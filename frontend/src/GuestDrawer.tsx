/** 为主人提供访客口令的签发、复制、到期查看与吊销操作。 */
import { useCallback, useEffect, useState } from 'react'
import { Ban, Check, Copy, KeyRound, Loader2, Plus, X } from 'lucide-react'
import { api } from './api'
import type { Notice } from './DemoBar'
import type { GuestToken } from './types'
import { Mono, copyText, parseTime, remaining } from './ui'

interface Props {
  open: boolean
  onClose: () => void
  onNotice: (tone: Notice['tone'], text: string) => void
}

const isActive = (g: GuestToken) => {
  if (g.revoked_at) return false
  const t = parseTime(g.expires_at)
  return t !== null && t > Date.now()
}

export function GuestDrawer({ open, onClose, onNotice }: Props) {
  const [items, setItems] = useState<GuestToken[]>([])
  const [loading, setLoading] = useState(false)
  const [issuing, setIssuing] = useState(false)
  // 明文口令仅在签发那一刻返回，保留在本次会话内供再次复制。
  const [plain, setPlain] = useState<Record<string, string>>({})
  const [copied, setCopied] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setItems(await api.guestTokens())
    } catch (e) {
      onNotice('error', e instanceof Error ? e.message.slice(0, 120) : '口令列表加载失败')
    } finally {
      setLoading(false)
    }
  }, [onNotice])

  useEffect(() => {
    if (open) void load()
  }, [open, load])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])

  const copy = async (id: string, token: string) => {
    const ok = await copyText(token)
    if (ok) {
      setCopied(id)
      window.setTimeout(() => setCopied((c) => (c === id ? null : c)), 1600)
    } else {
      onNotice('warn', '浏览器未允许写入剪贴板，请手动选择复制')
    }
  }

  const issue = async () => {
    setIssuing(true)
    try {
      const g = await api.issueGuestToken('面试访客', 24)
      setPlain((p) => ({ ...p, [g.id]: g.token }))
      const ok = await copyText(g.token)
      onNotice('ok', ok ? '24h 访客口令已签发并复制' : '24h 访客口令已签发')
      await load()
    } catch (e) {
      onNotice('error', e instanceof Error ? e.message.slice(0, 120) : '签发未成功')
    } finally {
      setIssuing(false)
    }
  }

  const revoke = async (id: string) => {
    try {
      await api.revokeGuestToken(id)
      setPlain((p) => {
        const next = { ...p }
        delete next[id]
        return next
      })
      onNotice('ok', '口令已吊销，立即失效')
      await load()
    } catch (e) {
      onNotice('error', e instanceof Error ? e.message.slice(0, 120) : '吊销未成功')
    }
  }

  const active = items.filter(isActive)

  return (
    <>
      <div
        onClick={onClose}
        className={`fixed inset-0 z-40 bg-black/30 transition-opacity ${open ? 'opacity-100' : 'pointer-events-none opacity-0'}`}
      />
      <aside
        aria-hidden={!open}
        inert={!open}
        className={`fixed top-0 right-0 bottom-0 z-50 flex w-[400px] max-w-full flex-col border-l border-line-strong bg-panel shadow-[-20px_0_60px_-30px_rgba(0,0,0,0.5)] transition-transform duration-300 ${open ? 'translate-x-0' : 'translate-x-full'}`}
      >
        <header className="flex items-center gap-2.5 border-b border-line px-5 py-4">
          <KeyRound className="size-4 text-mute" strokeWidth={1.8} />
          <h2 className="text-[14px] font-semibold">访客口令</h2>
          <button
            onClick={onClose}
            aria-label="关闭"
            className="ml-auto grid size-7 place-items-center rounded-md text-mute transition-colors hover:bg-raised hover:text-fg"
          >
            <X className="size-4" />
          </button>
        </header>

        <div className="px-5 pt-5">
          <p className="text-[13px] leading-relaxed text-dim">
            签发后发给面试官，可读并演练，不能管理口令。24 小时后自动失效，也可随时吊销。
          </p>
          <button
            onClick={() => void issue()}
            disabled={issuing}
            className="mt-4 inline-flex h-9 w-full items-center justify-center gap-1.5 rounded-lg bg-fg text-[13px] font-medium text-bg transition-opacity hover:opacity-90 disabled:opacity-50"
          >
            {issuing ? <Loader2 className="size-4 animate-spin" /> : <Plus className="size-4" />}
            签发 24h 面试访客口令并复制
          </button>
        </div>

        <div className="mt-6 flex items-center justify-between px-5 pb-2">
          <span className="font-mono text-[10px] tracking-[0.16em] text-mute uppercase">当前有效</span>
          <Mono className="text-mute">{active.length}</Mono>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 pb-6">
          {loading && active.length === 0 ? (
            <div className="py-6 text-mute">载入中…</div>
          ) : active.length === 0 ? (
            <div className="rounded-xl border border-dashed border-line-strong px-4 py-8 text-center text-dim">
              暂无有效口令
            </div>
          ) : (
            <ul className="flex flex-col gap-2">
              {active.map((g) => {
                const token = plain[g.id]
                return (
                  <li key={g.id} className="anim-rise rounded-xl border border-line bg-bg/40 p-3.5">
                    <div className="flex items-center gap-2">
                      <span className="text-[13px] font-medium">{g.label || '访客'}</span>
                      <span className="ml-auto text-[11.5px] text-mute">{remaining(g.expires_at)}</span>
                    </div>
                    {token ? (
                      <div className="mt-2.5 flex items-center gap-2 rounded-lg border border-line bg-panel px-2.5 py-1.5">
                        <code className="min-w-0 flex-1 truncate font-mono text-[12px]">{token}</code>
                        <button
                          onClick={() => void copy(g.id, token)}
                          aria-label="复制口令"
                          className="grid size-6 shrink-0 place-items-center rounded-md text-mute transition-colors hover:bg-raised hover:text-fg"
                        >
                          {copied === g.id ? <Check className="size-3.5 text-accent" /> : <Copy className="size-3.5" />}
                        </button>
                      </div>
                    ) : (
                      <div className="mt-2 text-[12px] text-mute">明文仅在签发时可见</div>
                    )}
                    <button
                      onClick={() => void revoke(g.id)}
                      className="mt-2.5 inline-flex h-7 items-center gap-1.5 rounded-md border border-line px-2.5 text-[12px] text-dim transition-colors hover:border-danger/50 hover:text-danger"
                    >
                      <Ban className="size-3.5" />
                      吊销
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </aside>
    </>
  )
}
