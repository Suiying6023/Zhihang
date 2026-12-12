/** 工单外联操作、自主级别和人工接管控制。 */
import { useEffect, useState, type FormEvent } from 'react'
import { Ban, Hand, Loader2 } from 'lucide-react'
import { api } from './api'
import type { Control, Notice, Opportunity, TicketControlPatch, TicketDetail, TicketSummary } from './types'
import { cn } from './ui'
import { TaskStatus, useProcessing } from './Processing'

const FIELD = 'mt-1 block w-full rounded-[2px] border border-line bg-bg px-2.5 py-1.5 text-[13px] text-fg'

export function TicketActions({ ticketId, opportunity, onNotice, onChanged }: {
  ticketId: string
  opportunity: Opportunity | null
  onNotice: (tone: Notice['tone'], text: string) => void
  onChanged: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [showInbound, setShowInbound] = useState(false)
  const [showInterview, setShowInterview] = useState(false)
  const { activeTasks, startTask, finishTask } = useProcessing()
  const task = activeTasks[ticketId]
  if (!opportunity) return null

  const run = async (action: () => Promise<unknown>, message: string) => {
    if (busy) return
    setBusy(true)
    const tracked = opportunity && (message.includes('准备') || message.includes('来信'))
    if (tracked) startTask(ticketId, message.includes('准备') ? '正在生成岗前准备' : '正在分析来信并拟定回复')
    try {
      await action()
      if (tracked) finishTask(ticketId)
      onNotice('ok', message)
      onChanged()
    } catch (e) {
      if (tracked) finishTask(ticketId)
      onNotice('error', e instanceof Error ? e.message.slice(0, 140) : '操作失败，请重试')
    } finally {
      setBusy(false)
    }
  }
  const recordInbound = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!opportunity) return
    const form = new FormData(event.currentTarget)
    const read = (name: string) => String(form.get(name) ?? '').trim()
    const text = read('text')
    if (!text) { onNotice('warn', '请输入来信原文'); return }
    const time = (name: string) => read(name) ? new Date(read(name)).toISOString() : undefined
    void run(async () => {
      await api.inbound(opportunity.id, {
        text, sender: read('sender') || undefined, platform_msg_id: read('platform_msg_id') || undefined,
        sent_at: time('sent_at'), scheduled_at: time('scheduled_at'), round_label: read('round_label') || undefined,
      })
      setShowInbound(false)
    }, 'HR 来信已录入')
  }
  return <section className="border border-line bg-panel px-3 py-2">
    <div className="flex flex-wrap items-center gap-2">
      <button disabled={busy || !!task} onClick={() => void run(() => api.prep(opportunity.id), '岗前准备已生成，可在待处理查看')}
        className="rounded-[2px] bg-fg px-3 py-1.5 text-bg disabled:opacity-50">{task ? <TaskStatus task={task} /> : '生成岗前准备'}</button>
      <button disabled={busy} aria-expanded={showInterview} onClick={() => setShowInterview((value) => !value)}
        className="rounded-[2px] border border-line-strong px-3 py-1.5 disabled:opacity-50">登记面试</button>
      <button disabled={busy} aria-expanded={showInbound} onClick={() => setShowInbound(!showInbound)}
        className="rounded-[2px] border border-line-strong px-3 py-1.5 disabled:opacity-50">录入 HR 来信</button>
    </div>
    {showInterview && opportunity && <form onSubmit={(event) => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      const scheduled = String(data.get('scheduled_at') ?? '')
      const round = String(data.get('round_label') ?? '').trim()
      if (!scheduled || !round) return
      void run(() => api.addInterview(opportunity.id, {
        scheduled_at: new Date(scheduled).toISOString(), round_label: round,
        notes: String(data.get('notes') ?? '').trim() || undefined,
      }), '面试已登记')
      setShowInterview(false)
    }} className="mt-3 grid gap-2 text-[12px] text-dim sm:grid-cols-3">
      <label>面试时间<input required type="datetime-local" name="scheduled_at" className={FIELD} /></label>
      <label>面试轮次<input required name="round_label" placeholder="如一面" className={FIELD} /></label>
      <label>备注（可选）<input name="notes" className={FIELD} /></label>
      <button className="w-fit border border-line-strong px-3 py-1.5 text-fg">保存面试</button>
    </form>}
    {showInbound && <form onSubmit={recordInbound} className="mt-3">
      <fieldset disabled={busy} className="space-y-2 text-[12px] text-dim">
        <label className="block">来信原文<textarea name="text" required rows={3} className={FIELD} /></label>
        <label className="block">发件人（可选）<input name="sender" className={FIELD} /></label>
        <details><summary className="cursor-pointer">补充时间、轮次或平台消息编号</summary>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            <label>来信时间<input type="datetime-local" name="sent_at" className={FIELD} /></label>
            <label>约定面试时间<input type="datetime-local" name="scheduled_at" className={FIELD} /></label>
            <label>面试轮次<input name="round_label" className={FIELD} /></label>
            <label>平台消息编号<input name="platform_msg_id" className={FIELD} /></label>
          </div>
        </details>
        <button className="rounded-[2px] border border-line-strong px-3 py-1.5 text-fg">保存来信</button>
      </fieldset>
    </form>}
  </section>
}

/* ---------- 控制条：自主级别 / 接管 / 取消 ---------- */

export function TicketControl({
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
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2.5 rounded-[2px] border border-line bg-panel px-4 py-3">
      {control && <button disabled={busy || cancelled} aria-pressed={control === 'human'}
        onClick={() => void patch({ control: control === 'human' ? 'agent' : 'human' }, control === 'human' ? '已恢复自动处理' : '已人工接管，新消息只记录不外发')}
        className={cn('inline-flex h-8 items-center gap-1.5 border px-3 text-[12px] disabled:opacity-50', control === 'human' ? 'border-warn/50 bg-warn-soft text-warn' : 'border-line-strong text-dim')}>
        <Hand className="size-3.5" />人工接管{control === 'human' ? '中' : '（已关闭）'}
      </button>}
      <button
        disabled={busy || cancelled}
        onClick={() => (armed ? void patch({ status: 'cancelled' }, '已放弃跟进') : setArmed(true))}
        className={cn(
          'ml-auto inline-flex h-8 items-center gap-1.5 rounded-[2px] border px-3 text-[12px] transition-colors disabled:cursor-not-allowed disabled:opacity-40',
          armed
            ? 'border-danger/60 bg-danger-soft text-danger'
            : 'border-line text-dim hover:border-danger/50 hover:text-danger',
        )}
      >
        {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Ban className="size-3.5" />}
        {cancelled ? '已放弃跟进' : armed ? '确认放弃跟进' : '放弃跟进'}
      </button>
    </div>
  )
}

