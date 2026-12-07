"""PostgreSQL models, schema upgrades and async session management."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app import domain as d

EMBEDDING_DIM = 256
SCHEMA_PATCHES: tuple[str, ...] = (
    "ALTER TABLE opportunities ADD COLUMN IF NOT EXISTS autonomy VARCHAR(16) NOT NULL DEFAULT 'L1'",
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS status VARCHAR(24) NOT NULL DEFAULT 'pending'",
    "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS thread_id VARCHAR(128) NOT NULL DEFAULT ''",
    "ALTER TABLE attentions ADD COLUMN IF NOT EXISTS checkpoint_thread_id VARCHAR(128)",
    "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS retry_count INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS scheduled_after TIMESTAMPTZ",
    "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS receipt_json JSONB",
    """UPDATE activations a SET model = '', tokens_in = 0, tokens_out = 0,
           tool_calls_json = jsonb_build_array((a.tool_calls_json -> -1) ||
                               jsonb_build_object('thread_id', c.checkpoint_thread_id))
       FROM events e JOIN attentions c ON c.id = e.payload_json ->> 'attention_id'
       WHERE a.trigger_event_id = e.id AND e.type = 'user_decision'
         AND a.outcome = 'confirm_decision' AND c.checkpoint_thread_id IS NOT NULL
         AND a.model <> '' AND a.tool_calls_json -> -1 ->> 'tool' = 'resume_checkpoint'""",
)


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
    autonomy: Mapped[str] = mapped_column(String(16), default=d.AutonomyLevel.L1.value)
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
    dedup_key: Mapped[str] = mapped_column(String(256), unique=True, index=True, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default=d.EventStatus.PENDING.value)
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
    thread_id: Mapped[str] = mapped_column(String(128), default="", nullable=False)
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
    checkpoint_thread_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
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


class GuestTokenRow(Base):
    __tablename__ = "guest_tokens"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("gtk"))
    label: Mapped[str] = mapped_column(String(120), nullable=False)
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
            for stmt in SCHEMA_PATCHES:
                await conn.execute(text(stmt))

    async def healthcheck(self) -> bool:
        async with self.engine.connect() as conn:
            return bool(await conn.scalar(text(
                "SELECT EXISTS (SELECT FROM pg_extension WHERE extname = 'vector')"
            )))

    async def close(self) -> None:
        await self.engine.dispose()
