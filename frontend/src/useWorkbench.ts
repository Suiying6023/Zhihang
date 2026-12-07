/** 加载健康状态、收件箱与委托，通过服务端事件推送刷新工作台。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { Health, InboxItem, StreamUpdate, TicketSummary } from './types'

export interface Pulse extends StreamUpdate {
  id: number
}

export type Link = 'live' | 'degraded' | 'offline'

export function useWorkbench(enabled: boolean) {
  const [health, setHealth] = useState<Health | null>(null)
  const [healthy, setHealthy] = useState(false)
  const [streaming, setStreaming] = useState(false)
  const [inbox, setInbox] = useState<InboxItem[]>([])
  const [tickets, setTickets] = useState<TicketSummary[]>([])
  const [pulses, setPulses] = useState<Pulse[]>([])
  const [tick, setTick] = useState(0)
  const [loaded, setLoaded] = useState(false)
  const pulseId = useRef(0)
  const timer = useRef<number | undefined>(undefined)
  const streamingRef = useRef(false)

  const refresh = useCallback(async () => {
    const [i, t, h] = await Promise.allSettled([api.inbox(), api.tickets(), api.health()])
    if (i.status === 'fulfilled') setInbox(i.value)
    if (t.status === 'fulfilled') setTickets(t.value)
    if (h.status === 'fulfilled') {
      setHealth(h.value)
      setHealthy(h.value.status === 'ok')
    } else {
      setHealthy(false)
    }
    setLoaded(true)
    setTick((n) => n + 1)
  }, [])

  const scheduleRefresh = useCallback(() => {
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => void refresh(), 120)
  }, [refresh])

  /** 异步 202 之后的兜底：立即刷一次，600ms 再刷一次；无 SSE 时再补一次。 */
  const nudge = useCallback(() => {
    void refresh()
    window.setTimeout(() => void refresh(), 600)
    if (!streamingRef.current) window.setTimeout(() => void refresh(), 1800)
  }, [refresh])

  const dismissPulse = useCallback((id: number) => {
    setPulses((p) => p.filter((x) => x.id !== id))
  }, [])

  // 健康检查（虚拟时钟 / 限流状态）轮询
  useEffect(() => {
    if (!enabled) return
    const t = window.setInterval(async () => {
      try {
        const h = await api.health()
        setHealth(h)
        setHealthy(h.status === 'ok')
      } catch {
        setHealthy(false)
      }
    }, 10000)
    return () => window.clearInterval(t)
  }, [enabled])

  // 初始加载
  useEffect(() => {
    if (enabled) void refresh()
  }, [enabled, refresh])

  // SSE 实时流
  useEffect(() => {
    if (!enabled) return
    const es = new EventSource('/api/stream')
    es.onopen = () => {
      streamingRef.current = true
      setStreaming(true)
      void refresh()
    }
    es.onerror = () => {
      streamingRef.current = false
      setStreaming(false)
      void refresh()
    }
    es.addEventListener('update', (ev) => {
      try {
        const data = JSON.parse((ev as MessageEvent<string>).data) as StreamUpdate
        const id = ++pulseId.current
        setPulses((p) => [...p.slice(-3), { ...data, id }])
        window.setTimeout(() => dismissPulse(id), 7000)
      } catch {
        /* 忽略心跳等非 JSON 帧 */
      }
      scheduleRefresh()
    })
    return () => {
      es.close()
      streamingRef.current = false
      setStreaming(false)
    }
  }, [enabled, refresh, scheduleRefresh, dismissPulse])

  const link: Link = healthy && streaming ? 'live' : healthy || streaming ? 'degraded' : 'offline'

  return { health, link, inbox, tickets, pulses, tick, loaded, refresh, nudge, dismissPulse }
}
