/** 提供通用状态标签、文本摘要、时间格式与剪贴板工具。 */
import type { ReactNode } from 'react'
import type { Autonomy, OutboxRow, TicketStatus } from './types'

export const cn = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(' ')

export const STATUS_META: Record<string, { label: string; tone: string; dot: string }> = {
  open: { label: '进行中', tone: 'text-info bg-info-soft', dot: 'bg-info' },
  running: { label: '执行中', tone: 'text-accent bg-accent-soft', dot: 'bg-accent' },
  waiting: { label: '待拍板', tone: 'text-warn bg-warn-soft', dot: 'bg-warn' },
  delivered: { label: '已交付', tone: 'text-dim bg-raised', dot: 'bg-mute' },
  cancelled: { label: '已取消', tone: 'text-mute bg-raised', dot: 'bg-mute' },
  failed: { label: '异常', tone: 'text-danger bg-danger-soft', dot: 'bg-danger' },
}

export const KIND_LABEL: Record<string, string> = {
  opportunity: '岗位委托',
  ingest: '材料收录',
  learning: '成长学习',
}

export const ATTENTION_LABEL: Record<string, string> = {
  need_decision: '需要决定',
  deliverable: '成果待验收',
  blocked: '异常卡住',
}

export const AUTONOMY_HINT: Record<Autonomy, string> = {
  L0: 'L0 · 外发前确认',
  L1: 'L1 · 约面与承诺需确认',
  L2: 'L2 · 可自动约面，承诺需确认',
}

export function StatusBadge({ status }: { status: TicketStatus | string }) {
  const m = STATUS_META[status] ?? { label: status, tone: 'text-dim bg-raised', dot: 'bg-mute' }
  return (
    <span className={cn('inline-flex items-center gap-1.5 rounded-[2px] px-2 py-0.5 text-[11px] font-medium', m.tone)}>
      <span className={cn('size-1.5 rounded-[2px]', m.dot)} />
      {m.label}
    </span>
  )
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn('font-mono text-[11px] tabular-nums', className)}>{children}</span>
}

export function Tag({ children, className, title }: { children: ReactNode; className?: string; title?: string }) {
  return (
    <span
      title={title}
      className={cn(
        'inline-flex items-center gap-1 rounded-[2px] bg-raised px-1.5 py-0.5 text-[11px] text-dim',
        className,
      )}
    >
      {children}
    </span>
  )
}

export function shortId(id: string | null | undefined) {
  if (!id) return '—'
  return id.length > 10 ? id.slice(0, 8) : id
}

export function parseTime(v: string | null | undefined): number | null {
  if (!v) return null
  const n = Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(v) ? v : v.replace(' ', 'T') + 'Z')
  return Number.isNaN(n) ? null : n
}

export function clock(v: string | null | undefined) {
  const t = parseTime(v)
  if (t === null) return '--:--:--'
  return new Date(t).toLocaleTimeString('zh-CN', { hour12: false })
}

export function ago(v: string | null | undefined) {
  const t = parseTime(v)
  if (t === null) return ''
  const s = Math.max(0, Math.round((Date.now() - t) / 1000))
  if (s < 10) return '刚刚'
  if (s < 60) return `${s} 秒前`
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`
  return `${Math.floor(s / 86400)} 天前`
}

export function messageText(payload: Record<string, unknown> | undefined): string {
  if (!payload) return ''
  for (const key of ['text', 'message', 'content', 'reply_text', 'reply', 'body']) {
    const value = payload[key]
    if (typeof value === 'string' && value.trim()) return value
  }
  return ''
}

/** 抽取一段对人类可读的摘要文本。 */
export function digest(j: unknown): string {
  if (j == null) return ''
  if (typeof j === 'string') return j
  if (typeof j === 'object' && !Array.isArray(j)) {
    const r = j as Record<string, unknown>
    const body = messageText(r)
    if (body) return body
    if (typeof r.summary === 'string' && r.summary) return r.summary
    if (typeof r.title === 'string' && r.title) return r.title
    return Object.entries(r)
      .filter(([, x]) => typeof x === 'string' || typeof x === 'number')
      .map(([k, x]) => `${k}: ${x}`)
      .join(' · ')
  }
  return JSON.stringify(j)
}


/* ---------- 出站回执 ---------- */

const OUTBOX_META: Record<string, [string, string]> = {
  pending: ['待发送', 'bg-warn-soft text-warn'],
  awaiting_manual: ['待手动发送', 'bg-warn-soft text-warn'],
  sending: ['发送中', 'bg-info-soft text-info'],
  sent: ['已发送', 'bg-accent-soft text-accent'],
  backoff: ['429 退避', 'bg-warn-soft text-warn'],
  blocked: ['已拦截', 'bg-danger-soft text-danger'],
  cancelled: ['已撤回', 'bg-raised text-mute'],
}

export function OutboxBadge({ s }: { s: string }) {
  const [label, tone] = OUTBOX_META[s] ?? [s, 'bg-raised text-dim']
  return <span className={cn('rounded-[2px] px-2 py-0.5 text-[11px] font-medium', tone)}>{label}</span>
}

/** 出站行的一句话状态：退避次数 / 下次重试 / 平台回执。 */
export function outboxNote(o: OutboxRow): string {
  const parts: string[] = []
  const receipt = o.receipt
  if (o.status === 'backoff') {
    parts.push(`第 ${o.retry_count} 次退避`)
    if (o.scheduled_after) parts.push(`下次重试 ${clock(o.scheduled_after)}`)
  }
  if (receipt) {
    if (receipt.status_code) parts.push(`平台回执 HTTP ${receipt.status_code}`)
    if (receipt.message_id) parts.push(receipt.message_id)
    if (receipt.delivery_status === 'read') parts.push('对方已读')
    if (receipt.sent_at) parts.push(stamp(receipt.sent_at))
    if (receipt.reason === 'human') parts.push('人工接管中')
    else if (receipt.error) parts.push(receipt.error)
  }
  return parts.join(' · ')
}

export const EVENT_LABEL: Record<string, string> = {
  hr_message: 'HR 来信', job_ingested: '岗位入库', user_drop: '资料录入',
  fact_updated: '事实更新', interview_feedback: '面试复盘', user_decision: '用户决策',
  followup_due: '已读未回跟进',
}

export const STAGE_LABEL: Record<string, string> = {
  screening: '初筛中', interviewing: '面试中',
}

/** 含日期的紧凑时间。 */
export function stamp(v: string | null | undefined) {
  const t = parseTime(v)
  if (t === null) return v ?? '—'
  const d = new Date(t)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** 距到期的人类可读剩余时间。 */
export function remaining(v: string | null | undefined, now = Date.now()) {
  const t = parseTime(v)
  if (t === null) return ''
  const minutes = Math.ceil((t - now) / 60000)
  return minutes > 0 ? `剩余 ${minutes} 分钟` : '已过期'
}

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    ta.remove()
    return ok
  }
}
