/** 展示委托列表、执行轨迹与事件因果链，管理自主级别和人工接管。 */
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  BellRing,
  Cpu,
  Database,
  Zap,
  Radio,
  Building2,
  MapPin,
  Wallet,
  Timer,
  Layers,
  Gauge,
  Search,
  Send,
} from 'lucide-react'
import { api } from './api'
import { JobPoolView } from './JobPoolView'
import { TicketActions, TicketControl } from './TicketOperations'
import { TaskStatus, useProcessing } from './Processing'
import type {
  ActivationRow,
  AttentionRow,
  EventRow,
  Notice,
  OutboxRow,
  OutboxStatus,
  Subscription,
  TicketDetail,
  TicketMessage,
  TicketSummary,
  Role,
} from './types'
import {
  ATTENTION_LABEL,
  KIND_LABEL,
  Mono,
  OutboxBadge,
  StatusBadge,
  Tag,
  ago,
  EVENT_LABEL,
  STAGE_LABEL,
  clock,
  cn,
  digest,
  messageText,
  outboxNote,
  parseTime,
  shortId,
  stamp,
} from './ui'

const GROUP_ORDER = ['waiting', 'running', 'open', 'delivered', 'failed', 'cancelled']

const POOL_LABEL: Record<string, string> = {
  top150: '优先队列', top_150: '优先队列', gap_pool: '高潜缺口', rejected: '未过初筛',
  eligible: '已过初筛', reserve_pool: '候补队列',
}
const SCORE_DIMS: [string, string, number][] = [
  ['fresh_exp', '应届', 35],
  ['tech_overlap', '技术', 30],
  ['hr_active', '活跃', 20],
  ['certainty', '条件', 15],
]

type TicketFilter = 'priority' | 'waiting' | 'all' | 'rejected'

interface Props {
  tickets: TicketSummary[]
  loaded: boolean
  selectedId: string | null
  onSelect: (id: string) => void
  tick: number
  onChanged: () => void
  onNotice: (tone: Notice['tone'], text: string) => void
  canSync: boolean
  role: Role
}

