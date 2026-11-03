"""Real PostgreSQL integration. Set WDO_TEST_DATABASE_URL to a disposable database."""

import json
import os
from importlib.resources import files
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
from strategy_examples import SEEDS
from wdo_monster.strategies import seed_code, seed_params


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
    assert len(store.query("SELECT id FROM strategies")) == 7
    rows = store.query("SELECT * FROM strategies")
    catalog = json.loads(files("wdo_monster").joinpath("catalog.json").read_text(encoding="utf-8"))
    assert len(catalog) == 7
    expected = {s["name"]: s for s in catalog}
    for row in rows:
        assert {k: row[k] for k in expected[row["name"]]} == expected[row["name"]]
        assert row["params"]["max_contracts"] == 1
    assert store.query("SELECT id FROM backtests") == []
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
    assert len(store.query("SELECT id FROM strategies")) == 7


def test_initial_setup_end_to_end_uses_real_storage_and_backtest_engine(store, monkeypatch):
    from unittest.mock import Mock
    from wdo_monster import bootstrap
    from wdo_monster.jobs import Jobs
    from wdo_monster.models import Contract

    now = datetime(2026, 11, 3, 12, tzinfo=SP)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(bootstrap, "datetime", Clock)
    for module in ("wdo_monster.bootstrap", "wdo_monster.jobs", "wdo_monster.core"):
        monkeypatch.setattr(module + ".collect_holidays", lambda settings, *args: settings)
    store.seed()
    broker = Mock(connected=False)
    broker.mt5.ACCOUNT_TRADE_MODE_DEMO = 0
    account = dict(login=123, trade_mode=0, equity=1000, currency="BRL")

    def connect():
        broker.connected = True
        return account

    broker.connect.side_effect = connect
    broker.guard.return_value = account
    broker.positions.return_value = broker.orders.return_value = []
    expiration = datetime(2026, 10, 30, 18, tzinfo=SP)
    broker.symbols.return_value = [dict(name="WDOX26", expiration_time=expiration.timestamp()),
                                   dict(name="WDOZ26", expiration_time=(expiration + timedelta(days=30)).timestamp())]
    broker.contract.side_effect = lambda symbol, **kwargs: Contract(
        symbol=symbol, tick_size="0.5", tick_value="5", expiration=expiration if symbol == "WDOX26"
        else expiration + timedelta(days=30),
    )
    start = datetime(2026, 10, 1, 9, tzinfo=SP)
    ticks = [Tick(time_msc=int((start + timedelta(minutes=i)).timestamp() * 1000),
                  bid=5000, ask=5000.5, last=5000, volume=1, flags=8) for i in range(31)]
    current_ticks = [t.model_copy(update={"time_msc": t.time_msc + 33 * 86_400_000}) for t in ticks]
    broker.ticks.side_effect = lambda symbol, lo, hi: [
        t for t in (ticks if symbol == "WDOX26" else current_ticks) if lo <= t.time_msc <= hi
    ]
    core = Core(store, broker)
    jobs = Jobs(store, core, "")
    core.jobs = jobs
    jobs._submit = Mock()
    try:
        jobs.initial_setup()
        bootstrap.prepare(jobs)
        assert jobs.initial_status["status"] == "completed", jobs.initial_status
        rows = store.query("SELECT request,status,result FROM backtests")
        assert len(rows) == 7
        assert all(r["status"] == "completed" and r["request"]["capital"] == "1000" for r in rows)
        assert all(r["result"]["initial_capital"] == "1000" for r in rows)
        assert store.one("SELECT count(*) AS n FROM candles WHERE symbol='WDOZ26'")["n"] > 0
        assert store.one("SELECT symbol FROM checkpoints")["symbol"] == "WDOZ26"
        assert not core.running
        assert core.settings.symbol == "WDOZ26"
        assert core.settings.calendar_valid_until is None
        count = store.one("SELECT count(*) AS n FROM collection_runs")["n"]
        bootstrap.prepare(jobs)
        assert store.one("SELECT count(*) AS n FROM collection_runs")["n"] == count
        assert store.one("SELECT count(*) AS n FROM backtests")["n"] == 7
    finally:
        jobs.close()


