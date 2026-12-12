import { useEffect, useRef, useState } from 'react'
import { Search, Trash2 } from 'lucide-react'
import { api } from './api'
import { TaskStatus, useProcessing } from './Processing'
import type { DocumentHit, DocumentItem, DocumentKind, DropRequest, Notice, Role, TicketSummary } from './types'
import { Tag, stamp } from './ui'

const DOCUMENT_LABEL: Record<DocumentKind, string> = {
  jd: '岗位描述', company_reg: '工商', interview_exp: '面经', debrief: '复盘', audio_transcript: '录音转写', note: '笔记',
}
const FIELD = 'rounded-[2px] border border-line bg-bg px-3 py-2 text-[13px]'

export function DropView({ tickets, tick, onChanged, onNotice, role }: {
  tickets: TicketSummary[]
  tick: number
  onChanged: () => void
  onNotice: (tone: Notice['tone'], text: string) => void
  role: Role
}) {
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [kind, setKind] = useState<DocumentKind | 'auto'>('auto')
  const [oppId, setOppId] = useState('')
  const [busy, setBusy] = useState(false)
  const [deleting, setDeleting] = useState<string | null>(null)
  const [items, setItems] = useState<DocumentItem[]>([])
  const [hits, setHits] = useState<DocumentHit[]>([])
  const [query, setQuery] = useState('')
  const [error, setError] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [searching, setSearching] = useState(false)
  const [revision, setRevision] = useState(0)
  const [openId, setOpenId] = useState<string | null>(null)
  const [retryDrop, setRetryDrop] = useState<{ body: DropRequest; key: string } | null>(null)
  const requestNumber = useRef(0)
  const { activeTasks, startTask, finishTask } = useProcessing()
  const opps = tickets.filter((t) => t.kind === 'opportunity')
  const taskKey = opps.find((t) => t.entity_id === oppId)?.id ?? 'global'
  const task = activeTasks[taskKey]

  useEffect(() => {
    let alive = true
    api.documents().then((rows) => {
      if (alive) { setItems(rows); setLoaded(true); setError('') }
    }).catch((e: unknown) => {
      if (alive) { setError(e instanceof Error ? e.message : '资料加载失败'); setLoaded(true) }
    })
    return () => { alive = false }
  }, [tick, revision])

  useEffect(() => {
    const current = ++requestNumber.current
    if (!query.trim()) { setHits([]); setSearching(false); return }
    setSearching(true)
    const timer = window.setTimeout(() => {
      api.searchDocuments(query.trim()).then((rows) => {
        if (current === requestNumber.current) { setHits(rows); setError('') }
      }).catch((e: unknown) => {
        if (current === requestNumber.current) setError(e instanceof Error ? e.message : '搜索失败')
      }).finally(() => { if (current === requestNumber.current) setSearching(false) })
    }, 250)
    return () => { window.clearTimeout(timer); requestNumber.current++ }
  }, [query, revision, tick])

  const submit = async () => {
    if (busy || task || !content.trim()) return
    setBusy(true)
    startTask(taskKey, '正在保存并整理资料')
    const body = { title: title.trim() || content.trim().slice(0, 24), content: content.trim(), opportunity_id: oppId || undefined }
    try {
      await api.createDocument({ ...body, kind: kind === 'auto' ? 'note' : kind, tags: kind === 'auto' ? [] : [DOCUMENT_LABEL[kind]] })
      setTitle('')
      setContent('')
      setRevision((n) => n + 1)
      if (kind === 'auto' || kind === 'debrief') {
        try {
          const dropBody = { ...body, kind: kind === 'debrief' ? 'debrief' as const : 'profile' as const }
          const key = crypto.randomUUID()
          const result = await api.drop(dropBody, key)
          setRetryDrop(null)
          if (result.deduplicated || result.status === 'done') finishTask(taskKey)
          onNotice('ok', '资料已保存，正在整理')
        } catch (e) {
          setRetryDrop({ body: { ...body, kind: kind === 'debrief' ? 'debrief' : 'profile' }, key: crypto.randomUUID() })
          finishTask(taskKey)
          onNotice('warn', `资料已保存，整理失败。${e instanceof Error ? e.message : '请稍后重试'}`)
        }
      } else {
        finishTask(taskKey)
        onNotice('ok', '资料已保存')
      }
      onChanged()
    } catch (e) {
      finishTask(taskKey)
      onNotice('error', e instanceof Error ? e.message : '资料保存失败')
    } finally { setBusy(false) }
  }

  const remove = async (id: string) => {
    if (deleting || !window.confirm('删除这份资料？')) return
    setDeleting(id)
    try {
      await api.deleteDocument(id)
      setItems((rows) => rows.filter((row) => row.id !== id))
      setHits((rows) => rows.filter((row) => row.id !== id))
      setRevision((n) => n + 1)
      onChanged()
      onNotice('ok', '资料已删除')
    } catch (e) { onNotice('error', e instanceof Error ? e.message : '删除失败') }
    finally { setDeleting(null) }
  }

  const searchingLibrary = !!query.trim()
  const rows = searchingLibrary ? hits : items
  const retryOrganize = async () => {
    if (!retryDrop || busy) return
    setBusy(true)
    try {
      await api.drop(retryDrop.body, retryDrop.key)
      setRetryDrop(null)
      onNotice('ok', '资料整理已重新提交')
      onChanged()
    } catch (e) { onNotice('error', e instanceof Error ? e.message : '整理重试失败') }
    finally { setBusy(false) }
  }
  return <div className="mx-auto w-full max-w-[920px] px-4 py-5 sm:px-7">
    <h1 className="mb-4 text-[18px] font-semibold">资料库</h1>
    {role === 'owner' && <form onSubmit={(e) => { e.preventDefault(); void submit() }} className="border border-line bg-panel p-3">
      <fieldset disabled={busy}>
        <textarea aria-label="快速记录或粘贴资料" placeholder="快速记录 / 粘贴资料" required rows={4} maxLength={kind === 'auto' || kind === 'debrief' ? 8000 : undefined}
          value={content} onChange={(e) => setContent(e.target.value)} className="block w-full resize-y bg-transparent text-[13px]" />
        <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-line pt-3">
          <input aria-label="资料标题" placeholder="标题（可选）" maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} className={`${FIELD} min-w-32 flex-1`} />
          <select aria-label="关联岗位" value={oppId} onChange={(e) => setOppId(e.target.value)} className={`${FIELD} max-w-full sm:max-w-60`}>
            <option value="">关联岗位（可选）</option>
            {opps.map((o) => <option key={o.id} value={o.entity_id}>{o.title}</option>)}
          </select>
          <select aria-label="资料标签" value={kind} onChange={(e) => setKind(e.target.value as DocumentKind | 'auto')} className={FIELD}>
            <option value="auto">自动整理</option>
            {Object.entries(DOCUMENT_LABEL).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
          <button disabled={busy || !!task || !content.trim()} className="rounded-[2px] bg-fg px-3 py-2 text-bg disabled:opacity-50">
            {task ? <TaskStatus task={task} /> : busy ? '保存中…' : '保存资料'}
          </button>
        </div>
      </fieldset>
    </form>}
    <div className="mt-5 flex flex-wrap items-center gap-2 border-b border-line pb-3">
      <label className="flex min-w-0 flex-1 items-center gap-2 border border-line bg-panel px-3">
        <Search className="size-3.5 text-mute" />
        <input aria-label="搜索资料" placeholder="搜索资料内容" value={query} onChange={(e) => setQuery(e.target.value)} className="h-10 min-w-0 w-full bg-transparent" />
      </label>
      <span className="text-[12px] text-dim">{!loaded && !searching ? '加载中…' : searching ? '搜索中…' : `${rows.length} 份`}</span>
    </div>
    {error && <p role="alert" className="py-3 text-danger">{error}</p>}
    {retryDrop && role === 'owner' && <button onClick={() => void retryOrganize()} disabled={busy} className="mt-3 text-[12px] text-accent underline disabled:opacity-50">重试整理</button>}
    {!loaded && <p className="py-4 text-dim">加载中…</p>}
    {loaded && !searching && rows.length === 0 && <p className="py-4 text-dim">{searchingLibrary ? '没有找到相关资料' : '暂无资料，粘贴内容即可保存。'}</p>}
    <ul className="divide-y divide-line">
      {rows.map((row) => {
        const metadata = items.find((item) => item.id === row.id)
        const linked = opps.find((opp) => opp.entity_id === metadata?.opportunity_id)
        return <li key={row.id} className="py-3">
          <div className="flex items-start gap-2">
            <Tag>{DOCUMENT_LABEL[row.kind] ?? '资料'}</Tag>
            <button type="button" onClick={() => setOpenId((cur) => cur === row.id ? null : row.id)} className="min-w-0 flex-1 text-left font-medium hover:underline">{row.title}</button>
            {role === 'owner' && <button aria-label={`删除资料 ${row.title}`} disabled={!!deleting} onClick={() => void remove(row.id)} className="p-1 text-mute hover:text-danger disabled:opacity-40"><Trash2 className="size-3.5" /></button>}
          </div>
          <p className={openId === row.id ? 'mt-1.5 whitespace-pre-wrap break-words text-[12.5px] leading-relaxed text-dim' : 'mt-1 line-clamp-2 whitespace-pre-wrap break-words text-[12.5px] text-dim'}>{'content' in row ? row.content : row.preview}</p>
          <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-mute">
            {metadata?.company && <span>{metadata.company}</span>}
            {linked && <span>{linked.title}</span>}
            {metadata && <><span>{metadata.segment_count} 个片段</span><time dateTime={metadata.created_at}>{stamp(metadata.created_at)}</time></>}
            {row.tags?.map((tag) => <Tag key={tag}>{tag}</Tag>)}
          </div>
        </li>
      })}
    </ul>
  </div>
}
