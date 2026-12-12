/** 组装工作台页面，协调导航、通知、资料投喂与访客管理。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { CheckCircle2, CircleAlert, Info, Moon, TriangleAlert } from 'lucide-react'
import { CompaniesView } from './CompaniesView'
import { DropView } from './DropView'
import { FactsView } from './FactsView'
import { GuestDrawer } from './GuestDrawer'
import { InboxView } from './InboxView'
import { PulseDock } from './PulseDock'
import { Sidebar, type View } from './Sidebar'
import { TicketsView } from './TicketsView'
import { ModelLogsView } from './ModelLogsView'
import { ProcessingBar, ProcessingContext } from './Processing'
import type { AuthMe, Notice } from './types'
import { cn } from './ui'
import { useWorkbench } from './useWorkbench'

const NOTICE_STYLE: Record<Notice['tone'], { icon: typeof Info; tone: string }> = {
  ok: { icon: CheckCircle2, tone: 'text-accent' },
  quiet: { icon: Moon, tone: 'text-info' },
  warn: { icon: TriangleAlert, tone: 'text-warn' },
  error: { icon: CircleAlert, tone: 'text-danger' },
}

export function Workbench({ me, onLogout }: { me: AuthMe; onLogout: () => void }) {
  const wb = useWorkbench()
  const [view, setView] = useState<View>('inbox')
  const [selected, setSelected] = useState<string | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [guestsOpen, setGuestsOpen] = useState(false)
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

  const ns = notice ? NOTICE_STYLE[notice.tone] : null
  const processing = { activeTasks: wb.activeTasks, startTask: wb.startTask, finishTask: wb.finishTask }

  return (
    <div className="flex h-full flex-col md:flex-row">
      <Sidebar
        view={view}
        onView={setView}
        pending={wb.inbox.length}
        ticketCount={wb.tickets.length}
        passedCount={wb.tickets.filter((ticket) => ticket.stage_a_passed).length}
        link={wb.link}
        role={me.role}
        canLogout={me.role === 'guest' || !me.local_trusted}
        onGuests={() => setGuestsOpen(true)}
        onLogout={onLogout}
        dark={dark}
        onToggleTheme={() => setDark((d) => !d)}
      />

      <ProcessingContext.Provider value={processing}>
      <main className="relative flex min-h-0 min-w-0 flex-1 flex-col">
        {notice && ns && (
          <div
            key={notice.id}
            role="status"
            className="fixed top-3 left-1/2 z-[60] flex w-max max-w-[92vw] -translate-x-1/2 items-center gap-2 rounded-[2px] border border-line-strong bg-panel px-4 py-2 text-[12.5px] "
          >
            <ns.icon className={cn('size-3.5 shrink-0', ns.tone)} />
            <span className="truncate">{notice.text}</span>
          </div>
        )}

        <ProcessingBar />
        <div className="min-h-0 min-w-0 flex-1 overflow-y-auto">
          {view === 'inbox' && (
          <InboxView
              items={wb.inbox}
              tickets={wb.tickets}
              tick={wb.tick}
              loaded={wb.loaded}
              onOpenTicket={openTicket}
              onNavigate={setView}
              onResolved={() => {
                say('ok', '决定已提交')
                wb.nudge()
              }}
              onError={(m) => say('error', m)}
              role={me.role}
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
              canSync={me.role === 'owner'}
              role={me.role}
            />
          )}
          {view === 'companies' && <CompaniesView tick={wb.tick} tickets={wb.tickets} onOpenTicket={openTicket} />}
          {view === 'facts' && <FactsView tick={wb.tick} onNotice={say} onChanged={wb.nudge} role={me.role} />}
          {view === 'drop' && (
            <DropView
              tickets={wb.tickets}
              tick={wb.tick}
              onChanged={wb.nudge}
              onNotice={say}
              role={me.role}
            />
          )}
          {view === 'logs' && <ModelLogsView />}
        </div>
      </main>
      </ProcessingContext.Provider>

      {me.role === 'owner' && <GuestDrawer open={guestsOpen} onClose={() => setGuestsOpen(false)} onNotice={say} />}
      <PulseDock pulses={wb.pulses} onDismiss={wb.dismissPulse} />
    </div>
  )
}
