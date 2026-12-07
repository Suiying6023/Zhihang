/** 定义前端使用的委托、事件、回执与接口数据类型。 */
export type TicketStatus = 'open' | 'running' | 'waiting' | 'delivered' | 'cancelled' | 'failed'
export type Autonomy = 'L0' | 'L1' | 'L2'
export type Control = 'agent' | 'human'
export type TicketKind = 'scouting' | 'opportunity' | 'ingest' | 'learning'
export type AttentionKind = 'need_decision' | 'deliverable' | 'blocked'
export type EventType = 'job_ingested' | 'hr_message' | 'user_drop' | 'fact_updated' | 'user_decision' | 'interview_feedback' | 'followup_due'
export type EntityType = 'opportunity' | 'company' | 'fact' | 'learning'
export type Role = 'owner' | 'guest' | 'anonymous'
export type OutboxStatus = 'pending' | 'sent' | 'backoff' | 'blocked' | 'cancelled'
export type DropKind = 'debrief' | 'profile' | 'jd'
export type StreamKind = 'event' | 'activation' | 'attention' | 'resolved' | 'outbox' | 'clock'

export interface AuthMe {
  authenticated: boolean
  role: Role
  local_trusted: boolean
}
export interface LoginResult { ok: true; role: Role; token: string }
export interface GuestToken {
  id: string
  label: string
  role: Role
  created_at: string
  expires_at: string
  revoked_at: string | null
}
export interface Health {
  status: 'ok'
  db: 'postgres'
  pgvector: boolean
  llm_primary: string
  llm_fallback: string
  llm_mode: 'live' | 'sandbox'
  virtual_now: string
  rate_limited: boolean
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
export interface EventResult extends QueueResult {
  routed_ticket_id: string | null
  activation_id: string | null
  attention_id: string | null
}
export interface DropRequest {
  title: string
  content: string
  kind: DropKind
  opportunity_id?: string
}
export interface DropResult extends QueueResult { ok: true; entity_id: string }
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
  thread_id: string
  updated_at: string
  activation_count: number
  open_attentions: number
}
export interface Opportunity {
  id: string
  company: string
  title: string
  city: string
  salary_text: string
  jd_summary: string
  stage: string
  control: Control
  autonomy: Autonomy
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
  payload: { trigger_event_id?: string; message?: string; opportunity_id?: string }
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
interface Attention {
  id: string
  ticket_id: string
  kind: AttentionKind
  title: string
  prompt: string
  options: string[]
  evidence: { trigger_event_id?: string; event_type?: EventType; payload?: Record<string, unknown> }
  status: 'open' | 'resolved'
  checkpoint_thread_id: string | null
  created_at: string
}
export interface AttentionRow extends Attention {
  resolution: Record<string, unknown> | null
  updated_at: string
}
export interface InboxItem extends Attention { ticket_title: string }
export interface TicketDetail {
  ticket: TicketSummary
  subscriptions: Subscription[]
  opportunity: Opportunity | null
  activations: ActivationRow[]
  events: EventRow[]
  outbox: OutboxRow[]
  attentions: AttentionRow[]
}
export interface TicketControlPatch {
  autonomy?: Autonomy
  control?: Control
  status?: 'open' | 'cancelled'
}
export interface Company {
  company: string
  opportunities: Opportunity[]
  events: EventRow[]
  outbox: OutboxRow[]
}
export interface StreamUpdate {
  kind: StreamKind
  ticket_id: string | null
  summary: string
  timestamp: string
}
