from types import SimpleNamespace
from datetime import datetime, timedelta
from importlib.resources import files
import json
from unittest.mock import Mock
from uuid import uuid4

import toon_format
import pytest

from wdo_monster.jobs import Jobs
from wdo_monster.models import SP, Proposal, Settings, SwitchChoice, Tick
from strategy_examples import SEEDS
from wdo_monster.strategies import seed_code, seed_params


@pytest.fixture
def market_now(monkeypatch):
    now = datetime(2026, 11, 3, 9, 10, tzinfo=SP)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr("wdo_monster.jobs.datetime", Clock)
    return now


@pytest.mark.parametrize("expert,count,age,catching_up,allowed", [
    (False, 0, 1, False, False),
    (False, 1, 1, False, False),
    (False, 9, 1, False, False),
    (False, 10, 1, True, False),
    (False, 10, 20, False, False),
    (False, 10, 1, False, True),
    (False, 60, 1, False, True),
    (True, 1, 1, False, False),
    (True, 60, 1, False, True),
])
def test_ai_requires_fresh_data_before_submitting(expert, count, age, catching_up, allowed, market_now):
    now = market_now
    last = int((now - timedelta(minutes=age)).timestamp() * 1000)
    strategy = dict(id=1, family="test", version=1, name="test", description="test",
                    params={"timeframe": 1}, hash="test", code="test")
    candles = [dict(timeframe=1, data={"time_msc": last - i * 60_000}) for i in range(count)]
    job = object.__new__(Jobs)
    job.expert_not_before = datetime(2026, 10, 1, tzinfo=SP)
    job.api_key = "test"
    job.core = SimpleNamespace(settings=Settings(symbol="WDOZ26"), day=None,
                               collector=SimpleNamespace(catching_up=catching_up))
    job.store = Mock()
    job.store.query.side_effect = [[strategy], candles, []]
    job.store.one.return_value = {"id": "run"}
    job._submit = Mock()
    if allowed:
        job.ai("expert" if expert else "switch")
        job._submit.assert_called_once()
    else:
        with pytest.raises(ValueError):
            job.ai("expert" if expert else "switch")
        job._submit.assert_not_called()
        job.store.one.assert_not_called()


def test_hourly_switch_recovers_missed_minute_without_duplicate_startup():
    job = object.__new__(Jobs)
    job.expert_not_before = datetime(2026, 10, 1, tzinfo=SP)
    job.api_key, job.last_scheduled = "test", None
    now = datetime(2026, 11, 3, 10, 3, tzinfo=SP)
    job.core = SimpleNamespace(running=True, settings=Settings(calendar_valid_until=now.date()),
                               bars={1: SimpleNamespace(closed=[])})
    runs = set()
    job.store = SimpleNamespace(one=lambda query, args: (
        {"id": "run"} if "expert" in query or args[0] in runs else None
    ))
    job.ai = Mock(side_effect=lambda kind, period: runs.add(period))
    job.schedule(now)
    job.schedule(now + timedelta(minutes=1))
    job.schedule(now + timedelta(hours=1))
    assert job.ai.call_args_list == [
        (("switch", "hour:2026-11-03T10"),), (("switch", "hour:2026-11-03T11"),),
    ]
    job.core.emergency_uncertain = {"pending"}
    job.schedule(now + timedelta(hours=2))
    assert job.ai.call_count == 2
    job.core.emergency_uncertain = set()
    job.core.day = {"blocked": True}
    job.schedule(now + timedelta(hours=3))
    assert job.ai.call_count == 2
    job.core.running = False
    job.schedule(now + timedelta(hours=4))
    assert job.ai.call_count == 2


