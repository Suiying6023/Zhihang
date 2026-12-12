BEGIN;

CREATE TABLE organizations (
    id VARCHAR(64) NOT NULL,
    name VARCHAR(200) NOT NULL,
    aliases_json JSONB NOT NULL,
    founded_date DATE,
    registered_capital_wan FLOAT,
    company_size VARCHAR(100) NOT NULL,
    relation_type VARCHAR(6) NOT NULL,
    parent_org_id VARCHAR(64),
    is_blocked BOOLEAN NOT NULL,
    block_reason TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT organization_relation CHECK (relation_type IN ('direct', 'agency', 'client')),
    FOREIGN KEY(parent_org_id) REFERENCES organizations (id)
);

CREATE UNIQUE INDEX ix_organizations_name ON organizations (name);

CREATE TABLE contacts (
    id VARCHAR(64) NOT NULL,
    organization_id VARCHAR(64) NOT NULL,
    channel_user_id VARCHAR(256),
    name VARCHAR(200) NOT NULL,
    title VARCHAR(200) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(organization_id) REFERENCES organizations (id),
    UNIQUE (channel_user_id)
);

CREATE TABLE p9_label_records (
    id VARCHAR(64) NOT NULL,
    canonical_id VARCHAR(128) NOT NULL,
    body_version_id VARCHAR(256) NOT NULL,
    title VARCHAR(200) NOT NULL,
    job_description TEXT NOT NULL,
    input_state_json JSONB NOT NULL,
    questions_json JSONB NOT NULL,
    answers_json JSONB NOT NULL,
    resolved_answers_json JSONB NOT NULL,
    model VARCHAR(120) NOT NULL,
    attempted_at TIMESTAMP WITH TIME ZONE NOT NULL,
    error_json JSONB,
    PRIMARY KEY (id),
    UNIQUE (canonical_id, body_version_id)
);

CREATE TABLE gap_cards (
    id VARCHAR(64) NOT NULL,
    skill_key VARCHAR(100) NOT NULL,
    display_name VARCHAR(160) NOT NULL,
    tier VARCHAR(2) NOT NULL,
    intuition_plain TEXT NOT NULL,
    pain_point TEXT NOT NULL,
    typical_scenario TEXT NOT NULL,
    gap_summary TEXT NOT NULL,
    action_plan_json JSONB NOT NULL,
    ai_cost_text TEXT NOT NULL,
    user_cost_text TEXT NOT NULL,
    energy_level VARCHAR(64) NOT NULL,
    unlock_count INTEGER NOT NULL,
    unlock_preview_json JSONB NOT NULL,
    decision VARCHAR(9) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (skill_key),
    CONSTRAINT gap_tier CHECK (tier IN ('T1', 'T2', 'T3')),
    CONSTRAINT gap_decision CHECK (decision IN ('pending', 'approved', 'parked', 'abandoned'))
);

ALTER TABLE opportunities
    ADD COLUMN organization_id varchar(64) REFERENCES organizations(id),
    ADD COLUMN contact_id varchar(64) REFERENCES contacts(id),
    ADD COLUMN body_version_id varchar(256),
    ADD COLUMN salary_min_k double precision,
    ADD COLUMN salary_max_k double precision,
    ADD COLUMN experience_text varchar(120) NOT NULL DEFAULT '',
    ADD COLUMN recruiter_active_days integer,
    ADD COLUMN p9_labels_json jsonb NOT NULL DEFAULT '{}',
    ADD COLUMN rank_score double precision NOT NULL DEFAULT 0,
    ADD COLUMN score_breakdown_json jsonb NOT NULL DEFAULT '{}',
    ADD COLUMN risk_flags_json jsonb NOT NULL DEFAULT '[]',
    ADD COLUMN pool_bucket varchar(32) NOT NULL DEFAULT '',
    ADD COLUMN gap_tags_json jsonb NOT NULL DEFAULT '[]',
    ADD COLUMN stage_a_passed boolean,
    ADD COLUMN stage_a_reasons_json jsonb NOT NULL DEFAULT '[]';

ALTER TABLE facts
    ADD COLUMN status varchar(10) NOT NULL DEFAULT 'active' CONSTRAINT fact_status CHECK (status IN ('active','superseded')),
    ADD COLUMN superseded_by varchar(64) REFERENCES facts(id),
    ADD COLUMN skills_json jsonb NOT NULL DEFAULT '[]';

ALTER TABLE materials
    DROP CONSTRAINT material_status,
    ADD CONSTRAINT material_status CHECK (status IN ('draft','sent','stale')),
    ADD COLUMN cited_fact_ids_json jsonb NOT NULL DEFAULT '[]';

ALTER TABLE outbox ADD COLUMN proactive_after timestamptz;
CREATE INDEX ix_outbox_proactive_after ON outbox(proactive_after);

COMMIT;
