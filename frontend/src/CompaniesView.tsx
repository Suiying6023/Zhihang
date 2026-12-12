/** 按公司展示岗位信息、沟通记录与外发消息回执。 */
import { useEffect, useMemo, useState } from 'react'
import { Building2, MapPin, MessageSquare, Search, Send, Wallet, type LucideIcon } from 'lucide-react'
import { api } from './api'
import type { Company, CompanyFilter, Opportunity, TicketSummary } from './types'
import { EVENT_LABEL, STAGE_LABEL, OutboxBadge, Mono, Tag, cn, digest, outboxNote, stamp } from './ui'

interface Entry {
  id: string
  kind: 'interaction' | 'outbox'
  title: string
  body: string
  note: string
  status?: string
  time: string
}

interface CompanyAgg {
  name: string
  organization: Company['organization']
  opportunities: Opportunity[]
  timeline: Entry[]
  hasInteraction: boolean
}

function timeline(company: Company): CompanyAgg {
  const entries: Entry[] = [
    ...company.events
      .filter((e) => e.type !== 'job_ingested')
      .map((e): Entry => ({
        id: e.id, kind: 'interaction', title: EVENT_LABEL[e.type], body: digest(e.payload),
        time: e.created_at, note: '',
      })),
    ...company.outbox.map((o): Entry => ({
      id: o.id, kind: 'outbox', title: `外发 · ${o.lane === 'proactive' ? '主动' : '回复'}`,
      body: digest(o.payload), note: outboxNote(o), status: o.status, time: o.created_at,
    })),
  ]
  return { name: company.company, organization: company.organization, opportunities: company.opportunities,
           hasInteraction: company.outbox.length > 0 || company.events.some((e) => e.type === 'hr_message' || e.type === 'interview_feedback'),
           timeline: entries.sort((a, b) => Date.parse(b.time) - Date.parse(a.time)) }
}

const ICON: Record<Entry['kind'], LucideIcon> = { interaction: MessageSquare, outbox: Send }
const TONE: Record<Entry['kind'], string> = { interaction: 'text-info', outbox: 'text-accent' }

