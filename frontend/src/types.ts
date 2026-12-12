/** 定义前端使用的委托、事件、回执与接口数据类型。 */
export type TicketStatus = 'open' | 'running' | 'waiting' | 'delivered' | 'cancelled' | 'failed'
export type Autonomy = 'L0' | 'L1' | 'L2'
export type Control = 'agent' | 'human'
export type TicketKind = 'opportunity' | 'ingest' | 'learning'
export type AttentionKind = 'need_decision' | 'deliverable' | 'blocked'
export type EventType = 'job_ingested' | 'hr_message' | 'user_drop' | 'fact_updated' | 'user_decision' | 'interview_feedback' | 'followup_due'
export type EntityType = 'opportunity' | 'company' | 'fact' | 'learning'
export type Role = 'owner' | 'guest' | 'anonymous'
export type OutboxStatus = 'pending' | 'awaiting_manual' | 'sending' | 'sent' | 'backoff' | 'blocked' | 'cancelled'
export type DropKind = 'debrief' | 'profile' | 'jd'
export type DocumentKind = 'jd' | 'company_reg' | 'interview_exp' | 'debrief' | 'audio_transcript' | 'note'
export type StreamKind = 'event' | 'processing' | 'activation' | 'attention' | 'resolved' | 'outbox' | 'error' | 'warning' | 'blocked'

export interface Notice {
  id: number
  tone: 'ok' | 'quiet' | 'warn' | 'error'
  text: string
}

export interface AuthMe {
  authenticated: boolean
  role: Role
  local_trusted: boolean
  guest_quota?: { used: number; limit: number; remaining: number } | null
}
export interface LoginResult { ok: true; role: Role; token: string }
export interface GuestToken {
  id: string
  label: string
  role: Role
  created_at: string
  expires_at: string
  revoked_at: string | null
  llm_calls_used: number
  llm_calls_limit: number
}
export interface Health {
  status: 'ok'
  db: 'postgres'
  pgvector: boolean
  llm_primary: string
  llm_fallback: string
  llm_mode: 'live' | 'sandbox'
}

