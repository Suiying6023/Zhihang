/** 展示委托列表、执行轨迹与事件因果链，管理自主级别和人工接管。 */
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Ban,
  BellRing,
  Bot,
  Cpu,
  Database,
  Hand,
  Send,
  Zap,
  Radio,
  Building2,
  MapPin,
  Wallet,
  Timer,
  Layers,
  Gauge,
  Loader2,
} from 'lucide-react'
import { api } from './api'
import type { Notice } from './DemoBar'
import type {
  ActivationRow,
  Autonomy,
  AttentionRow,
  Control,
  EventRow,
  OutboxRow,
  Subscription,
  TicketControlPatch,
  TicketDetail,
  TicketSummary,
} from './types'
import {
  ATTENTION_LABEL,
  AUTONOMY_HINT,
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
  outboxNote,
  shortId,
} from './ui'

const GROUP_ORDER = ['waiting', 'running', 'open', 'delivered', 'failed', 'cancelled']

interface Props {
  tickets: TicketSummary[]
  loaded: boolean
  selectedId: string | null
  onSelect: (id: string) => void
  tick: number
  onChanged: () => void
  onNotice: (tone: Notice['tone'], text: string) => void
}

export function TicketsView({ tickets, loaded, selectedId, onSelect, tick, onChanged, onNotice }: Props) {
  const groups = useMemo(() => {
    const m = new Map<string, TicketSummary[]>()
    for (const t of tickets) m.set(t.status, [...(m.get(t.status) ?? []), t])
    return [...m.entries()].sort((a, b) => rank(a[0]) - rank(b[0]))
  }, [tickets])

  const activeId = selectedId && tickets.some((t) => t.id === selectedId) ? selectedId : (groups[0]?.[1][0]?.id ?? null)

  return (
    <div className="flex h-full min-h-0">
      <section className="flex w-[340px] shrink-0 flex-col border-r border-line">
        <div className="px-5 pt-8 pb-4">
          <h1 className="text-[22px] font-semibold tracking-tight">委托驾驶舱</h1>
          <p className="mt-1 text-dim">并行推进的委托与它们的激活轨迹。</p>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-3 pb-6">
          {loaded && tickets.length === 0 && (
            <div className="mx-2 mt-4 rounded-xl border border-dashed border-line-strong px-4 py-10 text-center text-dim">
              暂无委托
              <div className="mt-1 text-[12px] text-mute">从顶部「初始化」开始</div>
            </div>
          )}
          {groups.map(([status, list]) => (
            <div key={status} className="mb-4">
              <div className="flex items-center justify-between px-2 pt-2 pb-1.5">
                <StatusBadge status={status} />
                <Mono className="text-mute">{list.length}</Mono>
              </div>
              <div className="flex flex-col gap-1">
                {list.map((t) => (
                  <TicketCard key={t.id} t={t} active={t.id === activeId} onClick={() => onSelect(t.id)} />
                ))}
              </div>
            </div>
          ))}
        </div>
      </section>

      <section className="min-w-0 flex-1 overflow-y-auto">
        {activeId ? <TicketTrace id={activeId} tick={tick} onChanged={onChanged} onNotice={onNotice} /> : <Empty />}
      </section>
    </div>
  )
}

const rank = (s: string) => {
  const i = GROUP_ORDER.indexOf(s)
  return i === -1 ? 99 : i
}

function TicketCard({ t, active, onClick }: { t: TicketSummary; active: boolean; onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      className={cn(
        'rounded-xl border px-3.5 py-3 text-left transition-colors',
        active ? 'border-line-strong bg-raised' : 'border-transparent hover:bg-raised/50',
      )}
    >
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1 text-[13px] leading-snug font-medium">{t.title}</div>
        {t.open_attentions > 0 && (
          <span className="mt-0.5 inline-flex shrink-0 items-center gap-1 rounded-full bg-warn-soft px-1.5 text-[10.5px] font-medium text-warn">
            <BellRing className="size-2.5" />
            {t.open_attentions}
          </span>
        )}
      </div>
      <div className="mt-2 flex items-center gap-2 text-[11px] text-mute">
        <span>{KIND_LABEL[t.kind] ?? t.kind}</span>
        <span>·</span>
        <Mono>{t.autonomy}</Mono>
        {t.control === 'human' && (
          <>
            <span>·</span>
            <span className="text-warn">人工</span>
          </>
        )}
        <span>·</span>
        <span>
          激活 <Mono className="text-dim">{t.activation_count}</Mono>
        </span>
        <span className="ml-auto">{ago(t.updated_at)}</span>
      </div>
    </button>
  )
}

