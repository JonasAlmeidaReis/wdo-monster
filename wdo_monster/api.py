import asyncio
import logging
import secrets
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder

from .broker import Broker
from .core import Core
from .db import Store, jsonable
from .jobs import Jobs
from .models import BacktestRequest, CollectionRequest, Proposal, Settings


def create_app(env, store=None, broker=None):
    @asynccontextmanager
    async def lifespan(app):
        nonlocal store, broker
        store = store or Store(env.database_url.get_secret_value())
        store.lock_instance()
        store.migrate()
        store.seed()
        broker = broker or Broker(env.mt5_path, timezone=env.mt5_timezone)
        core = Core(store, broker)
        jobs = Jobs(store, core, env.openai_api_key.get_secret_value())
        core.jobs = jobs
        app.state.core, app.state.store, app.state.jobs = core, store, jobs
        core.start_thread()
        try:
            jobs.initial_setup()
            yield
        finally:
            # Stop producers, then finish background tasks before closing their database.
            core.close()
            jobs.close()
            store.close()

    app = FastAPI(title="WDO Monster", lifespan=lifespan)

    def auth(authorization: str = Header(default="")):
        expected = "Bearer " + env.api_token.get_secret_value()
        if not secrets.compare_digest(authorization, expected):
            raise HTTPException(401, "Token inválido")

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(RuntimeError)
    async def failed(request, exc):
        from fastapi.responses import JSONResponse

        logging.getLogger(__name__).exception("Falha operacional")
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.get("/health", dependencies=[Depends(auth)])
    def health():
        app.state.store.one("SELECT 1")
        return {"ok": True, "demo_only": True}

    @app.get("/state", dependencies=[Depends(auth)])
    def state():
        return jsonable(app.state.core.status())

    @app.post("/connect", dependencies=[Depends(auth)])
    def connect():
        result = app.state.core.connect()
        app.state.jobs.initial_setup()
        return result

    @app.post("/setup", dependencies=[Depends(auth)])
    def initial_setup():
        return app.state.jobs.initial_setup()

    @app.get("/symbols", dependencies=[Depends(auth)])
    def symbols():
        if not app.state.core.broker.connected:
            raise ValueError("Conecte o MT5 primeiro")
        return jsonable(app.state.core.broker.symbols())

    @app.get("/settings", dependencies=[Depends(auth)])
    def get_settings():
        return app.state.core.settings

    @app.put("/settings", dependencies=[Depends(auth)])
    def settings(value: Settings):
        app.state.core.configure(value)
        return {"ok": True}

    @app.post("/start", dependencies=[Depends(auth)])
    def start():
        app.state.core.enable()
        return {"ok": True}

    @app.post("/pause", dependencies=[Depends(auth)])
    def pause():
        app.state.core.pause()
        return {"ok": True}

    @app.post("/flatten", dependencies=[Depends(auth)])
    def flatten():
        app.state.core.flatten()
        return {"ok": True}

    @app.post("/shutdown", dependencies=[Depends(auth)])
    def shutdown():
        core = app.state.core
        with core.lock:
            if core.broker.connected and (core.broker.positions() or core.broker.orders()):
                raise ValueError("Zere a exposição antes de desligar o motor")
            core.pause()
            core.broker.shutdown()
        return {"ok": True}

    @app.get("/strategies", dependencies=[Depends(auth)])
    def strategies():
        return jsonable(app.state.store.query("SELECT * FROM strategies ORDER BY family,version"))

    @app.post("/strategies", dependencies=[Depends(auth)])
    def strategy(value: Proposal):
        return jsonable(
            app.state.store.add_strategy(
                value.name,
                value.description,
                value.code,
                value.params.model_dump(mode="json"),
                "manual",
                value.parent_id,
            )
        )

    @app.post("/strategies/{strategy_id}/approve", dependencies=[Depends(auth)])
    def approve(strategy_id: int):
        app.state.store.review(strategy_id, True)
        return {"ok": True}

    @app.post("/strategies/{strategy_id}/reject", dependencies=[Depends(auth)])
    def reject(strategy_id: int):
        app.state.store.review(strategy_id, False)
        return {"ok": True}

    @app.get("/backtests", dependencies=[Depends(auth)])
    def backtests():
        return jsonable(
            app.state.store.query("""SELECT id,strategy_id,strategy_hash,request,status,error,created_at,
            result - 'trades' AS summary FROM backtests ORDER BY created_at DESC LIMIT 100""")
        )

    @app.get("/backtests/{job_id}", dependencies=[Depends(auth)])
    def backtest_result(job_id: UUID):
        row = app.state.store.one("SELECT * FROM backtests WHERE id=%s", (job_id,))
        if not row:
            raise HTTPException(404, "Backtest não encontrado")
        return jsonable(row)

    @app.post("/backtests", dependencies=[Depends(auth)])
    def backtest(value: BacktestRequest):
        return {"id": app.state.jobs.backtest(value)}

    @app.post("/ai/{kind}", dependencies=[Depends(auth)])
    def ai(kind: str):
        return {"id": app.state.jobs.ai(kind)}

    @app.get("/ai", dependencies=[Depends(auth)])
    def analyses():
        return jsonable(
            app.state.store.query("""SELECT id,kind,period,status,model,output,error,created_at,
            response_id,usage,estimated_cost_usd
            FROM ai_runs ORDER BY created_at DESC LIMIT 100""")
        )

    @app.get("/operations", dependencies=[Depends(auth)])
    def operations():
        return jsonable(app.state.store.operations(app.state.core.settings.confirmed_account))

    @app.get("/events", dependencies=[Depends(auth)])
    def events(after: int = 0):
        return jsonable(
            app.state.store.query("SELECT * FROM events WHERE id>%s ORDER BY id DESC LIMIT 200", (after,))
        )

    @app.get("/contracts", dependencies=[Depends(auth)])
    def contracts():
        return jsonable(app.state.store.query("SELECT * FROM contracts ORDER BY symbol"))

    @app.post("/collections", dependencies=[Depends(auth)])
    def collect(value: CollectionRequest):
        return {"id": app.state.jobs.collect(value)}

    @app.get("/collections", dependencies=[Depends(auth)])
    def collections():
        return jsonable(
            app.state.store.query("SELECT * FROM collection_runs ORDER BY created_at DESC LIMIT 100")
        )

    @app.websocket("/events/ws")
    async def stream(ws: WebSocket):
        if not secrets.compare_digest(
            ws.headers.get("authorization", ""), "Bearer " + env.api_token.get_secret_value()
        ):
            await ws.close(code=1008)
            return
        await ws.accept()
        last_id = 0
        try:
            while True:
                snapshot = await asyncio.to_thread(app.state.core.status)
                events = await asyncio.to_thread(
                    app.state.store.query,
                    "SELECT * FROM events WHERE id>%s ORDER BY id LIMIT 100",
                    (last_id,),
                )
                if events:
                    last_id = events[-1]["id"]
                await ws.send_json(jsonable_encoder(jsonable(dict(state=snapshot, events=events))))
                await asyncio.sleep(1)
        except WebSocketDisconnect:
            pass

    return app
