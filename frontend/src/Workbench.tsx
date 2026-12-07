/** 组装工作台页面，协调导航、通知、资料投喂与访客管理。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { CheckCircle2, CircleAlert, Info, Moon, TriangleAlert } from 'lucide-react'
import { api } from './api'
import { CompaniesView } from './CompaniesView'
import { DemoBar, type Notice } from './DemoBar'
import { DropView, type DropFlow } from './DropView'
import { GuestDrawer } from './GuestDrawer'
import { InboxView } from './InboxView'
import { PulseDock } from './PulseDock'
import { Sidebar, type View } from './Sidebar'
import { TicketsView } from './TicketsView'
import type { AuthMe, DropRequest } from './types'
import { cn } from './ui'
import { useWorkbench } from './useWorkbench'

const NOTICE_STYLE: Record<Notice['tone'], { icon: typeof Info; tone: string }> = {
  ok: { icon: CheckCircle2, tone: 'text-accent' },
  quiet: { icon: Moon, tone: 'text-info' },
  warn: { icon: TriangleAlert, tone: 'text-warn' },
  error: { icon: CircleAlert, tone: 'text-danger' },
}

export function Workbench({ me, onLogout }: { me: AuthMe; onLogout: () => void }) {
  const wb = useWorkbench(true)
  const [view, setView] = useState<View>('inbox')
  const [selected, setSelected] = useState<string | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [guestsOpen, setGuestsOpen] = useState(false)
  const [dropFlow, setDropFlow] = useState<DropFlow | null>(null)
  const [dark, setDark] = useState(() => document.documentElement.classList.contains('dark'))
  const noticeId = useRef(0)

  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
    try {
      localStorage.setItem('zh-theme', dark ? 'dark' : 'light')
    } catch {
      /* 隐私模式下忽略 */
    }
  }, [dark])

  useEffect(() => {
    if (!notice) return
    const t = window.setTimeout(() => setNotice(null), 4200)
    return () => window.clearTimeout(t)
  }, [notice])

  const say = useCallback((tone: Notice['tone'], text: string) => {
    setNotice({ id: ++noticeId.current, tone, text })
  }, [])

  const openTicket = (id: string) => {
    setSelected(id)
    setView('tickets')
  }

  const submitDrop = async (body: DropRequest) => {
    try {
      const r = await api.drop(body)
      setDropFlow({ eventId: r.event_id, entityId: r.entity_id, title: body.title,
                    kind: body.kind, opportunityId: body.opportunity_id })
      setView('drop')
      say('ok', r.deduplicated ? '该投喂已收录过，未重复处理' : '已受理投喂，ingest 正在唤醒相关委托')
      wb.nudge()
      return true
    } catch (e) {
      say('error', e instanceof Error ? e.message.slice(0, 140) : '投喂未能提交')
      return false
    }
  }

  const ns = notice ? NOTICE_STYLE[notice.tone] : null

  return (
    <div className="flex h-full">
      <Sidebar
        view={view}
        onView={setView}
        pending={wb.inbox.length}
        ticketCount={wb.tickets.length}
        link={wb.link}
        health={wb.health}
        role={me.role}
        canLogout={me.role === 'guest' || !me.local_trusted}
        onGuests={() => setGuestsOpen(true)}
        onLogout={onLogout}
        dark={dark}
        onToggleTheme={() => setDark((d) => !d)}
      />

      <main className="relative flex min-w-0 flex-1 flex-col">
        <DemoBar
          tickets={wb.tickets}
          health={wb.health}
          preferredTicketId={selected}
          onNotice={say}
          onNudge={wb.nudge}
          onDrop={submitDrop}
        />

        {notice && ns && (
          <div
            key={notice.id}
            className="anim-rise absolute top-16 left-1/2 z-20 flex max-w-[560px] -translate-x-1/2 items-center gap-2 rounded-full border border-line-strong bg-panel px-4 py-2 text-[12.5px] shadow-[0_8px_30px_-12px_rgba(0,0,0,0.5)]"
          >
            <ns.icon className={cn('size-3.5 shrink-0', ns.tone)} />
            <span className="truncate">{notice.text}</span>
          </div>
        )}

        <div className="min-h-0 flex-1 overflow-y-auto">
          {view === 'inbox' && (
            <InboxView
              items={wb.inbox}
              loaded={wb.loaded}
              onOpenTicket={openTicket}
              onResolved={() => {
                say('ok', '决定已提交')
                wb.nudge()
              }}
              onError={(m) => say('error', m)}
            />
          )}
          {view === 'tickets' && (
            <TicketsView
              tickets={wb.tickets}
              loaded={wb.loaded}
              selectedId={selected}
              onSelect={setSelected}
              tick={wb.tick}
              onChanged={wb.nudge}
              onNotice={say}
            />
          )}
          {view === 'companies' && <CompaniesView tick={wb.tick} />}
          {view === 'drop' && (
            <DropView
              tickets={wb.tickets}
              tick={wb.tick}
              flow={dropFlow}
              onSubmit={submitDrop}
              onOpenTicket={openTicket}
            />
          )}
        </div>
      </main>

      {me.role === 'owner' && <GuestDrawer open={guestsOpen} onClose={() => setGuestsOpen(false)} onNotice={say} />}
      <PulseDock pulses={wb.pulses} onDismiss={wb.dismissPulse} />
    </div>
  )
}
