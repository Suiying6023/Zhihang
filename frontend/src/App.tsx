/** 检查登录状态，切换登录页与工作台，并处理会话失效。 */
import { useCallback, useEffect, useState } from 'react'
import { api, setUnauthorizedHandler } from './api'
import { Login } from './Login'
import type { AuthMe } from './types'
import { Workbench } from './Workbench'

type Gate = { state: 'checking' } | { state: 'offline' } | { state: 'login' } | { state: 'ready'; me: AuthMe }

export default function App() {
  const [gate, setGate] = useState<Gate>({ state: 'checking' })

  const check = useCallback(async () => {
    try {
      const me = await api.me()
      setGate(me.authenticated ? { state: 'ready', me } : { state: 'login' })
    } catch {
      setGate({ state: 'offline' })
    }
  }, [])

  useEffect(() => {
    void check()
  }, [check])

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
      <button className="mt-3 rounded-lg border border-line px-3 py-2" onClick={() => void check()}>重新连接</button>
    </div></main>
  }
  if (gate.state === 'login') return <Login onDone={() => void check()} />
  return <Workbench me={gate.me} onLogout={() => void logout()} />
}
