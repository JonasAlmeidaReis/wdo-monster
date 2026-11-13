import json
import logging
import os
import threading
import time
from datetime import UTC, datetime, time as clock, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from .broker import MAGIC, BrokerDisconnected, OrderNotSent, rollover_due
from .collector import Collector
from .db import jb
from .holidays import collect_holidays
from .market import Bars, prices, risk_hits, size
from .models import D, SP, Settings, StrategyParams
from .runner import Runner

log = logging.getLogger(__name__)


class OrderRejected(ValueError):
    """A known rejection; this request must not be retried blindly."""


class Core:
    def __init__(self, store, broker):
        self.store, self.broker = store, broker
        self.settings = store.get_config()
        self.collector = Collector(broker, store)
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.running = False
        self.connection_lost = False
        self.entry_block = ""
        self.rejected_intents = {}
        self.active = None
        self.runner = None
        self.bars = {1: Bars(1), 5: Bars(5)}
        self.pending = None
        self.contract = None
        self.account = None
        self.position_cache, self.order_cache = [], []
        self.error = "Conecte uma conta demo e configure o contrato/calendário"
        self.day = None
        self.latest_tick = None
        self.last_snapshot = 0
        self.emergency_uncertain = set()
        self.emergency_since = datetime.now(UTC)
        self.global_latches = set()
        self.journal_corrupt = False
        self._restore_journal()
        for intent in store.query(
            "SELECT request FROM order_intents WHERE account=%s AND status IN ('prepared','sent','uncertain')",
            (self.settings.confirmed_account,),
        ):
            self.emergency_uncertain.add(intent["request"]["comment"])
        self.jobs = None
        row = store.one("SELECT value FROM app_config WHERE key='active_strategy'")
        if row and row["value"]:
            self.active = store.strategy(row["value"])

    def _restore_journal(self):
        path = Path(".local/emergency.jsonl")
        if not path.exists():
            return
        raw = path.read_bytes()
        valid, pending, rejected = [], {}, {}
        damaged = False
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError("Registro do diário precisa ser um objeto")
                if record.get("kind") == "journal_corrupt":
                    self.journal_corrupt = True
                elif record.get("account") == self.settings.confirmed_account:
                    if record.get("kind") == "risk":
                        self.global_latches.add(record["day"])
                    elif record.get("kind") == "resolved":
                        pending.pop(record["comment"], None)
                    elif record.get("kind") == "rejected":
                        if not isinstance(record["id"], str):
                            raise ValueError("ID da ordem precisa ser uma string")
                        intent_id = UUID(record["id"])
                        result = record["result"]
                        if not isinstance(result, dict):
                            raise ValueError("Resultado da ordem precisa ser um objeto")
                        pending.pop(record["comment"], None)
                        rejected[intent_id] = result
                    elif record.get("request"):
                        at = datetime.fromisoformat(record["at"])
                        if at.tzinfo is None:
                            raise ValueError("Registro sem fuso horário")
                        pending[record["request"]["comment"]] = at
            except (ValueError, KeyError, TypeError, UnicodeError):
                damaged = True
                continue
            valid.append(line)
        self.emergency_uncertain.update(pending)
        self.emergency_since = min(pending.values(), default=self.emergency_since)
        if damaged:
            quarantine = path.with_suffix(f".{uuid4().hex}.corrupt")
            with quarantine.open("xb") as file:
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
            valid.append(json.dumps(dict(kind="journal_corrupt", quarantine=str(quarantine))).encode())
            temporary = path.with_suffix(".tmp")
            with temporary.open("wb") as file:
                file.write(b"\n".join(valid) + b"\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
            self.journal_corrupt = True
        elif raw and not raw.endswith(b"\n"):
            with path.open("ab") as file:
                file.write(b"\n")
                file.flush()
                os.fsync(file.fileno())
        if self.journal_corrupt:
            self.error = "Diário de emergência corrompido; reconcilie a quarentena antes de liberar entradas"
            log.error(self.error)
        for intent_id, result in rejected.items():
            self.store.query(
                """UPDATE order_intents SET status='rejected',result=%s
                WHERE id=%s AND account=%s AND status IN ('prepared','sent','uncertain')""",
                (jb(result), intent_id, self.settings.confirmed_account),
            )

    def start_thread(self):
        self.thread = threading.Thread(target=self._loop, name="wdo-core", daemon=True)
        self.thread.start()

    def audit(self, kind, data):
        self.store.event(kind, data)

    def journal(self, kind, **data):
        path = Path(".local/emergency.jsonl")
        path.parent.mkdir(exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(
                json.dumps(
                    dict(
                        at=datetime.now(UTC).isoformat(),
                        account=self.settings.confirmed_account,
                        kind=kind,
                        **data,
                    )
                )
                + "\n"
            )
            file.flush()
            os.fsync(file.fileno())

    def connect(self):
        with self.lock:
            account = self.broker.connect()
            if account["trade_mode"] != self.broker.mt5.ACCOUNT_TRADE_MODE_DEMO:
                self.broker.shutdown()
                raise ValueError("Conta real não é permitida")
            self.account = account
            self.error = "Confirme a conta e o contrato nas configurações"
            return dict(
                login=account["login"], equity=account["equity"], currency=account["currency"], demo=True
            )

    def configure(self, settings: Settings):
        if settings.calendar_valid_until:
            year = datetime.now(SP).year
            settings = collect_holidays(
                settings,
                min(year, settings.calendar_valid_until.year),
                settings.calendar_valid_until.year,
            )
        with self.lock:
            old = self.settings
            widening = (
                settings.limits.daily_pct > old.limits.daily_pct
                or settings.limits.max_contracts > old.limits.max_contracts
                or settings.limits.max_spread_ticks > old.limits.max_spread_ticks
            )
            structural = (
                settings.symbol != old.symbol
                or settings.confirmed_account != old.confirmed_account
                or settings.holidays != old.holidays
                or settings.session_starts != old.session_starts
                or settings.session_ends != old.session_ends
                or settings.calendar_valid_until != old.calendar_valid_until
            )
            if widening or structural:
                if (
                    self.running
                    or self.emergency_uncertain
                    or (self.broker.connected and (self.broker.positions() or self.broker.orders()))
                ):
                    raise ValueError("Pause e fique sem exposição para ampliar limites ou mudar conta/sessão")
            if settings.symbol and self.broker.connected:
                self.broker.guard(settings.confirmed_account)
                contract = self.broker.contract(settings.symbol)
                self.store.contract(contract)
                self.contract = contract
            self.audit(
                "settings_change",
                dict(before=old.model_dump(mode="json"), after=settings.model_dump(mode="json")),
            )
            self.store.config("settings", settings.model_dump(mode="json"))
            self.settings = settings
            self.pending = None

    def enable(self):
        setup = getattr(self.jobs, "initial_status", None)
        if setup and setup["status"] != "completed":
            raise ValueError("Conclua a preparação inicial antes de habilitar entradas")
        if self.journal_corrupt:
            raise ValueError("Diário de emergência corrompido; reconciliação manual necessária")
        self.configure(self.settings)
        with self.lock:
            now = datetime.now(SP)
            account = self.broker.guard(self.settings.confirmed_account)
            self.store.lock_account(self.settings.confirmed_account)
            session = self.settings.session(now.date())
            if not self.settings.symbol or not session:
                raise ValueError("Configure contrato e calendário válido para hoje")
            if self.emergency_uncertain or self.store.one(
                """SELECT id FROM order_intents
                WHERE account=%s AND status IN ('prepared','sent','uncertain') LIMIT 1""",
                (self.settings.confirmed_account,),
            ):
                raise ValueError("Existem ordens sem reconciliação")
            if self.broker.positions() or self.broker.orders():
                raise ValueError("Retome somente sem posições ou pendências")
            self.contract = self.broker.contract(self.settings.symbol)
            self.store.contract(self.contract)
            if now.time() < session[2]:
                self._ensure_day(now, account, [])
                if self.day["blocked"]:
                    raise ValueError("Limite global bloqueado até a próxima sessão")
            self._sync(now, account)
            if self.active and self.runner is None:
                self.runner = self._prepare_runner(self.active)
            self.running = True
            self.error = "Aguardando coleta e recomendação do SWITCH" if not self.active else ""
            if now.time() >= session[2]:
                self.error = "Motor habilitado; aguardando a próxima sessão"
            self.audit("operation_started", dict(account=self.settings.confirmed_account))

    def pause(self):
        with self.lock:
            self.running = False
            self.pending = None
            self.audit("operation_paused", {})

    def _prepare_runner(self, strategy):
        runner = Runner(strategy["code"], strategy["params"])
        try:
            row = self.store.one(
                "SELECT value FROM app_config WHERE key=%s", (f"state_{strategy['family']}",)
            )
            if row:
                runner.set_state(row["value"])
            self._restore_fills(runner, strategy, datetime.now(SP).date())
            return runner
        except BaseException:
            runner.close()
            raise

    def _restore_fills(self, runner, strategy, day):
        start = datetime.combine(day, clock(), SP)
        rows = self.store.query(
            """SELECT DISTINCT d.data->>'type' AS side FROM deals d
            JOIN strategies s ON s.id=d.strategy_id
            WHERE d.account=%s AND s.family=%s AND d.at >= %s AND d.at < %s
            AND d.data->>'entry' IN ('0','2') AND d.data->>'type' IN ('0','1')""",
            (self.settings.confirmed_account, strategy["family"], start, start + timedelta(days=1)),
        )
        flags = {day.isoformat() + ("buy" if row["side"] == "0" else "sell"): True for row in rows}
        if any(not runner.state.get(key) for key in flags):
            runner.set_state({**runner.state, **flags})
            self.store.config(f"state_{strategy['family']}", runner.state)

    def switch(self, strategy_id, reason):
        with self.lock:
            positions, orders = self.broker.positions(), self.broker.orders()
            rejected = None
            if positions:
                rejected = "Posição aberta"
            elif orders or self.emergency_uncertain:
                rejected = "Ordem pendente ou envio em andamento"
            elif self.store.one(
                """SELECT id FROM order_intents WHERE account=%s
                AND status IN ('prepared','sent','uncertain') LIMIT 1""",
                (self.settings.confirmed_account,),
            ):
                rejected = "Envio sem reconciliação"
            candidate = self.store.strategy(strategy_id) if strategy_id is not None else None
            if candidate and (candidate["status"] != "approved" or not candidate["enabled"]):
                rejected = "Versão não aprovada ou desabilitada"
            if candidate and self.day and str(candidate["family"]) in self.day["blocked_families"]:
                rejected = "Estratégia bloqueada no dia"
            if rejected:
                self.audit(
                    "switch_decision",
                    dict(strategy_id=strategy_id, reason=reason, applied=False, rejected_reason=rejected),
                )
                return False
            self.pending = None
            if candidate and self.active and candidate["id"] == self.active["id"] and self.runner:
                if self.running and not self.connection_lost:
                    self.error = ""
                self.audit(
                    "switch_decision",
                    dict(strategy_id=strategy_id, reason=reason, applied=True, rejected_reason=None),
                )
                return True
            prepared = None
            try:
                prepared = self._prepare_runner(candidate) if candidate else None
                self.store.config("active_strategy", strategy_id)
            except BaseException:
                if prepared:
                    prepared.close()
                raise
            old_runner, self.runner = self.runner, prepared
            self.active = candidate
            if self.running and not self.connection_lost:
                self.error = "" if candidate else "SWITCH recomendou não operar"
            if old_runner:
                old_runner.close()
            self.audit(
                "switch_decision",
                dict(strategy_id=strategy_id, reason=reason, applied=True, rejected_reason=None),
            )
            return True

    def _ensure_day(self, now, account, positions):
        row = self.store.one(
            "SELECT * FROM trading_days WHERE account=%s AND day=%s", (account["login"], now.date())
        )
        if not row:
            midnight = datetime.combine(now.date(), clock(), SP)
            history = self.broker.history(midnight, now)
            if positions or any(d["type"] in (0, 1) for d in history):
                raise ValueError(
                    "Base diária ausente com operações anteriores; não é seguro redefinir capital"
                )
            e0 = D(str(account["equity"]))
            if e0 <= 0:
                raise ValueError("Patrimônio inicial inválido")
            self.store.query(
                """INSERT INTO trading_days(account,day,e0) VALUES (%s,%s,%s)
                ON CONFLICT DO NOTHING""",
                (account["login"], now.date(), e0),
            )
            row = self.store.one(
                "SELECT * FROM trading_days WHERE account=%s AND day=%s", (account["login"], now.date())
            )
        self.day = row
        if now.date().isoformat() in self.global_latches and not row["blocked"]:
            self.store.query(
                "UPDATE trading_days SET blocked=true WHERE account=%s AND day=%s",
                (account["login"], now.date()),
            )
            self.day["blocked"] = True

    def _sync(self, now, account):
        for intent_id, result in list(self.rejected_intents.items()):
            self.store.query(
                "UPDATE order_intents SET status='rejected',result=%s WHERE id=%s",
                (jb(result), intent_id),
            )
            del self.rejected_intents[intent_id]
        midnight = datetime.combine(now.date(), clock(), SP)
        since = midnight - timedelta(days=7)
        intents = self.store.query(
            """SELECT * FROM order_intents WHERE account=%s AND
            (created_at >= %s OR status IN ('prepared','sent','uncertain'))""",
            (account["login"], since),
        )
        unresolved = [i for i in intents if i["status"] in ("prepared", "sent", "uncertain")]
        since = min([since] + [i["created_at"] for i in unresolved])
        if self.emergency_uncertain:
            since = min(since, self.emergency_since)
        deals = self.broker.history(since, now)
        comment_map = {i["request"].get("comment"): i for i in intents}
        owners = {
            r["position_id"]: r["strategy_id"]
            for r in self.store.query(
                "SELECT position_id,strategy_id FROM deals WHERE account=%s AND strategy_id IS NOT NULL",
                (account["login"],),
            )
        }
        # A confirmed opening order identifies its position even before deal history catches up.
        for intent in intents:
            result = intent["result"] or {}
            if (intent["status"] == "confirmed" and intent["action"] == "entry"
                    and result.get("retcode") in (10009, 10010) and result.get("order")
                    and intent["strategy_id"]):
                owners.setdefault(result["order"], intent["strategy_id"])
        for deal in deals:
            intent = comment_map.get(deal.get("comment"))
            if not intent:
                intent = next(
                    (
                        i
                        for i in intents
                        if (i["result"] or {}).get("order") == deal.get("order") and deal.get("order")
                    ),
                    None,
                )
            sid = owners.get(deal["position_id"]) or (intent["strategy_id"] if intent else None)
            if sid:
                owners[deal["position_id"]] = sid
            self.store.query(
                """INSERT INTO deals(account,ticket,position_id,strategy_id,at,profit,data)
                VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(account,ticket)
                DO UPDATE SET strategy_id=COALESCE(deals.strategy_id,EXCLUDED.strategy_id)""",
                (
                    account["login"],
                    deal["ticket"],
                    deal["position_id"],
                    sid,
                    datetime.fromtimestamp(deal["time_msc"] / 1000, UTC),
                    D(str(deal["profit"])),
                    jb(deal),
                ),
            )
        if self.active and self.runner:
            self._restore_fills(self.runner, self.active, now.date())
        if unresolved or self.emergency_uncertain:
            orders = self.broker.history_orders(since, now)
            for intent in unresolved:
                matches = [o for o in orders if o.get("comment") == intent["request"].get("comment")]
                match = next((o for o in matches if o["state"] in (2, 3, 4, 5, 6)), None)
                if match:
                    self.store.query(
                        "UPDATE order_intents SET status='confirmed',result=%s WHERE id=%s",
                        (jb(match), intent["id"]),
                    )
            for comment in list(self.emergency_uncertain):
                if any(d.get("comment") == comment for d in deals) or any(
                    o.get("comment") == comment and o["state"] in (2, 3, 4, 5, 6) for o in orders
                ):
                    self.journal("resolved", comment=comment)
                    self.emergency_uncertain.remove(comment)
        return owners, deals

    def _send(self, request, action, strategy_id=None):
        intent_id = uuid4()
        request["comment"] = "wdo:" + intent_id.hex[:20]
        try:
            self.store.query(
                """INSERT INTO order_intents(id,account,strategy_id,day,action,request,status)
                VALUES (%s,%s,%s,%s,%s,%s,'prepared')""",
                (
                    intent_id,
                    self.settings.confirmed_account,
                    strategy_id,
                    datetime.now(SP).date(),
                    action,
                    jb(request),
                ),
            )
        except Exception:
            if action == "entry":
                raise
            self.journal("intent", request=request)
        try:
            result = self.broker.send(request, self.settings.confirmed_account)
        except OrderNotSent as exc:
            result = dict(retcode=10013, comment=str(exc), rejected_before_send=True)
        except Exception:
            self.emergency_uncertain.add(request["comment"])
            raise
        code = result["retcode"]
        status = (
            "rejected"
            if result.get("rejected_before_send")
            else "confirmed"
            if code in (10009, 10010)
            else "sent"
            if code == 10008
            else ("uncertain" if code in (-1, 10012, 10031) else "rejected")
        )
        if status in ("uncertain", "sent"):
            self.emergency_uncertain.add(request["comment"])
        try:
            self.store.query(
                "UPDATE order_intents SET status=%s,result=%s WHERE id=%s", (status, jb(result), intent_id)
            )
        except Exception:
            if status == "rejected":
                self.journal("rejected", id=str(intent_id), comment=request["comment"], result=result)
                self.rejected_intents[intent_id] = result
            else:
                self.emergency_uncertain.add(request["comment"])
            raise
        if status == "rejected":
            raise OrderRejected(f"Ordem recusada: {result.get('comment', code)}")
        return result

    def flatten(self, reason="manual"):
        with self.lock:
            self.running = False
            self.pending = None
            self._flatten(reason)

    def _flatten(self, reason):
        if self.emergency_uncertain:
            return
        for order in self.broker.orders():
            if order["magic"] == MAGIC:
                request = dict(
                    action=self.broker.mt5.TRADE_ACTION_REMOVE, order=order["ticket"], magic=MAGIC, comment=""
                )
                self._send(request, "cancel", self.active["id"] if self.active else None)
        for position in self.broker.positions():
            if position["magic"] == MAGIC:
                request = self.broker.close_request(position, "")
                self._send(request, "close", self.active["id"] if self.active else None)
        try:
            self.audit("flatten", dict(reason=reason))
        except Exception:
            log.exception("Encerramento registrado no diário local; banco indisponível")

    def _latch_global(self, day):
        stamp = day.isoformat()
        if stamp not in self.global_latches:
            self.global_latches.add(stamp)
            self.journal("risk", day=stamp)

    def _protect(self, now, account, owners, history):
        session = self.settings.session(now.date())
        if (not session or now.time() >= session[2]) and not self.position_cache and not self.order_cache:
            return
        self._ensure_day(now, account, self.position_cache)
        e0, equity = self.day["e0"], D(str(account["equity"]))
        transfers = [
            d
            for d in history
            if d["type"] not in (0, 1) and d["time_msc"] > self.day["captured_at"].timestamp() * 1000
        ]
        if transfers:
            raise ValueError("Movimentação de saldo detectada; reconciliação necessária")
        global_hit = equity <= e0 * (1 - self.settings.limits.daily_pct / 100)
        if global_hit and not self.day["blocked"]:
            self._latch_global(now.date())
            self.store.query(
                "UPDATE trading_days SET blocked=true WHERE account=%s AND day=%s",
                (account["login"], now.date()),
            )
            self.day["blocked"] = True
            self.audit("global_limit", dict(equity=equity, e0=e0))
        if self.day["blocked"]:
            self._flatten("global_limit")
            return
        for position in self.position_cache:
            owner_id = owners.get(position["identifier"])
            if owner_id and (not self.active or self.active["id"] != owner_id):
                if self.runner:
                    self.runner.close()
                    self.runner = None
                self.active = self.store.strategy(owner_id)
                self.store.config("active_strategy", owner_id)
                self.audit("active_reconciled", dict(strategy_id=owner_id))
        if not self.active:
            return
        params = StrategyParams.model_validate(self.active["params"])
        pnl = self.strategy_pnl(self.active["family"], now)
        for position in self.position_cache:
            if owners.get(position["identifier"]) == self.active["id"]:
                pnl += D(str(position["profit"]))
        _, hit = risk_hits(e0, equity, pnl, params, self.settings.limits)
        family = str(self.active["family"])
        if hit and family not in self.day["blocked_families"]:
            self.day["blocked_families"].append(family)
            self.store.query(
                "UPDATE trading_days SET blocked_families=%s WHERE account=%s AND day=%s",
                (jb(self.day["blocked_families"]), account["login"], now.date()),
            )
            self.audit("strategy_limit", dict(family=family, pnl=pnl))
        if family in self.day["blocked_families"]:
            self._flatten("strategy_limit")

    def strategy_pnl(self, family, now):
        row = self.store.one(
            """SELECT COALESCE(sum(d.profit),0) AS pnl FROM deals d
            JOIN strategies s ON s.id=d.strategy_id WHERE d.account=%s AND s.family=%s AND d.at >= %s""",
            (self.settings.confirmed_account, family, datetime.combine(now.date(), clock(), SP)),
        )
        return row["pnl"]

    def _tick(self, tick):
        changed = {period: bars.push(tick) for period, bars in self.bars.items()}
        for period, done in changed.items():
            if done:
                bar = self.bars[period].closed[-1]
                self.store.query(
                    "INSERT INTO candles VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (self.settings.symbol, period, bar["time_msc"], jb(bar)),
                )
        if (self.collector.catching_up or not self.running or not self.active
                or self.entry_block or self.emergency_uncertain):
            self.pending = None
            return
        now = datetime.now(SP)
        session = self.settings.session(now.date())
        if not session or not session[0] <= now.time() < session[1] or not self.day:
            self.pending = None
            return
        if abs(now.timestamp() * 1000 - tick.time_msc) > 2000 or self.position_cache or self.order_cache:
            self.pending = None
            return
        if self.day["blocked"] or str(self.active["family"]) in self.day["blocked_families"]:
            self.pending = None
            return
        params = StrategyParams.model_validate(self.active["params"])
        if self.runner is None:
            if not changed[params.timeframe]:
                return
            self.runner = self._prepare_runner(self.active)
        if self.pending and tick.time_msc > self.pending[1]:
            signal, _ = self.pending
            self.pending = None
            self._enter(signal, tick, params, now)
            return
        if changed[params.timeframe]:
            signal = self.runner.evaluate(
                dict(
                    bars=self.bars[params.timeframe].closed,
                    equity=str(self.account["equity"]),
                    day=now.date().isoformat(),
                )
            )
            self.store.config(f"state_{self.active['family']}", self.runner.state)
            if signal.side != "none":
                self.pending = signal, tick.time_msc

    def _warmup(self, cursor):
        self.bars = {1: Bars(1), 5: Bars(5)}
        starts = {}
        for period, bars in self.bars.items():
            boundary = cursor // bars.period * bars.period
            rows = self.store.query(
                """SELECT data FROM candles WHERE symbol=%s AND timeframe=%s
                AND time_msc < %s ORDER BY time_msc DESC LIMIT 1000""",
                (self.settings.symbol, period, boundary),
            )
            bars.closed = [row["data"] for row in reversed(rows)]
            starts[period] = bars.closed[-1]["time_msc"] + bars.period if bars.closed else 0
        start = datetime.fromtimestamp(min(starts.values()) / 1000, UTC)
        end = datetime.fromtimestamp(cursor / 1000, UTC)
        for tick in self.store.iter_ticks(self.settings.symbol, start, end):
            for period, bars in self.bars.items():
                if tick.time_msc >= starts[period] and bars.push(tick):
                    bar = bars.closed[-1]
                    self.store.query(
                        "INSERT INTO candles VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                        (self.settings.symbol, period, bar["time_msc"], jb(bar)),
                    )

    def _enter(self, signal, tick, params, now):
        def blocked(reason):
            self.audit("entry_blocked", dict(account=self.settings.confirmed_account,
                       strategy_id=self.active["id"], symbol=self.contract.symbol,
                       side=signal.side, reason=reason))

        if self.journal_corrupt or self.entry_block:
            if signal is not None:
                blocked(self.entry_block or "Diário emergencial corrompido")
            return
        account = self.broker.guard(self.settings.confirmed_account)
        if self.broker.positions() or self.broker.orders() or self.emergency_uncertain:
            blocked("Posição aberta, ordem pendente ou envio incerto")
            return
        if self.store.one(
            """SELECT id FROM order_intents WHERE account=%s
            AND status IN ('prepared','sent','uncertain') LIMIT 1""",
            (account["login"],),
        ):
            blocked("Envio sem reconciliação")
            return
        quote = self.broker.quote(self.contract.symbol)
        if abs(now.timestamp() * 1000 - quote.time_msc) > 2000 or quote.bid <= 0 or quote.ask < quote.bid:
            blocked("Cotação inválida ou desatualizada")
            return
        if quote.ask - quote.bid > self.contract.tick_size * self.settings.limits.max_spread_ticks:
            blocked("Spread acima do limite")
            return
        entry = quote.ask if signal.side == "buy" else quote.bid
        stop, target = prices(signal, entry, self.contract)
        pnl = self.strategy_pnl(self.active["family"], now)
        volume = size(
            self.day["e0"],
            D(str(account["equity"])),
            pnl,
            params,
            self.settings.limits,
            self.contract,
            entry,
            stop,
        )
        if volume <= 0:
            blocked("Quantidade configurada incompatível com o orçamento de risco ou os limites do contrato")
            return
        request = self.broker.entry_request(self.contract, signal, volume, stop, target, "", entry)
        result = self._send(request, "entry", self.active["id"])
        self.pending = None
        if result["retcode"] in (10009, 10010, 10008):
            self.runner.filled(signal.side, now.date())
            self.store.config(f"state_{self.active['family']}", self.runner.state)
        self.position_cache, self.order_cache = self.broker.positions(), self.broker.orders()

    def step(self):
        now = datetime.now(SP)
        if not self.broker.connected or not self.settings.confirmed_account or not self.settings.symbol:
            return
        account = self.broker.guard(self.settings.confirmed_account)
        self.account = account
        if self.connection_lost:
            self.audit("connection_restored", {})
            self.connection_lost = False
            self.error = "" if self.active else "Aguardando coleta e recomendação do SWITCH"
        self.store.lock_account(account["login"])
        self.position_cache, self.order_cache = self.broker.positions(), self.broker.orders()
        if len(self.position_cache) > 1:
            self._flatten("multiple_positions")
            raise ValueError("Exposição inesperada: mais de uma posição")
        if any(p["magic"] != MAGIC for p in self.position_cache) or any(
            o["magic"] != MAGIC for o in self.order_cache
        ):
            raise ValueError("Intervenção externa detectada; reconciliação necessária")
        if time.monotonic() - self.last_snapshot >= 1:
            owners, deals = self._sync(now, account)
            self.store.query(
                "INSERT INTO snapshots(account,data) VALUES (%s,%s)",
                (
                    account["login"],
                    jb(dict(account=account, positions=self.position_cache, orders=self.order_cache)),
                ),
            )
            self.last_snapshot = time.monotonic()
            self._protect(now, account, owners, deals)
            for position in self.position_cache:
                if position["magic"] == MAGIC and (
                    position["identifier"] not in owners or not position["sl"] or not position["tp"]
                ):
                    self._flatten("Posição sem proteção ou identificação")
                    raise ValueError("Aguardando encerramento de posição sem proteção ou identificação")
            if self.entry_block:
                self.audit("core_recovered", dict(previous_error=self.entry_block))
                self.entry_block = ""
                self.error = "" if self.active else "Aguardando coleta e recomendação do SWITCH"
        setup = getattr(self.jobs, "initial_status", None)
        if setup and setup["status"] != "completed":
            return
        session = self.settings.session(now.date())
        if not session or now.time() >= session[2]:
            self.pending = None
            if self.position_cache or self.order_cache:
                self._flatten("session_end")
        if self.contract is None or self.contract.symbol != self.settings.symbol:
            self.contract = self.broker.contract(self.settings.symbol)
            self.store.contract(self.contract)
        if rollover_due(self.contract.expiration, now.date(), self.settings):
            if self.position_cache or self.order_cache:
                raise ValueError("Rolagem aguardando encerramento da exposição")
            candidates = sorted(
                (
                    s
                    for s in self.broker.symbols()
                    if s["expiration_time"] > self.contract.expiration.timestamp()
                ),
                key=lambda s: s["expiration_time"],
            )
            if not candidates:
                raise ValueError("Nenhum próximo contrato WDO disponível")
            self.settings.symbol = candidates[0]["name"]
            self.store.config("settings", self.settings.model_dump(mode="json"))
            self.contract = self.broker.contract(self.settings.symbol)
            self.store.contract(self.contract)
            self.bars = {1: Bars(1), 5: Bars(5)}
            self.pending = None
            self.audit("rollover", dict(symbol=self.settings.symbol))
        try:
            if self.collector.symbol != self.settings.symbol:
                self.collector.select(self.settings.symbol)
                self._warmup(self.collector.cursor)
            for tick in self.collector.step(int(now.timestamp() * 1000)):
                self.latest_tick = tick
                self._tick(tick)
        except Exception:
            self.collector.symbol = None
            raise
        if self.jobs:
            try:
                self.jobs.schedule(now)
            except ValueError as exc:
                self.error = str(exc)
                self.audit("ai_schedule_deferred", dict(reason=str(exc)))

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                with self.lock:
                    self.step()
            except Exception as exc:
                with self.lock:
                    temporary = isinstance(exc, BrokerDisconnected)
                    changed = self.error != str(exc)
                    was_running = self.running
                    self.pending = None
                    if self.runner and not isinstance(exc, (BrokerDisconnected, OrderRejected)):
                        self.runner.close()
                        self.runner = None
                    self.error = str(exc)
                    self.entry_block = str(exc)
                    self.connection_lost = temporary
                if changed:
                    log.exception("CORE aguardando conexão" if temporary else "CORE aguardando recuperação")
                    try:
                        self.audit(
                            "connection_lost" if temporary else "core_error",
                            dict(error=str(exc), was_running=was_running),
                        )
                    except Exception:
                        log.exception("Não foi possível registrar a falha no banco")
                # Server-side stops remain active; time/global exits also work during DB failure.
                try:
                    if self.broker.connected and self.settings.confirmed_account:
                        account = self.broker.guard(self.settings.confirmed_account)
                        now = datetime.now(SP)
                        session = self.settings.session(now.date())
                        global_hit = (
                            self.day
                            and D(str(account["equity"]))
                            <= self.day["e0"] * (1 - self.settings.limits.daily_pct / 100)
                        )
                        if global_hit or not session or now.time() >= session[2]:
                            try:
                                if global_hit:
                                    self._latch_global(now.date())
                            finally:
                                self._flatten("emergency")
                except Exception:
                    log.exception("Não foi possível executar encerramento emergencial")
            self.stop_event.wait(0.25)

    def status(self):
        with self.lock:
            blocked = self.entry_block
            if self.journal_corrupt:
                blocked = "Diário de emergência corrompido; reconciliação manual necessária"
            elif self.emergency_uncertain:
                blocked = "Envio incerto; aguardando reconciliação no MT5"
            elif self.day and self.day["blocked"]:
                blocked = "Limite global atingido; entradas bloqueadas até a próxima sessão"
            elif self.active and self.day and str(self.active["family"]) in self.day["blocked_families"]:
                blocked = "Estratégia bloqueada pelo limite diário"
            elif self.running and self.active and self.runner is None and not blocked:
                blocked = "Aguardando próximo candle para recuperar a estratégia"
            return dict(
                running=self.running,
                blocked_reason=blocked,
                initial_setup=getattr(self.jobs, "initial_status", None),
                connected=self.broker.connected,
                error=self.error,
                account=self.account,
                symbol=self.settings.symbol,
                active_strategy=self.active["id"] if self.active else None,
                positions=self.position_cache,
                orders=self.order_cache,
                day=self.day,
                catching_up=self.collector.catching_up,
                collection=self.collector.progress(int(datetime.now(SP).timestamp() * 1000)),
                journal_corrupt=self.journal_corrupt,
                tick=self.latest_tick.model_dump(mode="json") if self.latest_tick else None,
            )

    def close(self):
        self.running = False
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=15)
        if self.runner:
            self.runner.close()
        self.broker.shutdown()
