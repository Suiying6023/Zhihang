/** 提交复盘、个人资料或岗位描述，展示关联委托的处理进度。 */
import { useEffect, useState } from 'react'
import { ArrowRight, Check, Loader2, Send, Sparkles } from 'lucide-react'
import { api } from './api'
import type { DropKind, DropRequest, TicketDetail, TicketSummary } from './types'
import { KIND_LABEL, Mono, StatusBadge, Tag, cn } from './ui'

export interface DropFlow {
  eventId: string
  entityId: string
  kind: DropKind
  title: string
  opportunityId?: string
}

const SAMPLE_TITLE = '嘉立创一面复盘'
const SAMPLE_CONTENT =
  '嘉立创一面复盘：被追问向量库索引——HNSW 与 IVFFlat 的取舍、召回率与延迟如何权衡，我答得不够扎实，需要系统补一下向量库索引。'

/** 一键样例；若已有嘉立创岗位委托则自动挂到该岗位上。 */
export function sampleDrop(tickets: TicketSummary[]): DropRequest {
  const opp = tickets.find((t) => t.kind === 'opportunity' && t.entity_id === 'opp-jlc-ai-platform' && t.status !== 'cancelled')
  return {
    title: SAMPLE_TITLE,
    content: SAMPLE_CONTENT,
    kind: 'debrief',
    ...(opp ? { opportunity_id: opp.entity_id } : {}),
  }
}

const KINDS: { id: DropKind; label: string }[] = [
  { id: 'debrief', label: '面试复盘' },
  { id: 'profile', label: '个人履历' },
  { id: 'jd', label: '岗位 JD' },
]

interface Props {
  tickets: TicketSummary[]
  tick: number
  flow: DropFlow | null
  onSubmit: (body: DropRequest) => Promise<boolean>
  onOpenTicket: (id: string) => void
}

export function DropView({ tickets, tick, flow, onSubmit, onOpenTicket }: Props) {
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [kind, setKind] = useState<DropKind>('debrief')
  const [oppId, setOppId] = useState('')
  const [busy, setBusy] = useState(false)

  const opps = tickets.filter((t) => t.entity_type === 'opportunity' && t.kind === 'opportunity')

  const fillSample = () => {
    const s = sampleDrop(tickets)
    setTitle(s.title)
    setContent(s.content)
    setKind('debrief')
    setOppId(s.opportunity_id ?? '')
  }

  const submit = async () => {
    if (!content.trim() || busy) return
    setBusy(true)
    const ok = await onSubmit({
      title: title.trim() || content.trim().slice(0, 24),
      content: content.trim(),
      kind,
      ...(oppId ? { opportunity_id: oppId } : {}),
    })
    setBusy(false)
    if (ok) {
      setTitle('')
      setContent('')
    }
  }

  return (
    <div className="mx-auto flex w-full max-w-[760px] flex-col px-8 py-10">
      <header className="mb-7">
        <h1 className="text-[22px] font-semibold tracking-tight">随手投喂</h1>
        <p className="mt-1 text-dim">丢一段复盘、履历或 JD 进来，相关委托会自行接力。</p>
      </header>

      <div className="rounded-2xl border border-line bg-panel p-5">
        <div className="flex flex-wrap items-center gap-1.5">
          {KINDS.map((k) => (
            <button
              key={k.id}
              onClick={() => setKind(k.id)}
              className={cn(
                'h-7 rounded-md border px-2.5 text-[12px] transition-colors',
                kind === k.id
                  ? 'border-line-strong bg-raised text-fg'
                  : 'border-transparent text-dim hover:bg-raised/60 hover:text-fg',
              )}
            >
              {k.label}
            </button>
          ))}
          <button
            onClick={fillSample}
            className="ml-auto inline-flex h-7 items-center gap-1.5 rounded-md border border-line px-2.5 text-[12px] text-dim transition-colors hover:border-line-strong hover:bg-raised hover:text-fg"
          >
            <Sparkles className="size-3.5 text-info" strokeWidth={1.9} />
            嘉立创一面复盘：被追问向量库索引
          </button>
        </div>

        <input
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          maxLength={200}
          placeholder="标题（可选）"
          className="mt-4 h-9 w-full rounded-lg border border-line bg-bg/50 px-3 text-[13.5px] placeholder:text-mute focus:border-line-strong"
        />
        <textarea
          value={content}
          onChange={(e) => setContent(e.target.value)}
          rows={6}
          maxLength={8000}
          placeholder="写下发生了什么、被问到什么、哪里没答好……"
          className="mt-2.5 block w-full resize-y rounded-lg border border-line bg-bg/50 px-3 py-2.5 text-[13.5px] leading-relaxed placeholder:text-mute focus:border-line-strong"
        />

        <div className="mt-3 flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-[12px] text-mute">
            关联岗位
            <select
              value={oppId}
              onChange={(e) => setOppId(e.target.value)}
              className="h-8 max-w-[240px] rounded-lg border border-line bg-bg/50 px-2 text-[12.5px] text-fg focus:border-line-strong"
            >
              <option value="">不指定</option>
              {opps.map((o) => (
                <option key={o.id} value={o.entity_id}>
                  {o.title}
                </option>
              ))}
            </select>
          </label>
          <button
            onClick={() => void submit()}
            disabled={!content.trim() || busy}
            className="ml-auto inline-flex h-9 items-center gap-1.5 rounded-lg bg-fg px-4 text-[13px] font-medium text-bg transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {busy ? <Loader2 className="size-4 animate-spin" /> : <Send className="size-4" />}
            投喂
          </button>
        </div>
      </div>

      {flow && <Linkage flow={flow} tickets={tickets} tick={tick} onOpenTicket={onOpenTicket} />}
    </div>
  )
}