def test_switch_offers_all_strategies_after_ten_minutes_but_expert_still_requires_warmup(market_now):
    job = object.__new__(Jobs)
    job.expert_not_before = datetime(2026, 10, 1, tzinfo=SP)
    job.core = SimpleNamespace(settings=Settings(symbol="WDOZ26"), day=None,
                               collector=SimpleNamespace(catching_up=False))
    stamp = int(market_now.timestamp() * 1000)
    strategies = [dict(strategy, id=index, family="test", version=1) for index, strategy in enumerate(
        json.loads(files("wdo_monster").joinpath("catalog.json").read_text(encoding="utf-8")), 1
    )]
    candles = [dict(timeframe=1, data={"time_msc": stamp - i * 60_000}) for i in range(1, 11)]
    candles.append(dict(timeframe=5, data={"time_msc": stamp - 5 * 60_000}))
    job.store = Mock()
    job.store.query.side_effect = [strategies, candles, []]
    assert [s["id"] for s in job.context()["strategies"]] == list(range(1, 8))
    job.store.query.side_effect = [strategies, candles, []]
    with pytest.raises(ValueError, match="EXPERT aguarda"):
        job.context(expert=True)


@pytest.mark.parametrize("hour,minute,opening,holiday,expected", [
    (9, 9, None, False, False),
    (9, 10, None, False, True),
    (9, 11, None, False, True),
    (10, 9, "10:00", False, False),
    (10, 10, "10:00", False, True),
    (9, 10, None, True, False),
    (16, 45, None, False, False),
])
def test_switch_analysis_starts_ten_minutes_after_opening(hour, minute, opening, holiday, expected):
    job = object.__new__(Jobs)
    job.expert_not_before = datetime(2026, 10, 1, tzinfo=SP)
    job.api_key, job.last_scheduled = "test", None
    now = datetime(2026, 11, 3, hour, minute, tzinfo=SP)
    day = now.date().isoformat()
    settings = Settings(calendar_valid_until=now.date(),
                        session_starts={day: opening} if opening else {},
                        holidays=[now.date()] if holiday else [])
    job.core = SimpleNamespace(running=True, settings=settings, bars={1: SimpleNamespace(closed=[])})
    job.store = SimpleNamespace(one=lambda query, args: {"id": "run"} if "expert" in query else None)
    job.ai = Mock()
    job.schedule(now)
    assert job.ai.called == expected


def test_switch_retries_within_0910_when_tenth_candle_arrives():
    now = datetime(2026, 11, 3, 9, 10, tzinfo=SP)
    job = object.__new__(Jobs)
    job.expert_not_before = datetime(2026, 10, 1, tzinfo=SP)
    job.api_key, job.last_scheduled = "test", None
    job.core = SimpleNamespace(running=True, settings=Settings(calendar_valid_until=now.date()),
                               bars={1: SimpleNamespace(closed=[])})
    job.store = SimpleNamespace(one=lambda query, args: {"id": "run"} if "expert" in query else None)
    job.ai = Mock(side_effect=[ValueError("Aguardando candles"), None])
    with pytest.raises(ValueError):
        job.schedule(now)
    job.schedule(now + timedelta(seconds=1))
    assert job.ai.call_count == 1
    job.core.bars[1].closed.append({"time_msc": int(now.timestamp() * 1000) - 60_000})
    job.schedule(now + timedelta(seconds=2))
    job.schedule(now + timedelta(seconds=3))
    assert job.ai.call_count == 2


def test_switch_does_not_use_yesterdays_candles_for_opening(market_now):
    job = object.__new__(Jobs)
    job.expert_not_before = datetime(2026, 10, 1, tzinfo=SP)
    job.core = SimpleNamespace(settings=Settings(symbol="WDOZ26"),
                               collector=SimpleNamespace(catching_up=False))
    stamp = int(market_now.timestamp() * 1000)
    candles = [dict(timeframe=1, data={"time_msc": stamp - 86_400_000 - i * 60_000})
               for i in range(10)]
    candles.append(dict(timeframe=1, data={"time_msc": stamp - 60_000}))
    job.store = Mock()
    job.store.query.side_effect = [[{"params": {"timeframe": 1}}], candles, []]
    with pytest.raises(ValueError, match="10 minutos"):
        job.context()


