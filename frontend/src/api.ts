/** 封装后端接口请求、错误信息与会话失效通知。 */
import type {
  AttentionRow,
  AuthMe,
  Company,
  Fact,
  GapCard,
  GapDecision,
  DocumentRequest,
  Opportunity,
  DropRequest,
  DropResult,
  GuestToken,
  Health,
  InboundRequest,
  InboxItem,
  LoginResult,
  ResolveRequest,
  ResolveResult,
  SentMessageInfo,
  TicketControlPatch,
  TicketDetail,
  TicketSummary,
  DocumentItem,
  DocumentHit,
  Interview,
  ModelLogsResponse,
  CompanyFilter,
  JobHarborSyncResult,
  OpportunityPoolBucket,
  OpportunityPoolResponse,
  OpportunityPoolSort,
  OpportunityPoolItem,
  ScreeningRules,
  ScreeningRulesUpdateResponse,
} from './types'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

let onUnauthorized: (() => void) | null = null

/** 任一受保护接口返回 401 时触发（会话过期 / 口令被吊销），由鉴权门禁接管。 */
export const setUnauthorizedHandler = (fn: (() => void) | null) => {
  onUnauthorized = fn
}

function detailOf(text: string): string {
  try {
    const j = JSON.parse(text) as { detail?: unknown; message?: unknown }
    const d = j.detail ?? j.message
    if (typeof d === 'string') return d
  } catch {
    /* 非 JSON 响应体，原样返回 */
  }
  return text
}

async function request<T>(path: string, init?: RequestInit, quiet401 = false): Promise<T> {
  const res = await fetch(path, {
    credentials: 'same-origin',
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  })
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    if (res.status === 401 && !quiet401) onUnauthorized?.()
    throw new ApiError(res.status, detailOf(text) || `请求失败 (${res.status})`)
  }
  const text = await res.text()
  return (text ? JSON.parse(text) : undefined) as T
}

const post = <T>(path: string, body?: unknown, quiet401 = false) =>
  request<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) }, quiet401)

export const api = {
  // 鉴权
  me: () => request<AuthMe>('/api/auth/me', undefined, true),
  login: (password_or_token: string) => post<LoginResult>('/api/auth/login', { password_or_token }, true),
  logout: () => post<{ ok: boolean }>('/api/auth/logout', undefined, true),
  guestTokens: () =>
    request<{ items: GuestToken[] }>('/api/auth/guest-tokens').then((r) => r.items),
  issueGuestToken: (label: string, ttl_minutes = 30, llm_calls_limit = 60) =>
    post<GuestToken & { token: string }>('/api/auth/guest-tokens', { label, ttl_minutes, llm_calls_limit }),
  revokeGuestToken: (id: string) =>
    request<GuestToken>(`/api/auth/guest-tokens/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  // 工作台
  health: () => request<Health>('/api/health'),
  inbox: () => request<{ items: InboxItem[] }>('/api/inbox?status=open').then((r) => r.items),
  tickets: () => request<{ items: TicketSummary[] }>('/api/tickets').then((r) => r.items),
  ticket: (id: string) => request<TicketDetail>(`/api/tickets/${encodeURIComponent(id)}`),
  control: (id: string, patch: TicketControlPatch) =>
    request<{ ok: true; ticket: TicketSummary; opportunity: Opportunity | null }>(`/api/tickets/${encodeURIComponent(id)}/control`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),
  companies: (params: { q?: string; filter?: CompanyFilter; limit?: number } = {}) => {
    const query = new URLSearchParams({
      q: params.q ?? '',
      filter: params.filter ?? 'all',
      limit: String(params.limit ?? 60),
    })
    return request<{ items: Company[] }>(`/api/companies?${query.toString()}`).then((r) => r.items)
  },
  opportunities: (params: { page?: number; page_size?: number; q?: string; bucket?: OpportunityPoolBucket; sort?: OpportunityPoolSort } = {}) => {
    const query = new URLSearchParams({
      page: String(params.page ?? 1),
      page_size: String(params.page_size ?? 30),
      q: params.q ?? '',
      bucket: params.bucket ?? 'all',
      sort: params.sort ?? 'score',
    })
    return request<OpportunityPoolResponse>(`/api/opportunities?${query.toString()}`)
  },
  followOpportunity: (id: string) => post<TicketSummary>(`/api/opportunities/${encodeURIComponent(id)}/follow`),
  labelOpportunity: (id: string) => post<OpportunityPoolItem>(`/api/opportunities/${encodeURIComponent(id)}/label`),
  syncJobharbor: () => post<JobHarborSyncResult>('/api/jobharbor/sync'),
  screeningRules: () => request<ScreeningRules>('/api/screening-rules'),
  updateScreeningRules: (patch: Partial<ScreeningRules>) => request<ScreeningRulesUpdateResponse>('/api/screening-rules', {
    method: 'PATCH',
    body: JSON.stringify(patch),
  }),
  facts: () => request<{ items: Fact[] }>('/api/facts').then((r) => r.items),
  addFact: (body: { predicate: string; value: string; skills?: string[] }) => post<Fact>('/api/facts', body),
  deleteFact: (id: string) => request<{ ok: true }>(`/api/facts/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  gapCards: () => request<{ items: GapCard[] }>('/api/gap-cards').then((r) => r.items),
  decideGap: (id: string, decision: GapDecision) =>
    post<GapCard>(`/api/gap-cards/${encodeURIComponent(id)}/decide`, { decision }),
  resolve: (id: string, body: ResolveRequest) =>
    post<ResolveResult>(`/api/inbox/${encodeURIComponent(id)}/resolve`, body),
  inbound: (id: string, body: InboundRequest) =>
    post<unknown>(`/api/opportunities/${encodeURIComponent(id)}/inbound`, body),
  markSent: (id: string, body: SentMessageInfo = {}) =>
    post<unknown>(`/api/outbox/${encodeURIComponent(id)}/mark-sent`, body),
  prep: (id: string) => post<AttentionRow>(`/api/opportunities/${encodeURIComponent(id)}/prep`),
  interviews: () => request<{ items: Interview[] }>('/api/interviews').then((r) => r.items),
  addInterview: (id: string, body: { scheduled_at: string; round_label: string; notes?: string }) =>
    post<AttentionRow>(`/api/opportunities/${encodeURIComponent(id)}/interviews`, body),
  documents: () => request<{ items: DocumentItem[] }>('/api/documents').then((r) => r.items),
  searchDocuments: (query: string) => request<{ items: DocumentHit[] }>(`/api/documents/search?q=${encodeURIComponent(query)}&limit=8`).then((r) => r.items),
  deleteDocument: (id: string) => request<{ ok: true }>(`/api/documents/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  modelLogs: () => request<ModelLogsResponse>('/api/model-logs?limit=100'),
  createDocument: (body: DocumentRequest) => post<unknown>('/api/documents', body),
  drop: (body: DropRequest, idempotencyKey: string) =>
    request<DropResult>('/api/drop', {
      method: 'POST',
      headers: { 'Idempotency-Key': idempotencyKey },
      body: JSON.stringify(body),
    }),
}
