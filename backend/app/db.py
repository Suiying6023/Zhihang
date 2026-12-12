"""PostgreSQL models and async session management."""

from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app import domain as d

EMBEDDING_DIM = 256


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


def _ts_upd() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Base(DeclarativeBase):
    pass


class ScreeningRulesRow(Base):
    __tablename__ = "screening_rules"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    rules_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = _ts_upd()


async def load_screening_rules(session: AsyncSession) -> d.ScreeningRules:
    row = await session.get(ScreeningRulesRow, "default")
    return d.ScreeningRules.model_validate(row.rules_json) if row else d.ScreeningRules()


async def save_screening_rules(
    session: AsyncSession, rules: d.ScreeningRules
) -> ScreeningRulesRow:
    row = await session.get(ScreeningRulesRow, "default")
    if row is None:
        row = ScreeningRulesRow(id="default", rules_json=rules.model_dump(mode="json"))
        session.add(row)
    else:
        row.rules_json = rules.model_dump(mode="json")
    await session.flush()
    return row


class OrganizationRow(Base):
    __tablename__ = "organizations"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("org"))
    name: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    aliases_json: Mapped[list[str]] = mapped_column(JSONB, default=list)
    founded_date: Mapped[date | None] = mapped_column(Date)
    registered_capital_wan: Mapped[float | None] = mapped_column(Float)
    company_size: Mapped[str] = mapped_column(String(100), default="")
    relation_type: Mapped[str] = mapped_column(Enum("direct", "agency", "client",
        name="organization_relation", native_enum=False, create_constraint=True), default="direct")
    parent_org_id: Mapped[str | None] = mapped_column(ForeignKey("organizations.id"))
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    block_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts_upd()


