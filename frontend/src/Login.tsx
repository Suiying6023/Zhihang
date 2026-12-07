/** 使用主人密码或访客口令登录工作台。 */
import { useState, type FormEvent } from 'react'
import { ArrowRight, KeyRound, Loader2, Navigation } from 'lucide-react'
import { ApiError, api } from './api'

export function Login({ onDone }: { onDone: () => void }) {
  const [value, setValue] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    const v = value.trim()
    if (!v || busy) return
    setBusy(true)
    setError(null)
    try {
      await api.login(v)
      onDone()
    } catch (err) {
      setError(
        err instanceof ApiError && (err.status === 401 || err.status === 403)
          ? '口令无效或已过期'
          : err instanceof Error
            ? err.message.slice(0, 120)
            : '登录未成功',
      )
      setBusy(false)
    }
  }

  return (
    <div className="grid h-full place-items-center px-6">
      <form onSubmit={submit} className="anim-rise w-full max-w-[340px]">
        <div className="mb-8 flex items-center gap-2.5">
          <span className="grid size-8 place-items-center rounded-lg border border-line-strong bg-raised">
            <Navigation className="size-4 -rotate-12 text-accent" strokeWidth={2.4} />
          </span>
          <div className="leading-tight">
            <div className="text-[15px] font-semibold tracking-tight">职航</div>
            <div className="font-mono text-[10px] tracking-[0.18em] text-mute uppercase">Zhihang</div>
          </div>
        </div>

        <h1 className="text-[20px] font-semibold tracking-tight">登录工作台</h1>
        <p className="mt-1 text-dim">输入主人密码，或面试访客口令。</p>

        <label className="relative mt-6 block">
          <KeyRound className="pointer-events-none absolute top-1/2 left-3 size-3.5 -translate-y-1/2 text-mute" />
          <input
            autoFocus
            type="password"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            placeholder="密码 / 访客口令"
            autoComplete="current-password"
            className="h-10 w-full rounded-lg border border-line bg-panel pr-3 pl-9 text-[13.5px] placeholder:text-mute focus:border-line-strong"
          />
        </label>

        <div className="mt-2 h-4 text-[12px] text-danger">{error}</div>

        <button
          type="submit"
          disabled={!value.trim() || busy}
          className="mt-2 inline-flex h-10 w-full items-center justify-center gap-1.5 rounded-lg bg-fg text-[13.5px] font-medium text-bg transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
        >
          {busy ? <Loader2 className="size-4 animate-spin" /> : <ArrowRight className="size-4" />}
          进入
        </button>
      </form>
    </div>
  )
}
