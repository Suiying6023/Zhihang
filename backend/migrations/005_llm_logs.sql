CREATE TABLE IF NOT EXISTS llm_logs (
    id varchar(64) PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    ticket_id varchar(64),
    ticket_title varchar(240) NOT NULL DEFAULT '',
    event_type varchar(48) NOT NULL DEFAULT '',
    purpose varchar(24) NOT NULL DEFAULT 'chat',
    model varchar(120) NOT NULL DEFAULT '',
    slot varchar(24) NOT NULL DEFAULT 'primary',
    tokens_in integer NOT NULL DEFAULT 0,
    tokens_out integer NOT NULL DEFAULT 0,
    latency_ms integer NOT NULL DEFAULT 0,
    ok boolean NOT NULL DEFAULT true,
    error text NOT NULL DEFAULT '',
    summary text NOT NULL DEFAULT '',
    tool_calls_json jsonb NOT NULL DEFAULT '[]'::jsonb
);
