/** 封装后端接口请求、错误信息与会话失效通知。 */
import type {
  AuthMe,
  Company,
  Opportunity,
  DropRequest,
  DropResult,
  EventRequest,
  EventResult,
  GuestToken,
  Health,
  InboxItem,
  LoginResult,
  ResolveResult,
  TicketControlPatch,
  TicketDetail,
  TicketSummary,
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
  issueGuestToken: (label: string, ttl_hours: number) =>
    post<GuestToken & { token: string }>('/api/auth/guest-tokens', { label, ttl_hours }),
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
  companies: () => request<{ items: Company[] }>('/api/companies').then((r) => r.items),
  postEvent: (body: EventRequest) => post<EventResult>('/api/events', body),
  resolve: (id: string, decision: string, note: string) =>
    post<ResolveResult>(`/api/inbox/${encodeURIComponent(id)}/resolve`, { decision, note }),
  drop: (body: DropRequest) => post<DropResult>('/api/drop', body),

  // 演练与虚拟时钟
  seed: () => post<{ ok: true; seeded: boolean; ticket_ids: string[]; summary: string }>('/api/demo/seed'),
  simClock: (hours: number) => post<{ ok: true; virtual_now: string; triggered_event_ids: string[]; summary: string }>('/api/sim/clock', { hours }),
  simRateLimit: (enabled: boolean) => post<{ ok: true; rate_limited: boolean }>('/api/sim/rate-limit', { enabled }),
}