def test_seed_does_not_recreate_a_seed_replaced_by_a_manual_version(store):
    store.seed()
    original = store.one("SELECT * FROM strategies WHERE name=%s", (SEEDS[0][0],))
    params = {**original["params"], "risk_pct": "2"}
    replacement = store.add_strategy(
        original["name"],
        "Versão selecionada",
        original["code"],
        params,
        parent_id=original["id"],
        origin="manual",
    )
    store.query("DELETE FROM strategies WHERE id=%s", (original["id"],))
    store.seed()
    store.seed()
    assert len(store.query("SELECT id FROM strategies")) == 7
    remaining = store.one("SELECT * FROM strategies WHERE name=%s", (original["name"],))
    assert remaining["id"] == replacement["id"]
    assert remaining["origin"] == "manual" and remaining["status"] == "pending"
    assert remaining["params"] == params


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


def test_empty_ingestion_never_rewinds_live_checkpoint(store):
    store.ingest("WDOZ26", [], 2000)
    store.ingest("WDOZ26", [], 1000)
    assert store.one("SELECT time_msc FROM checkpoints")["time_msc"] == 2000


def test_historical_ticks_leave_live_checkpoint_unchanged(store):
    stamp = int(datetime(2026, 10, 30, tzinfo=SP).timestamp() * 1000)
    tick = Tick(time_msc=stamp, bid=5000, ask="5000.5", last=5000, flags=8)
    store.ingest("WDOZ26", [tick])
    assert store.one("SELECT time_msc FROM checkpoints") is None
    store.ingest("WDOZ26", [], stamp - 1000)
    store.ingest("WDOZ26", [tick])
    store.ingest("WDOZ26", [])
    assert store.one("SELECT time_msc FROM checkpoints")["time_msc"] == stamp - 1000
    assert len(list(store.iter_ticks("WDOZ26", tick.dt, tick.dt + timedelta(seconds=1)))) == 1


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
        assert len(rows) == 7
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


@pytest.mark.parametrize("enabled", [False, True])
def test_global_limit_flattens_and_latches_even_when_paused(store, monkeypatch, tmp_path, enabled):
    monkeypatch.chdir(tmp_path)
    now = datetime.now(SP)
    broker = SimpleNamespace(
        connected=False, history=lambda *args: [], positions=lambda: [], orders=lambda: []
    )
    core = Core(store, broker)
    core.settings = Settings(confirmed_account=123)
    core.running = enabled
    core._ensure_day(now, {"login": 123, "equity": 10000}, [])
    core._protect(now, {"login": 123, "equity": 9500}, {}, [])
    assert core.day["blocked"]
    assert core.running == enabled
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
        "INSERT INTO deals(account,ticket,position_id,strategy_id,at,profit,data) VALUES (123,1,1,%s,%s,%s,'{}')",
        (first["id"], now, -D(first["params"]["daily_pct"]) * 100),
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


