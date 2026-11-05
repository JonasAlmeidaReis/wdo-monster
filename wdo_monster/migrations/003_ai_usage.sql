ALTER TABLE ai_runs ADD COLUMN response_id text;
ALTER TABLE ai_runs ADD COLUMN usage jsonb;
ALTER TABLE ai_runs ADD COLUMN estimated_cost_usd numeric;