export function TicketsView({ tickets, loaded, selectedId, onSelect, tick, onChanged, onNotice, canSync, role }: Props) {
  const [query, setQuery] = useState('')
  const [mode, setMode] = useState<'tickets' | 'pool'>('tickets')
  const hasPriority = useMemo(() => tickets.some((t) => t.stage_a_passed === true || t.kind !== 'opportunity'), [tickets])
  const [filter, setFilter] = useState<TicketFilter>(() => 'priority')
  const effectiveFilter = filter === 'priority' && !hasPriority ? 'all' : filter

  const filtered = useMemo(() => {
    const term = query.trim().toLocaleLowerCase()
    return tickets
      .filter((t) => {
        if (term) {
          const hay = `${t.title} ${t.city ?? ''} ${t.salary_text ?? ''}`.toLocaleLowerCase()
          if (!hay.includes(term)) return false
        }
        if (effectiveFilter === 'priority') return t.stage_a_passed === true || t.kind !== 'opportunity'
        if (effectiveFilter === 'waiting') return t.status === 'waiting' || t.open_attentions > 0
        if (effectiveFilter === 'rejected') return t.stage_a_passed === false
        return true
      })
      .sort((a, b) => {
        if (a.open_attentions !== b.open_attentions) return b.open_attentions - a.open_attentions
        const sa = a.stage_a_passed === true ? (a.rank_score ?? 0) : -1
        const sb = b.stage_a_passed === true ? (b.rank_score ?? 0) : -1
        if (sa !== sb) return sb - sa
        return rank(a.status) - rank(b.status)
      })
  }, [tickets, query, effectiveFilter])

  const counts = useMemo(() => ({
    priority: tickets.filter((t) => t.stage_a_passed === true || t.kind !== 'opportunity').length,
    waiting: tickets.filter((t) => t.status === 'waiting' || t.open_attentions > 0).length,
    rejected: tickets.filter((t) => t.stage_a_passed === false).length,
    all: tickets.length,
  }), [tickets])

  const activeId = selectedId ?? (filtered[0]?.id ?? null)

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 border-b border-line bg-panel px-4 pt-3 sm:px-6">
        <button aria-pressed={mode === 'tickets'} onClick={() => setMode('tickets')} className={cn('min-h-10 border-b-2 px-3 pb-2 text-[12.5px]', mode === 'tickets' ? 'border-accent font-medium' : 'border-transparent text-dim')}>跟进中 ({tickets.length})</button>
        <button aria-pressed={mode === 'pool'} onClick={() => setMode('pool')} className={cn('min-h-10 border-b-2 px-3 pb-2 text-[12.5px]', mode === 'pool' ? 'border-accent font-medium' : 'border-transparent text-dim')}>职港岗位池</button>
      </div>
      {mode === 'pool' ? (
        <div className="min-h-0 flex-1 overflow-y-auto">
          <JobPoolView
            canSync={canSync}
            role={role}
            onNotice={onNotice}
            onChanged={onChanged}
            onOpenTicket={(id) => { setMode('tickets'); onSelect(id) }}
          />
        </div>
      ) : <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
      <section className="flex max-h-[34%] shrink-0 flex-col border-b border-line bg-panel/40 lg:max-h-none lg:w-[320px] lg:border-r lg:border-b-0">
        <div className="border-b border-line px-4 pt-4 pb-3">
          <div className="flex items-baseline justify-between">
            <h1 className="text-[16px] font-semibold tracking-tight">岗位</h1>
            <Mono className="text-mute">{filtered.length} / {tickets.length}</Mono>
          </div>
          <label className="mt-2.5 flex items-center gap-2 rounded-[2px] border border-line bg-bg px-2.5">
            <Search className="size-3.5 shrink-0 text-mute" />
            <input
              aria-label="搜索岗位、城市或薪资"
              placeholder="搜索岗位 / 城市 / 薪资"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className="h-10 min-w-0 flex-1 bg-transparent text-[12.5px] placeholder:text-mute"
            />
          </label>
          <div className="mt-2 flex flex-wrap gap-1 text-[11.5px]">
            {([
              ['priority', `优先 ${counts.priority}`],
              ['waiting', `待拍板 ${counts.waiting}`],
              ['all', `全部 ${counts.all}`],
              ['rejected', `未过筛 ${counts.rejected}`],
            ] as [TicketFilter, string][]).map(([id, label]) => (
              <button
                key={id}
                aria-pressed={effectiveFilter === id}
                onClick={() => setFilter(id)}
                className={cn(
                  'min-h-9 rounded-[2px] border px-2 py-1 transition-colors',
                  effectiveFilter === id ? 'border-line-strong bg-raised font-medium text-fg' : 'border-transparent text-dim hover:text-fg',
                )}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
          {loaded && tickets.length === 0 ? (
            <div className="mx-2 mt-4 rounded-[2px] border border-dashed border-line-strong px-4 py-10 text-center text-dim">
              暂无岗位
              <div className="mt-1 text-[12px] text-dim">可在资料库添加岗位描述或其他资料。</div>
            </div>
          ) : filtered.length === 0 ? (
            <div className="px-4 py-8 text-center text-[12px] text-dim">当前筛选下没有岗位</div>
          ) : (
            <div className="flex flex-col gap-0.5">
              {filtered.map((t) => (
                <TicketCard key={t.id} t={t} active={t.id === activeId} onClick={() => onSelect(t.id)} />
              ))}
            </div>
          )}
        </div>
      </section>

      <section className="min-w-0 flex-1 overflow-y-auto">
        {activeId && <TicketTrace key={activeId} id={activeId} tick={tick} onChanged={onChanged} onNotice={onNotice} role={role} />}
      </section>
    </div>}
    </div>
  )
}

const rank = (s: string) => {
  const i = GROUP_ORDER.indexOf(s)
  return i === -1 ? 99 : i
}

function TicketCard({ t, active, onClick }: { t: TicketSummary; active: boolean; onClick: () => void }) {
  const passed = t.stage_a_passed === true
  return (
    <button
      onClick={onClick}
      className={cn(
        'rounded-[2px] border-l-2 px-3 py-2.5 text-left transition-colors',
        active ? 'border-accent bg-raised text-fg' : 'border-transparent hover:bg-raised/50',
      )}
    >
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1 truncate text-[12.5px] leading-snug font-medium">{t.title}</div>
        {passed && t.rank_score != null && (
          <Mono className="shrink-0 rounded-[2px] bg-accent-soft px-1.5 py-px font-medium text-accent">{t.rank_score}</Mono>
        )}
        {t.open_attentions > 0 && (
          <span className="inline-flex shrink-0 items-center gap-0.5 rounded-[2px] bg-warn-soft px-1.5 py-px text-[10.5px] font-medium text-warn">
            <BellRing className="size-2.5" />
            {t.open_attentions}
          </span>
        )}
      </div>
      <div className="mt-1 flex items-center gap-1.5 text-[11px] text-mute">
        {t.city && <span>{t.city}</span>}
        {t.salary_text && <span>{t.salary_text}</span>}
        {!t.city && !t.salary_text && <span>{KIND_LABEL[t.kind] ?? t.kind}</span>}
        {t.stage_a_passed === false && <span className="text-dim">· 未过筛</span>}
        {t.control === 'human' && <span className="text-warn">· 人工</span>}
        <span className="ml-auto shrink-0">{ago(t.updated_at)}</span>
      </div>
    </button>
  )
}

/* ---------- 激活轨迹透视 ---------- */

function TicketTrace({
  id,
  tick,
  onChanged,
  onNotice,
  role,
}: {
  id: string
  tick: number
  onChanged: () => void
  onNotice: (tone: Notice['tone'], text: string) => void
  role: Role
}) {
  const [detail, setDetail] = useState<TicketDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [jdExpanded, setJdExpanded] = useState(false)
  const [tab, setTab] = useState<'conversation' | 'trace'>('conversation')
  const revision = useRef(0)

  useEffect(() => {
    let alive = true
    const requested = revision.current
    api
      .ticket(id)
      .then((d) => {
        if (!alive || requested !== revision.current) return
        setDetail(d)
        setError(null)
      })
      .catch((e: unknown) => alive && setError(e instanceof Error ? e.message.slice(0, 160) : '加载失败'))
    return () => {
      alive = false
    }
  }, [id, tick])

  if (error && !detail) return <div className="p-10 text-danger">{error}</div>
  if (!detail) return <div className="p-10 text-mute">载入中…</div>

  const { ticket, opportunity: opp, activations } = detail
  const subs = detail.subscriptions
  const tokens = activations.reduce((s, a) => s + (a.tokens_in ?? 0) + (a.tokens_out ?? 0), 0)
  const lat = activations.length
    ? Math.round(activations.reduce((s, a) => s + (a.latency_ms ?? 0), 0) / activations.length)
    : 0

  return (
    <div className="mx-auto flex w-full max-w-[920px] flex-col gap-3 px-4 py-4 sm:px-6">
      <header className="border-b border-line pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-[17px] font-semibold tracking-tight">{ticket.title}</h2>
          <StatusBadge status={ticket.status} />
          {opp?.stage && <Tag>{STAGE_LABEL[opp.stage] ?? opp.stage}</Tag>}
          {opp?.control === 'human' && <Tag className="bg-warn-soft text-warn">人工接管</Tag>}
        </div>
        {opp && (
          <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12.5px] text-dim">
            {opp.company && <span className="inline-flex items-center gap-1 font-medium text-fg"><Building2 className="size-3.5 text-mute" />{opp.company}</span>}
            {opp.city && <span className="inline-flex items-center gap-1"><MapPin className="size-3.5 text-mute" />{opp.city}</span>}
            {opp.salary_text && <span className="inline-flex items-center gap-1"><Wallet className="size-3.5 text-mute" />{opp.salary_text}</span>}
            {opp.stage_a_passed === true && (
              <>
                <span className="font-mono font-semibold text-accent">{opp.rank_score ?? 0} 分</span>
                {opp.pool_bucket && <Tag>{POOL_LABEL[opp.pool_bucket] ?? '其他队列'}</Tag>}
                {SCORE_DIMS.map(([key, label, max]) => {
                  const val = opp.score_breakdown?.[key]
                  return typeof val === 'number' ? <span key={key} className="text-[11.5px]">{label} <Mono className="text-fg">{val}/{max}</Mono></span> : null
                })}
                {typeof opp.score_breakdown?.risk_penalty === 'number' && opp.score_breakdown.risk_penalty < 0 && (
                  <span className="text-[11.5px] text-danger">扣分 <Mono>{opp.score_breakdown.risk_penalty}</Mono></span>
                )}
              </>
            )}
          </div>
        )}
        {opp?.stage_a_passed === false && opp.stage_a_reasons && opp.stage_a_reasons.length > 0 && (
          <p className="mt-2 border-l-2 border-warn bg-warn-soft/50 px-2.5 py-1 text-[12px] text-warn">
            未过初筛：{opp.stage_a_reasons.join('；')}
          </p>
        )}
        {opp && ((opp.risk_flags?.length ?? 0) > 0 || (opp.gap_tags?.length ?? 0) > 0) && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {opp.risk_flags?.map((flag) => <Tag key={flag} className="bg-danger-soft text-danger">风险 · {flag}</Tag>)}
            {opp.gap_tags?.map((gap) => <Tag key={gap} className="bg-warn-soft text-warn">待补 · {gap}</Tag>)}
          </div>
        )}
      </header>

      <div className="flex flex-wrap items-center gap-2">
        {role === 'owner' && <TicketActions ticketId={ticket.id} opportunity={opp} onNotice={onNotice} onChanged={onChanged} />}
        {role === 'owner' && <TicketControl
          ticket={ticket}
          control={opp?.control ?? null}
          onApplied={({ ticket, opportunity }) => {
            revision.current++
            setDetail((d) => d && { ...d, ticket, opportunity })
            onChanged()
          }}
          onNotice={onNotice}
        />}
      </div>

      <div className="flex border-b border-line">
        {([['conversation', '沟通与详情'], ['trace', '记录与追溯']] as const).map(([id, label]) => (
          <button key={id} aria-pressed={tab === id} onClick={() => setTab(id)}
            className={cn('min-h-10 border-b-2 px-3 py-2 text-[12px]', tab === id ? 'border-accent font-medium text-fg' : 'border-transparent text-dim')}>
            {label}
          </button>
        ))}
      </div>

      {tab === 'conversation' && (opp || detail.messages?.length || detail.outbox.length) ? <Conversation detail={detail} onNotice={onNotice} onMarked={(id) => {
        revision.current++
        setDetail((d) => d && { ...d, outbox: d.outbox.map((row) => row.id === id ? { ...row, status: 'sent' } : row) })
      }} /> : null}

      {tab === 'conversation' && opp && (opp.dossier_notes || opp.jd_summary) && (
        <div className="divide-y divide-line border border-line bg-panel">
          {opp.dossier_notes && (
            <details open={opp.dossier_notes.length <= 180} className="px-3.5 py-2.5">
              <summary className="cursor-pointer text-[12.5px] font-medium">岗位备注与摘要</summary>
              <p className="mt-2 break-words whitespace-pre-wrap text-[12.5px] leading-relaxed text-dim">{opp.dossier_notes}</p>
            </details>
          )}
          {opp.jd_summary && (
            <details open={jdExpanded} onToggle={(e) => setJdExpanded(e.currentTarget.open)} className="px-3.5 py-2.5">
              <summary className="cursor-pointer text-[12.5px] font-medium">岗位 JD 原文（{opp.jd_summary.length} 字）</summary>
              <p className="mt-2 break-words whitespace-pre-wrap text-[12.5px] leading-relaxed text-dim">{opp.jd_summary}</p>
            </details>
          )}
        </div>
      )}
      {tab === 'trace' && <details open className="border border-line p-3">
        <summary className="cursor-pointer font-medium">记录与追溯</summary>
        <div className="mt-3 space-y-4">
          <Mono className="break-all text-dim">#{ticket.id}</Mono>
          {subs.length > 0 && <Subs subs={subs} />}
          <div className="grid grid-cols-3 gap-2">
            <Stat icon={Layers} label="激活次数" value={String(ticket.activation_count)} />
            <Stat icon={Cpu} label="Token 总量" value={tokens.toLocaleString('en-US')} />
            <Stat icon={Gauge} label="平均耗时" value={activations.length ? `${lat} ms` : '—'} />
          </div>
          <Trace detail={detail} />
        </div>
      </details>}
    </div>
  )
}

