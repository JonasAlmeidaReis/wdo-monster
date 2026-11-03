import json
import threading
from datetime import datetime, timedelta
from importlib.resources import files
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from wdo_monster.bootstrap import build_candles, contracts, contract_window, prepare, previous_symbol
from wdo_monster.jobs import Jobs
from wdo_monster.models import SP, Contract, Settings, Tick


@pytest.fixture
def setup_job(monkeypatch):
    now = datetime(2026, 11, 3, 9, tzinfo=SP)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr("wdo_monster.bootstrap.datetime", Clock)
    monkeypatch.setattr("wdo_monster.bootstrap.collect_holidays", lambda settings, *args: settings)
    monkeypatch.setattr("wdo_monster.bootstrap.build_candles", Mock())
    catalog = json.loads(files("wdo_monster").joinpath("catalog.json").read_text(encoding="utf-8"))
    seeds = [dict(s, id=i) for i, s in enumerate(catalog, 1)]
    metadata = Contract(symbol="WDOX26", tick_size="0.5", tick_value="5",
                        expiration=datetime(2026, 10, 30, 18, tzinfo=SP))
    current_metadata = metadata.model_copy(update={
        "symbol": "WDOZ26", "expiration": datetime(2026, 11, 30, 18, tzinfo=SP),
    })
    store = Mock()
    store.query.side_effect = lambda sql, args=(): seeds if "FROM strategies" in sql else []

    def one(sql, args=()):
        if "FROM contracts" in sql:
            contract = current_metadata if args[0] == "WDOZ26" else metadata
            return {"data": contract.model_dump(mode="json")}
        if "WHERE id=" in sql:
            return dict(status="completed", error=None, result={"ticks": 100})
        return None

    store.one.side_effect = one
    store.strategy.side_effect = lambda sid: seeds[sid - 1]
    broker = Mock()
    broker.positions.return_value = broker.orders.return_value = []
    broker.symbols.return_value = [
        dict(name="WDOZ26", expiration_time=datetime(2026, 11, 30, 18, tzinfo=SP).timestamp()),
        dict(name="WDOX26", expiration_time=metadata.expiration.timestamp()),
        dict(name="WDOF27", expiration_time=datetime(2026, 12, 30, 18, tzinfo=SP).timestamp()),
    ]
    broker.contract.side_effect = lambda symbol, **kwargs: current_metadata if symbol == "WDOZ26" else metadata
    core = Mock(settings=Settings(), broker=broker, running=False, emergency_uncertain=set())
    core.connect.return_value = {"login": 123, "demo": True}
    core.configure.side_effect = lambda value: setattr(core, "settings", value)
    jobs = SimpleNamespace(core=core, store=store, initial_status={}, setup_running=True, closed=False,
                           _collect=Mock(), _backtest=Mock(), messages=[])

    def notice(status, message, **data):
        jobs.initial_status = {**jobs.initial_status, **data, "status": status, "message": message}
        jobs.messages.append(message)

    jobs.setup_notice = notice
    return jobs


def test_first_install_collects_both_contracts_and_runs_exactly_seven_backtests(setup_job):
    jobs = setup_job
    prepare(jobs)
    assert jobs.initial_status["status"] == "completed"
    assert not jobs.setup_running
    assert jobs.core.settings.symbol == "WDOZ26"
    assert jobs.core.settings.calendar_valid_until is None
    requests = [call.args[1] for call in jobs._collect.call_args_list]
    assert requests[0].symbol == "WDOX26"
    assert requests[0].start == datetime(2026, 10, 1, tzinfo=SP)
    expired = [r for r in requests if r.symbol == "WDOX26"]
    current = [r for r in requests if r.symbol == "WDOZ26"]
    assert expired[-1].end == datetime(2026, 11, 1, tzinfo=SP)
    assert current[0].start == datetime(2026, 11, 1, tzinfo=SP)
    assert current[-1].end == datetime(2026, 11, 3, 9, tzinfo=SP)
    assert all(r.end - r.start <= timedelta(days=30) for r in requests)
    assert all(a.end == b.start for a, b in zip(current, current[1:]))
    assert len(jobs._backtest.call_args_list) == 7
    for call in jobs._backtest.call_args_list:
        request = call.args[2]
        assert request.capital == 1000
        assert request.symbol == "WDOX26"
    jobs.core.enable.assert_not_called()
    assert all(any(f"Etapa {n}/5" in message for message in jobs.messages) for n in range(1, 6))
    jobs.store.ingest.assert_called_once_with(
        "WDOZ26", [], checkpoint=int(datetime(2026, 11, 3, 9, tzinfo=SP).timestamp() * 1000),
    )


