"""SQLite schema, WAL connection management, and database-level invariants for Zhihang."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS organizations (
    org_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    founded_date TEXT,
    registered_capital_wan REAL,
    company_size TEXT,
    relation_type TEXT NOT NULL DEFAULT 'direct',
    parent_org_id TEXT,
    is_blocked INTEGER NOT NULL DEFAULT 0,
    block_reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
    contact_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(org_id),
    channel_user_id TEXT UNIQUE,
    name TEXT,
    title TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS opportunities (
    opp_id TEXT PRIMARY KEY,
    canonical_id TEXT UNIQUE NOT NULL,
    org_id TEXT NOT NULL REFERENCES organizations(org_id),
    contact_id TEXT REFERENCES contacts(contact_id),
    title TEXT NOT NULL,
    city TEXT,
    salary_text TEXT,
    salary_min_k REAL,
    salary_max_k REAL,
    experience_text TEXT,
    recruiter_active_days INTEGER,
    job_description TEXT NOT NULL,
    p9_labels_json TEXT NOT NULL DEFAULT '{}',
    rank_score REAL NOT NULL DEFAULT 0,
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
    risk_flags_json TEXT NOT NULL DEFAULT '[]',
    pool_bucket TEXT NOT NULL DEFAULT 'rejected',
    gap_tags_json TEXT NOT NULL DEFAULT '[]',
    stage_a_passed INTEGER NOT NULL DEFAULT 0,
    stage_a_reasons_json TEXT NOT NULL DEFAULT '[]',
    stage TEXT NOT NULL DEFAULT 'queued',
    control TEXT NOT NULL DEFAULT 'agent' CHECK(control IN ('agent', 'human')),
    autonomy_mode TEXT NOT NULL DEFAULT 'safe_auto' CHECK(autonomy_mode IN ('safe_auto', 'full_auto')),
    greeted_at TEXT,
    peer_read INTEGER NOT NULL DEFAULT 0,
    reply_count INTEGER NOT NULL DEFAULT 0,
    followup_count INTEGER NOT NULL DEFAULT 0,
    active_ticket_id TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interactions (
    interaction_id TEXT PRIMARY KEY,
    opp_id TEXT REFERENCES opportunities(opp_id),
    org_id TEXT NOT NULL REFERENCES organizations(org_id),
    contact_id TEXT REFERENCES contacts(contact_id),
    direction TEXT NOT NULL CHECK(direction IN ('in', 'out', 'note')),
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    source_ref TEXT,
    document_id TEXT,
    segment_id TEXT,
    occurred_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversation_drafts (
    opp_id TEXT PRIMARY KEY REFERENCES opportunities(opp_id),
    content TEXT NOT NULL,
    revision INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('draft', 'sending', 'sent')),
    anchor TEXT,
    receipt TEXT
);

CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    channel_user_id TEXT NOT NULL,
    company TEXT,
    contact TEXT,
    title TEXT,
    canonical_id TEXT,
    opp_id TEXT REFERENCES opportunities(opp_id),
    draft_content TEXT,
    draft_revision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(account_id, channel_user_id)
);

CREATE TABLE IF NOT EXISTS facts (
    fact_id TEXT PRIMARY KEY,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    predicate TEXT NOT NULL,
    value TEXT NOT NULL,
    skills_json TEXT NOT NULL DEFAULT '[]',
    source_kind TEXT NOT NULL CHECK(source_kind IN (
        'self_stated', 'jd_text', 'hr_said', 'user_judgment', 'verified_evidence', 'model_inference'
    )),
    source_ref TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'superseded')),
    superseded_by TEXT,
    learning_topic_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS materials (
    material_id TEXT PRIMARY KEY,
    opp_id TEXT NOT NULL REFERENCES opportunities(opp_id),
    kind TEXT NOT NULL CHECK(kind IN ('greet', 'resume_bullets', 'resume_pdf')),
    content_json TEXT NOT NULL,
    cited_fact_ids_json TEXT NOT NULL DEFAULT '[]',
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft', 'sent', 'stale')),
    sent_at TEXT,
    updated_at TEXT NOT NULL
);

-- Iron Law 5 (DB guard): sent materials cannot have their content or cited facts modified.
CREATE TRIGGER IF NOT EXISTS trg_materials_immutable_sent
BEFORE UPDATE ON materials
WHEN OLD.status = 'sent' AND (
    NEW.content_json != OLD.content_json
    OR NEW.cited_fact_ids_json != OLD.cited_fact_ids_json
    OR NEW.status != 'sent'
)
BEGIN
    SELECT RAISE(ABORT, 'Iron Law 5 violation: sent material is immutable');
END;

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    opp_id TEXT REFERENCES opportunities(opp_id),
    goal TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN (
        'open', 'running', 'waiting', 'delivered', 'cancelled', 'failed'
    )),
    waiting_on TEXT,
    autonomy_mode TEXT NOT NULL DEFAULT 'safe_auto' CHECK(autonomy_mode IN ('safe_auto', 'full_auto')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subscriptions (
    sub_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id TEXT NOT NULL REFERENCES tickets(ticket_id),
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('own', 'context')),
    UNIQUE(ticket_id, subject_type, subject_id, mode)
);

CREATE TABLE IF NOT EXISTS outbox_queue (
    outbox_id TEXT PRIMARY KEY,
    opp_id TEXT NOT NULL REFERENCES opportunities(opp_id),
    ticket_id TEXT REFERENCES tickets(ticket_id),
    channel_lane TEXT NOT NULL CHECK(channel_lane IN ('proactive_paced', 'reactive_instant')),
    action TEXT NOT NULL CHECK(action IN ('greet', 'followup', 'chat', 'send_resume')),
    payload_json TEXT NOT NULL,
    idempotency_key TEXT UNIQUE NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'executed', 'blocked', 'failed')),
    block_reason TEXT,
    scheduled_after TEXT,
    executed_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attentions (
    attention_id TEXT PRIMARY KEY,
    ticket_id TEXT REFERENCES tickets(ticket_id),
    opp_id TEXT REFERENCES opportunities(opp_id),
    kind TEXT NOT NULL CHECK(kind IN ('need_decision', 'deliverable_ready', 'deadline', 'blocked')),
    title TEXT NOT NULL,
    question TEXT NOT NULL,
    options_json TEXT NOT NULL DEFAULT '[]',
    basis_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'resolved', 'dismissed')),
    resolution_text TEXT,
    resolved_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gap_cards (
    card_id TEXT PRIMARY KEY,
    skill_key TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    tier TEXT NOT NULL CHECK(tier IN ('T1', 'T2', 'T3')),
    intuition_plain TEXT NOT NULL,
    pain_point TEXT NOT NULL,
    typical_scenario TEXT NOT NULL,
    gap_summary TEXT NOT NULL,
    action_plan_json TEXT NOT NULL DEFAULT '[]',
    ai_cost_text TEXT NOT NULL,
    user_cost_text TEXT NOT NULL,
    energy_level TEXT NOT NULL,
    unlock_count INTEGER NOT NULL DEFAULT 0,
    unlock_preview_json TEXT NOT NULL DEFAULT '[]',
    decision TEXT NOT NULL DEFAULT 'pending' CHECK(decision IN (
        'pending', 'approved', 'parked', 'abandoned', 'mastered'
    )),
    forged_artifact_path TEXT,
    digestion_pack_json TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    dedup_key TEXT UNIQUE,
    occurred_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS p9_label_records (
    label_id INTEGER PRIMARY KEY,
    canonical_id TEXT NOT NULL,
    body_version_id TEXT NOT NULL,
    title TEXT NOT NULL,
    job_description TEXT NOT NULL,
    input_state_json TEXT NOT NULL,
    questions_json TEXT NOT NULL,
    answers_json TEXT NOT NULL,
    resolved_answers_json TEXT NOT NULL,
    model TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    error_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_p9_labels_source ON p9_label_records(canonical_id, body_version_id);
"""


