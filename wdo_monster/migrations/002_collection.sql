CREATE TABLE IF NOT EXISTS collection_runs (
    id uuid PRIMARY KEY, request jsonb NOT NULL, status text NOT NULL,
    result jsonb, error text, created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz
);