def test_resume_reuses_completed_collections_and_backtests(setup_job):
    jobs = setup_job
    original = jobs.store.one.side_effect

    def one(sql, args=()):
        if "FROM collection_runs" in sql:
            return {"result": {"ticks": 100}}
        if "FROM backtests" in sql:
            return {"id": "completed"}
        return original(sql, args)

    jobs.store.one.side_effect = one
    prepare(jobs)
    assert jobs.initial_status["status"] == "completed"
    jobs._collect.assert_not_called()
    jobs._backtest.assert_not_called()


def test_resume_clamps_a_previous_full_history_plan_to_the_operating_month(setup_job):
    jobs = setup_job
    prepare(jobs)
    jobs.initial_status["plan"]["current_start"] = datetime(2025, 10, 1, tzinfo=SP).isoformat()
    jobs.initial_status["plan"]["past_start"] = datetime(2026, 11, 1, tzinfo=SP).isoformat()
    jobs._collect.reset_mock()
    prepare(jobs)
    assert jobs.initial_status["status"] == "completed"
    current = [call.args[1] for call in jobs._collect.call_args_list if call.args[1].symbol == "WDOZ26"]
    assert current[0].start == datetime(2026, 11, 1, tzinfo=SP)
    assert jobs._collect.call_args_list[0].args[1].start == datetime(2026, 10, 1, tzinfo=SP)


@pytest.mark.parametrize("failure", ["empty", "collection", "backtest", "seed", "account", "exposure"])
def test_failure_is_visible_and_never_enables_trading(setup_job, failure):
    jobs = setup_job
    original = jobs.store.one.side_effect
    if failure == "seed":
        jobs.store.query.side_effect = lambda *args: []
    elif failure == "account":
        jobs.initial_status["account"] = 456
    elif failure == "exposure":
        jobs.core.broker.positions.return_value = [{"ticket": 1}]
    else:
        def one(sql, args=()):
            if "WHERE id=" in sql:
                if failure == "backtest" and "FROM backtests" in sql:
                    return dict(status="failed", error="Falha de simulação")
                if "FROM collection_runs" in sql:
                    return dict(status="failed" if failure == "collection" else "completed",
                                result={"ticks": 0 if failure == "empty" else 100}, error="Falha MT5")
            return original(sql, args)

        jobs.store.one.side_effect = one
    prepare(jobs)
    assert jobs.initial_status["status"] == "failed"
    assert "retome" in jobs.initial_status["message"]
    assert not jobs.setup_running
    jobs.core.enable.assert_not_called()
    jobs.store.ingest.assert_not_called()


@pytest.mark.parametrize("configured,status,expected", [(False, None, True), (True, None, False),
                                                       (True, "failed", True), (True, "completed", False)])
def test_automatic_setup_only_applies_to_new_or_incomplete_installations(configured, status, expected):
    jobs = object.__new__(Jobs)
    jobs.lock = threading.Lock()
    jobs.setup_running = False
    jobs.initial_status = {"status": status} if status else None
    jobs.core = SimpleNamespace(settings=Settings(symbol="WDOZ26" if configured else ""))
    jobs._submit = Mock()
    jobs.setup_notice = Mock()
    jobs.initial_setup()
    jobs.initial_setup()
    assert jobs._submit.call_count == int(expected)


def test_contract_selection_ignores_continuous_custom_and_disabled_symbols():
    now = datetime(2026, 11, 3, tzinfo=SP)
    before, after = now.timestamp() - 100, now.timestamp() + 100
    current, expired = contracts([
        dict(name="WDO$", expiration_time=0),
        dict(name="WDOX26", expiration_time=before),
        dict(name="WDOZ26", expiration_time=after),
        dict(name="custom", expiration_time=after - 1, custom=True),
        dict(name="disabled", expiration_time=after - 1, trade_mode=0),
        dict(name="later", expiration_time=after + 100),
    ], now)
    assert current["name"] == "WDOZ26"
    assert expired["name"] == "WDOX26"


@pytest.mark.parametrize("current,previous", [("WDOZ26", "WDOX26"), ("WDOF27", "WDOZ26")])
def test_previous_monthly_contract_handles_year_boundary(current, previous):
    assert previous_symbol(current) == previous


@pytest.mark.parametrize("symbol,start,end", [
    ("WDOX26", (2026, 10, 1), (2026, 11, 1)),
    ("WDOZ26", (2026, 11, 1), (2026, 12, 1)),
    ("WDOF27", (2026, 12, 1), (2027, 1, 1)),
    ("WDOH24", (2024, 2, 1), (2024, 3, 1)),
])
def test_collection_window_uses_month_code_including_year_boundary_and_leap_year(symbol, start, end):
    assert contract_window(symbol) == (datetime(*start, tzinfo=SP), datetime(*end, tzinfo=SP))


