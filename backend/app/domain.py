"""Ticket states and validated request, response and event contracts."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class LlmMode(StrEnum):
    LIVE = "live"
    SANDBOX = "sandbox"


class AuthRole(StrEnum):
    OWNER = "owner"
    GUEST = "guest"
    ANONYMOUS = "anonymous"


class OpportunityControl(StrEnum):
    AGENT = "agent"
    HUMAN = "human"


class EntityType(StrEnum):
    OPPORTUNITY = "opportunity"
    COMPANY = "company"
    FACT = "fact"
    LEARNING = "learning"


class EventType(StrEnum):
    JOB_INGESTED = "job_ingested"
    HR_MESSAGE = "hr_message"
    USER_DROP = "user_drop"
    FACT_UPDATED = "fact_updated"
    USER_DECISION = "user_decision"
    INTERVIEW_FEEDBACK = "interview_feedback"
    FOLLOWUP_DUE = "followup_due"


class EventStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    IGNORED = "ignored"


class TicketKind(StrEnum):
    SCOUTING = "scouting"
    OPPORTUNITY = "opportunity"
    INGEST = "ingest"
    LEARNING = "learning"


class TicketStatus(StrEnum):
    OPEN = "open"
    RUNNING = "running"
    WAITING = "waiting"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    FAILED = "failed"


class AutonomyLevel(StrEnum):
    L0 = "L0"
    L1 = "L1"
    L2 = "L2"


class SubscriptionMode(StrEnum):
    OWN = "own"
    CONTEXT = "context"


class AttentionKind(StrEnum):
    NEED_DECISION = "need_decision"
    DELIVERABLE = "deliverable"
    BLOCKED = "blocked"


class AttentionStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class OutboxLane(StrEnum):
    PROACTIVE = "proactive"
    REACTIVE = "reactive"


class OutboxStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    BACKOFF = "backoff"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class StreamEventKind(StrEnum):
    EVENT = "event"
    ACTIVATION = "activation"
    ATTENTION = "attention"
    RESOLVED = "resolved"
    OUTBOX = "outbox"
    CLOCK = "clock"


class DropKind(StrEnum):
    DEBRIEF = "debrief"
    PROFILE = "profile"
    JD = "jd"


class Items[T](BaseModel):
    items: list[T]


class AuthMeOut(BaseModel):
    authenticated: bool
    role: AuthRole
    local_trusted: bool


class LoginIn(BaseModel):
    password_or_token: str = Field(min_length=1, max_length=256)


class LoginOut(BaseModel):
    ok: Literal[True] = True
    role: AuthRole
    token: str


class GuestTokenCreateIn(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    ttl_hours: int = Field(default=24, ge=1, le=720)


class RowView(BaseModel):
    id: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class GuestTokenView(RowView):
    label: str
    role: AuthRole
    expires_at: datetime
    revoked_at: datetime | None


class GuestTokenCreatedOut(GuestTokenView):
    token: str


GuestTokenListOut = Items[GuestTokenView]


class HealthOut(BaseModel):
    status: Literal["ok"] = "ok"
    db: Literal["postgres"] = "postgres"
    pgvector: bool = True
    llm_primary: str
    llm_fallback: str
    llm_mode: LlmMode
    virtual_now: str
    rate_limited: bool


class EventIn(BaseModel):
    type: EventType
    entity_type: EntityType
    entity_id: str = Field(min_length=1, max_length=128)
    dedup_key: str = Field(min_length=1, max_length=256)
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_payload(self):
        if self.type == EventType.JOB_INGESTED:
            JobFields.model_validate(self.payload)
        elif self.type == EventType.USER_DROP:
            DropIn.model_validate(self.payload)
        elif self.type == EventType.INTERVIEW_FEEDBACK:
            FeedbackFields.model_validate(self.payload)
        return self


class JobFields(BaseModel):
    company: str = Field(default="未知公司", max_length=200)
    title: str = Field(default="", max_length=200)
    city: str = Field(default="", max_length=100)
    salary_text: str = Field(default="", max_length=120)
    jd_summary: str = ""
    stage: str = Field(default="screening", max_length=64)
    control: OpportunityControl = OpportunityControl.AGENT
    autonomy: AutonomyLevel = AutonomyLevel.L1


class FeedbackFields(BaseModel):
    title: str = Field(default="", max_length=200)
    weak_topics: list[str] = Field(default_factory=list, max_length=16)


class QueueResult(BaseModel):
    deduplicated: bool
    event_id: str
    status: Literal["queued", "deduplicated", "done"]
    summary: str


class EventOut(QueueResult):
    routed_ticket_id: str | None = None
    activation_id: str | None = None
    attention_id: str | None = None


class AttentionBase(RowView):
    ticket_id: str
    kind: AttentionKind
    title: str
    prompt: str
    options: list[str] = Field(validation_alias="options_json")
    evidence: dict[str, Any] = Field(validation_alias="evidence_json")
    checkpoint_thread_id: str | None = None
    status: AttentionStatus


class InboxItem(AttentionBase):
    ticket_title: str


InboxOut = Items[InboxItem]


class ResolveIn(BaseModel):
    decision: str = Field(min_length=1, max_length=500)
    note: str = Field(default="", max_length=2000)


class ResolveOut(BaseModel):
    ok: Literal[True] = True
    event_id: str
    ticket_status: TicketStatus
    activation_id: str | None = None


class TicketControlIn(BaseModel):
    autonomy: AutonomyLevel | None = None
    control: OpportunityControl | None = None
    status: Literal["open", "cancelled"] | None = None


class TicketSummary(BaseModel):
    id: str
    kind: TicketKind
    title: str
    goal: str
    status: TicketStatus
    autonomy: AutonomyLevel
    entity_type: EntityType
    entity_id: str
    thread_id: str = ""
    updated_at: datetime
    control: OpportunityControl | None = None
    activation_count: int
    open_attentions: int


TicketListOut = Items[TicketSummary]


class SubscriptionView(RowView):
    ticket_id: str
    entity_type: EntityType
    entity_id: str
    mode: SubscriptionMode


class OpportunityView(JobFields, RowView):
    updated_at: datetime


class TicketControlOut(BaseModel):
    ok: Literal[True] = True
    ticket: TicketSummary
    opportunity: OpportunityView | None = None


class ActivationView(RowView):
    ticket_id: str
    trigger_event_id: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    summary: str
    tool_calls: list[dict[str, Any]] = Field(validation_alias="tool_calls_json")
    outcome: str


class EventView(RowView):
    type: EventType
    entity_type: EntityType
    entity_id: str
    dedup_key: str
    status: EventStatus
    payload: dict[str, Any] = Field(validation_alias="payload_json")
    consumed_at: datetime | None


class OutboxView(RowView):
    ticket_id: str
    lane: OutboxLane
    action: str
    payload: dict[str, Any] = Field(validation_alias="payload_json")
    idempotency_key: str
    status: OutboxStatus
    retry_count: int
    scheduled_after: datetime | None
    receipt: dict[str, Any] | None = Field(validation_alias="receipt_json")


class AttentionView(AttentionBase):
    resolution: dict[str, Any] | None = Field(validation_alias="resolution_json")
    updated_at: datetime


class TicketDetailOut(BaseModel):
    ticket: TicketSummary
    opportunity: OpportunityView | None
    subscriptions: list[SubscriptionView]
    activations: list[ActivationView]
    events: list[EventView]
    outbox: list[OutboxView]
    attentions: list[AttentionView]


class CompanyView(BaseModel):
    company: str
    opportunities: list[OpportunityView] = Field(default_factory=list)
    events: list[EventView] = Field(default_factory=list)
    outbox: list[OutboxView] = Field(default_factory=list)


CompanyListOut = Items[CompanyView]


class DropIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=8000)
    kind: DropKind = DropKind.DEBRIEF
    opportunity_id: str | None = Field(default=None, max_length=128)


class DropOut(QueueResult):
    entity_id: str
    ok: Literal[True] = True


class SimClockIn(BaseModel):
    hours: int = Field(ge=1, le=720)


class SimClockOut(BaseModel):
    ok: Literal[True] = True
    virtual_now: str
    triggered_event_ids: list[str]
    summary: str


class SimRateLimitIn(BaseModel):
    enabled: bool


class SimRateLimitOut(BaseModel):
    ok: Literal[True] = True
    rate_limited: bool


class StreamMessage(BaseModel):
    kind: StreamEventKind
    ticket_id: str | None = None
    summary: str
    timestamp: datetime


class SeedOut(BaseModel):
    ok: Literal[True] = True
    seeded: bool
    ticket_ids: list[str]
    summary: str
