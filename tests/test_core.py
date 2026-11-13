import json
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from wdo_monster.broker import MAGIC, Broker, BrokerDisconnected, OrderNotSent
from wdo_monster.core import Core, OrderRejected
from wdo_monster.market import Bars
from wdo_monster.models import D, SP, Settings, Tick
from wdo_monster.runner import Runner


@pytest.fixture
def core(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    store = Mock()
    store.get_config.return_value = Settings(confirmed_account=123)
    store.query.return_value = []
    store.one.return_value = None
    broker = Mock(connected=True)
    broker.positions.return_value = []
    broker.orders.return_value = []
    return Core(store, broker)


def sending_broker():
    broker = Broker("", SimpleNamespace(TRADE_ACTION_DEAL=1, order_send=Mock()))
    broker.guard = Mock(return_value={"margin_free": 1000})
    broker.call = Mock(side_effect=lambda name, *args: (
        100 if name == "order_calc_margin" else SimpleNamespace(retcode=0)
    ))
    return broker


def test_status_exposes_collection_progress(core):
    core.store.one.return_value = {"time_msc": int(datetime.now(SP).timestamp() * 1000) - 120000}
    core.collector.select("WDOZ26")
    state = core.status()
    assert state["catching_up"]
    assert state["collection"]["percent"] == 0
    assert state["collection"]["cursor_msc"] == core.collector.cursor
    assert state["collection"]["target_msc"] > core.collector.cursor


def test_initial_preparation_blocks_trading_until_completed(core):
    core.jobs = SimpleNamespace(initial_status={"status": "running"})
    with pytest.raises(ValueError, match="preparação inicial"):
        core.enable()
    core.broker.guard.assert_not_called()


@pytest.mark.parametrize("hour", [12, 22])
def test_enable_after_close_defers_daily_base_until_next_session(core, monkeypatch, hour):
    now = datetime(2026, 11, 4, hour, tzinfo=SP)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr("wdo_monster.core.datetime", Clock)
    core.settings.symbol = "WDOZ26"
    core.settings.calendar_valid_until = now.date() + timedelta(days=1)
    core.configure = Mock()
    core.broker.guard.return_value = {"login": 123, "equity": 10000}
    core.broker.history.return_value = [{"type": 0}]
    core._sync = Mock(return_value=({}, []))

    if hour == 12:
        with pytest.raises(ValueError, match="Base diária ausente"):
            core.enable()
        assert not core.running
        return

    core.enable()
    core._protect(now, core.broker.guard.return_value, {}, [])
    assert core.running
    assert core.day is None
    core.broker.history.assert_not_called()
    now = now.replace(day=5, hour=9)
    core.broker.history.return_value = []
    core.store.one.side_effect = [None, {"e0": D(10000), "blocked": False, "captured_at": now}]
    core._protect(now, core.broker.guard.return_value, {}, [])
    assert core.day["e0"] == 10000
    assert core.running


@pytest.mark.parametrize("exposure", ["position_cache", "order_cache"])
def test_after_close_still_checks_risk_with_exposure(core, exposure):
    now = datetime(2026, 11, 4, 22, tzinfo=SP)
    core.settings.calendar_valid_until = now.date()
    setattr(core, exposure, [{"magic": MAGIC}])
    core._ensure_day = Mock(side_effect=ValueError("Base diária ausente"))
    with pytest.raises(ValueError, match="Base diária ausente"):
        core._protect(now, {}, {}, [])
    core._ensure_day.assert_called_once()


@pytest.mark.parametrize("age,spread,reason", [(3000, "0.5", "desatualizada"),
                                               (0, "10", "Spread")])
def test_refused_signal_records_strategy_and_reason(core, age, spread, reason):
    from wdo_monster.models import Contract, Signal, StrategyParams
    now = datetime.now(SP)
    core.active = {"id": 2}
    core.contract = Contract(symbol="WDOZ26", tick_size="0.5", tick_value=5)
    core.broker.guard.return_value = {"login": 123}
    core.broker.quote.return_value = Tick(time_msc=int(now.timestamp() * 1000) - age,
                                         bid="5000", ask=D("5000") + D(spread))
    core._enter(Signal(side="sell", stop_distance=1, target_distance=2), None, StrategyParams(), now)
    kind, data = core.store.event.call_args.args
    assert kind == "entry_blocked"
    assert data["strategy_id"] == 2 and data["account"] == 123 and data["side"] == "sell"
    assert reason in data["reason"]
    core.broker.send.assert_not_called()


def test_temporary_disconnect_keeps_enabled_runner_but_discards_pending_signal(core):
    core.running = True
    core.runner = Mock()
    core.pending = ("old signal", 1)
    core.step = Mock(side_effect=BrokerDisconnected("Terminal desconectado"))
    core.broker.connected = False

    class OneStep(threading.Event):
        def wait(self, timeout):
            self.set()

    core.stop_event = OneStep()
    core._loop()
    assert core.running
    assert core.connection_lost
    assert core.pending is None
    core.runner.close.assert_not_called()
    assert core.store.event.call_args.args[0] == "connection_lost"


def test_reconnection_clears_error_without_enabling_paused_entries(core, monkeypatch):
    core.settings.symbol = "WDOZ26"
    core.connection_lost = True
    core.error = "Terminal desconectado; aguardando reconexão"
    core.broker.guard.return_value = {"login": 123}
    core._sync = Mock(return_value=({}, []))
    core._protect = Mock()
    core.collector = Mock(symbol="WDOZ26", cursor=1000)
    core.collector.step.return_value = []
    monkeypatch.setattr("wdo_monster.core.rollover_due", lambda *args: False)
    core.step()
    assert not core.running
    assert not core.connection_lost
    assert "desconectado" not in core.error
    core.store.event.assert_called_once_with("connection_restored", {})


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("failure", [OrderRejected("Recusada"), RuntimeError("Banco indisponível")])
def test_failure_preserves_user_enablement_and_discards_failed_signal(core, enabled, failure):
    core.running = enabled
    core.runner = Mock()
    runner = core.runner
    core.pending = ("old signal", 1)
    core.broker.connected = False
    core.step = Mock(side_effect=failure)

    class OneStep(threading.Event):
        def wait(self, timeout):
            self.set()

    core.stop_event = OneStep()
    core._loop()
    assert core.running == enabled
    assert core.pending is None
    assert core.entry_block == str(failure)
    assert (core.runner is runner) == isinstance(failure, OrderRejected)


def test_successful_preflight_clears_error_without_manual_start(core, monkeypatch):
    core.running = True
    core.settings.symbol = "WDOZ26"
    core.entry_block = core.error = "Banco indisponível"
    core.broker.guard.return_value = {"login": 123}
    core._sync = Mock(return_value=({}, []))
    core._protect = Mock()
    core.collector = Mock(symbol="WDOZ26", cursor=1000)
    core.collector.step.return_value = []
    monkeypatch.setattr("wdo_monster.core.rollover_due", lambda *args: False)
    core.step()
    assert core.running
    assert not core.entry_block
    core.store.event.assert_called_once_with("core_recovered", dict(previous_error="Banco indisponível"))
    core.pause()
    core.step()
    assert not core.running


@pytest.mark.parametrize("sl,tp,status,action,order,retcode,protected", [
    (5495.5, 5527, "confirmed", "entry", 99, 10009, True),
    (5495.5, 5527, "confirmed", "entry", 99, 10010, True),
    (0, 5527, "confirmed", "entry", 99, 10009, False),
    (5495.5, 0, "confirmed", "entry", 99, 10009, False),
    (5495.5, 5527, "confirmed", "entry", 100, 10009, False),
    (5495.5, 5527, "uncertain", "entry", 99, 10012, False),
    (5495.5, 5527, "sent", "entry", 99, 10008, False),
    (5495.5, 5527, "rejected", "entry", 99, 10013, False),
    (5495.5, 5527, "confirmed", "close", 99, 10009, False),
])
def test_position_identified_by_confirmed_entry_before_deal_history_arrives(
    core, monkeypatch, sl, tp, status, action, order, retcode, protected
):
    now = datetime(2026, 11, 5, 12, 20, 0, 700000, tzinfo=SP)
    monkeypatch.setattr("wdo_monster.core.datetime", SimpleNamespace(
        now=lambda tz: now, combine=datetime.combine
    ))
    monkeypatch.setattr("wdo_monster.core.rollover_due", lambda *args: False)
    core.settings.symbol = "WDOZ26"
    core.settings.calendar_valid_until = now.date()
    core.active = dict(id=3, family="family", params={})
    core.running = True
    core.broker.guard.return_value = {"login": 123}
    # The position is visible before its deal falls within the history query's end time.
    core.broker.positions.return_value = [dict(
        identifier=99, ticket=101, magic=MAGIC, sl=sl, tp=tp, time_msc=int(now.timestamp() * 1000) + 422
    )]
    intent = dict(status=status, action=action, strategy_id=3, created_at=now,
                  request={"comment": "wdo:entry"}, result={"order": order, "retcode": retcode})
    core.store.query.side_effect = lambda statement, args=(): (
        [intent] if statement.startswith("SELECT * FROM order_intents") else []
    )
    core.broker.history.return_value = []
    core.broker.history_orders.return_value = []
    core._protect = Mock()
    core._flatten = Mock()
    core.contract = SimpleNamespace(symbol="WDOZ26", expiration=None)
    core.collector = Mock(symbol="WDOZ26")
    core.collector.step.return_value = []
    if protected:
        core.step()
        core._flatten.assert_not_called()
        assert core._protect.call_args.args[2] == {99: 3}
        assert core.running
    else:
        with pytest.raises(ValueError, match="sem proteção ou identificação"):
            core.step()
        core._flatten.assert_called_once_with("Posição sem proteção ou identificação")


@pytest.mark.parametrize("failure", ["guard", "order_calc_margin", "order_check", "margin"])
def test_failure_before_send_is_rejected_without_blocking_flatten(core, failure):
    broker = sending_broker()
    core.broker = broker
    if failure == "guard":
        broker.guard.side_effect = ValueError("Conta diferente")
    elif failure == "margin":
        broker.guard.return_value = {"margin_free": 0}
    else:
        normal = broker.call.side_effect

        def fail(name, *args):
            if name == failure:
                raise RuntimeError("MT5 indisponível")
            return normal(name, *args)

        broker.call.side_effect = fail
    request = dict(action=1, type=0, symbol="WDOZ26", volume=1, price=5000)
    with pytest.raises(ValueError, match="Ordem recusada"):
        core._send(request, "entry")
    broker.mt5.order_send.assert_not_called()
    assert core.store.query.call_args.args[1][0] == "rejected"
    assert not core.emergency_uncertain
    core.broker = Mock()
    core.broker.positions.return_value = []
    core.broker.orders.return_value = []
    core.flatten()
    core.broker.positions.assert_called_once()


def test_preflight_timeout_result_is_a_known_rejection(core):
    core.broker.send.return_value = dict(retcode=10012, comment="timeout", rejected_before_send=True)
    with pytest.raises(ValueError, match="Ordem recusada"):
        core._send({}, "entry")
    assert core.store.query.call_args.args[1][0] == "rejected"
    assert not core.emergency_uncertain


def test_exception_during_order_send_remains_uncertain(core):
    core.broker = sending_broker()
    core.broker.mt5.order_send.side_effect = RuntimeError("Conexão perdida durante envio")
    request = dict(action=1, type=0, symbol="WDOZ26", volume=1, price=5000)
    with pytest.raises(RuntimeError, match="durante envio"):
        core._send(request, "entry")
    assert request["comment"] in core.emergency_uncertain


@pytest.mark.parametrize("action,insert_fails", [("entry", False), ("close", True)])
def test_known_rejection_is_recovered_if_database_update_fails(core, action, insert_fails):
    core.broker.send.side_effect = OrderNotSent("Conta diferente")
    core.store.query.side_effect = [RuntimeError("Banco indisponível") if insert_fails else [],
                                    RuntimeError("Banco indisponível")]
    with pytest.raises(RuntimeError, match="Banco indisponível"):
        core._send({}, action)
    assert not core.emergency_uncertain
    core.store.query.side_effect = None
    core.store.query.reset_mock()
    restored = Core(core.store, core.broker)
    assert not restored.emergency_uncertain
    update = core.store.query.call_args_list[0]
    assert "SET status='rejected'" in update.args[0]
    assert update.args[1][0].obj["rejected_before_send"]


@pytest.mark.parametrize("hour,minute,closed,should_flatten", [
    (12, 59, False, False), (13, 0, False, True), (13, 1, False, True), (12, 0, True, True),
])
@pytest.mark.parametrize("audit_failure", [False, True])
def test_database_failure_obeys_session_close(core, monkeypatch, hour, minute, closed, should_flatten, audit_failure):
    now = datetime(2026, 10, 30, hour, minute, tzinfo=SP)
    core.settings = Settings(
        confirmed_account=123, calendar_valid_until=now.date(),
        session_ends={now.date().isoformat(): "13:00"}, holidays=[now.date()] if closed else [],
    )
    core.day = {"e0": D(10000)}
    core.broker.guard.return_value = {"equity": 10000}
    core.step = Mock(side_effect=RuntimeError("Banco indisponível"))
    core._flatten = Mock()
    if audit_failure:
        core.store.event.side_effect = RuntimeError("Banco indisponível")

    class OneStep(threading.Event):
        def wait(self, timeout):
            self.set()

    core.stop_event = OneStep()
    monkeypatch.setattr("wdo_monster.core.datetime", SimpleNamespace(now=lambda tz: now))
    core._loop()
    assert core._flatten.called == should_flatten


def test_known_rejection_is_reconciled_after_database_recovery_without_restart(core):
    core.running = True
    core.broker.send.side_effect = OrderNotSent("Sem margem")
    core.store.query.side_effect = [[], RuntimeError("Banco indisponível")]
    with pytest.raises(RuntimeError):
        core._send({}, "entry")
    assert core.running
    assert len(core.rejected_intents) == 1
    core.store.query.side_effect = None
    core.store.query.return_value = []
    core.broker.history.return_value = []
    core._sync(datetime.now(SP), {"login": 123})
    assert not core.rejected_intents
    assert not core.emergency_uncertain


@pytest.mark.parametrize("journal_only", [False, True])
def test_reconciliation_searches_old_unresolved_orders(core, journal_only):
    now = datetime(2026, 10, 30, 12, tzinfo=SP)
    old = now - timedelta(days=20)
    comment = "wdo:old"
    intent = dict(id="intent", request={"comment": comment}, status="uncertain", created_at=old,
                  strategy_id=1, result=None)
    if journal_only:
        core.journal("intent", request=intent["request"])
        from pathlib import Path

        path = Path(".local/emergency.jsonl")
        record = json.loads(path.read_text(encoding="utf-8"))
        record["at"] = old.isoformat()
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        core = Core(core.store, core.broker)
    else:
        core.emergency_uncertain.add(comment)
    core.store.query.side_effect = lambda statement, args=(): (
        [intent] if statement.startswith("SELECT * FROM order_intents") and not journal_only else []
    )
    core.broker.history.return_value = []
    core.broker.history_orders.side_effect = lambda start, end: (
        [{"comment": comment, "state": 4}] if start <= old <= end else []
    )
    core._sync(now, {"login": 123})
    assert not core.emergency_uncertain
    assert core.broker.history.call_args.args[0] <= old
    if not journal_only:
        updates = [call for call in core.store.query.call_args_list
                   if call.args[0].startswith("UPDATE order_intents")]
        assert len(updates) == 1


@pytest.mark.parametrize("broken", [b'{"account":123', b'\xff', b'null', b'{"account":123,"kind":"risk"}'])
def test_corrupt_journal_keeps_records_and_blocks_entries_but_allows_closing(core, tmp_path, broken):
    path = tmp_path / ".local" / "emergency.jsonl"
    path.parent.mkdir(exist_ok=True)
    record = dict(account=123, kind="risk", day="2026-10-30")
    raw = json.dumps(record).encode() + b"\n" + broken
    path.write_bytes(raw)
    restored = Core(core.store, core.broker)
    assert restored.journal_corrupt
    assert restored.global_latches == {"2026-10-30"}
    assert next(path.parent.glob("*.corrupt")).read_bytes() == raw
    assert all(isinstance(json.loads(line), dict) for line in path.read_bytes().splitlines())
    with pytest.raises(ValueError, match="reconciliação manual"):
        restored.enable()
    restored.broker.guard.reset_mock()
    restored._enter(None, None, None, None)
    restored.broker.guard.assert_not_called()
    restored.broker.positions.return_value = [{"magic": MAGIC, "ticket": 99}]
    restored.broker.close_request.return_value = {"position": 99}
    restored._send = Mock()
    restored.flatten()
    restored._send.assert_called_once_with({"position": 99}, "close", None)
    restored.journal("resolved", comment="another")
    assert Core(core.store, core.broker).journal_corrupt
    assert len(list(path.parent.glob("*.corrupt"))) == 1


def test_complete_journal_record_without_newline_remains_appendable(core, tmp_path):
    path = tmp_path / ".local" / "emergency.jsonl"
    path.parent.mkdir(exist_ok=True)
    record = dict(account=123, kind="risk", day="2026-10-30")
    path.write_text(json.dumps(record), encoding="utf-8")
    restored = Core(core.store, core.broker)
    assert not restored.journal_corrupt
    restored.journal("risk", day="2026-10-31")
    assert Core(core.store, core.broker).global_latches == {"2026-10-30", "2026-10-31"}


def test_emergency_global_block_survives_recovery_and_restart(core, monkeypatch):
    now = datetime(2026, 10, 30, 12, tzinfo=SP)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr("wdo_monster.core.datetime", Clock)
    core.settings.calendar_valid_until = now.date()
    core.day = {"e0": D(10000)}
    core.broker.guard.return_value = {"login": 123, "equity": 9400}
    core.step = Mock(side_effect=RuntimeError("Database unavailable"))

    def flatten(reason):
        assert now.date().isoformat() in core.global_latches
        assert Core(core.store, core.broker).global_latches == core.global_latches

    core._flatten = Mock(side_effect=flatten)

    class OneStep(threading.Event):
        def wait(self, timeout):
            self.set()

    core.stop_event = OneStep()
    core._loop()
    core._flatten.assert_called_once()
    restored = Core(core.store, core.broker)
    restored.store.one.return_value = {"e0": D(10000), "blocked": False}
    restored._ensure_day(now, {"login": 123, "equity": 9600}, [])
    assert restored.day["blocked"]


@pytest.mark.parametrize("resume", ["enable", "switch", "automatic"])
def test_timeout_discards_worker_and_resume_restores_state(core, monkeypatch, resume):
    now = datetime(2026, 10, 30, 12, tzinfo=SP)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr("wdo_monster.core.datetime", Clock)
    core.settings = Settings(symbol="WDOZ26", confirmed_account=123, calendar_valid_until=now.date())
    strategy = dict(id=1, family="family", status="approved", enabled=True, params={},
                    code="def on_bar(context, state, params):\n    while True: pass")
    core.active = strategy
    core.running = resume == "automatic"
    core.runner = Runner(strategy["code"], {}, timeout=0.05)
    failed = core.runner
    core.step = lambda: core.runner.evaluate({})
    core.broker.guard.return_value = {"equity": 10000}

    class OneStep(threading.Event):
        def wait(self, timeout):
            self.set()

    core.stop_event = OneStep()
    core._loop()
    assert core.runner is None and not failed.process.is_alive()
    strategy["code"] = "def on_bar(context, state, params): return {'side': 'none'}"
    core.store.one.side_effect = lambda statement, args=(): (
        {"value": {"saved": 7}} if statement.startswith("SELECT value") else None
    )
    core.store.strategy.return_value = strategy
    core.configure = Mock()
    core.day = {"blocked": False, "blocked_families": []}
    core._ensure_day = Mock()
    core._sync = Mock()
    try:
        if resume == "enable":
            core.enable()
        elif resume == "switch":
            assert core.switch(1, "retry")
        else:
            assert core.running
            core.entry_block = ""
            core.collector.catching_up = False
            core.account = {"equity": 10000}
            core.bars[5].push(Tick(time_msc=int((now - timedelta(minutes=5)).timestamp() * 1000),
                                   bid=5000, ask=5001, last=5000, flags=8))
            core._tick(Tick(time_msc=int(now.timestamp() * 1000), bid=5000, ask=5001,
                            last=5000, flags=8))
        assert core.runner is not failed
        assert core.runner.evaluate({}).side == "none"
        assert core.runner.state == {"saved": 7}
    finally:
        core.runner.close()


@pytest.mark.parametrize("fail_once", [False, True])
def test_warmup_recovers_candles_beyond_checkpoint_without_duplicate_volume(core, fail_once):
    start = datetime(2026, 10, 30, 9, tzinfo=SP)
    stamp = int(start.timestamp() * 1000)
    cursor = stamp + 370000
    data = [Tick(time_msc=stamp + offset, bid=price, ask=price + 1, last=price, flags=8, volume=2)
            for offset, price in [(0, 5000), (1000, 5002), (60000, 5001), (300000, 5003), (365000, 5004)]]
    saved = {}
    for period in (1, 5):
        saved[period] = [dict(time_msc=stamp - period * 60000, open=4999, high=4999,
                              low=4999, close=4999, volume=1)]

    def query(statement, args=()):
        nonlocal fail_once
        if statement.startswith("SELECT data FROM candles"):
            return [{"data": bar} for bar in reversed(saved[args[1]])]
        if statement.startswith("INSERT INTO candles"):
            if fail_once:
                fail_once = False
                raise RuntimeError("Database unavailable")
            saved[args[1]].append(args[3].obj)
        return []

    core.store.query.side_effect = query
    core.store.iter_ticks.side_effect = lambda symbol, lo, hi: (t for t in data if lo <= t.dt < hi)
    expected = {period: Bars(period) for period in (1, 5)}
    for period, bars in expected.items():
        bars.closed = list(saved[period])
        for tick in data:
            bars.push(tick)
    if fail_once:
        with pytest.raises(RuntimeError):
            core._warmup(cursor)
    core._warmup(cursor)
    core._warmup(cursor)
    for period, bars in expected.items():
        assert core.bars[period].closed == bars.closed
        assert core.bars[period].current == bars.current
        assert saved[period] == bars.closed


def test_tick_processing_failure_rebuilds_before_reading_more_ticks(core, monkeypatch):
    core.settings.symbol = "WDOZ26"
    core.broker.guard.return_value = {"login": 123}
    core._sync = Mock(return_value=({}, []))
    core._protect = Mock()
    core.collector = Mock(symbol="WDOZ26", cursor=1000)
    core.collector.step.return_value = [Tick(time_msc=1000, bid=5000, ask=5001)]
    core._tick = Mock(side_effect=RuntimeError("Database unavailable"))
    core._warmup = Mock()
    monkeypatch.setattr("wdo_monster.core.rollover_due", lambda *args: False)
    with pytest.raises(RuntimeError):
        core.step()
    assert core.collector.symbol is None
    core._tick.side_effect = None
    core.step()
    core._warmup.assert_called_once_with(1000)
