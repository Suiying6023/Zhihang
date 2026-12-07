/** 展示待决事项与交付成果，提交用户决定并跳转关联委托。 */
import { useState } from 'react'
import { ArrowUpRight, Check, Loader2, MessageSquareQuote, Moon } from 'lucide-react'
import { api } from './api'
import type { InboxItem } from './types'
import { ATTENTION_LABEL, Mono, Tag, ago, cn, digest } from './ui'

interface Props {
  items: InboxItem[]
  loaded: boolean
  onOpenTicket: (id: string) => void
  onResolved: () => void
  onError: (msg: string) => void
}

export function InboxView({ items, loaded, onOpenTicket, onResolved, onError }: Props) {
  return (
    <div className="mx-auto flex w-full max-w-[760px] flex-col px-8 py-10">
      <header className="mb-8 flex items-end justify-between">
        <div>
          <h1 className="text-[22px] font-semibold tracking-tight">今日决策台</h1>
          <p className="mt-1 text-dim">只有需要你拍板、验收或兜底的事才会出现在这里。</p>
        </div>
        {items.length > 0 && (
          <span className="rounded-full bg-warn-soft px-2.5 py-1 text-[12px] font-medium text-warn">
            {items.length} 项待处理
          </span>
        )}
      </header>

      {!loaded ? null : items.length === 0 ? (
        <Quiet />
      ) : (
        <div className="flex flex-col gap-4">
          {items.map((it) => (
            <DecisionCard key={it.id} item={it} onOpenTicket={onOpenTicket} onResolved={onResolved} onError={onError} />
          ))}
        </div>
      )}
    </div>
  )
}

function Quiet() {
  return (
    <div className="anim-rise flex flex-col items-center rounded-2xl border border-dashed border-line-strong px-6 py-24 text-center">
      <span className="mb-5 grid size-11 place-items-center rounded-full border border-line bg-raised">
        <Moon className="size-5 text-accent" strokeWidth={1.6} />
      </span>
      <div className="text-[16px] font-medium">当前无需打扰</div>
      <div className="mt-1.5 text-dim">后台委托静默推进中</div>
    </div>
  )
}

function DecisionCard({
  item,
  onOpenTicket,
  onResolved,
  onError,
}: {
  item: InboxItem
  onOpenTicket: (id: string) => void
  onResolved: () => void
  onError: (msg: string) => void
}) {
  const [note, setNote] = useState('')
  const [choice, setChoice] = useState<string | null>(null)

  const resolve = async (decision: string) => {
    setChoice(decision)
    try {
      await api.resolve(item.id, decision, note.trim())
      onResolved()
    } catch (e) {
      onError(e instanceof Error ? e.message.slice(0, 140) : '提交未成功')
      setChoice(null)
    }
  }

  const ev = item.evidence
  const quote = digest(ev.payload)
  const facts = Object.entries({ '触发事件': ev.trigger_event_id, '事件类型': ev.event_type })
    .filter(([, value]) => value)
  const settled = choice !== null

  return (
    <article className="anim-rise overflow-hidden rounded-2xl border border-line bg-panel shadow-[0_1px_0_0_rgba(255,255,255,0.02)_inset]">
      <div className="flex items-center gap-2 border-b border-line px-5 py-3">
        <span className="size-1.5 rounded-full bg-warn" />
        <span className="text-[12px] font-medium text-warn">{ATTENTION_LABEL[item.kind] ?? item.kind}</span>
        <span className="text-line-strong">/</span>
        <button
          onClick={() => onOpenTicket(item.ticket_id)}
          className="group inline-flex min-w-0 items-center gap-1 text-[12px] text-dim transition-colors hover:text-fg"
        >
          <span className="truncate">{item.ticket_title}</span>
          <ArrowUpRight className="size-3 shrink-0 opacity-0 transition-opacity group-hover:opacity-100" />
        </button>
        <Mono className="ml-auto text-mute">{ago(item.created_at)}</Mono>
      </div>

      <div className="px-5 pt-5 pb-5">
        <h2 className="text-[16px] font-semibold tracking-tight">{item.title}</h2>
        {item.prompt && <p className="mt-1.5 text-[13.5px] leading-relaxed text-dim">{item.prompt}</p>}

        {(quote || facts.length > 0) && (
          <div className="mt-4 rounded-xl border border-line bg-bg/50 p-3.5">
            <div className="mb-2 font-mono text-[10px] tracking-[0.16em] text-mute uppercase">事件依据</div>
            {quote && (
              <div className="flex gap-2.5">
                <MessageSquareQuote className="mt-0.5 size-3.5 shrink-0 text-mute" />
                <p className="text-[13px] text-fg">{quote}</p>
              </div>
            )}
            {facts.length > 0 && (
              <div className={cn('flex flex-wrap gap-1.5', quote && 'mt-3')}>
                {facts.map(([k, v]) => (
                  <Tag key={k}>
                    <span className="text-mute">{k}</span>
                    <span className="font-mono text-fg">{String(v)}</span>
                  </Tag>
                ))}
              </div>
            )}
          </div>
        )}

        <textarea
          value={note}
          onChange={(e) => setNote(e.target.value)}
          disabled={settled}
          rows={1}
          placeholder="附言（可选）— 随决定一并交给委托"
          className="mt-4 block w-full resize-none rounded-lg border border-line bg-bg/50 px-3 py-2 text-[13px] text-fg placeholder:text-mute focus:border-line-strong disabled:opacity-60"
        />

        <div className="mt-3 flex flex-wrap gap-2">
          {item.options.map((opt, i) => (
            <button
              key={opt}
              disabled={settled}
              onClick={() => void resolve(opt)}
              className={cn(
                'inline-flex h-8 items-center gap-1.5 rounded-lg border px-3.5 text-[13px] font-medium transition-colors disabled:cursor-not-allowed',
                i === 0
                  ? 'border-transparent bg-fg text-bg hover:opacity-90'
                  : 'border-line-strong text-fg hover:bg-raised',
                settled && choice !== opt && 'opacity-40',
              )}
            >
              {choice === opt && <Loader2 className="size-3.5 animate-spin" />}
              {opt}
            </button>
          ))}
          {item.options.length === 0 && (
            <button
              disabled={settled}
              onClick={() => void resolve('确认')}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-fg px-3.5 text-[13px] font-medium text-bg hover:opacity-90 disabled:opacity-50"
            >
              <Check className="size-3.5" /> 确认
            </button>
          )}
        </div>
      </div>
    </article>
  )
}
