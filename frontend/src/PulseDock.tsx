/** 展示事件、委托激活、待办与外发消息的实时动态提示。 */
import { Activity, BellRing, CheckCheck, Clock, Send, Zap, X } from 'lucide-react'
import type { StreamKind } from './types'
import type { Pulse } from './useWorkbench'
import { cn, clock } from './ui'

const META: Record<StreamKind, { label: string; icon: typeof Zap; tone: string }> = {
  event: { label: '事件', icon: Zap, tone: 'text-info' },
  activation: { label: '激活', icon: Activity, tone: 'text-accent' },
  attention: { label: '提请', icon: BellRing, tone: 'text-warn' },
  resolved: { label: '已决', icon: CheckCheck, tone: 'text-accent' },
  outbox: { label: '出站', icon: Send, tone: 'text-accent' },
  clock: { label: '时钟', icon: Clock, tone: 'text-dim' },
}

export function PulseDock({ pulses, onDismiss }: { pulses: Pulse[]; onDismiss: (id: number) => void }) {
  return (
    <div className="pointer-events-none fixed right-5 bottom-5 z-30 flex w-[320px] flex-col gap-2">
      {pulses.map((p) => {
        const m = META[p.kind] ?? META.event
        const Icon = m.icon
        return (
          <div
            key={p.id}
            className="anim-slide pointer-events-auto flex items-start gap-2.5 rounded-xl border border-line-strong bg-panel/95 px-3.5 py-2.5 shadow-[0_8px_30px_-12px_rgba(0,0,0,0.5)] backdrop-blur"
          >
            <span className="mt-0.5 grid size-5 shrink-0 place-items-center rounded-full bg-raised">
              <Icon className={cn('size-3', m.tone)} strokeWidth={2.2} />
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2 text-[11px]">
                <span className={cn('font-medium', m.tone)}>{m.label}</span>
                <span className="font-mono text-mute tabular-nums">{clock(p.timestamp)}</span>
              </div>
              <div className="mt-0.5 line-clamp-2 text-[12.5px] leading-snug text-fg">{p.summary}</div>
            </div>
            <button
              onClick={() => onDismiss(p.id)}
              aria-label="关闭"
              className="text-mute transition-colors hover:text-fg"
            >
              <X className="size-3.5" />
            </button>
          </div>
        )
      })}
    </div>
  )
}
