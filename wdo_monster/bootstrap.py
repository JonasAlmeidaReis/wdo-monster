"""First-install research preparation; never enables trading."""

import json
import logging
import re
from datetime import datetime, timedelta
from importlib.resources import files
from uuid import uuid4

from .db import jb
from .holidays import collect_holidays
from .market import Bars
from .models import SP, BacktestRequest, CollectionRequest, Contract

log = logging.getLogger(__name__)


def previous_symbol(symbol):
    match = re.fullmatch(r"WDO([FGHJKMNQUVXZ])(\d{2})", symbol)
    if not match:
        raise ValueError(f"Nome de contrato WDO não reconhecido: {symbol}")
    codes = "FGHJKMNQUVXZ"
    month, year = codes.index(match[1]), int(match[2])
    return f"WDO{codes[month - 1]}{(year - (month == 0)) % 100:02}"


def contract_window(symbol):
    match = re.fullmatch(r"WDO([FGHJKMNQUVXZ])(\d{2})", symbol)
    if not match:
        raise ValueError(f"Nome de contrato WDO não reconhecido: {symbol}")
    maturity = datetime(2000 + int(match[2]), "FGHJKMNQUVXZ".index(match[1]) + 1, 1, tzinfo=SP)
    # The letter defines maturity, not listing; collect only the preceding operating month.
    start = (maturity - timedelta(days=1)).replace(day=1)
    return start, maturity


def contracts(symbols, now):
    current = min(
        (s for s in symbols if s["expiration_time"] > now.timestamp()
         and s.get("trade_mode", 4) != 0 and not s.get("custom", False)),
        key=lambda s: s["expiration_time"], default=None,
    )
    if current is None:
        raise ValueError("Nenhum contrato WDO vigente foi disponibilizado pelo MT5")
    expired = max(
        (s for s in symbols if 0 < s["expiration_time"] <= now.timestamp()
         and not s.get("custom", False)),
        key=lambda s: s["expiration_time"], default=None,
    )
    return current, expired


def collect(jobs, request):
    if jobs.closed:
        raise RuntimeError("Aplicação encerrada; a preparação será retomada na próxima abertura")
    row = jobs.store.one(
        "SELECT result FROM collection_runs WHERE request=%s AND status='completed' ORDER BY created_at DESC LIMIT 1",
        (jb(request.model_dump(mode="json")),),
    )
    if row and row["result"] is not None:
        return row["result"].get("ticks", 0)
    jobs.store.contract(jobs.core.broker.contract(request.symbol, tradable=False))
    job_id = uuid4()
    jobs.store.query("INSERT INTO collection_runs(id,request,status) VALUES (%s,%s,'queued')",
                     (job_id, jb(request.model_dump(mode="json"))))
    jobs._collect(job_id, request)
    row = jobs.store.one("SELECT status,result,error FROM collection_runs WHERE id=%s", (job_id,))
    if row["status"] != "completed":
        raise RuntimeError(f"Coleta de {request.symbol}: {row['error']}")
    return (row["result"] or {}).get("ticks", 0)


def build_candles(jobs, plan):
    bars = {period: Bars(period) for period in (1, 5)}
    pending = []
    statement = """INSERT INTO candles SELECT %s,timeframe,time_msc,data
        FROM jsonb_to_recordset(%s) AS c(timeframe integer,time_msc bigint,data jsonb)
        ON CONFLICT DO NOTHING"""
    for tick in jobs.store.iter_ticks(
        plan["current"], datetime.fromisoformat(plan["current_start"]), datetime.fromisoformat(plan["current_end"]),
    ):
        if jobs.closed:
            raise RuntimeError("Aplicação encerrada; a preparação será retomada na próxima abertura")
        for period, builder in bars.items():
            if builder.push(tick):
                bar = builder.closed[-1]
                pending.append(dict(timeframe=period, time_msc=bar["time_msc"], data=bar))
        if len(pending) >= 1000:
            jobs.store.query(statement, (plan["current"], jb(pending)))
            pending = []
    if pending:
        jobs.store.query(statement, (plan["current"], jb(pending)))


