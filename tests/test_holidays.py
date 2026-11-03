import threading
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from wdo_monster.core import Core
from wdo_monster.holidays import collect_holidays
from wdo_monster.jobs import Jobs
from wdo_monster.models import SP, Settings


@pytest.fixture
def api(monkeypatch):
    client = httpx.Client
    requests = []

    def install(handler):
        def respond(request):
            requests.append(request)
            return handler(request)

        monkeypatch.setattr(
            "wdo_monster.holidays.httpx.Client",
            lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs),
        )
        return requests

    return install


def test_collects_each_year_preserves_closures_and_blocks_sessions_and_rollover(api):
    from wdo_monster.broker import rollover_due

    requests = api(lambda r: httpx.Response(200, json=[{"date": f"{r.url.path[-4:]}-01-01"}]))
    settings = Settings(holidays=["2026-12-24"], calendar_valid_until="2027-12-31")
    updated = collect_holidays(settings, 2026, 2027)
    assert [str(r.url) for r in requests] == [
        "https://brasilapi.com.br/api/feriados/v1/2026",
        "https://brasilapi.com.br/api/feriados/v1/2027",
    ]
    assert updated.holidays == [date(2026, 1, 1), date(2026, 12, 24), date(2027, 1, 1)]
    assert settings.holidays == [date(2026, 12, 24)]
    assert updated.session(date(2027, 1, 1)) is None
    assert rollover_due(datetime(2027, 1, 4, tzinfo=SP), date(2026, 12, 31), updated)


@pytest.mark.parametrize(
    "body", [[], {}, [{"name": "Natal"}], [{"date": "invalid"}], [{"date": "2025-01-01"}], [None]]
)
def test_rejects_invalid_calendar(api, body):
    api(lambda r: httpx.Response(200, json=body))
    with pytest.raises(RuntimeError, match="2026.*Brasil API"):
        collect_holidays(Settings(), 2026, 2026)


@pytest.mark.parametrize("failure", ["timeout", "status", "json"])
def test_failure_does_not_partially_update_settings(api, failure):
    def respond(request):
        if request.url.path.endswith("2026"):
            return httpx.Response(200, json=[{"date": "2026-01-01"}])
        if failure == "timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        if failure == "status":
            return httpx.Response(503)
        return httpx.Response(200, text="invalid json")

    api(respond)
    settings = Settings(holidays=["2026-12-24"])
    with pytest.raises(RuntimeError, match="2027.*Brasil API"):
        collect_holidays(settings, 2026, 2027)
    assert settings.holidays == [date(2026, 12, 24)]


def make_core():
    core = object.__new__(Core)
    core.lock = threading.RLock()
    core.settings = Settings()
    core.store = Mock()
    core.broker = Mock(connected=False)
    core.running = False
    core.emergency_uncertain = set()
    core.journal_corrupt = False
    core.jobs = None
    return core


@pytest.mark.parametrize("year_offset", [-1, 0, 1])
def test_configure_collects_only_through_reviewed_year(api, year_offset):
    year = datetime.now(SP).year
    reviewed_year = year + year_offset
    requests = api(lambda r: httpx.Response(200, json=[{"date": f"{r.url.path[-4:]}-01-01"}]))
    core = make_core()
    core.configure(Settings(calendar_valid_until=date(reviewed_year, 12, 31)))
    years = list(range(min(year, reviewed_year), reviewed_year + 1))
    assert [int(r.url.path[-4:]) for r in requests] == years
    assert core.settings.holidays == [date(y, 1, 1) for y in years]
    assert core.store.config.call_args.args[1]["holidays"] == [f"{y}-01-01" for y in years]


def test_configure_failure_preserves_saved_settings(api):
    api(lambda r: httpx.Response(503))
    core = make_core()
    old = core.settings
    with pytest.raises(RuntimeError):
        core.configure(Settings(calendar_valid_until=datetime.now(SP).date()))
    assert core.settings is old
    core.store.config.assert_not_called()


def test_start_refreshes_legacy_calendar_and_refuses_holiday(api):
    today = datetime.now(SP).date()
    api(lambda r: httpx.Response(200, json=[{"date": f"{r.url.path[-4:]}-{today:%m-%d}"}]))
    core = make_core()
    core.settings = Settings(symbol="WDOZ26", calendar_valid_until=today)
    with pytest.raises(ValueError, match="calendário válido"):
        core.enable()
    assert today in core.settings.holidays
    assert not core.running


def test_backtest_collects_historical_years_before_replay(api, monkeypatch):
    requests = api(lambda r: httpx.Response(200, json=[{"date": f"{r.url.path[-4:]}-01-01"}]))
    replay = Mock(return_value={})
    monkeypatch.setattr("wdo_monster.jobs.replay", replay)
    jobs = object.__new__(Jobs)
    jobs.store = Mock()
    request = SimpleNamespace(
        symbol="WDOZ25", start=datetime(2024, 12, 30, tzinfo=SP), end=datetime(2025, 1, 2, tzinfo=SP)
    )
    jobs._backtest("job", {}, request, None, Settings())
    assert len(requests) == 2
    assert date(2025, 1, 1) in replay.call_args.args[-1].holidays


def test_backtest_api_failure_is_recorded_without_replay(api, monkeypatch):
    api(lambda r: httpx.Response(503))
    replay = Mock()
    monkeypatch.setattr("wdo_monster.jobs.replay", replay)
    jobs = object.__new__(Jobs)
    jobs.store = Mock()
    request = SimpleNamespace(start=datetime(2025, 1, 1, tzinfo=SP), end=datetime(2025, 1, 2, tzinfo=SP))
    jobs._backtest("job", {}, request, None, Settings())
    replay.assert_not_called()
    assert "status='failed'" in jobs.store.query.call_args.args[0]
    assert "Brasil API" in jobs.store.query.call_args.args[1][0]
