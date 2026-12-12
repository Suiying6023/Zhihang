import { useEffect, useState } from 'react'
import { api } from './api'
import type { ModelLogsResponse } from './types'
import { stamp } from './ui'

const SLOT_LABEL: Record<string, string> = { primary: '主模型', decision: '决策模型', fallback: '备用模型', sandbox: '规则兜底', rule: '规则兜底' }
const PURPOSE_LABEL: Record<string, string> = { chat: '对话', tool_call: '工具调用', decision: '岗位打标', prep: '岗前准备' }
type Filter = 'all' | 'primary' | 'decision' | 'fallback' | 'error'
          
export function ModelLogsView() {
  const [data, setData] = useState<ModelLogsResponse | null>(null)
  const [filter, setFilter] = useState<Filter>('all')
  const [expanded, setExpanded] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    let alive = true
    setLoading(true)
    api.modelLogs().then((result) => { if (alive) { setData(result); setError('') } })
      .catch((e: unknown) => { if (alive) setError(e instanceof Error ? e.message : '日志加载失败') })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [revision])
  const rows = (data?.items ?? []).filter((row) => filter === 'all' || (filter === 'error' ? !row.ok : filter === 'fallback' ? row.slot === 'fallback' || row.slot === 'sandbox' : row.slot === filter))
  const summary = data?.summary
  return <div className="w-full min-w-0 px-4 py-5 sm:px-7">
    <header className="mb-4 flex items-center border-b border-line pb-3"><h1 className="text-[18px] font-semibold">模型日志</h1><button onClick={() => setRevision((n) => n + 1)} disabled={loading} className="ml-auto min-h-10 border border-line px-3 py-1.5 text-[12px] disabled:opacity-50">{loading ? '刷新中…' : '刷新'}</button></header>
    {error && <p role="alert" className="mb-3 text-danger">{error}</p>}
    <div className="grid grid-cols-2 divide-x divide-line border border-line bg-panel md:grid-cols-4">
      {[[`总调用`, `${summary?.total_calls ?? 0}（成功 ${summary?.ok_calls ?? 0} / 失败 ${summary?.failed_calls ?? 0}）`], ['输入 Token', (summary?.tokens_in ?? 0).toLocaleString()], ['输出 Token', `${(summary?.tokens_out ?? 0).toLocaleString()}（合计 ${(summary?.total_tokens ?? 0).toLocaleString()}）`], ['平均耗时', `${summary?.avg_latency_ms ?? 0} ms`]].map(([label, value]) => <div key={label} className="border-b border-line px-3 py-3 last:border-0 md:border-b-0"><div className="text-[11px] text-dim">{label}</div><div className="mt-1 font-mono text-[13px] tabular-nums">{value}</div></div>)}
    </div>
    <div className="flex flex-wrap gap-x-5 gap-y-2 border-b border-line py-3 text-[12px] text-dim">{summary?.by_model.map((model) => <span key={`${model.model}-${model.slot}`}><b className="font-medium text-fg">{model.model}</b> · {SLOT_LABEL[model.slot] ?? model.slot} · {model.calls} 次 · {model.tokens_in + model.tokens_out} Token · {model.avg_latency_ms} ms</span>)}</div>
    <div className="flex flex-wrap gap-1 border-b border-line py-3">{([['all', '全部'], ['primary', '主模型'], ['decision', '决策模型'], ['fallback', '规则兜底'], ['error', '异常']] as [Filter, string][]).map(([id, label]) => <button key={id} aria-pressed={filter === id} onClick={() => setFilter(id)} className={`min-h-10 border px-3 py-2 text-[12px] ${filter === id ? 'border-line-strong bg-raised' : 'border-transparent text-dim'}`}>{label}</button>)}</div>
    <div className="overflow-x-auto"><table className="w-full min-w-[900px] border-collapse text-left text-[12px]"><thead><tr className="border-b border-line text-dim">{['时间', '任务', '关联岗位', '模型', '输入 / 输出 Token', '耗时', '状态'].map((label) => <th key={label} className="px-2 py-2 font-medium">{label}</th>)}</tr></thead><tbody>{rows.map((row) => <><tr key={row.id} onClick={() => setExpanded((id) => id === row.id ? null : row.id)} className="cursor-pointer border-b border-line hover:bg-raised/50"><td className="whitespace-nowrap px-2 py-2">{stamp(row.created_at)}</td><td className="px-2 py-2">{(PURPOSE_LABEL[row.purpose] ?? row.purpose) || row.event_type}</td><td className="max-w-56 truncate px-2 py-2">{row.ticket_title || '—'}</td><td className="px-2 py-2">{row.model} <span className="text-mute">· {SLOT_LABEL[row.slot] ?? row.slot}</span></td><td className="px-2 py-2 font-mono">{row.tokens_in} / {row.tokens_out}</td><td className="px-2 py-2 font-mono">{row.latency_ms} ms</td><td className={`px-2 py-2 ${row.ok ? 'text-accent' : 'text-danger'}`}>{row.ok ? '成功' : '失败'}</td></tr>{expanded === row.id && <tr key={`${row.id}-detail`}><td colSpan={7} className="border-b border-line bg-raised/40 p-3"><p className="whitespace-pre-wrap">{row.summary || '无摘要'}</p>{row.error && <p className="mt-2 whitespace-pre-wrap text-danger">{row.error}</p>}<details className="mt-2"><summary className="cursor-pointer text-dim">工具调用（{row.tool_calls.length}）</summary><pre className="mt-2 overflow-x-auto whitespace-pre-wrap text-[11px]">{JSON.stringify(row.tool_calls, null, 2)}</pre></details></td></tr>}</>)}</tbody></table></div>
    {data && rows.length === 0 && <p className="py-5 text-center text-dim">暂无符合条件的记录</p>}
  </div>
}