def test_old_uncertain_intent_is_reconciled_after_restart(store, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    store.config("settings", Settings(confirmed_account=123).model_dump(mode="json"))
    now = datetime.now(SP)
    old = now - timedelta(days=20)
    broker = SimpleNamespace(connected=False, send=lambda *args: {"retcode": 10012},
                             history=lambda *args: [])
    first = Core(store, broker)
    first._send({}, "entry")
    store.query("UPDATE order_intents SET created_at=%s", (old,))
    comment = next(iter(first.emergency_uncertain))
    broker.history_orders = lambda start, end: (
        [dict(comment=comment, state=4)] if start <= old <= end else []
    )
    restored = Core(store, broker)
    restored._sync(now, {"login": 123})
    assert store.one("SELECT status FROM order_intents")["status"] == "confirmed"
    assert not restored.emergency_uncertain


def test_known_rejection_survives_database_update_failure(store, monkeypatch, tmp_path):
    from wdo_monster.broker import OrderNotSent

    monkeypatch.chdir(tmp_path)
    store.config("settings", Settings(confirmed_account=123).model_dump(mode="json"))

    def reject(*args):
        raise OrderNotSent("Margem insuficiente")

    broker = SimpleNamespace(connected=False, send=reject)
    core = Core(store, broker)
    query = store.query

    def fail_update(statement, args=()):
        if statement.startswith("UPDATE order_intents SET status=%s"):
            raise RuntimeError("Banco indisponível")
        return query(statement, args)

    with monkeypatch.context() as patch:
        patch.setattr(store, "query", fail_update)
        with pytest.raises(RuntimeError, match="Banco indisponível"):
            core._send({}, "entry")
    assert store.one("SELECT status FROM order_intents")["status"] == "prepared"
    restored = Core(store, broker)
    assert store.one("SELECT status FROM order_intents")["status"] == "rejected"
    assert not restored.emergency_uncertain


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
        StrategyParams.model_validate({**strategy["params"], "max_contracts": 2}),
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
        StrategyParams.model_validate({**strategy["params"], "max_contracts": 2}),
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


def test_warmup_repairs_candles_when_only_ticks_and_checkpoint_were_committed(store):
    from wdo_monster.market import Bars

    start = datetime(2026, 10, 30, 9, tzinfo=SP)
    stamp = int(start.timestamp() * 1000)
    data = [Tick(time_msc=stamp + minutes * 60000, bid=5000, ask=5001, last=5000, flags=8, volume=2)
            for minutes in (0, 1, 5, 6)]
    store.ingest("WDOZ26", data, data[-1].time_msc)
    core = Core(store, SimpleNamespace())
    core.settings.symbol = "WDOZ26"
    for _ in range(2):
        core._warmup(data[-1].time_msc + 1)
        for period in (1, 5):
            expected = Bars(period)
            for tick in data:
                expected.push(tick)
            saved = store.query("SELECT data FROM candles WHERE timeframe=%s ORDER BY time_msc", (period,))
            assert [row["data"] for row in saved] == expected.closed == core.bars[period].closed
            assert core.bars[period].current == expected.current


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_reconciled_entry_restores_daily_flags_from_deals(store, monkeypatch, tmp_path, restart, side):
    monkeypatch.chdir(tmp_path)
    store.config("settings", Settings(confirmed_account=123).model_dump(mode="json"))
    strategy = add(store, """def on_bar(context, state, params):
    if state.get(context['day'] + 'buy') or state.get(context['day'] + 'sell'):
        return {'side': 'none'}
    return {'side': 'buy', 'stop_distance': 1, 'target_distance': 2}
""")
    store.config(f"state_{strategy['family']}", {"saved": 7})
    now = datetime.now(SP)
    deals = []
    broker = SimpleNamespace(connected=False, send=lambda *args: {"retcode": 10009 if restart else 10012},
                             history=lambda *args: deals, history_orders=lambda *args: [])
    core = Core(store, broker)
    core.active = strategy
    core.runner = core._prepare_runner(strategy)
    assert core.runner.evaluate({"day": now.date().isoformat()}).side == "buy"
    try:
        core._send({"type": 0 if side == "buy" else 1}, "entry", strategy["id"])
        comment = store.one("SELECT request FROM order_intents")["request"]["comment"]
        deal = dict(ticket=1, position_id=99, order=1, type=0 if side == "buy" else 1,
                    entry=0, profit=0, time_msc=int(now.timestamp() * 1000), comment=comment)
        deals.extend([deal, {**deal, "ticket": 2, "type": 1 - deal["type"], "entry": 1}])
        if restart:
            core.runner.close()
            core = Core(store, broker)
            core.active = strategy
        core._sync(now, {"login": 123})
        if restart:
            core.runner = core._prepare_runner(strategy)
        assert core.runner.state == {"saved": 7, now.date().isoformat() + side: True}
        assert core.runner.evaluate({"day": now.date().isoformat()}).side == "none"
        assert store.one("SELECT value FROM app_config WHERE key=%s",
                         (f"state_{strategy['family']}",))["value"] == core.runner.state
        assert not core.emergency_uncertain
    finally:
        if core.runner:
            core.runner.close()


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


def test_invalid_catalog_hash_rolls_back_initialization(store, monkeypatch, tmp_path):
    catalog = json.loads(files("wdo_monster").joinpath("catalog.json").read_text(encoding="utf-8"))
    catalog[-1]["hash"] = "invalid"
    (tmp_path / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    monkeypatch.setattr("wdo_monster.db.files", lambda package: tmp_path)
    with pytest.raises(ValueError, match="Hash"):
        store.seed()
    assert store.query("SELECT id FROM strategies") == []
