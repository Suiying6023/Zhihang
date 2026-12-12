"""Ticket states and validated request, response and event contracts."""

from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal, Protocol, TypedDict

from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    model_validator,
)


class DeliveryReceipt(TypedDict, total=False):
    ok: bool
    platform_msg_id: str
    status_code: int
    reason: str
    outcome: str


class MessagingPort(Protocol):
    async def send_message(self, opportunity_id: str, text: str, lane: str, *,
                           idempotency_key: str) -> DeliveryReceipt: ...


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
    SENDING = "sending"
    AWAITING_MANUAL = "awaiting_manual"
    PENDING = "pending"
    SENT = "sent"
    BACKOFF = "backoff"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class StreamEventKind(StrEnum):
    PROCESSING = "processing"
    ERROR = "error"
    REFRESH = "refresh"
    ACTIVATION = "activation"
    ATTENTION = "attention"
    RESOLVED = "resolved"
    OUTBOX = "outbox"


class DropKind(StrEnum):
    DEBRIEF = "debrief"
    PROFILE = "profile"
    JD = "jd"


class Items[T](BaseModel):
    items: list[T]


class GuestQuotaOut(BaseModel):
    used: int
    limit: int

    @computed_field
    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)


class AuthMeOut(BaseModel):
    authenticated: bool
    role: AuthRole
    local_trusted: bool
    guest_quota: GuestQuotaOut | None = None


class ConsumeGuestQuotaIn(BaseModel):
    token_id: str
    source: str = "expense-audit"


class ConsumeGuestQuotaOut(GuestQuotaOut):
    allowed: Literal[True] = True


class LoginIn(BaseModel):
    password_or_token: str = Field(min_length=1, max_length=256)


class LoginOut(BaseModel):
    ok: Literal[True] = True
    role: AuthRole
    token: str


class GuestTokenCreateIn(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    ttl_minutes: int = Field(default=30, ge=5, le=1440)
    llm_calls_limit: int = Field(default=60, ge=5, le=500)


class RowView(BaseModel):
    id: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class GuestTokenView(RowView):
    llm_calls_used: int
    llm_calls_limit: int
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


class FactSourceKind(StrEnum):
    SELF_STATED = "self_stated"
    JD_TEXT = "jd_text"
    HR_SAID = "hr_said"
    USER_JUDGMENT = "user_judgment"
    VERIFIED_EVIDENCE = "verified_evidence"


class FactFields(BaseModel):
    skills: list[str] = Field(default_factory=list)
    predicate: str = Field(min_length=1, max_length=200)
    value: Any
    source_kind: FactSourceKind


class FactCreateIn(BaseModel):
    predicate: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1)
    skills: list[str] = Field(default_factory=list)


class DocumentKind(StrEnum):
    JD = "jd"
    COMPANY_REG = "company_reg"
    INTERVIEW_EXP = "interview_exp"
    DEBRIEF = "debrief"
    AUDIO_TRANSCRIPT = "audio_transcript"
    NOTE = "note"


class AudioSpan(BaseModel):
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    audio_start_ms: int = Field(ge=0)
    audio_end_ms: int = Field(gt=0)


class DocumentIn(BaseModel):
    kind: DocumentKind
    title: str = Field(min_length=1, max_length=240)
    content: str = Field(min_length=1)
    source_ref: str = ""
    raw_path: str = ""
    company: str = Field(default="", max_length=200)
    opportunity_id: str | None = Field(default=None, max_length=128)
    tags: list[str] = Field(default_factory=list)
    audio_spans: list[AudioSpan] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_offsets(self):
        if not self.content.strip():
            raise ValueError("文档正文为空")
        previous = 0
        for span in self.audio_spans:
            if not previous <= span.char_start < span.char_end <= len(self.content):
                raise ValueError("转写片段的字符范围重叠或越界")
            if span.audio_end_ms <= span.audio_start_ms:
                raise ValueError("录音结束时间须晚于开始时间")
            previous = span.char_end
        return self


class DocumentOut(BaseModel):
    document_id: str
    segment_count: int


class InterviewIn(BaseModel):
    scheduled_at: AwareDatetime
    round_label: str = Field(min_length=1, max_length=100)
    notes: str = ""


class MessageReceiptIn(BaseModel):
    platform_msg_id: str | None = Field(default=None, min_length=1, max_length=256)
    sent_at: AwareDatetime | None = None


