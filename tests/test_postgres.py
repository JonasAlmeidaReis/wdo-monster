"""Real PostgreSQL integration. Set WDO_TEST_DATABASE_URL to a disposable database."""

import os
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import SecretStr

from wdo_monster.api import create_app
from wdo_monster.core import Core
from wdo_monster.db import Store, jb, strategy_hash
from wdo_monster.models import D, SP, Settings, Tick
from wdo_monster.strategies import SEEDS, seed_code, seed_params


@pytest.fixture
def store():
    dsn = os.environ.get("WDO_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("WDO_TEST_DATABASE_URL não configurada")
    schema = "test_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    store = Store(make_conninfo(dsn, options=f"-c search_path={schema}"))
    store.migrate()
    try:
        yield store
    finally:
        store.close()
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def add(store, code=seed_code(SEEDS[0])):
    return store.add_strategy("Teste", "Descrição", code, seed_params(SEEDS[0]).model_dump(mode="json"))


def test_migration_seed_idempotence_and_pending_never_executes(store):
    store.migrate()
    store.seed()
    store.seed()
    assert len(store.query("SELECT id FROM strategies")) == 6
    rows = store.query("SELECT * FROM strategies")
    assert {r["code"] for r in rows} == {seed_code(seed) for seed in SEEDS}
    assert all(r["version"] == 1 and r["status"] == "approved" and r["approved_at"] for r in rows)
    assert all(r["hash"] == strategy_hash(r["code"], r["params"]) for r in rows)
    row = add(store, "raise RuntimeError('not executed')\n" + seed_code(SEEDS[0]))
    assert row["status"] == "pending"
    assert store.strategy(row["id"])["code"].startswith("raise")


def test_seed_preserves_existing_code_and_parameters(store):
    for i, seed in enumerate(SEEDS[:2]):
        params = seed_params(seed).model_dump(mode="json")
        if i:
            params["stop_atr"] = "3"
        store.add_strategy(
            seed[0],
            "Editada",
            seed_code(seed) if i else "# editada\n" + seed_code(seed),
            params,
            origin="seed",
            approved=True,
        )
    store.seed()
    assert len(store.query("SELECT id FROM strategies")) == 6


def test_approval_requires_completed_backtest_of_same_hash(store):
    row = add(store)
    with pytest.raises(ValueError, match="backtest"):
        store.review(row["id"], True)
    store.query(
        "INSERT INTO backtests(id,strategy_id,strategy_hash,request,status) VALUES (%s,%s,'wrong','{}','completed')",
        (uuid4(), row["id"]),
    )
    with pytest.raises(ValueError, match="backtest"):
        store.review(row["id"], True)
    store.query(
        "INSERT INTO backtests(id,strategy_id,strategy_hash,request,status) VALUES (%s,%s,%s,'{}','completed')",
        (uuid4(), row["id"], row["hash"]),
    )
    store.review(row["id"], True)
    assert store.strategy(row["id"])["status"] == "approved"
    newer = store.add_strategy("Nova", "Alteração", row["code"], row["params"], parent_id=row["id"])
    assert newer["family"] == row["family"]
    assert newer["version"] == 2
    assert newer["status"] == "pending"


def test_tick_ingestion_preserves_identical_rows_and_overlap(store):
    stamp = int(datetime(2026, 10, 30, tzinfo=SP).timestamp() * 1000)
    tick = Tick(time_msc=stamp, bid=5000, ask="5000.5", last=5000, flags=8)
    store.ingest("WDOZ26", [tick, tick], stamp)
    store.ingest("WDOZ26", [tick, tick, tick], stamp)
    rows = list(store.iter_ticks("WDOZ26", tick.dt, tick.dt + timedelta(seconds=1)))
    assert len(rows) == 3
    assert store.one("SELECT time_msc FROM checkpoints")["time_msc"] == stamp


def test_global_and_family_blocks_survive_new_core(store):
    now = datetime.now(SP)
    store.query(
        "INSERT INTO trading_days(account,day,e0,blocked,blocked_families) VALUES (123,%s,10000,true,%s)",
        (now.date(), jb(["family-one"])),
    )
    broker = SimpleNamespace(history=lambda *args: [], connected=False)
    core = Core(store, broker)
    core._ensure_day(now, {"login": 123, "equity": 9000}, [])
    assert core.day["e0"] == 10000
    assert core.day["blocked"] is True
    assert core.day["blocked_families"] == ["family-one"]


def test_switch_refusal_is_not_queued(store):
    store.seed()
    first, second = store.query("SELECT * FROM strategies ORDER BY id LIMIT 2")
    broker = SimpleNamespace(positions=lambda: [{"ticket": 1}], orders=lambda: [], connected=False)
    core = Core(store, broker)
    core.active = first
    assert not core.switch(second["id"], "teste")
    assert core.active["id"] == first["id"]
    assert core.pending is None
    event = store.one("SELECT data FROM events WHERE kind='switch_decision'")["data"]
    assert event["rejected_reason"] == "Posição aberta"
    broker.positions = lambda: []
    assert core.active["id"] == first["id"]


def test_uncertain_send_persists_and_does_not_repeat(store):
    sent = []
    broker = SimpleNamespace(
        connected=False, send=lambda req, account: sent.append(req) or {"retcode": 10012}
    )
    core = Core(store, broker)
    core.settings = Settings(confirmed_account=123)
    core._send({"comment": ""}, "entry")
    assert len(sent) == 1
    assert store.one("SELECT status FROM order_intents")["status"] == "uncertain"
    assert core.emergency_uncertain


def test_api_auth_pending_backtest_routes_and_review(store):
    broker = SimpleNamespace(connected=False, shutdown=lambda: None)
    env = SimpleNamespace(
        database_url=SecretStr("unused"),
        api_token=SecretStr("test-api-token-1234567890123456"),
        openai_api_key=SecretStr(""),
        mt5_path="",
    )
    with TestClient(create_app(env, store, broker)) as client:
        assert client.get("/state").status_code == 401
        headers = {"Authorization": "Bearer " + env.api_token.get_secret_value()}
        assert client.get("/health", headers=headers).json()["demo_only"]
        rows = client.get("/strategies", headers=headers).json()
        assert len(rows) == 6
        proposal = dict(
            name="Gerada",
            description="Teste manual",
            code=seed_code(SEEDS[0]),
            params=rows[0]["params"],
            parent_id=None,
        )
        response = client.post("/strategies", json=proposal, headers=headers)
        assert response.status_code == 200
        sid = response.json()["id"]
        assert response.json()["status"] == "pending"
        assert client.post(f"/strategies/{sid}/approve", headers=headers).status_code == 400
        assert client.post(f"/strategies/{sid}/reject", headers=headers).status_code == 200
        with client.websocket_connect("/events/ws", headers=headers) as ws:
            assert "state" in ws.receive_json()


def test_global_limit_flattens_and_latches_even_when_paused(store, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    now = datetime.now(SP)
    broker = SimpleNamespace(
        connected=False, history=lambda *args: [], positions=lambda: [], orders=lambda: []
    )
    core = Core(store, broker)
    core.settings = Settings(confirmed_account=123)
    core._ensure_day(now, {"login": 123, "equity": 10000}, [])
    core._protect(now, {"login": 123, "equity": 9500}, {}, [])
    assert core.day["blocked"]
    assert not core.running
    assert store.one("SELECT blocked FROM trading_days")["blocked"]
    assert (tmp_path / ".local/emergency.jsonl").exists()


def test_individual_limit_does_not_block_other_families(store, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    store.seed()
    first = store.one("SELECT * FROM strategies ORDER BY id LIMIT 1")
    now = datetime.now(SP)
    broker = SimpleNamespace(
        connected=False, history=lambda *args: [], positions=lambda: [], orders=lambda: []
    )
    core = Core(store, broker)
    core.settings = Settings(confirmed_account=123)
    core.active = first
    core._ensure_day(now, {"login": 123, "equity": 10000}, [])
    store.query(
        "INSERT INTO deals(account,ticket,position_id,strategy_id,at,profit,data) VALUES (123,1,1,%s,%s,-75,'{}')",
        (first["id"], now),
    )
    core._protect(now, {"login": 123, "equity": 9925}, {}, [])
    assert not core.day["blocked"]
    assert core.day["blocked_families"] == [str(first["family"])]


def test_uncertain_intent_restored_on_restart(store):
    store.config("settings", Settings(confirmed_account=123).model_dump(mode="json"))
    sent = []
    broker = SimpleNamespace(
        connected=False, send=lambda req, account: sent.append(req) or {"retcode": 10012}
    )
    first = Core(store, broker)
    first._send({"comment": ""}, "entry")
    restored = Core(store, broker)
    assert restored.emergency_uncertain == first.emergency_uncertain


def test_pending_backtest_completes_through_jobs_and_can_be_approved(store, monkeypatch):
    import time
    from wdo_monster.jobs import Jobs
    from wdo_monster.models import BacktestRequest, Contract, StrategyParams

    monkeypatch.setattr("wdo_monster.jobs.collect_holidays", lambda settings, *years: settings)
    start = datetime(2026, 10, 30, 9, 15, tzinfo=SP)
    code = """def on_bar(context,state,params):
    if not state.get('entered'):
        state['entered']=True
        return {'side':'buy','stop_distance':1,'target_distance':1}
    return {'side':'none'}
"""
    strategy = store.add_strategy(
        "Pendente", "Backtest manual", code, StrategyParams(timeframe=1, risk_pct="1").model_dump(mode="json")
    )
    store.contract(Contract(symbol="WDOZ26", tick_size="0.5", tick_value=5))
    ticks = [
        Tick(
            time_msc=int((start + timedelta(seconds=s)).timestamp() * 1000),
            bid=p,
            ask=D(p) + D("0.5"),
            last=p,
            flags=8,
            volume=10,
        )
        for s, p in [(0, 5000), (60, 5000), (61, 5000), (62, 5002), (120, 5002)]
    ]
    store.ingest("WDOZ26", ticks, ticks[-1].time_msc)
    core = SimpleNamespace(settings=Settings(calendar_valid_until=start.date()))
    jobs = Jobs(store, core, "")
    try:
        job_id = jobs.backtest(
            BacktestRequest(
                strategy_id=strategy["id"],
                symbol="WDOZ26",
                start=start,
                end=start + timedelta(hours=8),
                slippage_ticks=0,
            )
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            result = store.one("SELECT * FROM backtests WHERE id=%s", (job_id,))
            if result["status"] in ("failed", "completed"):
                break
            time.sleep(0.05)
        assert result["status"] == "completed", result["error"]
        assert D(result["result"]["profit"]) == 15
        assert store.strategy(strategy["id"])["status"] == "pending"
        store.review(strategy["id"], True)
        assert store.strategy(strategy["id"])["status"] == "approved"
    finally:
        jobs.close()


def test_partial_fill_is_recorded_once_and_owned_after_reconciliation(store, monkeypatch, tmp_path):
    from wdo_monster.broker import MAGIC
    from wdo_monster.models import Contract, Signal, StrategyParams

    monkeypatch.chdir(tmp_path)
    store.seed()
    strategy = store.query("SELECT * FROM strategies ORDER BY id")[2]
    now = datetime.now(SP)
    account = dict(login=123, equity=10000)
    positions, sent = [], []
    tick = Tick(time_msc=int(now.timestamp() * 1000), bid=5000, ask="5000.5", last=5000, flags=8)

    def send(request, account_id):
        sent.append(request)
        positions.append(
            dict(
                ticket=101,
                identifier=101,
                magic=MAGIC,
                symbol="WDOZ26",
                type=0,
                profit=0,
                volume=1,
                sl=request["sl"],
                tp=request["tp"],
            )
        )
        return dict(retcode=10010, order=1, deal=1, volume=1)

    def entry(contract, signal, volume, stop, target, comment, price):
        return dict(
            action=1,
            symbol=contract.symbol,
            type=0,
            volume=float(volume),
            price=float(price),
            sl=float(stop),
            tp=float(target),
            comment=comment,
        )

    history = []
    broker = SimpleNamespace(
        connected=False,
        guard=lambda account_id: account,
        positions=lambda: positions,
        orders=lambda: [],
        quote=lambda symbol: tick,
        entry_request=entry,
        send=send,
        history=lambda *args: history,
    )
    core = Core(store, broker)
    core.settings = Settings(confirmed_account=123)
    core.active = strategy
    core.runner = SimpleNamespace(filled=lambda *args: None, state={})
    core.contract = Contract(symbol="WDOZ26", tick_size="0.5", tick_value=5)
    core._ensure_day(now, account, [])
    core._enter(
        Signal(side="buy", stop_distance=1, target_distance=2),
        tick,
        StrategyParams.model_validate(strategy["params"]),
        now,
    )
    assert len(sent) == 1
    assert sent[0]["volume"] == 2
    assert positions[0]["volume"] == 1
    assert store.one("SELECT status FROM order_intents")["status"] == "confirmed"
    history.append(
        dict(
            ticket=1,
            position_id=101,
            order=1,
            type=0,
            profit=0,
            time_msc=tick.time_msc,
            comment=sent[0]["comment"],
        )
    )
    owners, _ = core._sync(now, account)
    assert owners[101] == strategy["id"]
    core._enter(
        Signal(side="buy", stop_distance=1, target_distance=2),
        tick,
        StrategyParams.model_validate(strategy["params"]),
        now,
    )
    assert len(sent) == 1


def test_warmup_uses_closed_candles_and_rebuilds_only_current_bar(store):
    start = datetime(2026, 10, 30, 9, 0, tzinfo=SP)
    stamp = int(start.timestamp() * 1000)
    old_bar = dict(time_msc=stamp - 60000, open=4999, high=4999, low=4999, close=4999, volume=1)
    store.query("INSERT INTO candles VALUES ('WDOZ26',1,%s,%s)", (old_bar["time_msc"], jb(old_bar)))
    data = [
        Tick(time_msc=stamp + s, bid=p, ask=D(p) + D("0.5"), last=p, flags=8, volume=1)
        for s, p in [(0, 5000), (1000, 5001), (2000, 9999)]
    ]
    store.ingest("WDOZ26", data, stamp + 2000)
    core = Core(store, SimpleNamespace())
    core.settings = Settings(symbol="WDOZ26")
    core._warmup(stamp + 2000)
    assert core.bars[1].closed == [old_bar]
    assert core.bars[1].current["close"] == 5001
    core.bars[1].push(data[-1])
    assert core.bars[1].current["close"] == 9999


def test_switch_persistence_failure_preserves_old_code_and_strategy(store, monkeypatch):
    store.seed()
    first, second = store.query("SELECT * FROM strategies ORDER BY id LIMIT 2")
    broker = SimpleNamespace(positions=lambda: [], orders=lambda: [])
    core = Core(store, broker)
    core.active = first
    closed = []
    old = SimpleNamespace(close=lambda: closed.append("old"))
    new = SimpleNamespace(close=lambda: closed.append("new"))
    core.runner = old
    monkeypatch.setattr(core, "_prepare_runner", lambda strategy: new)

    def fail(*args):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(store, "config", fail)
    with pytest.raises(RuntimeError):
        core.switch(second["id"], "teste")
    assert core.active["id"] == first["id"]
    assert core.runner is old
    assert closed == ["new"]