function Conversation({ detail, onMarked, onNotice }: { detail: TicketDetail; onMarked: (id: string) => void; onNotice: (tone: Notice['tone'], text: string) => void }) {
  const [busy, setBusy] = useState<string | null>(null)
  const { activeTasks } = useProcessing()
  const task = activeTasks[detail.ticket.id]
  const lines: (TicketMessage & { status?: OutboxStatus })[] = [...(detail.messages ?? [])]
  if (!lines.length) {
    for (const e of detail.events) {
      const body = messageText(e.payload)
      if (e.type !== 'hr_message' || !body) continue
      lines.push({
        id: e.id, direction: 'inbound', text: body,
        sender: typeof e.payload.sender === 'string' ? e.payload.sender : '',
        sent_at: typeof e.payload.sent_at === 'string' ? e.payload.sent_at : e.created_at,
      })
    }
  }
  const messages = detail.messages ?? []
  for (const outbox of detail.outbox) {
    if (!['awaiting_manual', 'pending', 'backoff', 'blocked'].includes(outbox.status)) continue
    if (messages.some((message) => message.direction === 'outbound' && message.platform_msg_id && message.platform_msg_id === outbox.receipt?.message_id)) continue
    const body = messageText(outbox.payload)
    if (body) lines.push({ id: outbox.id, direction: 'outbound', sender: '', text: body, sent_at: outbox.created_at, status: outbox.status })
  }
  lines.sort((a, b) => (parseTime(a.sent_at) ?? 0) - (parseTime(b.sent_at) ?? 0))
  return <section className="border border-line bg-panel p-3">
    <h3 className="text-[14px] font-semibold">沟通记录</h3>
    {task && <div className="mt-2 border-l border-accent pl-2 text-accent"><TaskStatus task={task} /></div>}
    {lines.length ? <ol className="mt-3 max-h-[26rem] space-y-3 overflow-y-auto">
      {lines.map((line) => <li key={line.id} className={cn('rounded-[2px] border-l-2 py-1 pl-3', line.direction === 'inbound' ? 'border-info/50' : 'border-accent/50')}>
        <div className="flex flex-wrap items-center gap-2 text-[12px] text-dim">
          <span>{line.direction === 'inbound' ? '来信' : '出站'}{line.sender && ` · ${line.sender}`}</span>
          {line.status && <OutboxBadge s={line.status} />}
          <time dateTime={line.sent_at} className="ml-auto">{stamp(line.sent_at)}</time>
        </div>
          <p className="mt-1 whitespace-pre-wrap break-words">{line.text}</p>
          {line.direction === 'outbound' && line.status && ['awaiting_manual', 'pending', 'backoff', 'blocked'].includes(line.status) && <button disabled={busy === line.id} onClick={() => {
            if (busy) return
            setBusy(line.id)
            api.markSent(line.id).then(() => { onMarked(line.id); onNotice('ok', '已记录手动发送回执') }).catch((e: unknown) => onNotice('error', e instanceof Error ? e.message : '保存失败')).finally(() => setBusy(null))
          }} className="mt-2 border border-line-strong px-2 py-1 text-[11px] disabled:opacity-50">{busy === line.id ? '保存中…' : '标记已发送'}</button>}
      </li>)}
    </ol> : <p className="mt-2 text-dim">暂无往来记录，可在下方录入 HR 来信。</p>}
  </section>
}

