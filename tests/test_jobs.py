from types import SimpleNamespace
from datetime import datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import toon_format

from wdo_monster.jobs import Jobs
from wdo_monster.models import SP, Proposal, Tick
from strategy_examples import SEEDS
from wdo_monster.strategies import seed_code, seed_params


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


def test_switch_refuses_id_outside_approved_catalog(monkeypatch):
    from wdo_monster.models import SwitchChoice

    calls = []

    class Client:
        def __init__(self, **kwargs):
            self.responses = SimpleNamespace(
                parse=lambda **kwargs: SimpleNamespace(
                    output_parsed=SwitchChoice(strategy_id=999, reason="teste")
                )
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr("wdo_monster.jobs.OpenAI", Client)

    def query(statement, args=()):
        if statement.startswith("SELECT"):
            return [{"id": 1}]
        calls.append(statement)

    job = object.__new__(Jobs)
    job.api_key = "test"
    job.store = SimpleNamespace(query=query, event=lambda *args: None)
    job.core = SimpleNamespace(switch=lambda *args: calls.append("unsafe_switch"))
    job._ai(uuid4(), "switch", "gpt-6-luna", "market: test")
    assert "unsafe_switch" not in calls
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
