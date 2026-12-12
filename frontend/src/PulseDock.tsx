/** 提示新待办和异常。 */
import { BellRing, TriangleAlert, X } from 'lucide-react'
import type { Pulse } from './useWorkbench'
import { cn, clock } from './ui'

const META = {
  attention: { label: '新待办', icon: BellRing, tone: 'text-warn' },
  error: { label: '异常', icon: TriangleAlert, tone: 'text-danger' },
  warning: { label: '提醒', icon: TriangleAlert, tone: 'text-warn' },
  blocked: { label: '需要处理', icon: TriangleAlert, tone: 'text-danger' },
}

export function PulseDock({ pulses, onDismiss }: { pulses: Pulse[]; onDismiss: (id: number) => void }) {
  return (
    <div aria-live="polite" className="pointer-events-none fixed right-5 bottom-5 z-30 flex w-[320px] max-w-[90vw] flex-col gap-2">
      {pulses.map((p) => {
        const m = META[p.kind]
        const Icon = m.icon
        return (
          <div
            key={p.id}
            className="anim-slide pointer-events-auto flex items-start gap-2.5 rounded-[2px] border border-line-strong bg-panel/95 px-3.5 py-2.5  backdrop-blur"
          >
            <span className="mt-0.5 grid size-5 shrink-0 place-items-center rounded-[2px] bg-raised">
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