function Subs({ subs }: { subs: Subscription[] }) {
  return (
    <div className="mt-3 flex flex-wrap items-center gap-1.5">
      <span className="mr-1 font-mono text-[10px] tracking-[0.16em] text-mute uppercase">订阅</span>
      {subs.map((s) => (
        <Tag
          key={s.id}
          title={s.mode === 'own' ? '直投：该实体的事件直接唤醒本委托' : '广播：上下文事件唤醒本委托'}
          className={s.mode === 'own' ? 'border-accent/40 text-accent' : 'border-info/40 text-info'}
        >
          <Mono>{s.mode}</Mono>
          <span className="text-mute">{s.entity_type}</span>
          <Mono className="text-dim">{shortId(s.entity_id)}</Mono>
        </Tag>
      ))}
    </div>
  )
}

function Stat({ icon: Icon, label, value }: { icon: typeof Cpu; label: string; value: string }) {
  return (
    <div className="rounded-[2px] border border-line bg-panel px-4 py-3">
      <div className="flex items-center gap-1.5 text-[11.5px] text-mute">
        <Icon className="size-3.5" strokeWidth={1.7} />
        {label}
      </div>
      <div className="mt-1 font-mono text-[18px] tracking-tight tabular-nums">{value}</div>
    </div>
  )
}