def test_switch_schema_requires_a_positive_strategy_id():
    from pydantic import ValidationError

    for strategy_id in (None, 0, -1):
        with pytest.raises(ValidationError):
            SwitchChoice(strategy_id=strategy_id, reason="teste")


def test_expert_persists_pending_without_automatically_backtesting(monkeypatch):
    calls = []
    proposal = Proposal(
        name="EXPERT teste",
        description="Hipótese",
        code=seed_code(SEEDS[0]),
        params=seed_params(SEEDS[0]),
        parent_id=None,
    )

    class Client:
        def __init__(self, **kwargs):
            self.responses = SimpleNamespace(parse=self.parse)

        def parse(self, **kwargs):
            assert kwargs["model"] == "gpt-6-astra"
            assert toon_format.decode(kwargs["input"][1]["content"]) == {"market": "test"}
            return SimpleNamespace(output_parsed=proposal)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr("wdo_monster.jobs.OpenAI", Client)

    def save(*args):
        calls.append(("save", args))
        return {"id": 99}

    job = object.__new__(Jobs)
    job.expert_not_before = datetime(2026, 10, 1, tzinfo=SP)
    job.api_key = "test-key"
    job.store = SimpleNamespace(
        add_strategy=save,
        query=lambda *args: calls.append(("query", args)),
        event=lambda *args: calls.append(("event", args)),
    )
    job.core = SimpleNamespace(switch=lambda *args: calls.append(("switch", args)))
    job._ai(uuid4(), "expert", "gpt-6-astra", toon_format.encode({"market": "test"}))
    assert calls[0][0] == "save"
    assert calls[0][1][4] == "expert"
    assert len(calls) == 2
    assert calls[1][0] == "query"
    assert "status='completed'" in calls[1][1][0]


@pytest.mark.parametrize("strategy_id,approved_id,applied", [
    (1, 1, True), (4, 4, True), (5, 5, True), (6, 6, True), (999, 1, False), (999, 999, False)
])
def test_switch_applies_only_an_approved_strategy_from_the_supplied_catalog(
    monkeypatch, strategy_id, approved_id, applied
):
    calls = []

    class Client:
        def __init__(self, **kwargs):
            self.responses = SimpleNamespace(parse=self.parse)

        def parse(self, **kwargs):
            prompt = kwargs["input"][0]["content"]
            assert "incluindo agressivas e muito agressivas" in prompt
            assert "melhor alternativa de outro timeframe" in prompt
            assert "Não altere parâmetros nem limites" in prompt
            return SimpleNamespace(output_parsed=SwitchChoice(strategy_id=strategy_id, reason="teste"))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr("wdo_monster.jobs.OpenAI", Client)

    def query(statement, args=()):
        if statement.startswith("SELECT"):
            return [{"id": approved_id}]
        calls.append(statement)

    job = object.__new__(Jobs)
    job.expert_not_before = datetime(2026, 10, 1, tzinfo=SP)
    job.api_key = "test"
    job.store = SimpleNamespace(query=query, event=lambda *args: None)
    job.core = SimpleNamespace(switch=Mock(return_value=True))
    supplied_id = strategy_id if applied else 1
    job._ai(uuid4(), "switch", "gpt-6-luna", toon_format.encode({"strategies": [{"id": supplied_id}]}))
    if applied:
        job.core.switch.assert_called_once_with(strategy_id, "teste")
        assert "status='completed'" in calls[0]
    else:
        job.core.switch.assert_not_called()
        assert "status='failed'" in calls[0]


