/** 加载健康状态、收件箱与委托，通过服务端事件推送刷新工作台。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { InboxItem, StreamUpdate, TicketSummary } from './types'
import type { ActiveTasks } from './Processing'

export interface Pulse extends StreamUpdate {
  id: number
  kind: 'attention' | 'error' | 'warning' | 'blocked'
}

export type Link = 'live' | 'degraded' | 'offline'

export function useWorkbench() {
  const [healthy, setHealthy] = useState<boolean | null>(null)
  const [streaming, setStreaming] = useState<boolean | null>(null)
  const [link, setLink] = useState<Link>('live')
  const [inbox, setInbox] = useState<InboxItem[]>([])
  const [tickets, setTickets] = useState<TicketSummary[]>([])
  const [pulses, setPulses] = useState<Pulse[]>([])
  const [tick, setTick] = useState(0)
  const [loaded, setLoaded] = useState(false)
  const [activeTasks, setActiveTasks] = useState<ActiveTasks>({})
  const pulseId = useRef(0)
  const timer = useRef<number | undefined>(undefined)
  const delayedRefresh = useRef<number | undefined>(undefined)
  const requestNumber = useRef(0)
  const streamingRef = useRef(false)

  const startTask = useCallback((ticketId: string, summary: string) => {
    setActiveTasks((current) => ({
      ...current,
      [ticketId]: { summary, startedAt: current[ticketId]?.startedAt ?? Date.now() },
    }))
  }, [])

  const finishTask = useCallback((ticketId: string) => {
    setActiveTasks((current) => {
      if (!current[ticketId]) return current
      const next = { ...current }
      delete next[ticketId]
      return next
    })
  }, [])

  useEffect(() => {
    const tasks = Object.values(activeTasks)
    if (!tasks.length) return
    const timeout = window.setTimeout(() => {
      setActiveTasks((current) => Object.fromEntries(
        Object.entries(current).filter(([, task]) => Date.now() - task.startedAt < 60000),
      ))
    }, Math.max(0, Math.min(...tasks.map((task) => task.startedAt + 60000 - Date.now()))))
    return () => window.clearTimeout(timeout)
  }, [activeTasks])

  const refresh = useCallback(async () => {
    const current = ++requestNumber.current
    const [i, t] = await Promise.allSettled([api.inbox(), api.tickets()])
    if (current !== requestNumber.current) return
    if (i.status === 'fulfilled') setInbox(i.value)
    if (t.status === 'fulfilled') setTickets(t.value)
    setLoaded(true)
    setTick((n) => n + 1)
  }, [])

  const scheduleRefresh = useCallback(() => {
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => void refresh(), 120)
  }, [refresh])

  const nudge = useCallback(() => {
    scheduleRefresh()
    if (!streamingRef.current) {
      window.clearTimeout(delayedRefresh.current)
      delayedRefresh.current = window.setTimeout(() => void refresh(), 1800)
    }
  }, [refresh, scheduleRefresh])

  const dismissPulse = useCallback((id: number) => {
    setPulses((p) => p.filter((x) => x.id !== id))
  }, [])

  const connection = healthy === false && !streaming ? 'offline'
    : healthy === false || streaming === false ? 'degraded' : 'live'
  useEffect(() => {
    if (connection === 'live') {
      setLink('live')
      return
    }
    const timeout = window.setTimeout(() => setLink(connection), 2000)
    return () => window.clearTimeout(timeout)
  }, [connection])

  // SSE 实时流
  useEffect(() => {
    let active = true
    let interrupted = false
    let healthRequest = 0
    const checkHealth = async () => {
      const current = ++healthRequest
      const ok = await api.health().then((h) => h.status === 'ok', () => false)
      if (active && current === healthRequest) setHealthy(ok)
    }
    queueMicrotask(() => {
      if (active) {
        void refresh()
        void checkHealth()
      }
    })
    const es = new EventSource('/api/stream')
    es.onopen = () => {
      streamingRef.current = true
      setStreaming(true)
      if (interrupted) {
        interrupted = false
        void checkHealth()
        scheduleRefresh()
      }
    }
    es.onerror = () => {
      streamingRef.current = false
      setStreaming(false)
      if (!interrupted) {
        interrupted = true
        void checkHealth()
        scheduleRefresh()
      }
    }
    es.addEventListener('update', (ev) => {
      scheduleRefresh()
      const raw = (ev as MessageEvent<string>).data
      if (!raw.trim()) return
      try {
        const data = JSON.parse(raw) as StreamUpdate | null
        if (!data) return
        const kind = data.kind
        const key = data.ticket_id || 'global'
        if (kind === 'processing' && typeof data.summary === 'string') {
          setActiveTasks((current) => {
            const next = { ...current }
            const startedAt = current[key]?.startedAt ?? current.global?.startedAt ?? Date.now()
            if (key !== 'global' && !current[key]) delete next.global
            next[key] = { summary: data.summary, startedAt }
            return next
          })
        }
        if (kind === 'activation' || kind === 'attention' || kind === 'error' || kind === 'resolved') finishTask(key)
        if (kind !== 'attention' && kind !== 'error' && kind !== 'warning' && kind !== 'blocked') return
        if (typeof data.summary !== 'string' || !data.summary.trim()) return
        const id = ++pulseId.current
        setPulses((p) => [...p.slice(-2), { ...data, kind, id }])
        window.setTimeout(() => dismissPulse(id), 7000)
      } catch {
        /* 忽略心跳等非 JSON 帧 */
      }
    })
    return () => {
      active = false
      requestNumber.current++
      window.clearTimeout(timer.current)
      window.clearTimeout(delayedRefresh.current)
      es.close()
      streamingRef.current = false
    }
  }, [refresh, scheduleRefresh, dismissPulse, finishTask])

  return { link, inbox, tickets, pulses, tick, loaded, nudge, dismissPulse, activeTasks, startTask, finishTask }
}