function Empty() {
  return (
    <div className="grid h-full place-items-center text-dim">
      <div className="text-center">
        <Radio className="mx-auto mb-3 size-5 text-mute" strokeWidth={1.5} />
        选择一个委托，查看它的激活轨迹
      </div>
    </div>
  )
}

/* ---------- 激活轨迹透视 ---------- */

function TicketTrace({
  id,
  tick,
  onChanged,
  onNotice,
}: {
  id: string
  tick: number
  onChanged: () => void
  onNotice: (tone: Notice['tone'], text: string) => void
}) {
  const [detail, setDetail] = useState<TicketDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const shown = useRef<string | null>(null)
  const revision = useRef(0)

  useEffect(() => {
    let alive = true
    const requested = revision.current
    if (shown.current !== id) {
      setDetail(null)
      setError(null)
    }
    api
      .ticket(id)
      .then((d) => {
        if (!alive || requested !== revision.current) return
        shown.current = id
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
    <div key={ticket.id} className="anim-rise mx-auto flex max-w-[860px] flex-col gap-7 px-9 py-8">
      <header>
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={ticket.status} />
          <Tag>{KIND_LABEL[ticket.kind] ?? ticket.kind}</Tag>
          <Tag title={AUTONOMY_HINT[ticket.autonomy]}>
            <Mono>{AUTONOMY_HINT[ticket.autonomy] ?? ticket.autonomy}</Mono>
          </Tag>
          <Mono className="ml-auto text-mute">#{shortId(ticket.id)}</Mono>
        </div>
        <h2 className="mt-3 text-[20px] font-semibold tracking-tight">{ticket.title}</h2>
        {ticket.goal && <p className="mt-1 text-[13.5px] leading-relaxed text-dim">{ticket.goal}</p>}
        {subs.length > 0 && <Subs subs={subs} />}
      </header>

      <ControlBar
        ticket={ticket}
        control={opp?.control ?? null}
        onApplied={({ ticket, opportunity }) => {
          revision.current++
          setDetail((d) => d && d.ticket.id === ticket.id ? { ...d, ticket, opportunity } : d)
          onChanged()
        }}
        onNotice={onNotice}
      />

      {opp && (
        <div className="rounded-2xl border border-line bg-panel p-5">
          <div className="mb-3 font-mono text-[10px] tracking-[0.16em] text-mute uppercase">岗位上下文</div>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-[13px]">
            {opp.company && (
              <span className="inline-flex items-center gap-1.5 font-medium">
                <Building2 className="size-3.5 text-mute" />
                {opp.company}
              </span>
            )}
            {opp.title && <span>{opp.title}</span>}
            {opp.city && (
              <span className="inline-flex items-center gap-1.5 text-dim">
                <MapPin className="size-3.5 text-mute" />
                {opp.city}
              </span>
            )}
            {opp.salary_text && (
              <span className="inline-flex items-center gap-1.5 text-dim">
                <Wallet className="size-3.5 text-mute" />
                {opp.salary_text}
              </span>
            )}
            <span className="ml-auto flex items-center gap-1.5">
              {opp.stage && <Tag>{STAGE_LABEL[opp.stage] ?? opp.stage}</Tag>}
              {opp.control && (
                <Tag className={opp.control === 'human' ? 'border-warn/40 text-warn' : 'text-accent'}>
                  {opp.control === 'human' ? '人工接管' : 'Agent 代理'}
                </Tag>
              )}
            </span>
          </div>
          {opp.jd_summary && <p className="mt-3 text-[13px] leading-relaxed text-dim">{opp.jd_summary}</p>}
        </div>
      )}

      <div className="grid grid-cols-3 gap-3">
        <Stat icon={Layers} label="激活次数" value={String(activations.length)} />
        <Stat icon={Cpu} label="Token 总量" value={tokens.toLocaleString('en-US')} />
        <Stat icon={Gauge} label="平均耗时" value={activations.length ? `${lat} ms` : '—'} />
      </div>

      <Trace detail={detail} />
    </div>
  )
}

/* ---------- 订阅标签 ---------- */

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

/* ---------- 控制条：自主级别 / 接管 / 取消 ---------- */

const LEVELS: Autonomy[] = ['L0', 'L1', 'L2']

function Seg<T extends string>({
  value,
  options,
  disabled,
  onPick,
}: {
  value: T
  options: { id: T; label: string; icon?: typeof Bot; title?: string }[]
  disabled: boolean
  onPick: (v: T) => void
}) {
  return (
    <div className="inline-flex rounded-lg border border-line bg-bg/50 p-0.5">
      {options.map(({ id, label, icon: Icon, title }) => (
        <button
          key={id}
          title={title}
          disabled={disabled}
          aria-pressed={id === value}
          onClick={() => id !== value && onPick(id)}
          className={cn(
            'inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-[12px] transition-colors disabled:cursor-not-allowed disabled:opacity-50',
            id === value ? 'bg-raised text-fg shadow-[0_0_0_1px_var(--line-strong)]' : 'text-dim hover:text-fg',
          )}
        >
          {Icon && <Icon className="size-3.5" strokeWidth={1.9} />}
          {label}
        </button>
      ))}
    </div>
  )
}

function ControlBar({
  ticket,
  control,
  onApplied,
  onNotice,
}: {
  ticket: TicketSummary
  control: Control | null
  onApplied: (result: Pick<TicketDetail, 'ticket' | 'opportunity'>) => void
  onNotice: (tone: Notice['tone'], text: string) => void
}) {
  const [busy, setBusy] = useState(false)
  const [armed, setArmed] = useState(false)
  const cancelled = ticket.status === 'cancelled'

  useEffect(() => {
    if (!armed) return
    const t = window.setTimeout(() => setArmed(false), 3000)
    return () => window.clearTimeout(t)
  }, [armed])

  const patch = async (body: TicketControlPatch, ok: string) => {
    setBusy(true)
    try {
      const result = await api.control(ticket.id, body)
      onApplied(result)
      onNotice('ok', ok)
    } catch (e) {
      onNotice('error', e instanceof Error ? e.message.slice(0, 140) : '控制未能生效')
    } finally {
      setBusy(false)
      setArmed(false)
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2.5 rounded-2xl border border-line bg-panel px-4 py-3">
      <Seg
        value={ticket.autonomy}
        disabled={busy || cancelled}
        options={LEVELS.map((l) => ({ id: l, label: l, title: AUTONOMY_HINT[l] }))}
        onPick={(l) => {
          void patch({ autonomy: l }, `自主级别已切换为 ${AUTONOMY_HINT[l]}`)
        }}
      />
      {control && <Seg<Control>
        value={control}
        disabled={busy || cancelled}
        options={[
          { id: 'human', label: '人工接管', icon: Hand, title: '新消息不再自动外发' },
          { id: 'agent', label: 'Agent 托管', icon: Bot, title: '由 Agent 按自主级别推进' },
        ]}
        onPick={(c) => {
          void patch({ control: c }, c === 'human' ? '已人工接管，新消息不再自动外发' : '已交还 Agent 托管')
        }}
      />}
      <button
        disabled={busy || cancelled}
        onClick={() => (armed ? void patch({ status: 'cancelled' }, '委托已取消，迟到消息只记入时间线') : setArmed(true))}
        className={cn(
          'ml-auto inline-flex h-8 items-center gap-1.5 rounded-lg border px-3 text-[12px] transition-colors disabled:cursor-not-allowed disabled:opacity-40',
          armed
            ? 'border-danger/60 bg-danger-soft text-danger'
            : 'border-line text-dim hover:border-danger/50 hover:text-danger',
        )}
      >
        {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Ban className="size-3.5" />}
        {cancelled ? '已取消' : armed ? '再点一次确认取消' : '取消委托'}
      </button>
    </div>
  )
}

function Stat({ icon: Icon, label, value }: { icon: typeof Cpu; label: string; value: string }) {
  return (
    <div className="rounded-xl border border-line bg-panel px-4 py-3">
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
        <h3 className="text-[14px] font-semibold">激活轨迹</h3>
        <span className="flex items-center gap-1.5 text-[11.5px] text-mute">
          <span className="size-1.5 rounded-full bg-accent anim-ping" /> 实时
        </span>
        <span className="ml-auto text-[11.5px] text-mute">事件 → 激活 → 出站 / 提请</span>
      </div>

      {groups.length === 0 && !hasLoose ? (
        <div className="rounded-xl border border-dashed border-line-strong px-4 py-12 text-center text-dim">
          委托正在休眠，等待下一个事件唤醒
        </div>
      ) : (
        <ol className="flex flex-col gap-3">
          {hasLoose && (
            <li className="rounded-xl border border-line bg-panel p-4">
              <Branches outbox={loose.outbox} attentions={loose.attentions} />
            </li>
          )}
          {groups.map((g, i) => (
            <li key={g.key} className={cn('rounded-xl border border-line bg-panel p-4', i === 0 && 'anim-flash')}>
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
      badge={a.outcome ? <span className={cn('rounded-full px-2 py-0.5 text-[11px] font-medium', outcomeTone(a.outcome))}>{a.outcome}</span> : undefined}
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
              <span className={cn('rounded-full px-2 py-0.5 text-[11px] font-medium', a.status === 'open' ? 'bg-warn-soft text-warn' : 'bg-raised text-dim')}>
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
      <span className="absolute top-0 -left-7 grid size-[19px] place-items-center rounded-full border border-line-strong bg-panel">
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