def test_missing_latest_expired_contract_does_not_silently_choose_an_older_one(setup_job):
    jobs = setup_job
    jobs.core.broker.symbols.return_value[1] = dict(
        name="WDOV26", expiration_time=datetime(2026, 9, 30, tzinfo=SP).timestamp(),
    )
    original = jobs.core.broker.contract.side_effect
    def contract(symbol, **kwargs):
        if symbol == "WDOX26":
            raise RuntimeError("WDOX26 indisponível")
        return original(symbol, **kwargs)

    jobs.core.broker.contract.side_effect = contract
    prepare(jobs)
    assert jobs.initial_status["status"] == "completed"
    assert any("WDOX26 indisponível" in message for message in jobs.messages)
    assert all(call.args[1].symbol == "WDOZ26" for call in jobs._collect.call_args_list)
    assert len(jobs._backtest.call_args_list) == 7
    assert all(call.args[2].symbol == "WDOZ26" for call in jobs._backtest.call_args_list)


@pytest.mark.parametrize("failure", ["metadata", "invalid_metadata", "collection", "empty"])
def test_expired_contract_failure_uses_current_period_for_backtests_and_resume(setup_job, failure):
    jobs = setup_job
    if failure in ("metadata", "invalid_metadata"):
        jobs.core.broker.symbols.return_value = jobs.core.broker.symbols.return_value[:1]
        original = jobs.core.broker.contract.side_effect

        def contract(symbol, **kwargs):
            if symbol == "WDOX26":
                if failure == "metadata":
                    raise RuntimeError("Símbolo ausente")
                return original(symbol, **kwargs).model_copy(update={"expiration": None})
            return original(symbol, **kwargs)

        jobs.core.broker.contract.side_effect = contract
    else:
        original = jobs.store.one.side_effect

        def one(sql, args=()):
            if "FROM collection_runs WHERE id=" in sql and jobs._collect.call_args.args[1].symbol == "WDOX26":
                return dict(status="failed" if failure == "collection" else "completed",
                            error="Falha MT5", result={"ticks": 0})
            return original(sql, args)

        jobs.store.one.side_effect = one
    for _ in range(2):
        jobs._collect.reset_mock()
        jobs._backtest.reset_mock()
        prepare(jobs)
        assert jobs.initial_status["status"] == "completed", jobs.initial_status
        assert jobs.initial_status["plan"]["expired"] is None
        assert any("backtests usarão" in message for message in jobs.messages)
        assert any(call.args[1].symbol == "WDOZ26" for call in jobs._collect.call_args_list)
        assert len(jobs._backtest.call_args_list) == 7
        for call in jobs._backtest.call_args_list:
            request, metadata = call.args[2:4]
            assert request.symbol == metadata.symbol == "WDOZ26"
            assert request.start == datetime(2026, 11, 1, tzinfo=SP)
            assert request.end == datetime(2026, 11, 3, 9, tzinfo=SP)
            assert request.capital == 1000
        jobs.core.enable.assert_not_called()


def test_shutdown_during_expired_collection_does_not_continue_to_current(setup_job):
    jobs = setup_job

    def close(*args):
        jobs.closed = True
        raise RuntimeError("Aplicação encerrada")

    jobs._collect.side_effect = close
    prepare(jobs)
    assert jobs.initial_status["status"] == "failed"
    assert jobs._collect.call_count == 1
    jobs._backtest.assert_not_called()


def test_historical_candles_are_built_from_trades_without_enabling_core():
    start = datetime(2026, 11, 3, 9, tzinfo=SP)
    ticks = [Tick(time_msc=int((start + timedelta(minutes=i)).timestamp() * 1000),
                  bid=5000, ask=5001, last=5000 + i, volume=1, flags=8) for i in range(7)]
    store = Mock()
    store.iter_ticks.return_value = ticks
    jobs = SimpleNamespace(store=store, closed=False)
    build_candles(jobs, dict(current="WDOZ26", current_start=start.isoformat(),
                             current_end=(start + timedelta(minutes=7)).isoformat()))
    rows = store.query.call_args.args[1][1].obj
    assert len([r for r in rows if r["timeframe"] == 1]) == 6
    five = [r for r in rows if r["timeframe"] == 5]
    assert len(five) == 1
    assert five[0]["data"]["volume"] == 5

