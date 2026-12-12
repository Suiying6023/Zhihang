CREATE TABLE IF NOT EXISTS screening_rules (
    id varchar(32) PRIMARY KEY DEFAULT 'default',
    rules_json jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