class ContactRow(Base):
    __tablename__ = "contacts"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("con"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"))
    channel_user_id: Mapped[str | None] = mapped_column(String(256), unique=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    title: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = _ts()


class P9LabelRow(Base):
    __tablename__ = "p9_label_records"
    __table_args__ = (UniqueConstraint("canonical_id", "body_version_id"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("p9"))
    canonical_id: Mapped[str] = mapped_column(String(128))
    body_version_id: Mapped[str] = mapped_column(String(256))
    title: Mapped[str] = mapped_column(String(200))
    job_description: Mapped[str] = mapped_column(Text)
    input_state_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    questions_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    answers_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    resolved_answers_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    model: Mapped[str] = mapped_column(String(120))
    attempted_at: Mapped[datetime] = _ts()
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class GapCardRow(Base):
    __tablename__ = "gap_cards"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("gap"))
    skill_key: Mapped[str] = mapped_column(String(100), unique=True)
    display_name: Mapped[str] = mapped_column(String(160))
    tier: Mapped[str] = mapped_column(Enum("T1", "T2", "T3", name="gap_tier",
                                           native_enum=False, create_constraint=True))
    intuition_plain: Mapped[str] = mapped_column(Text)
    pain_point: Mapped[str] = mapped_column(Text)
    typical_scenario: Mapped[str] = mapped_column(Text)
    gap_summary: Mapped[str] = mapped_column(Text)
    action_plan_json: Mapped[list[str]] = mapped_column(JSONB)
    ai_cost_text: Mapped[str] = mapped_column(Text)
    user_cost_text: Mapped[str] = mapped_column(Text)
    energy_level: Mapped[str] = mapped_column(String(64))
    unlock_count: Mapped[int] = mapped_column(Integer)
    unlock_preview_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    decision: Mapped[str] = mapped_column(Enum("pending", "approved", "parked", "abandoned",
        name="gap_decision", native_enum=False, create_constraint=True), default="pending")
    updated_at: Mapped[datetime] = _ts_upd()


class OpportunityRow(Base):
    __tablename__ = "opportunities"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    company: Mapped[str] = mapped_column(String(200), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    city: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    salary_text: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    jd_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    stage: Mapped[str] = mapped_column(String(64), default="screening", nullable=False)
    control: Mapped[str] = mapped_column(String(32), default=d.OpportunityControl.AGENT.value)
    organization_id: Mapped[str | None] = mapped_column(ForeignKey("organizations.id"))
    contact_id: Mapped[str | None] = mapped_column(ForeignKey("contacts.id"))
    body_version_id: Mapped[str | None] = mapped_column(String(256))
    salary_min_k: Mapped[float | None] = mapped_column(Float)
    salary_max_k: Mapped[float | None] = mapped_column(Float)
    experience_text: Mapped[str] = mapped_column(String(120), default="")
    recruiter_active_days: Mapped[int | None] = mapped_column(Integer)
    p9_labels_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    rank_score: Mapped[float] = mapped_column(Float, default=0)
    score_breakdown_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    risk_flags_json: Mapped[list[str]] = mapped_column(JSONB, default=list)
    pool_bucket: Mapped[str] = mapped_column(String(32), default="")
    gap_tags_json: Mapped[list[str]] = mapped_column(JSONB, default=list)
    stage_a_passed: Mapped[bool | None] = mapped_column(Boolean)
    stage_a_reasons_json: Mapped[list[str]] = mapped_column(JSONB, default=list)
    dossier_notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts_upd()


class EventRow(Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_entity", "entity_type", "entity_id"),
        Index("ix_events_status_created", "status", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("evt"))
    type: Mapped[str] = mapped_column(String(48), default=d.EventType.HR_MESSAGE.value)
    entity_type: Mapped[str] = mapped_column(String(48), default=d.EntityType.OPPORTUNITY.value)
    entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(512), unique=True, index=True, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default=d.EventStatus.PENDING.value)
    guest_token_id: Mapped[str | None] = mapped_column(ForeignKey("guest_tokens.id"))
    claim_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()


class TicketRow(Base):
    __tablename__ = "tickets"
    __table_args__ = (Index("ix_tickets_entity", "entity_type", "entity_id"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("tkt"))
    kind: Mapped[str] = mapped_column(String(48), default=d.TicketKind.OPPORTUNITY.value)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    goal: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default=d.TicketStatus.OPEN.value)
    autonomy: Mapped[str] = mapped_column(String(16), default=d.AutonomyLevel.L1.value)
    entity_type: Mapped[str] = mapped_column(String(48), default=d.EntityType.OPPORTUNITY.value)
    entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts_upd()


class SubscriptionRow(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("ticket_id", "entity_type", "entity_id", "mode", name="uq_sub_binding"),
        Index("ix_subscriptions_route", "entity_type", "entity_id", "mode"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("sub"))
    ticket_id: Mapped[str] = mapped_column(String(64), ForeignKey("tickets.id", ondelete="CASCADE"))
    entity_type: Mapped[str] = mapped_column(String(48), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    mode: Mapped[str] = mapped_column(String(24), default=d.SubscriptionMode.OWN.value)
    created_at: Mapped[datetime] = _ts()


class ActivationRow(Base):
    __tablename__ = "activations"
    __table_args__ = (Index("ix_activations_ticket", "ticket_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("act"))
    ticket_id: Mapped[str] = mapped_column(String(64), ForeignKey("tickets.id", ondelete="CASCADE"))
    trigger_event_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("events.id", ondelete="CASCADE")
    )
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    tool_calls_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    outcome: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _ts()


class AttentionRow(Base):
    __tablename__ = "attentions"
    __table_args__ = (Index("ix_attentions_status_created", "status", "created_at"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("att"))
    ticket_id: Mapped[str] = mapped_column(String(64), ForeignKey("tickets.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32), default=d.AttentionKind.NEED_DECISION.value)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    options_json: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default=d.AttentionStatus.OPEN.value)
    resolution_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts_upd()


class OutboxRow(Base):
    __tablename__ = "outbox"
    __table_args__ = (
        Index("ix_outbox_ticket", "ticket_id", "created_at"),
        Index("ix_outbox_status_sched", "status", "scheduled_after"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("obx"))
    ticket_id: Mapped[str] = mapped_column(String(64), ForeignKey("tickets.id", ondelete="CASCADE"))
    lane: Mapped[str] = mapped_column(String(24), default=d.OutboxLane.REACTIVE.value)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(256), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(24), default=d.OutboxStatus.PENDING.value)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    proactive_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    scheduled_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    receipt_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = _ts()


class MemoryChunkRow(Base):
    __tablename__ = "memory_chunks"
    __table_args__ = (Index("ix_memory_scope_entity", "scope", "entity_id"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("mem"))
    scope: Mapped[str] = mapped_column(String(48), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
    created_at: Mapped[datetime] = _ts()


class FactRow(Base):
    __tablename__ = "facts"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("fact"))
    subject: Mapped[str] = mapped_column(String(128), index=True)
    status: Mapped[str] = mapped_column(Enum("active", "superseded", name="fact_status",
        native_enum=False, create_constraint=True), default="active")
    superseded_by: Mapped[str | None] = mapped_column(ForeignKey("facts.id"))
    skills_json: Mapped[list[str]] = mapped_column(JSONB, default=list)
    predicate: Mapped[str] = mapped_column(String(200))
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    source_kind: Mapped[str] = mapped_column(Enum(
        *(kind.value for kind in d.FactSourceKind), name="fact_source_kind",
        native_enum=False, create_constraint=True,
    ))
    created_at: Mapped[datetime] = _ts()


class DocumentRow(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("doc"))
    kind: Mapped[str] = mapped_column(Enum(
        *(kind.value for kind in d.DocumentKind), name="document_kind",
        native_enum=False, create_constraint=True,
    ))
    title: Mapped[str] = mapped_column(String(240))
    source_ref: Mapped[str] = mapped_column(Text, default="")
    raw_path: Mapped[str] = mapped_column(Text, default="")
    company: Mapped[str] = mapped_column(String(200), default="", index=True)
    opportunity_id: Mapped[str | None] = mapped_column(ForeignKey("opportunities.id"), index=True)
    created_at: Mapped[datetime] = _ts()


class SegmentRow(Base):
    __tablename__ = "segments"
    __table_args__ = (UniqueConstraint("document_id", "seq"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("seg"))
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    char_start: Mapped[int] = mapped_column(Integer)
    char_end: Mapped[int] = mapped_column(Integer)
    audio_start_ms: Mapped[int | None] = mapped_column(Integer)
    audio_end_ms: Mapped[int | None] = mapped_column(Integer)
    tags_json: Mapped[list[str]] = mapped_column(JSONB, default=list)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    created_at: Mapped[datetime] = _ts()


class MaterialRow(Base):
    __tablename__ = "materials"
    __table_args__ = (UniqueConstraint("opportunity_id", "kind", "version"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("mat"))
    opportunity_id: Mapped[str] = mapped_column(ForeignKey("opportunities.id"))
    kind: Mapped[str] = mapped_column(Enum("resume", "greeting", name="material_kind",
                                           native_enum=False, create_constraint=True))
    cited_fact_ids_json: Mapped[list[str]] = mapped_column(JSONB, default=list)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(Enum("draft", "sent", "stale", name="material_status",
                                             native_enum=False, create_constraint=True),
                                        default="draft")
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts()


class MessageRow(Base):
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("opportunity_id", "direction", "platform_msg_id"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("msg"))
    opportunity_id: Mapped[str] = mapped_column(ForeignKey("opportunities.id"), index=True)
    direction: Mapped[str] = mapped_column(Enum("inbound", "outbound", name="message_direction",
                                                native_enum=False, create_constraint=True))
    platform_msg_id: Mapped[str | None] = mapped_column(String(256))
    sender: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[datetime] = _ts()


class InterviewRow(Base):
    __tablename__ = "interviews"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("int"))
    opportunity_id: Mapped[str] = mapped_column(ForeignKey("opportunities.id"), index=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    round_label: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(32), default="scheduled")
    notes: Mapped[str] = mapped_column(Text, default="")


class LlmLogRow(Base):
    __tablename__ = "llm_logs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("log"))
    created_at: Mapped[datetime] = _ts()
    ticket_id: Mapped[str | None] = mapped_column(String(64))
    ticket_title: Mapped[str] = mapped_column(String(240), default="")
    event_type: Mapped[str] = mapped_column(String(48), default="")
    purpose: Mapped[str] = mapped_column(String(24), default="chat")
    model: Mapped[str] = mapped_column(String(120), default="")
    slot: Mapped[str] = mapped_column(String(24), default="primary")
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    tool_calls_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)


class GuestTokenRow(Base):
    __tablename__ = "guest_tokens"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("gtk"))
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    llm_calls_used: Mapped[int] = mapped_column(default=0, server_default="0")
    llm_calls_limit: Mapped[int] = mapped_column(default=20, server_default="20")
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    role: Mapped[str] = mapped_column(String(24), default=d.AuthRole.GUEST.value, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()


class Database:
    def __init__(self, database_url: str) -> None:
        self.engine = create_async_engine(database_url, pool_pre_ping=True)
        self.session_factory = async_sessionmaker(
            self.engine, expire_on_commit=False
        )

    async def init(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)

    async def healthcheck(self) -> bool:
        async with self.engine.connect() as conn:
            return bool(await conn.scalar(text(
                "SELECT EXISTS (SELECT FROM pg_extension WHERE extname = 'vector')"
            )))

    async def close(self) -> None:
        await self.engine.dispose()
