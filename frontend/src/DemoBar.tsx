/** 提供初始化、招聘消息、复盘投喂、虚拟时钟与限流演练操作。 */
import { useRef, useState } from 'react'
import {
  BellRing,
  FastForward,
  Gauge,
  Loader2,
  MailCheck,
  PenLine,
  Rocket,
  Timer,
  type LucideIcon,
} from 'lucide-react'
import { api } from './api'
import { sampleDrop } from './DropView'
import type { DropRequest, EventRequest, Health, TicketSummary } from './types'
import { cn, stamp } from './ui'

export interface Notice {
  id: number
  tone: 'ok' | 'quiet' | 'warn' | 'error'
  text: string
}

interface Props {
  tickets: TicketSummary[]
  health: Health | null
  preferredTicketId: string | null
  onNotice: (tone: Notice['tone'], text: string) => void
  onNudge: () => void
  onDrop: (body: DropRequest) => Promise<boolean>
}

type Key = 'seed' | 'routine' | 'escalate' | 'debrief' | 'clock' | 'limit'

const ROUTINE_TEXT = '你好，请问你什么时候能到岗？'
const ESCALATE_TEXT = '周二下午三点方便技术一面吗？'

export function DemoBar({ tickets, health, preferredTicketId, onNotice, onNudge, onDrop }: Props) {
  const [busy, setBusy] = useState<Key | null>(null)
  const seq = useRef(0)

  const target = () => {
    const withEntity = tickets.filter((t) => t.kind === 'opportunity' && t.status !== 'cancelled')
    return (
      withEntity.find((t) => t.id === preferredTicketId) ??
      withEntity.find((t) => t.entity_id === 'opp-jlc-ai-platform') ??
      withEntity[0]
    )
  }

  const run = async (key: Key, fn: () => Promise<void>) => {
    setBusy(key)
    try {
      await fn()
    } catch (e) {
      onNotice('error', e instanceof Error ? e.message.slice(0, 140) : '操作未能完成')
    } finally {
      setBusy(null)
      onNudge()
    }
  }

  const hrEvent = (text: string, prefix: string, t: TicketSummary): EventRequest => ({
    type: 'hr_message',
    entity_type: 'opportunity',
    entity_id: t.entity_id,
    dedup_key: `${prefix}-${t.entity_id}-${Date.now().toString(36)}-${++seq.current}`,
    payload: { sender: 'HR', text },
  })

  const withTarget = (fn: (t: TicketSummary) => Promise<void>) => async () => {
    const t = target()
    if (!t) {
      onNotice('warn', '还没有岗位委托，请先「初始化」')
      return
    }
    await fn(t)
  }

  /** `POST /api/events` 秒返 202；后续进展由 SSE 推送并自动刷新。 */
  const send = async (ev: EventRequest, accepted: string) => {
    const r = await api.postEvent(ev)
    if (r.deduplicated || r.status === 'deduplicated') onNotice('quiet', `已识别为重复事件，未重复处理 · ${r.summary}`)
    else onNotice('ok', `${accepted} · ${r.summary}`)
  }

  const limited = !!health?.rate_limited

  const actions: { key: Key; label: string; icon: LucideIcon; tone: string; go: () => Promise<void> }[] = [
    {
      key: 'seed',
      label: '初始化',
      icon: Rocket,
      tone: 'text-fg',
      go: async () => {
        const result = await api.seed()
        onNotice(result.seeded ? 'ok' : 'quiet', result.summary)
      },
    },
    {
      key: 'routine',
      label: '问到岗',
      icon: MailCheck,
      tone: 'text-accent',
      go: withTarget((t) => send(hrEvent(ROUTINE_TEXT, 'hr-routine', t), '到岗询问已入队')),
    },
    {
      key: 'escalate',
      label: '约一面',
      icon: BellRing,
      tone: 'text-warn',
      go: withTarget((t) => send(hrEvent(ESCALATE_TEXT, 'hr-interview', t), '面试邀请已入队')),
    },
    {
      key: 'debrief',
      label: '投喂复盘 · 联动',
      icon: PenLine,
      tone: 'text-info',
      go: async () => {
        const current = sampleDrop(tickets)
        const sample = current.opportunity_id ? current : sampleDrop(await api.tickets())
        if (!sample.opportunity_id) {
          onNotice('warn', '请先初始化嘉立创岗位')
          return
        }
        await onDrop(sample)
      },
    },
    {
      key: 'clock',
      label: '快进 +24h',
      icon: FastForward,
      tone: 'text-fg',
      go: async () => {
        const result = await api.simClock(24)
        onNotice('ok', result.summary)
      },
    },
    {
      key: 'limit',
      label: limited ? '关闭 429 限流' : '开启 429 限流',
      icon: Gauge,
      tone: limited ? 'text-warn' : 'text-fg',
      go: async () => {
        await api.simRateLimit(!limited)
        onNotice(limited ? 'ok' : 'warn', limited ? '已恢复平台通道' : '平台将返回 429，出站转入退避重排')
      },
    },
  ]

  return (
    <div className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-1.5 gap-y-1.5 border-b border-line bg-panel/60 px-5 py-2 backdrop-blur">
      <span className="mr-1.5 font-mono text-[10.5px] tracking-[0.16em] text-mute uppercase">演练</span>
      {actions.map(({ key, label, icon: Icon, tone, go }) => (
        <button
          key={key}
          disabled={busy !== null}
          onClick={() => void run(key, go)}
          className="inline-flex h-7 items-center gap-1.5 rounded-md border border-line bg-bg/40 px-2.5 text-[12px] text-dim transition-colors hover:border-line-strong hover:bg-raised hover:text-fg disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy === key ? (
            <Loader2 className="size-3.5 animate-spin" />
          ) : (
            <Icon className={cn('size-3.5', tone)} strokeWidth={1.9} />
          )}
          {label}
        </button>
      ))}

      <div className="ml-auto flex items-center gap-3 pl-3 text-[11.5px]">
        <span className="inline-flex items-center gap-1.5 text-dim" title="虚拟时钟">
          <Timer className="size-3.5 text-mute" strokeWidth={1.8} />
          <span className="font-mono tabular-nums">{health?.virtual_now ? stamp(health.virtual_now) : '—'}</span>
        </span>
        <span
          className={cn(
            'inline-flex items-center gap-1.5 rounded-full px-2 py-0.5',
            limited ? 'bg-warn-soft text-warn' : 'text-mute',
          )}
          title="平台限流状态"
        >
          <span className={cn('size-1.5 rounded-full', limited ? 'bg-warn' : 'bg-accent')} />
          {limited ? '429 限流中' : '通道正常'}
        </span>
      </div>
    </div>
  )
}