def test_historical_collection_never_advances_live_checkpoint():
    start = datetime(2026, 10, 30, 9, tzinfo=SP)
    tick = Tick(time_msc=int(start.timestamp() * 1000), bid=5000, ask=5001)
    jobs = object.__new__(Jobs)
    jobs.store = Mock()
    jobs.core = SimpleNamespace(broker=Mock())
    jobs.core.broker.ticks.side_effect = [[tick], []]
    jobs._collect("job", SimpleNamespace(symbol="WDOZ26", start=start, end=start + timedelta(minutes=2)))
    assert [call.args for call in jobs.store.ingest.call_args_list] == [("WDOZ26", [tick]), ("WDOZ26", [])]
    assert "status='completed'" in jobs.store.query.call_args.args[0]


def test_switch_context_excludes_backtests_and_account_results(market_now):
    job = object.__new__(Jobs)
    job.core = SimpleNamespace(settings=Settings(symbol="WDOZ26"), day={"e0": "1000"},
                               collector=SimpleNamespace(catching_up=False))
    stamp = int(market_now.timestamp() * 1000)
    strategy = dict(id=1, family="test", version=1, name="test", description="test",
                    params={"timeframe": 1}, hash="test")
    job.store = Mock()
    job.store.query.side_effect = [[strategy], [
        dict(timeframe=1, data={"time_msc": stamp - i * 60_000}) for i in range(1, 11)
    ]]
    context = job.context()
    assert "backtests" not in context
    assert "account_day" not in context
    assert not any("FROM backtests" in call.args[0] for call in job.store.query.call_args_list)
    query, args = job.store.query.call_args.args
    assert "time_msc >=" in query and args[1] is False
    assert datetime.fromtimestamp(args[2] / 1000, SP).date() == market_now.date()


def test_expert_waits_a_week_for_manual_and_scheduled_runs(market_now):
    job = object.__new__(Jobs)
    job.api_key, job.last_scheduled = "test", None
    job.expert_not_before = market_now + timedelta(days=7)
    job.core = SimpleNamespace(running=False, settings=Settings(calendar_valid_until=market_now.date()),
                               bars={1: SimpleNamespace(closed=[])})
    job.store = Mock()
    job.context = Mock()
    job._submit = Mock()
    with pytest.raises(ValueError, match="uma semana"):
        job.ai("expert")
    job.context.assert_not_called()
    job.ai = Mock()
    job.schedule(market_now)
    job.ai.assert_not_called()
    job.store.one.return_value = None
    # A primeira sexta-feira após os sete dias; não recupera a semana anterior à instalação.
    friday = datetime(2026, 11, 13, 17, tzinfo=SP)
    job.schedule(friday - timedelta(seconds=1))
    job.ai.assert_not_called()
    job.schedule(friday)
    job.ai.assert_called_once_with("expert", "week:2026-11-13")


def test_ai_records_usage_even_when_switch_choice_is_rejected(monkeypatch):
    from wdo_monster.jobs import estimated_cost
    usage = dict(input_tokens=1000, input_tokens_details={"cached_tokens": 200}, output_tokens=100)
    from decimal import Decimal
    assert estimated_cost("gpt-6-luna", usage) == Decimal("0.000132")
    assert estimated_cost("unknown", usage) is None
    assert estimated_cost("gpt-6-luna", usage, "priority") is None
    job = object.__new__(Jobs)
    job.api_key, job.store = "test", Mock()
    job.store.query.return_value = []
    job.core = Mock()
    client = Mock()
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    client.responses.parse.return_value = SimpleNamespace(id="resp_test", service_tier="default",
        usage=SimpleNamespace(model_dump=lambda **kwargs: usage),
        output_parsed=SwitchChoice(strategy_id=99, reason="teste"))
    monkeypatch.setattr("wdo_monster.jobs.OpenAI", lambda **kwargs: client)
    job._ai("job", "switch", "gpt-6-luna", toon_format.encode({"strategies": [{"id": 1}]}))
    first = job.store.query.call_args_list[0]
    assert "estimated_cost_usd" in first.args[0]
    assert first.args[1][0] == "resp_test"
    assert first.args[1][2] == estimated_cost("gpt-6-luna", usage)
    assert "status='failed'" in job.store.query.call_args.args[0]
    job.core.switch.assert_not_called()
