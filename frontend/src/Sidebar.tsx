/** 提供工作台导航、连接状态、主题切换与账号操作入口。 */
import { Building2, Compass, Inbox, KeyRound, LogOut, Moon, Navigation, PenLine, Sun } from 'lucide-react'
import type { Health, Role } from './types'
import type { Link } from './useWorkbench'
import { cn } from './ui'

export type View = 'inbox' | 'tickets' | 'companies' | 'drop'

interface Props {
  view: View
  onView: (v: View) => void
  pending: number
  ticketCount: number
  link: Link
  health: Health | null
  role: Role
  canLogout: boolean
  onGuests: () => void
  onLogout: () => void
  dark: boolean
  onToggleTheme: () => void
}

const LINK_META: Record<Link, { label: string; dot: string }> = {
  live: { label: '已连接 · 实时同步', dot: 'bg-accent' },
  degraded: { label: '连接不稳定', dot: 'bg-warn' },
  offline: { label: '未连接', dot: 'bg-danger' },
}

const ROLE_LABEL: Record<Role, string> = { owner: '主人', guest: '访客', anonymous: '匿名' }

export function Sidebar({
  view,
  onView,
  pending,
  ticketCount,
  link,
  health,
  role,
  canLogout,
  onGuests,
  onLogout,
  dark,
  onToggleTheme,
}: Props) {
  const meta = LINK_META[link]
  const items: { id: View; label: string; icon: typeof Inbox; badge: number; urgent: boolean }[] = [
    { id: 'inbox', label: '今日决策台', icon: Inbox, badge: pending, urgent: true },
    { id: 'tickets', label: '委托驾驶舱', icon: Compass, badge: ticketCount, urgent: false },
    { id: 'companies', label: '公司时间线', icon: Building2, badge: 0, urgent: false },
    { id: 'drop', label: '随手投喂', icon: PenLine, badge: 0, urgent: false },
  ]
  return (
    <aside className="flex w-[232px] shrink-0 flex-col border-r border-line bg-panel">
      <div className="flex items-center gap-2.5 px-5 pt-5 pb-6">
        <span className="grid size-7 place-items-center rounded-lg border border-line-strong bg-raised">
          <Navigation className="size-3.5 -rotate-12 text-accent" strokeWidth={2.4} />
        </span>
        <div className="leading-tight">
          <div className="text-[14px] font-semibold tracking-tight">职航</div>
          <div className="font-mono text-[10px] tracking-[0.18em] text-mute uppercase">Zhihang</div>
        </div>
      </div>

      <nav className="flex flex-col gap-0.5 px-3">
        {items.map(({ id, label, icon: Icon, badge, urgent }) => {
          const active = view === id
          return (
            <button
              key={id}
              onClick={() => onView(id)}
              className={cn(
                'group flex h-9 items-center gap-2.5 rounded-lg px-2.5 text-left text-[13px] transition-colors',
                active ? 'bg-raised text-fg' : 'text-dim hover:bg-raised/60 hover:text-fg',
              )}
            >
              <Icon className={cn('size-4', active ? 'text-fg' : 'text-mute group-hover:text-dim')} strokeWidth={1.8} />
              <span className="flex-1">{label}</span>
              {badge > 0 && (
                <span
                  className={cn(
                    'min-w-5 rounded-full px-1.5 text-center font-mono text-[10.5px] leading-5 tabular-nums',
                    urgent ? 'bg-warn text-bg font-semibold' : 'bg-line text-dim',
                  )}
                >
                  {badge}
                </span>
              )}
            </button>
          )
        })}
      </nav>

      <div className="mt-auto flex flex-col gap-3 border-t border-line px-3 py-4">
        {role === 'owner' && (
          <button
            onClick={onGuests}
            className="group flex h-9 items-center gap-2.5 rounded-lg px-2.5 text-left text-[13px] text-dim transition-colors hover:bg-raised/60 hover:text-fg"
          >
            <KeyRound className="size-4 text-mute group-hover:text-dim" strokeWidth={1.8} />
            访客口令
          </button>
        )}
        <div className="flex flex-col gap-3 px-2.5">
          <div className="flex items-center gap-2 text-[12px] text-dim">
            <span className={cn('size-2 rounded-full', meta.dot, link === 'live' && 'anim-ping')} />
            {meta.label}
          </div>
          <div className="flex items-center justify-between">
            <span className="font-mono text-[10.5px] text-mute">
              {health ? (health.llm_mode === 'live' ? '模型辅助' : '规则执行') : '—'}
              {health && ` · ${health.db}`}
              {` · ${ROLE_LABEL[role]}`}
            </span>
            <span className="flex items-center">
              {canLogout && (
                <button
                  onClick={onLogout}
                  aria-label="退出登录"
                  title="退出登录"
                  className="grid size-7 place-items-center rounded-md text-mute transition-colors hover:bg-raised hover:text-fg"
                >
                  <LogOut className="size-3.5" />
                </button>
              )}
              <button
                onClick={onToggleTheme}
                aria-label="切换明暗主题"
                className="grid size-7 place-items-center rounded-md text-mute transition-colors hover:bg-raised hover:text-fg"
              >
                {dark ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />}
              </button>
            </span>
          </div>
        </div>
      </div>
    </aside>
  )
}
