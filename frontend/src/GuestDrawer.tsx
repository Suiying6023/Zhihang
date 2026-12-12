/** 为管理员提供访客口令的签发、复制、到期查看与吊销操作。 */
import { useEffect, useState } from 'react'
import { Ban, Check, Copy, KeyRound, Loader2, Plus, X } from 'lucide-react'
import QRCode from 'qrcode'
import { api } from './api'
import type { GuestToken, Notice } from './types'
import { Mono, cn, copyText, parseTime, remaining } from './ui'

const TTL_PRESETS = [[30, '30 分钟'], [60, '60 分钟'], [240, '4 小时'], [480, '8 小时']] as const

interface Props {
  open: boolean
  onClose: () => void
  onNotice: (tone: Notice['tone'], text: string) => void
}

function GuestQR({ link }: { link: string }) {
  const [image, setImage] = useState('')
  const [failed, setFailed] = useState(false)
  const [enlarged, setEnlarged] = useState(false)
  useEffect(() => {
    let active = true
    QRCode.toDataURL(link, { width: 768, margin: 4, errorCorrectionLevel: 'M' })
      .then((url) => { if (active) setImage(url) })
      .catch(() => { if (active) setFailed(true) })
    return () => { active = false }
  }, [link])
  if (failed) return <p className="my-2 text-warn">二维码生成失败，可复制下方链接登录。</p>
  return image && <>
    <button type="button" onClick={() => setEnlarged(true)} aria-label="放大访客登录二维码" className="mx-auto my-3 block rounded-[2px] focus-visible:outline-2 focus-visible:outline-accent">
      <img src={image} alt="访客登录二维码，点击放大" width={768} height={768} className="size-44 max-w-full rounded-[2px] sm:size-48" />
    </button>
    {enlarged && <div role="dialog" aria-modal="true" aria-label="访客登录二维码" className="absolute inset-0 z-10 grid place-items-center bg-panel/95 p-4" onClick={() => setEnlarged(false)}>
      <button type="button" aria-label="关闭放大二维码" className="max-h-full max-w-full rounded-[2px] bg-white p-3">
        <img src={image} alt="访客登录二维码" width={768} height={768} className="size-[min(82vw,512px)] max-h-[78vh] max-w-full object-contain" />
      </button>
    </div>}
  </>
}

