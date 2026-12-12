/** 提供工作台导航、连接状态、主题切换与账号操作入口。 */
import {
  Building2, ChartNoAxesColumn, Compass, Inbox, KeyRound, LayoutGrid, LogOut, Moon,
  Navigation, PenLine, ReceiptText, Sun, TriangleAlert, Waypoints,
} from 'lucide-react'
import type { Role } from './types'
import type { Link } from './useWorkbench'
import { cn } from './ui'

export type View = 'inbox' | 'tickets' | 'companies' | 'drop' | 'facts' | 'logs'

const projectLinks = [
  { href: '#/portal', label: '项目入口', icon: LayoutGrid },
  { href: '/audit/', label: '差旅预审', icon: ReceiptText },
]

interface Props {
  view: View
  onView: (v: View) => void
  pending: number
  ticketCount: number
  passedCount: number
  link: Link
  role: Role
  canLogout: boolean
  onGuests: () => void
  onLogout: () => void
  dark: boolean
  onToggleTheme: () => void
}

export function Sidebar({
  view,
  onView,
  pending,
  ticketCount,
  passedCount,
  link,
  role,
  canLogout,
  onGuests,
  onLogout,
  dark,
  onToggleTheme,
}: Props) {
  const items: { id: View; label: string; icon: typeof Inbox; badge: number; urgent: boolean }[] = [
    { id: 'inbox', label: '待处理', icon: Inbox, badge: pending, urgent: true },
    { id: 'tickets', label: '岗位', icon: Compass, badge: ticketCount, urgent: false },
    { id: 'companies', label: '公司', icon: Building2, badge: 0, urgent: false },
    { id: 'drop', label: '资料库', icon: PenLine, badge: 0, urgent: false },
    { id: 'facts', label: '个人档案', icon: Waypoints, badge: 0, urgent: false },
    { id: 'logs', label: '模型日志', icon: ChartNoAxesColumn, badge: 0, urgent: false },
  ]
  return (
    <aside className="grid shrink-0 grid-cols-[auto_minmax(0,1fr)] border-b border-line bg-panel md:flex md:w-[200px] md:flex-col md:border-r md:border-b-0">
      <div className="flex items-center gap-2 px-4 py-2.5 md:px-4 md:pt-4 md:pb-4">
        <Navigation className="size-3.5 -rotate-12 text-accent" strokeWidth={2.4} />
        <span className="text-[14px] font-semibold tracking-tight">职航</span>
      </div>

      <nav aria-label="工作台导航" className="col-span-2 row-start-2 flex scroll-smooth gap-0.5 overflow-x-auto px-1 pb-1 md:flex-col md:px-3">
        {items.map(({ id, label, icon: Icon, badge, urgent }) => {
          const active = view === id
          return (
            <button
              key={id}
              onClick={() => onView(id)}
              className={cn(
                'group flex h-10 shrink-0 items-center gap-1.5 rounded-[2px] border-l-2 px-2 text-left text-[12px] transition-colors md:h-8 md:gap-2 md:px-2.5 md:text-[13px]',
                active ? 'border-accent bg-raised font-medium text-fg' : 'border-transparent text-dim hover:bg-raised/60 hover:text-fg',
              )}
            >
              <Icon className={cn('size-4', active ? 'text-fg' : 'text-mute group-hover:text-dim')} strokeWidth={1.8} />
              <span className="flex-1">{label}</span>
              {(badge > 0 || id === 'tickets') && (
                <span
                  className={cn(
                    'min-w-5 rounded-[2px] px-1.5 text-center font-mono text-[10.5px] leading-5 tabular-nums',
                    urgent ? 'bg-warn text-bg font-semibold' : 'bg-line text-dim',
                  )}
                >
                  {id === 'tickets' ? `${passedCount}/${ticketCount}` : badge}
                </span>
              )}
            </button>
          )
        })}
        {projectLinks.map(({ href, label, icon: Icon }) => (
          <a
            key={href}
            href={href}
            className="group flex h-10 shrink-0 items-center gap-1.5 rounded-[2px] border-l-2 border-transparent px-2 text-[12px] text-dim transition-colors hover:bg-raised/60 hover:text-fg md:h-8 md:gap-2 md:px-2.5 md:text-[13px]"
          >
            <Icon className="size-4 text-mute group-hover:text-dim" strokeWidth={1.8} />
            {label}
          </a>
        ))}
      </nav>

      <div className="col-start-2 row-start-1 flex flex-nowrap items-center justify-end gap-1 px-2 md:mt-auto md:flex-col md:items-stretch md:gap-3 md:border-t md:border-line md:px-3 md:py-4">
        {link === 'offline' && (
          <div role="alert" className={cn('flex items-center gap-1.5 rounded-[2px] px-2.5 py-1.5 text-[12px]',
            link === 'offline' ? 'bg-danger-soft text-danger' : 'bg-warn-soft text-warn',
          )}>
            <TriangleAlert className="size-3.5 shrink-0" />
            工作台连接中断
          </div>
        )}
        {role === 'owner' && (
          <button
            onClick={onGuests}
            className="group flex h-9 items-center gap-1 rounded-[2px] px-1.5 text-left text-[12px] text-dim transition-colors hover:bg-raised/60 hover:text-fg sm:gap-2.5 sm:px-2.5 sm:text-[13px]"
          >
            <KeyRound className="size-4 text-mute group-hover:text-dim" strokeWidth={1.8} />
            访客口令
          </button>
        )}
        <div className="flex items-center md:px-2.5">
          {canLogout && (
            <button
              onClick={onLogout}
              aria-label="退出登录"
              title="退出登录"
              className="grid size-9 place-items-center rounded-[2px] text-mute transition-colors hover:bg-raised hover:text-fg md:size-7"
            >
              <LogOut className="size-3.5" />
            </button>
          )}
          <button
            onClick={onToggleTheme}
            aria-label="切换明暗主题"
            className="grid size-9 place-items-center rounded-[2px] text-mute transition-colors hover:bg-raised hover:text-fg md:size-7"
          >
            {dark ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />}
          </button>
        </div>
      </div>
    </aside>
  )
}
