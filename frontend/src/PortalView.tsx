import { useCallback, useEffect, useState } from 'react'
import { ArrowRight, KeyRound, Navigation, ReceiptText } from 'lucide-react'
import { GuestDrawer } from './GuestDrawer'
import { api } from './api'
import type { AuthMe, Notice } from './types'

const auditHref = typeof window !== 'undefined' && window.location.port === '8782'
  ? 'http://127.0.0.1:8790/'
  : '/audit/'

const projects = [
  { href: '#/', name: '职航', description: '个人求职异步工作台', icon: Navigation },
  { href: auditHref, name: '差旅报销预审', description: '规则与大模型分层财务初审系统', icon: ReceiptText },
]

export function PortalView({ me }: { me: AuthMe }) {
  const [guestsOpen, setGuestsOpen] = useState(false)
  const [notice, setNotice] = useState('')
  const say = useCallback((_tone: Notice['tone'], text: string) => setNotice(text), [])
  const [quota, setQuota] = useState(me.guest_quota)

  useEffect(() => {
    let alive = true
    api.me().then((latest) => { if (alive) setQuota(latest.guest_quota) }).catch(() => undefined)
    return () => { alive = false }
  }, [])

  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(''), 4200)
    return () => window.clearTimeout(timer)
  }, [notice])

  return (
    <main className="mx-auto min-h-full w-full max-w-4xl px-4 py-5 sm:px-8 sm:py-8">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-4">
        <h1 className="text-lg font-semibold">项目入口</h1>
        {me.role === 'owner' && (
          <button
            type="button"
            onClick={() => setGuestsOpen(true)}
            className="inline-flex min-h-10 items-center gap-2 border border-line bg-panel px-3 py-2 text-dim transition-colors hover:bg-raised hover:text-fg"
          >
            <KeyRound className="size-4" strokeWidth={1.8} />
            访客口令
          </button>
        )}
        {me.role === 'guest' && quota && (
          <p className="text-dim">模型额度 剩余 <span className="font-mono tabular-nums">{quota.remaining} / {quota.limit}</span></p>
        )}
      </header>

      <div className="mt-6 grid gap-3 sm:grid-cols-2">
        {projects.map(({ href, name, description, icon: Icon }) => (
          <a
            key={href}
            href={href}
            className="group block min-w-0 break-words border border-line bg-panel p-4 transition-colors hover:border-line-strong hover:bg-raised focus-visible:outline-1 focus-visible:outline-accent sm:p-5"
          >
            <div className="flex items-center justify-between">
              <Icon className="size-5 text-accent" strokeWidth={1.8} />
              <ArrowRight className="size-4 text-mute group-hover:text-fg" strokeWidth={1.8} />
            </div>
            <h2 className="mt-4 text-base font-semibold">{name}</h2>
            <p className="mt-1 break-words text-dim">{description}</p>
          </a>
        ))}
      </div>

      {notice && (
        <div role="status" className="pointer-events-none fixed bottom-4 left-1/2 z-[60] w-max max-w-[90vw] -translate-x-1/2 border border-line-strong bg-panel px-4 py-2">
          {notice}
        </div>
      )}
      {me.role === 'owner' && <GuestDrawer open={guestsOpen} onClose={() => setGuestsOpen(false)} onNotice={say} />}
    </main>
  )
}