class MarkSentIn(MessageReceiptIn):
    sender: str = Field(default="本人", min_length=1, max_length=200)


class InboundIn(MessageReceiptIn):
    sender: str = Field(default="HR", min_length=1, max_length=200)
    text: str = Field(min_length=1, validation_alias=AliasChoices("text", "message"))
    scheduled_at: AwareDatetime | None = None
    round_label: str = Field(default="面试", min_length=1, max_length=100)


class EventIn(BaseModel):
    type: EventType
    entity_type: EntityType
    entity_id: str = Field(min_length=1, max_length=128)
    dedup_key: str = Field(min_length=1, max_length=512)
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_payload(self):
        if self.type == EventType.JOB_INGESTED:
            JobFields.model_validate(self.payload)
        elif self.type == EventType.HR_MESSAGE and self.entity_type == EntityType.OPPORTUNITY:
            InboundIn.model_validate(self.payload)
        elif self.type == EventType.FACT_UPDATED and "predicate" in self.payload:
            FactFields.model_validate(self.payload)
        elif self.type == EventType.USER_DROP:
            DropIn.model_validate(self.payload)
        elif self.type == EventType.INTERVIEW_FEEDBACK:
            FeedbackFields.model_validate(self.payload)
        return self


class OpportunityFields(BaseModel):
    company: str = Field(default="未知公司", max_length=200)
    title: str = Field(default="", max_length=200)
    city: str = Field(default="", max_length=100)
    salary_text: str = Field(default="", max_length=120)
    jd_summary: str = ""
    stage: str = Field(default="screening", max_length=64)
    control: OpportunityControl = OpportunityControl.AGENT


class ScreeningRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exclude_blocked_companies: bool = True
    exclude_huawei_od: bool = True
    require_open_job: bool = False
    check_active_days: bool = False
    max_active_days: int = Field(default=7, ge=1, le=365)
    min_salary_k: float = Field(default=7.0, ge=0, le=100)
    exclude_intern_daily: bool = True
    require_complete_body: bool = True
    require_p9_labels: bool = True
    exclude_parttime: bool = True
    exclude_outsourced: bool = True
    exclude_onsite: bool = True
    exclude_non_double_rest: bool = True
    exclude_heavy_overtime: bool = True
    exclude_reject_fresh_grad: bool = True
    exclude_grad_year_mismatch: bool = True
    exclude_master_phd: bool = True
    exclude_tier_one_school: bool = True
    penalize_micro_startup: bool = True
    penalize_multi_role: bool = True
    prefer_coastal: bool = True


class JobFields(OpportunityFields):
    body_version_id: str | None = Field(default=None, max_length=256)
    salary_min_k: float | None = Field(default=None, ge=0)
    salary_max_k: float | None = Field(default=None, ge=0)
    experience_text: str = Field(default="", max_length=120,
                                 validation_alias=AliasChoices("experience_text", "experience"))
    recruiter_active_days: int | None = Field(default=None, ge=0)
    activity_observed_at: AwareDatetime | None = None
    job_status: Literal["open", "closed", "unknown"] = Field(
        default="unknown", validation_alias=AliasChoices("job_status", "status"))
    is_blocked: bool = False
    block_reason: str = ""
    founded_year: int | None = None
    job_invalid: bool = False
    daily_rate: bool = False
    job_type: int | None = None
    body_completeness: str = "unknown"
    p9_labels: dict[str, dict[str, Any]] = Field(default_factory=dict)
    founded_date: date | None = None
    registered_capital_wan: float | None = Field(default=None, ge=0)
    company_size: str = Field(default="", max_length=100)
    relation_type: Literal["direct", "agency", "client"] = "direct"
    aliases: list[str] = Field(default_factory=list)
    parent_org_id: str | None = None
    channel_user_id: str | None = Field(default=None, max_length=256)
    recruiter_name: str = Field(default="", max_length=200)
    recruiter_title: str = Field(default="", max_length=200)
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
    status: AttentionStatus


class InboxItem(AttentionBase):
    ticket_title: str


InboxOut = Items[InboxItem]


