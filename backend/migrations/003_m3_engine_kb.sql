BEGIN;

ALTER TABLE events ADD COLUMN guest_token_id varchar(64) REFERENCES guest_tokens(id);

CREATE TABLE documents (
    id varchar(64) PRIMARY KEY,
    kind varchar(16) NOT NULL CHECK (kind IN ('jd', 'company_reg', 'interview_exp', 'debrief', 'audio_transcript', 'note')),
    title varchar(240) NOT NULL,
    source_ref text NOT NULL,
    raw_path text NOT NULL,
    company varchar(200) NOT NULL,
    opportunity_id varchar(128) REFERENCES opportunities(id),
    created_at timestamptz NOT NULL
);
CREATE INDEX ix_documents_company ON documents(company);
CREATE INDEX ix_documents_opportunity_id ON documents(opportunity_id);

CREATE TABLE segments (
    id varchar(64) PRIMARY KEY,
    document_id varchar(64) NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    seq integer NOT NULL,
    content text NOT NULL,
    char_start integer NOT NULL,
    char_end integer NOT NULL,
    audio_start_ms integer,
    audio_end_ms integer,
    tags_json jsonb NOT NULL,
    embedding vector(256) NOT NULL,
    created_at timestamptz NOT NULL,
    UNIQUE (document_id, seq)
);

UPDATE attentions AS a
SET evidence_json = (evidence_json - 'outbox_id') ||
                    jsonb_build_object('outbox_ids', COALESCE(
                        (SELECT jsonb_agg(o.id ORDER BY o.created_at)
                         FROM outbox o WHERE o.ticket_id = a.ticket_id AND o.status = 'blocked'
                           AND o.receipt_json->>'status_code' = '429'),
                        jsonb_build_array(evidence_json->>'outbox_id')
                    )),
    options_json = '["已手动处理"]'::jsonb
WHERE status = 'open' AND kind = 'blocked'
  AND evidence_json->>'reason' = 'rate_limit' AND evidence_json ? 'outbox_id';

COMMIT;