def prepare(jobs):
    try:
        jobs.setup_notice("running", "Etapa 1/5 — Conectando ao MT5 e identificando contratos.")
        account = jobs.core.connect()
        broker, store = jobs.core.broker, jobs.store
        if jobs.core.running or broker.positions() or broker.orders() or jobs.core.emergency_uncertain:
            raise ValueError("A preparação inicial exige entradas pausadas, conta sem exposição e sem ordens incertas")
        if jobs.initial_status.get("account") not in (None, account["login"]):
            raise ValueError("Retome a preparação na mesma conta DEMO")
        jobs.setup_notice("running", "Etapa 1/5 — Conta DEMO validada.", account=account["login"])
        now = datetime.now(SP)
        plan = jobs.initial_status.get("plan")
        if not plan:
            symbols = {s["name"]: s for s in broker.symbols()}
            for row in store.query("SELECT symbol,data FROM contracts"):
                if row["data"].get("expiration"):
                    symbols.setdefault(row["symbol"], dict(
                        name=row["symbol"],
                        expiration_time=datetime.fromisoformat(row["data"]["expiration"]).timestamp(),
                    ))
            current, expired = contracts(list(symbols.values()), now)
            jobs.core.configure(jobs.core.settings.model_copy(update=dict(
                symbol=current["name"], confirmed_account=account["login"],
            )))
            expected = previous_symbol(current["name"])
            if expired is None or expired["name"] != expected:
                try:
                    metadata = broker.contract(expected, tradable=False)
                    if not metadata.expiration or metadata.expiration.timestamp() > now.timestamp():
                        raise ValueError("O contrato anterior ainda não venceu")
                    expired = dict(name=expected, expiration_time=metadata.expiration.timestamp())
                except (ValueError, RuntimeError):
                    expired = None
            if expired is None:
                jobs.setup_notice(
                    "running", f"Etapa 2/5 — {expected} indisponível; pulando o vencido. "
                    "Os backtests usarão o período coletado do contrato atual."
                )
            start, end = contract_window(expired["name"] if expired else current["name"])
            current_start, current_end = contract_window(current["name"])
            plan = dict(
                current=current["name"], expired=expired["name"] if expired else None,
                past_start=start.isoformat(), past_end=min(end, now).isoformat(),
                current_start=current_start.isoformat(),
                current_end=min(current_end, now).isoformat(),
            )
            jobs.setup_notice("running", f"Etapa 1/5 — Atual: {plan['current']}; vencido: {plan['expired'] or 'indisponível'}.", plan=plan)
        start, end = contract_window(plan["current"])
        past_start, past_end = contract_window(plan["expired"] or plan["current"])
        if (plan["current_start"] != start.isoformat()
                or plan["past_start"] != past_start.isoformat()
                or plan["past_end"] != min(past_end, now).isoformat()):
            plan = dict(plan, current_start=start.isoformat(),
                        current_end=min(datetime.fromisoformat(plan["current_end"]), end).isoformat(),
                        past_start=past_start.isoformat(), past_end=min(past_end, now).isoformat())
            jobs.setup_notice("running", "Janela de coleta atualizada para o mês operacional do contrato.", plan=plan)
        if jobs.core.settings.symbol != plan["current"]:
            raise ValueError("O contrato configurado mudou; restaure o contrato da preparação antes de retomar")
        for symbol, start, end, stage in (
            (plan["expired"], plan["past_start"], plan["past_end"], 2),
            (plan["current"], plan["current_start"], plan["current_end"], 3),
        ):
            if symbol is None:
                continue
            try:
                cursor, end = datetime.fromisoformat(start), datetime.fromisoformat(end)
                total = 0
                while cursor < end:
                    stop = min(cursor + timedelta(days=30), end)
                    request = CollectionRequest(symbol=symbol, start=cursor, end=stop)
                    jobs.setup_notice("running", f"Etapa {stage}/5 — Coletando {symbol}: {cursor:%d/%m/%Y} a {stop:%d/%m/%Y}.", step=stage)
                    total += collect(jobs, request)
                    cursor = stop
                if total == 0:
                    raise ValueError(f"Nenhum tick disponibilizado para {symbol} no período solicitado")
            except (ValueError, RuntimeError) as exc:
                if stage != 2 or jobs.closed:
                    raise
                plan = dict(plan, expired=None)
                jobs.setup_notice("running", f"Etapa 2/5 — Pulando o vencido: {exc}. "
                                  "Os backtests usarão o período coletado do contrato atual.", plan=plan)
        symbol = plan["expired"] or plan["current"]
        start = plan["past_start"] if plan["expired"] else plan["current_start"]
        end = plan["past_end"] if plan["expired"] else plan["current_end"]
        jobs.setup_notice("running", f"Etapa 4/5 — Preparando sete backtests de {symbol} "
                          f"({start} a {end}) com capital de R$ 1.000,00.")
        catalog = json.loads(files("wdo_monster").joinpath("catalog.json").read_text(encoding="utf-8"))
        seeds = store.query("SELECT * FROM strategies WHERE origin='seed' AND version=1 AND status='approved' AND enabled")
        selected = [next((s for s in seeds if s["name"] == item["name"] and s["hash"] == item["hash"]), None)
                    for item in catalog]
        if len(selected) != 7 or any(s is None for s in selected):
            raise ValueError("As sete estratégias iniciais aprovadas não foram encontradas sem alterações")
        settings = jobs.core.settings.model_copy(update={"calendar_valid_until": now.date()})
        settings = collect_holidays(settings, datetime.fromisoformat(start).year, now.year)
        contract = Contract.model_validate(store.one(
            "SELECT data FROM contracts WHERE symbol=%s", (symbol,),
        )["data"])
        for index, strategy in enumerate(selected, 1):
            if jobs.closed:
                raise RuntimeError("Aplicação encerrada; a preparação será retomada na próxima abertura")
            request = BacktestRequest(strategy_id=strategy["id"], symbol=symbol,
                                      start=start, end=end, capital="1000")
            jobs.setup_notice("running", f"Etapa 4/5 — Backtest {index}/7: {strategy['name']} · R$ 1.000,00.",
                              backtests_done=index - 1)
            row = store.one(
                "SELECT id FROM backtests WHERE strategy_id=%s AND strategy_hash=%s AND request=%s AND status='completed' LIMIT 1",
                (strategy["id"], strategy["hash"], jb(request.model_dump(mode="json"))),
            )
            if row:
                continue
            job_id = uuid4()
            store.query(
                "INSERT INTO backtests(id,strategy_id,strategy_hash,request,status) VALUES (%s,%s,%s,%s,'queued')",
                (job_id, strategy["id"], strategy["hash"], jb(request.model_dump(mode="json"))),
            )
            jobs._backtest(job_id, store.strategy(strategy["id"]), request, contract, settings)
            result = store.one("SELECT status,error FROM backtests WHERE id=%s", (job_id,))
            if result["status"] != "completed":
                raise RuntimeError(f"Backtest {strategy['name']}: {result['error']}")
        jobs.setup_notice("running", f"Etapa 5/5 — Formando candles históricos M1/M5 de {plan['current']}.", backtests_done=7)
        build_candles(jobs, plan)
        jobs.store.ingest(plan["current"], [], checkpoint=int(datetime.fromisoformat(plan["current_end"]).timestamp() * 1000))
        jobs.setup_notice("completed", "Etapa 5/5 — Históricos, candles e sete backtests com R$ 1.000,00 concluídos. Revise calendário e limites antes de Iniciar.", backtests_done=7)
    except Exception as exc:
        jobs.setup_notice("failed", f"Preparação interrompida: {exc}. Corrija a causa e retome; etapas concluídas serão reaproveitadas.")
        log.exception("Preparação inicial interrompida")
    finally:
        jobs.setup_running = False
