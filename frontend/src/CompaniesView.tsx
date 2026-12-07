/** 按公司展示岗位信息、沟通记录与外发消息回执。 */
import { useEffect, useMemo, useState } from 'react'
import { Building2, MapPin, MessageSquare, Send, Wallet, type LucideIcon } from 'lucide-react'
import { api } from './api'
import type { Company, Opportunity } from './types'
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
  opportunities: Opportunity[]
  timeline: Entry[]
}

function timeline(company: Company): CompanyAgg {
  const entries: Entry[] = [
    ...company.events.map((e): Entry => ({
      id: e.id, kind: 'interaction', title: EVENT_LABEL[e.type], body: digest(e.payload),
      time: e.created_at, note: '',
    })),
    ...company.outbox.map((o): Entry => ({
      id: o.id, kind: 'outbox', title: `出站 · ${o.lane === 'proactive' ? '主动' : '回复'} · ${o.action}`,
      body: digest(o.payload), note: outboxNote(o), status: o.status, time: o.created_at,
    })),
  ]
  return { name: company.company, opportunities: company.opportunities,
           timeline: entries.sort((a, b) => Date.parse(b.time) - Date.parse(a.time)) }
}

const ICON: Record<Entry['kind'], LucideIcon> = { interaction: MessageSquare, outbox: Send }
const TONE: Record<Entry['kind'], string> = { interaction: 'text-info', outbox: 'text-accent' }

export function CompaniesView({ tick }: { tick: number }) {
  const [items, setItems] = useState<Company[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    let alive = true
    api
      .companies()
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
  }, [tick])

  const companies = useMemo(() => items.map(timeline), [items])

  return (
    <div className="mx-auto flex w-full max-w-[860px] flex-col px-8 py-10">
      <header className="mb-8">
        <h1 className="text-[22px] font-semibold tracking-tight">公司时间线</h1>
        <p className="mt-1 text-dim">按公司聚合岗位、互动记录与出站回执。</p>
      </header>

      {!loaded ? null : error && companies.length === 0 ? (
        <div className="text-danger">{error}</div>
      ) : companies.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-line-strong px-6 py-20 text-center text-dim">
          暂无公司记录
          <div className="mt-1 text-[12px] text-mute">从顶部「初始化」开始</div>
        </div>
      ) : (
        <div className="flex flex-col gap-6">
          {companies.map((c) => (
            <CompanyCard key={c.name} c={c} />
          ))}
        </div>
      )}
    </div>
  )
}

function CompanyCard({ c }: { c: CompanyAgg }) {
  return (
    <article className="anim-rise overflow-hidden rounded-2xl border border-line bg-panel">
      <header className="flex items-center gap-2.5 border-b border-line px-5 py-3.5">
        <span className="grid size-7 place-items-center rounded-lg border border-line bg-raised">
          <Building2 className="size-3.5 text-dim" strokeWidth={1.8} />
        </span>
        <h2 className="text-[15px] font-semibold tracking-tight">{c.name}</h2>
        <Mono className="ml-auto text-mute">
          {c.opportunities.length} 岗位 · {c.timeline.length} 条记录
        </Mono>
      </header>

      {c.opportunities.length > 0 && (
        <ul className="divide-y divide-line border-b border-line">
          {c.opportunities.map((o) => (
            <li key={o.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-5 py-3 text-[13px]">
              <span className="font-medium">{o.title ?? '岗位'}</span>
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
                    {o.control === 'human' ? '人工接管' : 'Agent 托管'}
                  </Tag>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}

      <div className="px-5 py-4">
        {c.timeline.length === 0 ? (
          <div className="py-4 text-center text-mute">尚无互动</div>
        ) : (
          <ol className="relative flex flex-col gap-4 pl-7">
            <span className="absolute top-2 bottom-2 left-[9px] w-px bg-line-strong" />
            {c.timeline.map((e) => {
              const Icon = ICON[e.kind]
              return (
                <li key={`${e.kind}-${e.id}`} className="relative">
                  <span className="absolute top-0 -left-7 grid size-[19px] place-items-center rounded-full border border-line-strong bg-panel">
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
        )}
      </div>
    </article>
  )
}