def jdump(value: Any) -> str:
    """Serialize Python structures to compact UTF-8 JSON."""
    return json.dumps(value, ensure_ascii=False)


def jload(raw: str | None, default: Any = None) -> Any:
    """Deserialize JSON text safely, returning a fallback when empty."""
    if not raw:
        return default
    return json.loads(raw)


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a configured SQLite connection with Row factory and foreign keys."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: str | Path) -> sqlite3.Connection:
    """Initialize schema and return an open SQLite connection."""
    conn = connect(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run statements atomically; use SAVEPOINT when already inside an active transaction."""
    if conn.in_transaction:
        sp = "sp_zhihang"
        conn.execute(f"SAVEPOINT {sp}")
        try:
            yield conn
            conn.execute(f"RELEASE SAVEPOINT {sp}")
        except Exception:
            conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
            conn.execute(f"RELEASE SAVEPOINT {sp}")
            raise
    else:
        try:
            conn.execute("BEGIN")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def get_runtime_state(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    """Read a key from runtime_state."""
    row = conn.execute("SELECT value FROM runtime_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_runtime_state(conn: sqlite3.Connection, key: str, value: str, now_iso: str) -> None:
    """Upsert a key in runtime_state."""
    conn.execute(
        """
        INSERT INTO runtime_state (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (key, value, now_iso),
    )
