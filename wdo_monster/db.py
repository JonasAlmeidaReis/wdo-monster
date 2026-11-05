import ast
import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from importlib.resources import files
from uuid import uuid4

from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .models import Settings, StrategyParams, Tick


def jsonable(value):
    return json.loads(json.dumps(value, default=str, allow_nan=False))


def jb(value):
    return Jsonb(jsonable(value))


def strategy_hash(code, params):
    return hashlib.sha256((code + "\n" + json.dumps(jsonable(params), sort_keys=True)).encode()).hexdigest()


def validate_code(code):
    tree = ast.parse(code)
    if not any(
        isinstance(n, ast.FunctionDef) and n.name == "on_bar" and len(n.args.args) == 3 for n in tree.body
    ):
        raise ValueError("Defina on_bar(context, state, params)")


class Store:
    def __init__(self, dsn):
        self.pool = ConnectionPool(
            dsn, min_size=1, max_size=8, kwargs={"row_factory": dict_row}, open=True, timeout=5
        )
        self.lock_conn = None
        self.instance_conn = None
        self.locked_account = None

    def close(self):
        if self.instance_conn:
            self.pool.putconn(self.instance_conn)
            self.instance_conn = None
        if self.lock_conn:
            self.pool.putconn(self.lock_conn)
            self.lock_conn = None
        self.pool.close()

    def lock_instance(self):
        if self.instance_conn:
            return
        conn = self.pool.getconn()
        conn.autocommit = True
        if not conn.execute("SELECT pg_try_advisory_lock(-870013) AS ok").fetchone()["ok"]:
            self.pool.putconn(conn)
            raise RuntimeError("Já existe um backend WDO Monster usando este banco")
        self.instance_conn = conn

    def query(self, query, args=()):
        with self.pool.connection() as conn:
            cur = conn.execute(query, args)
            return cur.fetchall() if cur.description else []

    def one(self, query, args=()):
        rows = self.query(query, args)
        return rows[0] if rows else None

    def migrate(self):
        with self.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(924001)")
            conn.execute("CREATE TABLE IF NOT EXISTS migrations (name text PRIMARY KEY)")
            for path in sorted(files("wdo_monster").joinpath("migrations").iterdir(), key=lambda p: p.name):
                if (
                    path.name.endswith(".sql")
                    and not conn.execute("SELECT 1 FROM migrations WHERE name=%s", (path.name,)).fetchone()
                ):
                    conn.execute(path.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO migrations VALUES (%s)", (path.name,))

    def lock_account(self, account):
        if self.lock_conn and self.locked_account == account and not self.lock_conn.closed:
            if not self.lock_conn.execute("SELECT 1").fetchone():
                raise RuntimeError("Trava operacional indisponível")
            return
        if self.lock_conn:
            if not self.lock_conn.closed:
                self.lock_conn.execute("SELECT pg_advisory_unlock(%s)", (self.locked_account,))
            self.pool.putconn(self.lock_conn)
            self.lock_conn = None
        conn = self.pool.getconn()
        conn.autocommit = True
        if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (account,)).fetchone()["ok"]:
            self.pool.putconn(conn)
            raise RuntimeError("Já existe um CORE para esta conta")
        self.lock_conn = conn
        self.locked_account = account

    def get_config(self):
        row = self.one("SELECT value FROM app_config WHERE key='settings'")
        return Settings.model_validate(row["value"]) if row else Settings()

    def config(self, key, value):
        self.query(
            "INSERT INTO app_config VALUES (%s,%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",
            (key, jb(value)),
        )

    def event(self, kind, data):
        self.query("INSERT INTO events(kind,data) VALUES (%s,%s)", (kind, jb(data)))

    def operations(self, account):
        return self.query("""WITH activity AS (
            SELECT min(d.at) FILTER (WHERE d.data->>'entry'='0') AS at,
                max(d.at) FILTER (WHERE d.data->>'entry' IN ('1','3')) AS exit_at,
                (array_agg(d.strategy_id ORDER BY d.at,d.ticket))[1] AS strategy_id,
                (array_agg(d.data->>'symbol' ORDER BY d.at,d.ticket))[1] AS symbol,
                'Finalizada' AS status,
                (array_agg(d.data->>'type' ORDER BY d.at,d.ticket))[1] AS side,
                (sum((d.data->>'volume')::numeric) FILTER (WHERE d.data->>'entry'='0'))::text AS volume,
                trim_scale(sum((d.data->>'price')::numeric * (d.data->>'volume')::numeric)
                    FILTER (WHERE d.data->>'entry'='0') /
                    nullif(sum((d.data->>'volume')::numeric) FILTER (WHERE d.data->>'entry'='0'),0))::text AS price,
                trim_scale(sum((d.data->>'price')::numeric * (d.data->>'volume')::numeric)
                    FILTER (WHERE d.data->>'entry' IN ('1','3')) /
                    nullif(sum((d.data->>'volume')::numeric) FILTER (WHERE d.data->>'entry' IN ('1','3')),0))::text AS exit_price,
                sum(d.profit) AS profit,
                COALESCE((array_agg(d.data->>'comment' ORDER BY d.at DESC,d.ticket DESC))[1],'') AS reason,
                d.position_id::text AS ticket
            FROM deals d WHERE d.account=%s AND d.strategy_id IS NOT NULL
            GROUP BY d.position_id
            HAVING sum((d.data->>'volume')::numeric) FILTER (WHERE d.data->>'entry'='0') > 0
                AND sum((d.data->>'volume')::numeric) FILTER (WHERE d.data->>'entry' IN ('1','3'))
                    >= sum((d.data->>'volume')::numeric) FILTER (WHERE d.data->>'entry'='0')
            UNION ALL
            SELECT i.created_at,NULL,i.strategy_id,i.request->>'symbol',i.status,i.request->>'type',
                i.request->>'volume',i.request->>'price',NULL,NULL,
                COALESCE(i.result->>'comment','Aguardando confirmação no histórico MT5'),i.id::text
            FROM order_intents i WHERE i.account=%s AND i.status='rejected' AND NOT EXISTS (
                SELECT 1 FROM deals d WHERE d.account=i.account AND (
                    d.data->>'comment'=i.request->>'comment' OR
                    (i.result->>'order' IS NOT NULL AND i.result->>'order'<>'0'
                     AND d.data->>'order'=i.result->>'order')))
            UNION ALL
            SELECT e.at,NULL,(e.data->>'strategy_id')::bigint,e.data->>'symbol','blocked',
                e.data->>'side',NULL,NULL,NULL,NULL,e.data->>'reason',e.id::text
            FROM events e WHERE e.kind='entry_blocked' AND e.data->>'account'=%s
        ) SELECT a.*,s.name AS strategy_name FROM activity a
        LEFT JOIN strategies s ON s.id=a.strategy_id ORDER BY a.at DESC,a.ticket DESC LIMIT 200""",
                          (account, account, str(account)))

    def seed(self):
        with self.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(924002)")
            catalog = json.loads(files("wdo_monster").joinpath("catalog.json").read_text(encoding="utf-8"))
            for seed in catalog:
                exists = conn.execute(
                    "SELECT 1 FROM strategies WHERE name=%s LIMIT 1",
                    (seed["name"],),
                ).fetchone()
                if exists:
                    continue
                params = StrategyParams.model_validate(seed["params"]).model_dump(mode="json")
                code = seed["code"]
                validate_code(code)
                if strategy_hash(code, params) != seed["hash"]:
                    raise ValueError("Hash inválido no catálogo inicial")
                conn.execute(
                    """INSERT INTO strategies
                    (family,version,name,description,code,params,hash,origin,status,approved_at)
                    VALUES (%s,1,%s,%s,%s,%s,%s,'seed','approved',now())""",
                    (
                        uuid4(),
                        seed["name"],
                        seed["description"],
                        code,
                        jb(params),
                        strategy_hash(code, params),
                    ),
                )

    def add_strategy(self, name, description, code, params, origin="expert", parent_id=None, approved=False):
        validate_code(code)
        params = StrategyParams.model_validate(params).model_dump(mode="json")
        with self.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(924002)")
            parent = conn.execute("SELECT family FROM strategies WHERE id=%s", (parent_id,)).fetchone()
            if parent_id and not parent:
                raise ValueError("Estratégia de origem inexistente")
            family = parent["family"] if parent else uuid4()
            version = conn.execute(
                "SELECT COALESCE(max(version),0)+1 AS n FROM strategies WHERE family=%s", (family,)
            ).fetchone()["n"]
            row = conn.execute(
                """INSERT INTO strategies
                (family,version,name,description,code,params,hash,origin,status,approved_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN now() END) RETURNING *""",
                (
                    family,
                    version,
                    name,
                    description,
                    code,
                    jb(params),
                    strategy_hash(code, params),
                    origin,
                    "approved" if approved else "pending",
                    approved,
                ),
            ).fetchone()
            return row

    def strategy(self, strategy_id):
        row = self.one("SELECT * FROM strategies WHERE id=%s", (strategy_id,))
        if not row:
            raise ValueError("Estratégia não encontrada")
        if row["hash"] != strategy_hash(row["code"], row["params"]):
            raise ValueError("Hash da versão inválido")
        return row

    def review(self, strategy_id, approve):
        with self.pool.connection() as conn:
            row = conn.execute("SELECT * FROM strategies WHERE id=%s FOR UPDATE", (strategy_id,)).fetchone()
            if not row or row["status"] != "pending":
                raise ValueError("A versão não está pendente")
            if row["hash"] != strategy_hash(row["code"], row["params"]):
                raise ValueError("Código alterado fora do versionamento")
            if (
                approve
                and not conn.execute(
                    """SELECT 1 FROM backtests
                WHERE strategy_id=%s AND strategy_hash=%s AND status='completed' LIMIT 1""",
                    (strategy_id, row["hash"]),
                ).fetchone()
            ):
                raise ValueError("Execute um backtest concluído desta versão antes de aprovar")
            conn.execute(
                "UPDATE strategies SET status=%s,approved_at=CASE WHEN %s THEN now() END WHERE id=%s",
                ("approved" if approve else "rejected", approve, strategy_id),
            )
            conn.execute(
                "INSERT INTO events(kind,data) VALUES ('strategy_review',%s)",
                (jb(dict(strategy_id=strategy_id, approved=approve, hash=row["hash"])),),
            )

    def contract(self, contract):
        self.query(
            """INSERT INTO contracts VALUES (%s,%s,now()) ON CONFLICT(symbol)
                   DO UPDATE SET data=EXCLUDED.data,updated_at=now()""",
            (contract.symbol, jb(contract.model_dump(mode="json"))),
        )

    def ingest(self, symbol, ticks, checkpoint=None):
        if not ticks:
            if checkpoint is not None:
                self.query(
                    """INSERT INTO checkpoints VALUES (%s,%s) ON CONFLICT(symbol)
                    DO UPDATE SET time_msc=GREATEST(checkpoints.time_msc,EXCLUDED.time_msc)""",
                    (symbol, checkpoint),
                )
            return
        counters = Counter()
        months = set()
        rows = []
        for tick in ticks:
            dt = datetime.fromtimestamp(tick.time_msc / 1000, UTC)
            months.add((dt.year, dt.month))
            ordinal = counters[tick.time_msc]
            counters[tick.time_msc] += 1
            rows.append(
                (
                    symbol,
                    tick.time_msc,
                    ordinal,
                    tick.bid,
                    tick.ask,
                    tick.last,
                    tick.volume,
                    tick.volume_real,
                    tick.flags,
                )
            )
        with self.pool.connection() as conn:
            for year, month in months:
                lo = int(datetime(year, month, 1, tzinfo=UTC).timestamp() * 1000)
                hi = int(datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC).timestamp() * 1000)
                partition = f"ticks_{year}_{month:02}"
                if not conn.execute("SELECT to_regclass(%s) AS name", (partition,)).fetchone()["name"]:
                    conn.execute("SELECT pg_advisory_xact_lock(924003)")
                    conn.execute(
                        sql.SQL(
                            "CREATE TABLE IF NOT EXISTS {} PARTITION OF ticks FOR VALUES FROM ({}) TO ({})"
                        ).format(sql.Identifier(partition), sql.Literal(lo), sql.Literal(hi))
                    )
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO ticks VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", rows
                )
            if checkpoint is not None:
                conn.execute(
                    """INSERT INTO checkpoints VALUES (%s,%s) ON CONFLICT(symbol)
                             DO UPDATE SET time_msc=GREATEST(checkpoints.time_msc,EXCLUDED.time_msc)""",
                    (symbol, checkpoint),
                )

    def iter_ticks(self, symbol, start, end):
        with self.pool.connection() as conn:
            with conn.cursor(name="replay", row_factory=dict_row) as cur:
                cur.execute(
                    """SELECT time_msc,bid,ask,last,volume,volume_real,flags FROM ticks
                    WHERE symbol=%s AND time_msc >= %s AND time_msc < %s ORDER BY time_msc,ordinal""",
                    (symbol, int(start.timestamp() * 1000), int(end.timestamp() * 1000)),
                )
                for row in cur:
                    yield Tick(**row)