/* ---------- 因果链 ---------- */

interface Step {
  act: ActivationRow
  outbox: OutboxRow[]
  attentions: AttentionRow[]
}
interface Group {
  key: string
  ts: number
  event: EventRow | null
  steps: Step[]
}

function buildGroups(d: TicketDetail) {
  const byEvent = new Map<string, Step>()
  const loose: Pick<Step, 'outbox' | 'attentions'> = { outbox: [], attentions: [] }
  const groups: Group[] = d.events.map((event) => ({
    key: event.id, ts: Date.parse(event.created_at), event, steps: [],
  }))
  const indexed = new Map(groups.map((g) => [g.key, g]))
  for (const act of d.activations) {
    const step: Step = { act, outbox: [], attentions: [] }
    byEvent.set(act.trigger_event_id, step)
    const group = indexed.get(act.trigger_event_id)
    if (group) group.steps.push(step)
    else groups.push({ key: act.id, ts: Date.parse(act.created_at), event: null, steps: [step] })
  }
  for (const row of d.outbox) {
    const step = byEvent.get(row.payload.trigger_event_id ?? '') ?? loose
    step.outbox.push(row)
  }
  for (const card of d.attentions) {
    const step = byEvent.get(card.evidence.trigger_event_id ?? '') ?? loose
    step.attentions.push(card)
  }
  return { groups: groups.sort((a, b) => b.ts - a.ts), loose }
}