class ResolveIn(BaseModel):
    decision: str = Field(default="", max_length=500)
    reply_text: str | None = Field(default=None, min_length=1, max_length=4000)
    note: str = Field(default="", max_length=2000)


    @model_validator(mode="after")
    def has_decision(self):
        if self.reply_text is not None and not self.reply_text.strip():
            raise ValueError("回复内容为空")
        if not self.decision.strip() and not (self.reply_text or "").strip():
            raise ValueError("请选择操作或填写回复")
        return self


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
    updated_at: datetime
    control: OpportunityControl | None = None
    rank_score: float | None = None
    pool_bucket: str | None = None
    stage_a_passed: bool | None = None
    city: str | None = None
    salary_text: str | None = None
    activation_count: int
    open_attentions: int


TicketListOut = Items[TicketSummary]


class SubscriptionView(RowView):
    ticket_id: str
    entity_type: EntityType
    entity_id: str
    mode: SubscriptionMode


class OrganizationView(RowView):
    name: str
    aliases: list[str] = Field(validation_alias="aliases_json")
    founded_date: date | None
    registered_capital_wan: float | None
    company_size: str
    relation_type: Literal["direct", "agency", "client"]
    parent_org_id: str | None
    is_blocked: bool
    block_reason: str


class OpportunityView(OpportunityFields, RowView):
    rank_score: float
    score_breakdown: dict[str, Any] = Field(validation_alias="score_breakdown_json")
    risk_flags: list[str] = Field(validation_alias="risk_flags_json")
    gap_tags: list[str] = Field(validation_alias="gap_tags_json")
    pool_bucket: str
    stage_a_passed: bool | None
    stage_a_reasons: list[str] = Field(validation_alias="stage_a_reasons_json")
    dossier_notes: str
    updated_at: datetime


class OpportunityPoolItem(BaseModel):
    id: str
    company: str
    title: str
    city: str
    salary_text: str
    salary_min_k: float | None
    salary_max_k: float | None
    experience_text: str
    recruiter_active_days: int | None
    stage: str
    pool_bucket: str
    stage_a_passed: bool | None
    stage_a_reasons: list[str]
    rank_score: float
    risk_flags: list[str]
    gap_tags: list[str]
    has_p9: bool
    p9_summary: dict[str, str]
    ticket_id: str | None
    jd_preview: str
    updated_at: datetime


class OpportunityPoolOut(BaseModel):
    total: int
    page: int
    page_size: int
    counts: dict[str, int]
    items: list[OpportunityPoolItem]


class JobHarborSyncIn(BaseModel):
    limit: int | None = Field(default=None, ge=1)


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


class MessageView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    opportunity_id: str
    direction: Literal["inbound", "outbound"]
    platform_msg_id: str | None
    sender: str
    text: str
    sent_at: datetime


class GapCardView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    skill_key: str
    display_name: str
    tier: Literal["T1", "T2", "T3"]
    intuition_plain: str
    pain_point: str
    typical_scenario: str
    gap_summary: str
    action_plan: list[str] = Field(validation_alias="action_plan_json")
    ai_cost_text: str
    user_cost_text: str
    energy_level: str
    unlock_count: int
    unlock_preview: list[dict[str, Any]] = Field(validation_alias="unlock_preview_json")
    decision: Literal["pending", "approved", "parked", "abandoned"]
    updated_at: datetime


class GapDecisionIn(BaseModel):
    decision: Literal["approved", "parked", "abandoned"]


class FactView(RowView):
    subject: str
    predicate: str
    value: Any
    source_kind: FactSourceKind
    status: Literal["active", "superseded"]
    superseded_by: str | None
    skills: list[str] = Field(validation_alias="skills_json")


class TicketDetailOut(BaseModel):
    messages: list[MessageView] = Field(default_factory=list)
    ticket: TicketSummary
    opportunity: OpportunityView | None
    subscriptions: list[SubscriptionView]
    activations: list[ActivationView]
    events: list[EventView]
    outbox: list[OutboxView]
    attentions: list[AttentionView]


class CompanyView(BaseModel):
    organization: OrganizationView | None = None
    company: str
    opportunities: list[OpportunityView] = Field(default_factory=list)
    events: list[EventView] = Field(default_factory=list)
    outbox: list[OutboxView] = Field(default_factory=list)


CompanyListOut = Items[CompanyView]


class DropIn(BaseModel):
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=8000)
    kind: DropKind = DropKind.DEBRIEF
    opportunity_id: str | None = Field(default=None, max_length=128)


class DropOut(QueueResult):
    entity_id: str
    ok: Literal[True] = True


class StreamMessage(BaseModel):
    kind: StreamEventKind
    ticket_id: str | None = None
    summary: str
    timestamp: datetime
