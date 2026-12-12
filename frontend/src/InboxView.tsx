/** 展示待决事项与交付成果，提交用户决定并跳转关联委托。 */
import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, Moon, PencilLine, Send, CalendarDays } from 'lucide-react'
import { api } from './api'
import type { InboxItem, Interview, ResolveRequest, Role, TicketSummary } from './types'
import { useProcessing } from './Processing'
import { Background } from './EvidenceContent'
import { ATTENTION_LABEL, Mono, ago, messageText } from './ui'

interface Props {
  items: InboxItem[]
  loaded: boolean
  onOpenTicket: (id: string) => void
  onNavigate?: (view: 'tickets' | 'drop') => void
  tickets?: TicketSummary[]
  tick?: number
  onResolved: () => void
  onError: (msg: string) => void
  role: Role
}

export function InboxView({ items, loaded, onOpenTicket, onNavigate, onResolved, onError, tickets = [], tick = 0, role }: Props) {
  const [interviews, setInterviews] = useState<Interview[]>([])
  const [busy, setBusy] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    api.interviews().then((rows) => alive && setInterviews(rows.filter((row) => Date.parse(row.scheduled_at) >= Date.now()).sort((a, b) => Date.parse(a.scheduled_at) - Date.parse(b.scheduled_at))))
      .catch((e: unknown) => onError(e instanceof Error ? e.message : '近期面试加载失败'))
    return () => { alive = false }
  }, [tick])
  const prepare = async (interview: Interview) => {
    if (busy) return
    setBusy(interview.id)
    try { await api.prep(interview.opportunity_id); onResolved() }
    catch (e) { onError(e instanceof Error ? e.message : '岗前准备生成失败') }
    finally { setBusy(null) }
  }
  return (
    <div className="mx-auto w-full max-w-[920px] px-4 py-5 sm:px-7 sm:py-6">
      <header className="mb-4 flex flex-wrap items-end justify-between gap-2 border-b border-line pb-3 sm:mb-5">
        <div>
          <h1 className="text-[18px] font-semibold tracking-tight">待处理</h1>
          <p className="mt-0.5 text-[12px] text-dim">仅展示需要确认、验收交付或人工兜底的事项。</p>
        </div>
        {items.length > 0 && (
          <span className="rounded-[2px] bg-warn-soft px-2 py-0.5 font-mono text-[12px] font-medium text-warn">
            {items.length} 项待处理
          </span>
        )}
      </header>

      {interviews.length > 0 && <section className="mb-5 border border-line bg-panel">
        <div className="flex items-center gap-2 border-b border-line px-3 py-2"><CalendarDays className="size-3.5 text-dim"/><h2 className="font-medium">近期面试</h2></div>
        <ul className="divide-y divide-line">
          {interviews.map((interview) => {
            const ticket = tickets.find((row) => row.entity_id === interview.opportunity_id)
            return <li key={interview.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2">
              <time className="font-mono text-[12px]">{new Date(interview.scheduled_at).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</time>
              <span className="font-medium">{interview.company}</span><span>{interview.title}</span><span className="text-dim">{interview.round_label}</span>
              {ticket && <button onClick={() => onOpenTicket(ticket.id)} className="ml-auto text-[12px] text-accent">查看岗位</button>}
              {role === 'owner' && <button disabled={busy === interview.id} onClick={() => void prepare(interview)} className="text-[12px] text-dim disabled:opacity-50">{busy === interview.id ? '生成中…' : '生成岗前准备'}</button>}
            </li>
          })}
        </ul>
      </section>}

      {!loaded ? null : items.length === 0 ? (
        <Quiet onNavigate={onNavigate} />
      ) : (
        <div className="flex flex-col gap-3">
          {items.map((it) => (
            <DecisionCard key={it.id} item={it} onOpenTicket={onOpenTicket} onResolved={onResolved} onError={onError} readOnly={role === 'guest'} />
          ))}
        </div>
      )}
    </div>
  )
}

function Quiet({ onNavigate }: { onNavigate?: (view: 'tickets' | 'drop') => void }) {
  return (
    <div className="flex flex-col items-center rounded-[2px] border border-dashed border-line-strong px-6 py-14 text-center">
      <Moon className="mb-3 size-5 text-accent" strokeWidth={1.7} />
      <div className="text-[14px] font-medium">当前无需打扰</div>
      <div className="mt-1 text-[12px] text-dim">常规筛岗与记录在后台运行，可随时查看优先岗位或录入新资料。</div>
      {onNavigate && (
        <div className="mt-4 flex flex-wrap justify-center gap-2">
          <button
            onClick={() => onNavigate('tickets')}
            className="rounded-[2px] border border-line-strong px-3 py-1.5 text-[12px] font-medium hover:bg-raised"
          >
            查看优先岗位
          </button>
          <button
            onClick={() => onNavigate('drop')}
            className="rounded-[2px] border border-line px-3 py-1.5 text-[12px] text-dim hover:bg-raised hover:text-fg"
          >
            录入新资料
          </button>
        </div>
      )}
    </div>
  )
}

const ACTION_OPTIONS = new Set(['确认', '确认发送', '确认约面', '暂不发送', '暂不约面', '转由本人接管沟通', '已查看', '已手动处理'])

function DecisionCard({
  item,
  onOpenTicket,
  onResolved,
  onError,
  readOnly,
}: {
  item: InboxItem
  onOpenTicket: (id: string) => void
  onResolved: () => void
  onError: (msg: string) => void
  readOnly: boolean
}) {
  const ev = item.evidence
  const originalDraft = ev.draft?.outbox_message?.trim() ?? ''
  const [reply, setReply] = useState(originalDraft)
  const [busy, setBusy] = useState(false)
  const { startTask, finishTask } = useProcessing()
  const replyBox = useRef<HTMLTextAreaElement>(null)
  const quote = messageText(ev.payload)

  const resolve = async (body: ResolveRequest) => {
    if (busy) return
    setBusy(true)
    startTask(item.ticket_id, '正在处理待办')
    try {
      await api.resolve(item.id, body)
      finishTask(item.ticket_id)
      onResolved()
    } catch (e) {
      finishTask(item.ticket_id)
      onError(e instanceof Error ? e.message.slice(0, 140) : '提交未成功')
      setBusy(false)
    }
  }

  const isDecision = item.kind === 'need_decision'
  const actionOptions = item.options.filter((option) => ACTION_OPTIONS.has(option.trim()) && !['确认', '确认发送', '确认约面', '暂不发送', '暂不约面'].includes(option.trim()))
  const replyOptions = item.options.filter((option) => !ACTION_OPTIONS.has(option.trim()) && option.trim() && !['调整回复', '修改回复'].includes(option.trim()))
  const unchangedDraft = !!originalDraft && reply.trim() === originalDraft

  return (
    <article className=" overflow-hidden rounded-[2px] border border-line bg-panel ">
      <div className="flex min-w-0 flex-wrap items-center gap-2 border-b border-line px-4 py-3 sm:px-5">
        <span className="size-1.5 rounded-[2px] bg-warn" />
        <span className="text-[12px] font-medium text-warn">{ATTENTION_LABEL[item.kind] ?? item.kind}</span>
        <span className="text-line-strong">/</span>
        <button
          onClick={() => onOpenTicket(item.ticket_id)}
          className="group inline-flex min-w-0 flex-1 items-center gap-1 text-[12px] text-dim transition-colors hover:text-fg"
        >
          <span className="truncate">{item.ticket_title}</span>
          <ArrowUpRight className="size-3 shrink-0 opacity-0 transition-opacity group-hover:opacity-100" />
        </button>
        <Mono className="ml-auto shrink-0 text-mute">{ago(item.created_at)}</Mono>
      </div>

      <div className="px-4 py-4">
        <h2 className="break-words text-[15px] font-semibold tracking-tight">{item.title}</h2>
        {item.prompt && item.prompt.trim() !== quote.trim() && (
          <p className="mt-1 text-[13px] leading-relaxed text-dim">{item.prompt}</p>
        )}
        {quote && (
          <blockquote className="mt-2.5 break-words border-l-2 border-line-strong bg-raised/30 py-1.5 pr-3 pl-3 text-[13px] leading-relaxed whitespace-pre-wrap">
            {quote}
          </blockquote>
        )}
        <Background evidence={ev} kind={item.kind} />

        <fieldset disabled={busy || readOnly} className="mt-4 border-t border-line pt-4 disabled:opacity-60">
          {!isDecision && <div className="flex flex-wrap gap-2">
            {(item.options.length ? item.options : ['确认']).map((opt) => ACTION_OPTIONS.has(opt.trim()) ? (
              <button key={opt} onClick={() => void resolve({ decision: opt })}
                className="min-h-10 rounded-[2px] border border-line-strong px-3 py-2 font-medium hover:bg-raised">{opt}</button>
            ) : (
              <button key={opt} onClick={() => { setReply(opt); replyBox.current?.focus() }}
                className="inline-flex min-h-10 items-center gap-2 rounded-[2px] border border-line px-3 py-2 text-left hover:bg-raised">
                <span>{opt}</span><span className="inline-flex shrink-0 items-center gap-1 text-[12px] text-dim"><PencilLine className="size-3" />填入回复</span>
              </button>
            ))}
          </div>}
          {isDecision && <>
            <label className="block text-[12px] text-dim">拟发回复
              <textarea ref={replyBox} value={reply} onChange={(e) => setReply(e.target.value)} rows={4}
                placeholder="输入要直接发送给对方的回复" className="mt-1 block w-full rounded-[2px] border border-line bg-bg/50 px-3 py-2 text-[13px] text-fg" />
            </label>
            {replyOptions.length > 0 && <div className="mt-2 flex flex-wrap gap-1.5">
              {replyOptions.map((option) => <button key={option} onClick={() => { setReply(option); replyBox.current?.focus() }} className="rounded-[2px] border border-line px-2 py-1 text-[11.5px] text-dim hover:bg-raised">{option}</button>)}
            </div>}
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {reply.trim() && <button disabled={busy} onClick={() => void (unchangedDraft ? resolve({ decision: '确认发送' }) : resolve({ reply_text: reply.trim() }))}
                className="inline-flex min-h-10 items-center gap-1.5 rounded-[2px] bg-fg px-3 py-2 font-medium text-bg disabled:opacity-40">
                <Send className="size-3.5" />{unchangedDraft ? '确认发送' : originalDraft ? '发送修改后回复' : '发送回复'}
              </button>}
              {item.options.includes('确认约面') && <button disabled={busy} onClick={() => void resolve({ decision: '确认约面' })} className="rounded-[2px] border border-line-strong px-3 py-1.5 font-medium hover:bg-raised">确认约面</button>}
              {item.options.filter((option) => ['暂不发送', '暂不约面'].includes(option.trim())).map((option) => <button key={option} disabled={busy} onClick={() => void resolve({ decision: option })} className="rounded-[2px] border border-line px-3 py-1.5 text-dim hover:bg-raised">{option}</button>)}
              {actionOptions.map((option) => <button key={option} disabled={busy} onClick={() => void resolve({ decision: option })} className="rounded-[2px] border border-line px-3 py-1.5 text-dim hover:bg-raised">{option}</button>)}
            </div>
          </>}
        </fieldset>
      </div>
    </article>
  )
}