export function CompaniesView({ tick, tickets = [], onOpenTicket }: { tick: number; tickets?: TicketSummary[]; onOpenTicket?: (id: string) => void }) {
  const [items, setItems] = useState<Company[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [query, setQuery] = useState('')
  const [appliedQuery, setAppliedQuery] = useState('')
  const [filter, setFilter] = useState('全部')
  const serverFilter: CompanyFilter = filter === '通过初筛' ? 'passed' : filter === '有互动' ? 'interaction' : filter === '已屏蔽' ? 'blocked' : 'all'

  useEffect(() => {
    const timer = window.setTimeout(() => setAppliedQuery(query.trim()), 250)
    return () => window.clearTimeout(timer)
  }, [query])

  useEffect(() => {
    let alive = true
    api
      .companies({ q: appliedQuery, filter: serverFilter, limit: 60 })
      .then((r) => {
        if (!alive) return
        setItems(r)
        setError(null)
        setLoaded(true)
      })
      .catch((e: unknown) => {
        if (!alive) return
        setError(e instanceof Error ? e.message.slice(0, 140) : '加载失败')
        setLoaded(true)
      })
    return () => {
      alive = false
    }
  }, [appliedQuery, serverFilter, tick])

  const companies = useMemo(() => items.map(timeline), [items])
  const ticketByOpp = useMemo(() => new Map(
    tickets.filter((t) => t.kind === 'opportunity').map((t) => [t.entity_id, t.id]),
  ), [tickets])
  const visible = companies

  return (
    <div className="mx-auto flex w-full max-w-[900px] flex-col px-4 py-5 sm:px-7 sm:py-7">
      <header className="mb-4 border-b border-line pb-3">
        <h1 className="text-[18px] font-semibold tracking-tight">公司</h1>
        <p className="mt-0.5 text-[12px] text-dim">按公司聚合岗位与真实沟通记录，点击岗位名可直达详情。</p>
      </header>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <label className="flex min-w-48 flex-1 items-center gap-2 rounded-[2px] border border-line bg-panel px-3">
          <Search className="size-3.5 text-dim" />
          <input aria-label="搜索公司、岗位或城市" placeholder="公司 / 岗位 / 城市" value={query}
            onChange={(e) => setQuery(e.target.value)} className="h-9 min-w-0 flex-1 bg-transparent" />
        </label>
        {['全部', '通过初筛', '有互动', '已屏蔽'].map((label) => <button key={label} aria-pressed={filter === label}
          onClick={() => setFilter(label)} className={cn('min-h-10 rounded-[2px] border px-3 py-2', filter === label ? 'border-line-strong bg-raised' : 'border-line text-dim')}>{label}</button>)}
        <span className="text-[12px] text-dim">{loaded ? `当前展示前 60 家匹配结果 · ${visible.length} 家` : '加载中…'}</span>
      </div>
      {error && companies.length > 0 && <p role="alert" className="mb-3 text-danger">{error}</p>}

      {!loaded ? null : error && companies.length === 0 ? (
        <div className="text-danger">{error}</div>
      ) : companies.length === 0 ? (
        <div className="rounded-[2px] border border-dashed border-line-strong px-6 py-20 text-center text-dim">
          暂无公司记录
          <div className="mt-1 text-[12px] text-dim">可在资料库录入工商信息并关联公司。</div>
        </div>
      ) : visible.length === 0 ? <p className="py-10 text-center text-dim">没有符合条件的公司</p> : (
        <div className="flex flex-col gap-3">
          {visible.map((c) => (
            <CompanyCard key={c.name} c={c} ticketByOpp={ticketByOpp} onOpenTicket={onOpenTicket} />
          ))}
        </div>
      )}
    </div>
  )
}

const RELATION_LABEL: Record<string, string> = {
  direct: '直招', direct_hire: '直招', outsource: '外包', outsourcing: '外包', agency: '中介', unknown: '待核实',
}

function CompanyCard({ c, ticketByOpp, onOpenTicket }: { c: CompanyAgg; ticketByOpp: Map<string, string>; onOpenTicket?: (id: string) => void }) {
  const org = c.organization
  return (
    <article className=" overflow-hidden rounded-[2px] border border-line bg-panel">
      <header className="flex min-w-0 flex-wrap items-center gap-2.5 border-b border-line px-4 py-3.5 sm:px-5">
        <span className="grid size-7 place-items-center rounded-[2px] border border-line bg-raised">
          <Building2 className="size-3.5 text-dim" strokeWidth={1.8} />
        </span>
        <h2 className="min-w-0 break-words text-[15px] font-semibold tracking-tight">{c.name}</h2>
        <Mono className="ml-auto text-mute">
          {c.opportunities.length} 岗位 · {c.timeline.length} 条记录
        </Mono>
      </header>

      {org && <div aria-label="工商摘要" className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-line px-5 py-3 text-[12px] text-dim empty:hidden">
        {org.founded_date && <span>成立时间 {org.founded_date}</span>}
        {org.registered_capital_wan != null && <span>注册资本 {org.registered_capital_wan.toLocaleString('zh-CN')} 万元</span>}
        {org.company_size && <span>规模 {org.company_size}</span>}
        {org.relation_type && <Tag>{RELATION_LABEL[org.relation_type] ?? org.relation_type}</Tag>}
        {org.is_blocked === true && <Tag className="border-danger/40 text-danger">
          已屏蔽
        </Tag>}
        {org.is_blocked === true && org.block_reason && <span className="text-danger">{org.block_reason}</span>}
      </div>}
      {c.opportunities.length > 0 && (
        <ul className="divide-y divide-line border-b border-line">
          {c.opportunities.map((o) => (
            <li key={o.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 text-[13px] sm:px-5">
              {ticketByOpp.has(o.id) && onOpenTicket ? (
                <button onClick={() => onOpenTicket(ticketByOpp.get(o.id)!)} className="text-left font-medium hover:underline">
                  {o.title ?? '岗位'}
                </button>
              ) : (
                <span className="font-medium">{o.title ?? '岗位'}</span>
              )}
              {o.city && (
                <span className="inline-flex items-center gap-1.5 text-dim">
                  <MapPin className="size-3.5 text-mute" />
                  {o.city}
                </span>
              )}
              {o.salary_text && (
                <span className="inline-flex items-center gap-1.5 text-dim">
                  <Wallet className="size-3.5 text-mute" />
                  {o.salary_text}
                </span>
              )}
              <span className="ml-auto flex items-center gap-1.5">
                {o.stage && <Tag>{STAGE_LABEL[o.stage] ?? o.stage}</Tag>}
                {o.control && (
                  <Tag className={o.control === 'human' ? 'border-warn/40 text-warn' : 'text-accent'}>
                    {o.control === 'human' ? '人工接管' : '自动处理'}
                  </Tag>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}

      {c.timeline.length > 0 && <div className="px-5 py-3.5">
          <ol className="relative flex flex-col gap-3 pl-7">
            <span className="absolute top-2 bottom-2 left-[9px] w-px bg-line-strong" />
            {c.timeline.map((e) => {
              const Icon = ICON[e.kind]
              return (
                <li key={`${e.kind}-${e.id}`} className="relative">
                  <span className="absolute top-0 -left-7 grid size-[19px] place-items-center rounded-[2px] border border-line-strong bg-panel">
                    <Icon className={cn('size-2.5', TONE[e.kind])} strokeWidth={2.2} />
                  </span>
                  <div className="flex items-center gap-2">
                    <span className="text-[12.5px] font-medium">{e.title}</span>
                    {e.status && <OutboxBadge s={e.status} />}
                    <Mono className="ml-auto shrink-0 text-mute">
                      {e.time ? stamp(e.time) : '—'}
                    </Mono>
                  </div>
                  {e.body && <p className="mt-1 text-[13px] leading-relaxed text-dim">{e.body}</p>}
                  {e.note && <p className="mt-0.5 text-[11.5px] text-mute">{e.note}</p>}
                </li>
              )
            })}
          </ol>
      </div>}
    </article>
  )
}