function Trace({ detail }: { detail: TicketDetail }) {
  const { groups, loose } = useMemo(() => buildGroups(detail), [detail])
  const hasLoose = loose.outbox.length + loose.attentions.length > 0

  return (
    <div>
      <div className="mb-4 flex items-center gap-2">
        <h3 className="text-[14px] font-semibold">处理记录</h3>
        <span className="ml-auto text-[11.5px] text-mute">来信 → 处理 → 回复 / 待办</span>
      </div>

      {groups.length === 0 && !hasLoose ? (
        <div className="rounded-[2px] border border-dashed border-line-strong px-4 py-12 text-center text-dim">
          暂无处理记录。可在资料库补充相关资料。
        </div>
      ) : (
        <ol className="flex flex-col gap-3">
          {hasLoose && (
            <li className="rounded-[2px] border border-line bg-panel p-4">
              <Branches outbox={loose.outbox} attentions={loose.attentions} />
            </li>
          )}
          {groups.map((g, i) => (
            <li key={g.key} className={cn('rounded-[2px] border border-line bg-panel p-4', i === 0 && 'anim-flash')}>
              <div className="relative flex flex-col gap-3 pl-7">
                <span className="absolute top-3 bottom-3 left-[9px] w-px bg-line-strong" />
                {g.event ? (
                  <EventNode e={g.event} />
                ) : (
                  <Node icon={Zap} tone="text-mute" title="委托激活" time={g.steps[0]?.act.created_at} />
                )}
                {g.event && g.steps.length === 0 && (
                  <Node icon={Radio} tone="text-mute" title={g.event.status === 'pending' || g.event.status === 'processing' ? '等待处理' : '未触发激活'} />
                )}
                {g.steps.map((s) => (
                  <div key={s.act.id} className="flex flex-col gap-3">
                    <ActivationNode a={s.act} />
                    <Branches outbox={s.outbox} attentions={s.attentions} />
                  </div>
                ))}
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

function EventNode({ e }: { e: EventRow }) {
  const body = digest(e.payload)
  return (
    <Node
      icon={Zap}
      tone="text-info"
      title={`事件 · ${EVENT_LABEL[e.type] ?? e.type}`}
      time={e.created_at ?? e.consumed_at ?? undefined}
      body={body}
      meta={e.dedup_key ? <Mono className="truncate text-mute">{e.dedup_key}</Mono> : undefined}
    />
  )
}

function outcomeTone(o: string) {
  const s = o.toLowerCase()
  if (/fail|error|blocked/.test(s)) return 'text-danger bg-danger-soft'
  if (/escal|attention|decision|human|wait/.test(s)) return 'text-warn bg-warn-soft'
  if (/outbox|reply|draft|silent|done|ok|deliver/.test(s)) return 'text-accent bg-accent-soft'
  return 'text-dim bg-raised'
}

function ActivationNode({ a }: { a: ActivationRow }) {
  return (
    <Node
      icon={Cpu}
      tone="text-accent"
      title="激活"
      time={a.created_at}
      body={a.summary}
      badge={a.outcome ? <span className={cn('rounded-[2px] px-2 py-0.5 text-[11px] font-medium', outcomeTone(a.outcome))}>{a.outcome}</span> : undefined}
      meta={
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-mute">
          {a.model && <Mono className="text-dim">{a.model}</Mono>}
          <Mono>
            ↓{(a.tokens_in ?? 0).toLocaleString('en-US')} ↑{(a.tokens_out ?? 0).toLocaleString('en-US')} tok
          </Mono>
          {a.latency_ms !== undefined && (
            <Mono className="inline-flex items-center gap-1">
              <Timer className="size-3" />
              {a.latency_ms} ms
            </Mono>
          )}
          {a.tool_calls.map((call, i) => (
            <Tag key={i} title={[call.model, call.query].filter(Boolean).join(' · ')} className={cn(
              call.tool === 'search_memory' && 'border-info/40 text-info',
              (call.slot === 'sandbox' || call.slot === 'fallback') && 'border-warn/40 text-warn',
            )}>
              {call.tool === 'search_memory' && <Database className="size-3" />}
              <Mono>{call.tool}</Mono>
              {call.slot && <span>{{ primary: '主槽', fallback: '备槽', sandbox: '内置策略' }[call.slot]}</span>}
              {call.tool === 'search_memory' && <span>pgvector · 命中 {call.hits ?? 0} 条</span>}
            </Tag>
          ))}
        </div>
      }
    />
  )
}

function Branches({ outbox, attentions }: { outbox: OutboxRow[]; attentions: AttentionRow[] }) {
  if (outbox.length + attentions.length === 0) return null
  return (
    <div className="flex flex-col gap-3">
      {outbox.map((o) => (
        <Node
          key={o.id}
          icon={Send}
          tone="text-accent"
          title={`出站 · ${o.lane === 'proactive' ? '主动' : '回复'}${o.action ? ` · ${o.action}` : ''}`}
          time={o.created_at}
          body={digest(o.payload)}
          badge={o.status && <OutboxBadge s={o.status} />}
          meta={outboxNote(o) ? <span className={o.status === 'backoff' ? 'text-warn' : 'text-mute'}>{outboxNote(o)}</span> : undefined}
        />
      ))}
      {attentions.map((a) => (
        <Node
          key={a.id}
          icon={BellRing}
          tone="text-warn"
          title={`提请 · ${a.kind ? (ATTENTION_LABEL[a.kind] ?? a.kind) : '待处理'}`}
          time={a.created_at}
          body={a.title ?? a.prompt}
          badge={
            a.status && (
              <span className={cn('rounded-[2px] px-2 py-0.5 text-[11px] font-medium', a.status === 'open' ? 'bg-warn-soft text-warn' : 'bg-raised text-dim')}>
                {a.status === 'open' ? '待处理' : '已处理'}
              </span>
            )
          }
        />
      ))}
    </div>
  )
}

function Node({
  icon: Icon,
  tone,
  title,
  time,
  body,
  badge,
  meta,
}: {
  icon: typeof Zap
  tone: string
  title: string
  time?: string
  body?: string
  badge?: React.ReactNode
  meta?: React.ReactNode
}) {
  return (
    <div className="relative">
      <span className="absolute top-0 -left-7 grid size-[19px] place-items-center rounded-[2px] border border-line-strong bg-panel">
        <Icon className={cn('size-2.5', tone)} strokeWidth={2.2} />
      </span>
      <div className="flex items-center gap-2">
        <span className="text-[12.5px] font-medium">{title}</span>
        {badge}
        <Mono className="ml-auto shrink-0 text-mute">{clock(time)}</Mono>
      </div>
      {body && <p className="mt-1 text-[13px] leading-relaxed text-dim">{body}</p>}
      {meta && <div className="mt-1.5 text-[11px]">{meta}</div>}
    </div>
  )
}
