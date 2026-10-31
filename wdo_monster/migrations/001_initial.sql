CREATE TABLE IF NOT EXISTS app_config (
    key text PRIMARY KEY, value jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS strategies (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    family uuid NOT NULL, version integer NOT NULL,
    name text NOT NULL, description text NOT NULL, code text NOT NULL,
    params jsonb NOT NULL, hash text NOT NULL,
    origin text NOT NULL CHECK (origin IN ('seed','expert','manual')),
    status text NOT NULL CHECK (status IN ('pending','approved','rejected')),
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(), approved_at timestamptz,
    UNIQUE (family, version)
);
CREATE TABLE IF NOT EXISTS contracts (
    symbol text PRIMARY KEY, data jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ticks (
    symbol text NOT NULL, time_msc bigint NOT NULL, ordinal integer NOT NULL,
    bid numeric NOT NULL, ask numeric NOT NULL, last numeric NOT NULL,
    volume bigint NOT NULL, volume_real numeric NOT NULL, flags integer NOT NULL,
    PRIMARY KEY (symbol, time_msc, ordinal)
) PARTITION BY RANGE (time_msc);
CREATE TABLE IF NOT EXISTS checkpoints (
    symbol text PRIMARY KEY, time_msc bigint NOT NULL
);
CREATE TABLE IF NOT EXISTS candles (
    symbol text NOT NULL, timeframe integer NOT NULL, time_msc bigint NOT NULL,
    data jsonb NOT NULL, PRIMARY KEY (symbol, timeframe, time_msc)
);
CREATE TABLE IF NOT EXISTS trading_days (
    account bigint NOT NULL, day date NOT NULL, e0 numeric NOT NULL CHECK (e0>0),
    blocked boolean NOT NULL DEFAULT false, blocked_families jsonb NOT NULL DEFAULT '[]',
    captured_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account, day)
);
CREATE TABLE IF NOT EXISTS snapshots (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account bigint NOT NULL, at timestamptz NOT NULL DEFAULT now(), data jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(), kind text NOT NULL, data jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS order_intents (
    id uuid PRIMARY KEY, account bigint NOT NULL, strategy_id bigint REFERENCES strategies(id),
    day date NOT NULL, action text NOT NULL, request jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('prepared','sent','confirmed','rejected','uncertain')),
    result jsonb, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS deals (
    account bigint NOT NULL, ticket bigint NOT NULL, position_id bigint NOT NULL,
    strategy_id bigint REFERENCES strategies(id), at timestamptz NOT NULL,
    profit numeric NOT NULL, data jsonb NOT NULL, PRIMARY KEY (account,ticket)
);
CREATE TABLE IF NOT EXISTS backtests (
    id uuid PRIMARY KEY, strategy_id bigint NOT NULL REFERENCES strategies(id),
    strategy_hash text NOT NULL, request jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('queued','running','completed','failed')),
    result jsonb, error text, created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz
);
CREATE TABLE IF NOT EXISTS ai_runs (
    id uuid PRIMARY KEY, kind text NOT NULL, period text NOT NULL,
    status text NOT NULL, model text NOT NULL, input_toon text NOT NULL,
    output jsonb, error text, created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(kind,period)
);
CREATE INDEX IF NOT EXISTS deals_position_idx ON deals(account,position_id);
CREATE INDEX IF NOT EXISTS deals_at_idx ON deals(account,at);
CREATE INDEX IF NOT EXISTS events_at_idx ON events(at);
