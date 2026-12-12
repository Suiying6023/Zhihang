/** 处理登录、回跳与项目入口导航。 */
import { useEffect, useRef, useState } from 'react'
import { api, setUnauthorizedHandler } from './api'
import { Login } from './Login'
import { PortalView } from './PortalView'
import type { AuthMe } from './types'
import { Workbench } from './Workbench'

type Gate = { state: 'checking' } | { state: 'offline' } | { state: 'login'; error?: string } | { state: 'ready'; me: AuthMe }

async function sessionGate(): Promise<Gate> {
  try {
    const me = await api.me()
    if (!me.authenticated) return { state: 'login' }
    const next = new URLSearchParams(window.location.search).get('next')
    if (next?.startsWith('/audit')) {
      const target = new URL(next, window.location.origin)
      if (target.pathname === '/audit' || target.pathname.startsWith('/audit/')) {
        window.location.replace(target.href)
        return { state: 'checking' }
      }
    }
    return { state: 'ready', me }
  } catch {
    return { state: 'offline' }
  }
}

async function initialGate(): Promise<Gate> {
  const hash = window.location.hash
  const token = hash.startsWith('#/guest?') ? new URLSearchParams(hash.slice('#/guest?'.length)).get('t') : null
  if (token !== null) {
    window.history.replaceState(null, '', window.location.pathname + window.location.search)
    const invalid = { state: 'login', error: '口令无效或已过期' } as const
    if (!token) return invalid
    try {
      const result = await api.login(token)
      if (!result.ok) return invalid
      if (result.role === 'guest') window.history.replaceState(null, '', '#/portal')
    } catch {
      return invalid
    }
    const gate = await sessionGate()
    return gate.state === 'login' ? invalid : gate
  }
  return sessionGate()
}

export default function App() {
  const [gate, setGate] = useState<Gate>({ state: 'checking' })
  const [portal, setPortal] = useState(() => window.location.hash === '#/portal')
  const startup = useRef<Promise<Gate> | null>(null)
  const check = async () => setGate(await sessionGate())
  const guest = gate.state === 'ready' && gate.me.role === 'guest'

  useEffect(() => {
    let active = true
    startup.current ??= initialGate()
    void startup.current.then((result) => {
      if (active) {
        setPortal(window.location.hash === '#/portal')
        setGate(result)
      }
    })
    return () => { active = false }
  }, [])

  useEffect(() => {
    let active = true
    const navigate = (event: HashChangeEvent | PageTransitionEvent) => {
      if ('persisted' in event && !event.persisted) return
      const showPortal = window.location.hash === '#/portal'
      setPortal(showPortal)
      if (showPortal && guest) {
        void sessionGate().then((result) => { if (active) setGate(result) })
      }
    }
    window.addEventListener('hashchange', navigate)
    window.addEventListener('pageshow', navigate)
    return () => {
      active = false
      window.removeEventListener('hashchange', navigate)
      window.removeEventListener('pageshow', navigate)
    }
  }, [guest])

  useEffect(() => {
    setUnauthorizedHandler(() => setGate({ state: 'login' }))
    return () => setUnauthorizedHandler(null)
  }, [])

  const logout = async () => {
    try {
      await api.logout()
    } finally {
      setGate({ state: 'login' })
    }
  }

  if (gate.state === 'checking') return null
  if (gate.state === 'offline') {
    return <main className="grid h-full place-items-center"><div className="text-center">
      <p>工作台连接中断</p>
      <button className="mt-3 rounded-[2px] border border-line px-3 py-2" onClick={() => void check()}>重新连接</button>
    </div></main>
  }
  if (gate.state === 'login') return <Login initialError={gate.error} onDone={check} />
  if (portal) return <PortalView me={gate.me} />
  return <Workbench me={gate.me} onLogout={() => void logout()} />
}