/* ---------- 联动面板：ingest → opportunity + learning ---------- */

function Linkage({
  flow,
  tickets,
  tick,
  onOpenTicket,
}: {
  flow: DropFlow
  tickets: TicketSummary[]
  tick: number
  onOpenTicket: (id: string) => void
}) {
  const ingest = tickets.find((t) => t.kind === 'ingest' && t.entity_id === flow.entityId)
  const ingestDetail = useTrace(ingest?.id, tick)
  const parsed = ingestDetail?.activations.find((a) => a.trigger_event_id === flow.eventId)
  const feedback = parsed?.tool_calls.find((c) => c.tool === 'emit_event')
  const target = feedback?.entity_id ?? flow.opportunityId
  const opportunity = tickets.find((t) => t.kind === 'opportunity' && t.entity_id === target)
  const learning = tickets.find((t) => t.kind === 'learning' && t.entity_id === 'career-growth')
  const oppDetail = useTrace(opportunity?.id, tick)
  const learnDetail = useTrace(flow.kind === 'debrief' ? learning?.id : undefined, tick)
  const lanes = [
    { name: 'ingest', label: '解析投喂', ticket: ingest, activation: parsed },
    { name: 'opportunity', label: '记录复盘', ticket: opportunity,
      activation: oppDetail?.activations.find((a) => a.trigger_event_id === feedback?.event_id) },
    { name: 'learning', label: '补强计划', ticket: learning,
      activation: learnDetail?.activations.find((a) => a.trigger_event_id === feedback?.event_id) },
  ]

  return (
    <section className="anim-rise mt-8">
      <div className="mb-3 flex items-center gap-2">
        <h3 className="text-[14px] font-semibold">联动</h3>
        <span className="flex items-center gap-1.5 text-[11.5px] text-mute">
          <span className="size-1.5 rounded-full bg-accent anim-ping" /> 实时
        </span>
        <span className="ml-auto truncate text-[11.5px] text-mute">{flow.title}</span>
      </div>

      <div className="grid grid-cols-[1fr_auto_1fr] items-stretch gap-3">
        <Lane {...lanes[0]} onOpenTicket={onOpenTicket} />
        {flow.kind === 'debrief' && <>
          <div className="flex items-center justify-center text-mute"><ArrowRight className="size-4" /></div>
          <div className="flex flex-col gap-3">
            <Lane {...lanes[1]} empty={feedback ? '未关联岗位' : '等待复盘路由'} onOpenTicket={onOpenTicket} />
            <Lane {...lanes[2]} onOpenTicket={onOpenTicket} />
          </div>
        </>}
      </div>
    </section>
  )
}

function useTrace(id: string | undefined, tick: number) {
  const [detail, setDetail] = useState<TicketDetail | null>(null)
  useEffect(() => {
    if (!id) return
    let alive = true
    api.ticket(id).then((d) => alive && setDetail(d)).catch(() => undefined)
    return () => { alive = false }
  }, [id, tick])
  return detail?.ticket.id === id ? detail : null
}

function Lane({ name, label, ticket: t, activation, empty, onOpenTicket }: {
  name: string
  label: string
  ticket?: TicketSummary
  activation?: TicketDetail['activations'][number]
  empty?: string
  onOpenTicket: (id: string) => void
}) {
  return (
    <div className="rounded-xl border border-line bg-panel p-4">
      <div className="flex items-center gap-2">
        <span className="font-mono text-[10.5px] tracking-[0.14em] text-mute uppercase">{name}</span>
        <span className="text-[12.5px] font-medium">{label}</span>
        <span className="ml-auto">
          {!t ? null : activation ? (
            <span className="inline-flex items-center gap-1 text-[11.5px] text-accent">
              <Check className="size-3.5" /> 已唤醒
            </span>
          ) : (
            <span className="inline-flex items-center gap-1 text-[11.5px] text-mute">
              <Loader2 className="size-3.5 animate-spin" /> 等待唤醒
            </span>
          )}
        </span>
      </div>

      {!t ? (
        <p className="mt-2 text-[12.5px] text-mute">{empty ?? '等待创建委托'}</p>
      ) : (
        <>
          <button
            onClick={() => onOpenTicket(t.id)}
            className="mt-2 block max-w-full truncate text-left text-[13px] text-fg hover:underline"
          >
            {t.title}
          </button>
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
            <StatusBadge status={t.status} />
            <Tag>{KIND_LABEL[t.kind] ?? t.kind}</Tag>
            <Mono className="text-mute">{activation ? '本次激活 1 次' : '本次尚未激活'}</Mono>
          </div>
          {activation?.summary && <p className="mt-2.5 text-[12.5px] leading-relaxed text-dim">{activation.summary}</p>}
        </>
      )}
    </div>
  )
}