export interface EventRequest {
  type: EventType
  entity_type: EntityType
  entity_id: string
  dedup_key: string
  payload: Record<string, unknown>
}
interface QueueResult {
  deduplicated: boolean
  event_id: string
  status: 'queued' | 'deduplicated' | 'done'
  summary: string
}
export interface DropRequest {
  title: string
  content: string
  kind: DropKind
  opportunity_id?: string
}
export interface DropResult extends QueueResult { ok: true; entity_id: string }
export interface DocumentRequest {
  kind: DocumentKind
  title: string
  content: string
  source_ref?: string
  company?: string
  opportunity_id?: string
  tags?: string[]
}
export interface SentMessageInfo {
  sender?: string
  platform_msg_id?: string
  sent_at?: string
}
export interface InboundRequest extends SentMessageInfo {
  text: string
  scheduled_at?: string
  round_label?: string
}
export interface ResolveRequest {
  decision?: string
  note?: string
  reply_text?: string
}
export interface ResolveResult {
  ok: true
  event_id: string
  ticket_status: TicketStatus
  activation_id: string | null
}
export interface TicketSummary {
  id: string
  kind: TicketKind
  title: string
  goal: string
  status: TicketStatus
  autonomy: Autonomy
  control: Control | null
  entity_type: EntityType
  entity_id: string
  updated_at: string
  rank_score?: number | null
  pool_bucket?: string | null
  stage_a_passed?: boolean | null
  city?: string | null
  salary_text?: string | null
  activation_count: number
  open_attentions: number
}
export type OpportunityPoolBucket = 'all' | 'passed' | 'labelled' | 'unlabelled' | 'following'
export type OpportunityPoolSort = 'score' | 'recent' | 'salary'
export interface OpportunityPoolItem {
  id: string
  company: string
  title: string
  city: string
  salary_text: string
  salary_min_k: number | null
  salary_max_k: number | null
  experience_text: string
  recruiter_active_days: number | null
  stage: string
  pool_bucket: string
  stage_a_passed: boolean | null
  stage_a_reasons: string[]
  rank_score: number
  risk_flags: string[]
  gap_tags: string[]
  has_p9: boolean
  p9_summary: Record<string, string>
  ticket_id: string | null
  jd_preview: string
  updated_at: string
}
export interface OpportunityPoolResponse {
  total: number
  page: number
  page_size: number
  counts: { all: number; passed: number; labelled: number; unlabelled: number; following: number }
  items: OpportunityPoolItem[]
}
export interface JobHarborSyncResult {
  ok: true
  imported: number
  updated: number
  total_opportunities: number
  duration_ms: number
}
export interface ScreeningRules {
  exclude_blocked_companies: boolean
  exclude_huawei_od: boolean
  require_open_job: boolean
  check_active_days: boolean
  max_active_days: number
  min_salary_k: number
  exclude_intern_daily: boolean
  require_complete_body: boolean
  require_p9_labels: boolean
  exclude_parttime: boolean
  exclude_outsourced: boolean
  exclude_onsite: boolean
  exclude_non_double_rest: boolean
  exclude_heavy_overtime: boolean
  exclude_reject_fresh_grad: boolean
  exclude_grad_year_mismatch: boolean
  exclude_master_phd: boolean
  exclude_tier_one_school: boolean
  penalize_micro_startup: boolean
  penalize_multi_role: boolean
  prefer_coastal: boolean
}
export interface ScreeningRulesUpdateResponse {
  rules: ScreeningRules
  passed_count: number
  total_count: number
  duration_ms: number
}
export interface Opportunity {
  id: string
  company: string
  title: string
  city: string
  salary_text: string
  jd_summary: string
  dossier_notes: string
  rank_score?: number
  score_breakdown?: Record<string, EvidenceValue>
  risk_flags?: string[]
  pool_bucket?: string
  stage_a_passed?: boolean | null
  stage_a_reasons?: string[]
  gap_tags?: string[]
  stage: string
  control: Control
  created_at: string
  updated_at: string
}
export interface Subscription {
  id: string
  ticket_id: string
  entity_type: EntityType
  entity_id: string
  mode: 'own' | 'context'
  created_at: string
}
export interface EventRow extends EventRequest {
  id: string
  status: 'pending' | 'processing' | 'done' | 'ignored'
  created_at: string
  consumed_at: string | null
}
export interface ActivationRow {
  id: string
  ticket_id: string
  trigger_event_id: string
  model: string
  tokens_in: number
  tokens_out: number
  latency_ms: number
  summary: string
  tool_calls: {
    tool: string
    query?: string
    hits?: number
    event_id?: string
    entity_id?: string
    model?: string
    slot?: 'primary' | 'fallback' | 'sandbox'
  }[]
  outcome: string
  created_at: string
}
export interface OutboxRow {
  id: string
  ticket_id: string
  lane: 'proactive' | 'reactive'
  action: string
  payload: { trigger_event_id?: string; message?: string; text?: string; opportunity_id?: string }
  idempotency_key: string
  status: OutboxStatus
  retry_count: number
  scheduled_after: string | null
  receipt: {
    ok: boolean
    status_code?: number
    message_id?: string
    delivery_status?: string
    sent_at?: string
    reason?: string
    error?: string
  } | null
  created_at: string
}
export type EvidenceValue = string | number | boolean | null | EvidenceValue[] | { [key: string]: EvidenceValue }
export type FactSourceKind = 'self_stated' | 'jd_text' | 'hr_said' | 'user_judgment' | 'verified_evidence'
export interface Fact {
  id: string
  subject: string
  predicate: string
  value: EvidenceValue
  source_kind: FactSourceKind
  status: 'active' | 'superseded'
  superseded_by: string | null
  skills: string[]
  created_at: string
}
export type GapDecision = 'approved' | 'parked' | 'abandoned'
export interface GapCard {
  id: string
  skill_key: string
  display_name: string
  tier: 'T1' | 'T2' | 'T3'
  intuition_plain: string
  pain_point: string
  typical_scenario: string
  gap_summary: string
  action_plan: string[]
  ai_cost_text: string
  user_cost_text: string
  energy_level: string
  unlock_count: number
  unlock_preview: { opportunity_id: string; company: string; title: string; rank_score: number; salary_text: string }[]
  decision: 'pending' | GapDecision
  updated_at: string
}
export interface Evidence {
  draft?: {
    outbox_message?: string
    interview_at?: string | null
    outbox_action?: string
  }
  background_brief?: {
    summary?: string
    facts?: EvidenceValue
    schedule?: EvidenceValue
    sources?: EvidenceValue
  }
  prior_requests?: EvidenceValue[]
  prep?: Record<string, EvidenceValue>
  outbox_ids?: string[]
  trigger_event_id?: string
  event_type?: EventType
  payload?: Record<string, unknown>
}
export interface PrepFocusPoint {
  topic: string
  status: 'matched' | 'partial' | 'gap'
  evidence?: string
  tip?: string
}
interface Attention {
  id: string
  ticket_id: string
  kind: AttentionKind
  title: string
  prompt: string
  options: string[]
  evidence: Evidence
  status: 'open' | 'resolved'
  created_at: string
}
export interface AttentionRow extends Attention {
  resolution: Record<string, unknown> | null
  updated_at: string
}
export interface InboxItem extends Attention { ticket_title: string }
export interface TicketMessage {
  id: string
  direction: 'inbound' | 'outbound'
  sender: string
  text: string
  sent_at: string
  platform_msg_id?: string | null
}
export interface TicketDetail {
  ticket: TicketSummary
  subscriptions: Subscription[]
  opportunity: Opportunity | null
  activations: ActivationRow[]
  events: EventRow[]
  outbox: OutboxRow[]
  attentions: AttentionRow[]
  messages?: TicketMessage[]
}
export interface TicketControlPatch {
  autonomy?: Autonomy
  control?: Control
  status?: 'open' | 'cancelled'
}
export interface Company {
  company: string
  organization?: {
    founded_date?: string | null
    registered_capital_wan?: number | null
    company_size?: string
    relation_type?: string
    is_blocked?: boolean
    block_reason?: string | null
  } | null
  opportunities: Opportunity[]
  events: EventRow[]
  outbox: OutboxRow[]
}
export type CompanyFilter = 'all' | 'passed' | 'interaction' | 'blocked'
export interface StreamUpdate {
  kind: StreamKind
  ticket_id: string | null
  summary: string
  timestamp: string
}

export interface DocumentItem {
  id: string
  kind: DocumentKind
  title: string
  company: string | null
  opportunity_id: string | null
  source_ref: string | null
  tags: string[]
  segment_count: number
  preview: string
  created_at: string
}

export interface DocumentHit {
  id: string
  kind: DocumentKind
  title: string
  content: string
  source_ref?: string | null
  tags?: string[]
}

export interface Interview {
  id: string
  opportunity_id: string
  ticket_id: string | null
  company: string
  title: string
  round_label: string
  scheduled_at: string
  status: string
  notes: string | null
}

export interface ModelLogsResponse {
  summary: {
    total_calls: number
    ok_calls: number
    failed_calls: number
    tokens_in: number
    tokens_out: number
    total_tokens: number
    avg_latency_ms: number
    by_model: { model: string; slot: string; calls: number; tokens_in: number; tokens_out: number; avg_latency_ms: number }[]
  }
  items: {
    id: string
    created_at: string
    ticket_id: string | null
    ticket_title: string
    event_type: string
    purpose: string
    model: string
    slot: string
    tokens_in: number
    tokens_out: number
    latency_ms: number
    ok: boolean
    error: string
    summary: string
    tool_calls: Record<string, unknown>[]
  }[]
}