export function GuestDrawer({ open, onClose, onNotice }: Props) {
  const [items, setItems] = useState<GuestToken[]>([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [minutes, setMinutes] = useState(60)
  const [llmCallsLimit, setLlmCallsLimit] = useState(60)
  const [label, setLabel] = useState('')
  const [tokens, setTokens] = useState<Record<string, string>>({})
  const [copied, setCopied] = useState<string | null>(null)
  const [now, setNow] = useState(Date.now)
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    if (!open) return
    let active = true
    setLoading(true)
    api.guestTokens()
      .then((rows) => { if (active) setItems(rows) })
      .catch((e: unknown) => { if (active) onNotice('error', e instanceof Error ? e.message.slice(0, 120) : '口令列表加载失败') })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [open, revision, onNotice])

  useEffect(() => {
    if (!open) return
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [open])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])

  const copy = async (id: string, link: string) => {
    const ok = await copyText(link)
    if (ok) {
      setCopied(id)
      window.setTimeout(() => setCopied((c) => (c === id ? null : c)), 1600)
    } else {
      onNotice('warn', '浏览器未允许写入剪贴板，请手动选择复制')
    }
  }

  const issue = async () => {
    if (busy || loading) return
    setBusy(true)
    try {
      const { token, ...guest } = await api.issueGuestToken(label.trim() || '访客', minutes, llmCallsLimit)
      setTokens((p) => ({ ...p, [guest.id]: token }))
      setItems((rows) => [guest, ...rows.filter((g) => g.id !== guest.id)])
      setNow(Date.now())
      setRevision((n) => n + 1)
      onNotice('ok', `访客口令已签发，有效期 ${minutes} 分钟，额度 ${llmCallsLimit} 次`)
    } catch (e) {
      onNotice('error', e instanceof Error ? e.message.slice(0, 120) : '签发未成功')
    } finally {
      setBusy(false)
    }
  }

  const revoke = async (id: string) => {
    if (busy) return
    setBusy(true)
    try {
      await api.revokeGuestToken(id)
      setItems((rows) => rows.filter((g) => g.id !== id))
      setTokens((p) => {
        const next = { ...p }
        delete next[id]
        return next
      })
      onNotice('ok', '口令已吊销，立即失效')
      setRevision((n) => n + 1)
    } catch (e) {
      onNotice('error', e instanceof Error ? e.message.slice(0, 120) : '吊销未成功')
    } finally {
      setBusy(false)
    }
  }

  const active = items.filter((g) => !g.revoked_at && (parseTime(g.expires_at) ?? 0) > now)

  return (
    <>
      <div
        onClick={onClose}
        className={`fixed inset-0 z-40 bg-black/30 transition-opacity ${open ? 'opacity-100' : 'pointer-events-none opacity-0'}`}
      />
      <aside
        aria-hidden={!open}
        inert={!open}
        className={`fixed top-0 right-0 bottom-0 z-50 flex w-full max-w-full flex-col border-l border-line-strong bg-panel transition-transform duration-300 sm:w-[400px] ${open ? 'translate-x-0' : 'translate-x-full'}`}
      >
        <header className="flex items-center gap-2.5 border-b border-line px-5 py-4">
          <KeyRound className="size-4 text-mute" strokeWidth={1.8} />
          <h2 className="text-[14px] font-semibold">访客口令</h2>
          <button
            onClick={onClose}
            aria-label="关闭"
            className="ml-auto grid size-7 place-items-center rounded-[2px] text-mute transition-colors hover:bg-raised hover:text-fg"
          >
            <X className="size-4" />
          </button>
        </header>

        <div className="px-4 pt-4 sm:px-5 sm:pt-5">
          <label className="block text-[12px] text-dim">访客备注（可选）
            <input value={label} onChange={(e) => setLabel(e.target.value)} className="mt-1 block w-full rounded-[2px] border border-line bg-bg px-3 py-2 text-fg" />
          </label>
          <div className="mt-3 flex flex-wrap items-center gap-1.5 text-[12px] text-dim" role="group" aria-label="口令有效期">
            <span className="mr-1">有效期</span>
            {TTL_PRESETS.map(([value, label]) => <button key={value} aria-pressed={minutes === value}
              onClick={() => setMinutes(value)} disabled={busy} className={cn('min-h-9 rounded-[2px] border px-2.5',
                minutes === value ? 'border-line-strong bg-raised text-fg' : 'border-line')}>{label}</button>)}
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[12px] text-dim" role="group" aria-label="模型调用配额">
            <span className="mr-1">模型配额</span>
            {[20, 60, 150, 300].map((value) => <button key={value} aria-pressed={llmCallsLimit === value}
              onClick={() => setLlmCallsLimit(value)} disabled={busy} className={cn('min-h-9 rounded-[2px] border px-3',
                llmCallsLimit === value ? 'border-line-strong bg-raised text-fg' : 'border-line')}>{value} 次</button>)}
          </div>
          <button
            onClick={() => void issue()}
            disabled={busy || loading}
            className="mt-4 inline-flex h-9 w-full items-center justify-center gap-1.5 rounded-[2px] bg-fg text-[13px] font-medium text-bg transition-opacity hover:opacity-90 disabled:opacity-50"
          >
            {busy ? <Loader2 className="size-4 animate-spin" /> : <Plus className="size-4" />}
            签发访客口令
          </button>
        </div>

        <div className="mt-5 flex items-center justify-between px-4 pb-2 sm:px-5">
          <span className="font-mono text-[10px] tracking-[0.16em] text-mute uppercase">当前有效</span>
          <button disabled={busy || loading} onClick={() => setRevision((n) => n + 1)} className="ml-auto mr-2 text-[12px] text-dim hover:underline">刷新用量</button>
          <Mono className="text-mute">{active.length}</Mono>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-6 sm:px-5">
          {loading && active.length === 0 ? (
            <div className="py-6 text-mute">载入中…</div>
          ) : active.length === 0 ? (
            <div className="rounded-[2px] border border-dashed border-line-strong px-4 py-8 text-center text-dim">
              选择有效期并签发口令，即可邀请访客扫码登录。
            </div>
          ) : (
            <ul className="flex flex-col gap-2">
              {active.map((g) => {
                const token = tokens[g.id]
                const link = token && `${window.location.origin}/#/guest?t=${encodeURIComponent(token)}`
                return (
                  <li key={g.id} className=" rounded-[2px] border border-line bg-bg/40 p-3.5">
                    <div className="flex items-center gap-2">
                      <span className="text-[13px] font-medium">{g.label || '访客'}</span>
                      <span className="ml-auto text-[12px] text-dim">{remaining(g.expires_at, now)}</span>
                    </div>
                    <p className="mt-1 text-[12px] text-dim">真实 LLM 剩余 {Math.max(0, g.llm_calls_limit - g.llm_calls_used)} 次 · 已用 {g.llm_calls_used} / {g.llm_calls_limit}</p>
                    {link ? <>
                      <GuestQR link={link} />
                      <div className="flex items-center gap-2 rounded-[2px] border border-line bg-panel px-2.5 py-1.5">
                        <input aria-label="访客登录链接" value={link} readOnly onFocus={(e) => e.target.select()} className="min-w-0 flex-1 truncate bg-transparent font-mono text-[12px]" />
                        <button
                          onClick={() => void copy(g.id, link)}
                          className="inline-flex shrink-0 items-center gap-1 rounded-[2px] px-1 py-1 text-[12px] text-dim hover:bg-raised"
                        >
                          {copied === g.id ? <Check className="size-3.5 text-accent" /> : <Copy className="size-3.5" />}
                          {copied === g.id ? '已复制' : '复制链接'}
                        </button>
                      </div>
                      <details className="mt-1 text-[12px] text-dim"><summary className="cursor-pointer">手动登录口令</summary>
                        <code className="select-all break-all">{token}</code>
                      </details>
                    </> : (
                      <div className="mt-2 text-[12px] text-mute">登录链接仅在签发窗口可见</div>
                    )}
                    <button
                      onClick={() => void revoke(g.id)}
                      disabled={busy || loading}
                      className="mt-2.5 inline-flex h-7 items-center gap-1.5 rounded-[2px] border border-line px-2.5 text-[12px] text-dim transition-colors hover:border-danger/50 hover:text-danger"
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
