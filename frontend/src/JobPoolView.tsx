/** 分页浏览职港岗位池，按需触发决策打标与跟进。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronLeft, ChevronRight, Loader2, MapPin, RotateCcw, Search, Settings2, Tag as TagIcon } from 'lucide-react'
import { api } from './api'
import { useProcessing } from './Processing'
import type { Notice, OpportunityPoolBucket, OpportunityPoolItem, OpportunityPoolSort, Role, ScreeningRules } from './types'
import { Mono, STAGE_LABEL, Tag, cn, stamp } from './ui'

const PAGE_SIZE = 30
const BUCKETS: [OpportunityPoolBucket, string][] = [
  ['all', '全部'],
  ['passed', '已过筛'],
  ['labelled', '已打标'],
  ['unlabelled', '未打标'],
  ['following', '跟进中'],
]
const P9_LABEL: Record<string, string> = {
  role: '岗位方向', primary: '核心职责', direction: '岗位方向', job_direction: '岗位方向',
  fresh_grad: '应届', fresh_graduate: '应届', education: '学历', degree: '学历',
  schedule: '作息', work_schedule: '作息', overtime: '加班',
  labor_relation: '用工性质', employment_type: '用工性质', employment: '用工性质',
}
const P9_VALUE: Record<string, string> = {
  ai_app: 'AI 应用', backend: '后端', algorithm: '算法', data: '数据', frontend: '前端', other: '其他',
  development: '研发', research: '研究', testing: '测试', operations: '运维', product: '产品',
  accept: '接受', reject: '拒收', unstated: '未说明', unclear: '待确认',
  bachelor: '本科', master: '硕士', phd: '博士', college: '大专', unlimited: '不限',
  two_days_off: '双休', single_rest: '单休', alternating: '大小周',
  minimal: '少加班', anti_heavy: '不提倡加班', normal: '常规', heavy: '重度加班',
  direct: '直招', outsourced: '外包', dispatched: '劳务派遣',
}
type BooleanRuleKey =
  | 'exclude_blocked_companies' | 'exclude_huawei_od' | 'require_open_job' | 'check_active_days'
  | 'exclude_intern_daily' | 'require_complete_body' | 'require_p9_labels' | 'exclude_parttime'
  | 'exclude_outsourced' | 'exclude_onsite' | 'exclude_non_double_rest' | 'exclude_heavy_overtime'
  | 'exclude_reject_fresh_grad' | 'exclude_grad_year_mismatch' | 'exclude_master_phd'
  | 'exclude_tier_one_school' | 'penalize_micro_startup' | 'penalize_multi_role' | 'prefer_coastal'
const RULE_GROUPS: { title: string; items: [BooleanRuleKey, string][] }[] = [
  { title: '基础过滤', items: [
    ['exclude_blocked_companies', '公司屏蔽名录 / 外包黑名单'], ['exclude_huawei_od', '排除华为 OD'], ['require_open_job', '仅看在招有效岗'],
    ['check_active_days', '限制招聘方活跃天数'], ['exclude_intern_daily', '排除实习与日薪'], ['require_complete_body', '要求正文完整'],
  ] },
  { title: '决策模型红线', items: [
    ['require_p9_labels', '要求已完成决策打标'], ['exclude_parttime', '排除兼职 / 项目合作'], ['exclude_outsourced', '排除外包 / 劳务派遣'],
    ['exclude_onsite', '排除长期驻场'], ['exclude_non_double_rest', '排除单休 / 大小周'], ['exclude_heavy_overtime', '排除重度加班'],
    ['exclude_reject_fresh_grad', '排除拒收应届生'], ['exclude_grad_year_mismatch', '排除毕业届别不符'], ['exclude_master_phd', '排除要求硕博'],
    ['exclude_tier_one_school', '排除名校硬门槛'],
  ] },
  { title: '打分加减分', items: [
    ['penalize_micro_startup', '小微初创扣分'], ['penalize_multi_role', '职责混乱 / 身兼多职扣分'], ['prefer_coastal', '沿海城市同分优先'],
  ] },
]

interface Props {
  canSync: boolean
  role: Role
  onNotice: (tone: Notice['tone'], text: string) => void
  onOpenTicket: (id: string) => void
  onChanged: () => void
}

export function JobPoolView({ canSync, role, onNotice, onOpenTicket, onChanged }: Props) {
  const [query, setQuery] = useState('')
  const [appliedQuery, setAppliedQuery] = useState('')
  const [bucket, setBucket] = useState<OpportunityPoolBucket>('all')
  const [sort, setSort] = useState<OpportunityPoolSort>('score')
  const [page, setPage] = useState(1)
  const [items, setItems] = useState<OpportunityPoolItem[]>([])
  const [counts, setCounts] = useState({ all: 0, passed: 0, labelled: 0, unlabelled: 0, following: 0 })
  const [total, setTotal] = useState(0)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const revision = useRef(0)
  const { activeTasks, startTask, finishTask } = useProcessing()
  const syncTask = activeTasks['jobharbor-sync']
  const rulesTask = activeTasks['screening-rules']
  const [rulesOpen, setRulesOpen] = useState(false)
  const [rules, setRules] = useState<ScreeningRules | null>(null)
  const [draftRules, setDraftRules] = useState<ScreeningRules | null>(null)
  const [rulesLoading, setRulesLoading] = useState(false)
  const [rulesError, setRulesError] = useState<string | null>(null)

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setAppliedQuery(query.trim())
      setPage(1)
    }, 250)
    return () => window.clearTimeout(timer)
  }, [query])

  const load = useCallback(async () => {
    const current = ++revision.current
    setLoaded(false)
    try {
      const result = await api.opportunities({ page, page_size: PAGE_SIZE, q: appliedQuery, bucket, sort })
      if (current !== revision.current) return
      setItems(result.items)
      setCounts(result.counts)
      setTotal(result.total)
      setError(null)
    } catch (e: unknown) {
      if (current !== revision.current) return
      setError(e instanceof Error ? e.message.slice(0, 160) : '岗位池加载失败')
    } finally {
      if (current === revision.current) setLoaded(true)
    }
  }, [appliedQuery, bucket, page, sort])

  useEffect(() => { void load() }, [load])

  const fetchRules = async () => {
    setRulesLoading(true)
    try {
      const current = await api.screeningRules()
      setRules(current)
      setDraftRules(current)
      setRulesError(null)
    } catch (e: unknown) {
      setRulesError(e instanceof Error ? e.message : '筛选规则加载失败')
    } finally {
      setRulesLoading(false)
    }
  }

  const toggleRules = () => {
    const next = !rulesOpen
    setRulesOpen(next)
    if (next && !rules && !rulesLoading) void fetchRules()
  }

  const setBooleanRule = (key: BooleanRuleKey, value: boolean) => {
    setDraftRules((current) => current && ({ ...current, [key]: value }))
  }

  const applyRules = async () => {
    if (rulesTask || !rules || !draftRules) return
    startTask('screening-rules', '正在应用筛选规则并重算')
    try {
      const result = await api.updateScreeningRules(draftRules)
      setRules(result.rules)
      setDraftRules(result.rules)
      await load()
      onChanged()
      onNotice('ok', `重算完成，当前 ${result.passed_count.toLocaleString('zh-CN')} 个岗位过筛（${result.duration_ms} ms）`)
    } catch (e: unknown) {
      onNotice('error', e instanceof Error ? e.message : '筛选规则应用失败')
    } finally {
      finishTask('screening-rules')
    }
  }

  const discardRuleChanges = () => setDraftRules(rules)

  const label = async (item: OpportunityPoolItem) => {
    const taskId = `opportunity:${item.id}`
    if (activeTasks[taskId]) return
    startTask(taskId, `正在为「${item.title}」打标`)
    try {
      await api.labelOpportunity(item.id)
      onNotice('ok', '岗位已完成决策打标')
      await load()
      onChanged()
    } catch (e: unknown) {
      onNotice('error', e instanceof Error ? e.message : '打标失败')
    } finally {
      finishTask(taskId)
    }
  }

  const follow = async (item: OpportunityPoolItem) => {
    if (item.ticket_id) {
      onOpenTicket(item.ticket_id)
      return
    }
    const taskId = `opportunity:${item.id}`
    if (activeTasks[taskId]) return
    startTask(taskId, `正在创建「${item.title}」跟进`)
    try {
      const ticket = await api.followOpportunity(item.id)
      onNotice('ok', '已加入跟进')
      onChanged()
      onOpenTicket(ticket.id)
      await load()
    } catch (e: unknown) {
      onNotice('error', e instanceof Error ? e.message : '跟进失败')
    } finally {
      finishTask(taskId)
    }
  }

  const sync = async () => {
    if (syncTask) return
    startTask('jobharbor-sync', '正在同步职港岗位池')
    try {
      const result = await api.syncJobharbor()
      onNotice('ok', `同步完成，导入 ${result.imported} 条，更新 ${result.updated} 条`)
      await load()
      onChanged()
    } catch (e: unknown) {
      onNotice('error', e instanceof Error ? e.message : '同步失败')
    } finally {
      finishTask('jobharbor-sync')
    }
  }

  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const start = total === 0 ? 0 : (page - 1) * PAGE_SIZE + 1
  const end = Math.min(page * PAGE_SIZE, total)

  return (
    <div className="mx-auto flex min-h-full w-full max-w-[1280px] flex-col px-4 py-4 sm:px-6">
      <header className="border-b border-line pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-[16px] font-semibold tracking-tight">职港岗位池</h2>
            <p className="mt-0.5 text-[11.5px] text-dim">按需决策打标，展示当前筛选前 30 条</p>
          </div>
        </div>
      </header>

      <div className="flex flex-wrap items-center gap-2 border-b border-line py-3">
        <label className="flex min-w-48 flex-1 items-center gap-2 rounded-[2px] border border-line bg-panel px-2.5">
          <Search className="size-3.5 shrink-0 text-mute" />
          <input
            aria-label="搜索岗位、公司或城市"
            placeholder="岗位 / 公司 / 城市"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="h-9 min-w-0 flex-1 bg-transparent text-[12.5px] placeholder:text-mute"
          />
        </label>
        <div className="flex flex-wrap gap-1 text-[11.5px]">
          {BUCKETS.map(([id, text]) => (
            <button
              key={id}
              aria-pressed={bucket === id}
              onClick={() => { setBucket(id); setPage(1) }}
              className={cn('min-h-9 rounded-[2px] border px-2 py-1.5', bucket === id ? 'border-line-strong bg-raised font-medium' : 'border-transparent text-dim hover:text-fg')}
            >
              {text} {counts[id]}
            </button>
          ))}
        </div>
        <label className="relative flex items-center rounded-[2px] border border-line bg-panel">
          <select value={sort} onChange={(e) => { setSort(e.target.value as OpportunityPoolSort); setPage(1) }} className="h-8 appearance-none bg-transparent px-2.5 pr-7 text-[12px]">
            <option value="score">按评分</option>
            <option value="salary">按薪资</option>
            <option value="recent">最近更新</option>
          </select>
          <ChevronDown className="pointer-events-none absolute right-2 size-3.5 text-mute" />
        </label>
        <button onClick={toggleRules} aria-expanded={rulesOpen} className={cn('inline-flex h-8 shrink-0 items-center gap-1.5 rounded-[2px] border px-2.5 text-[12px]', rulesOpen ? 'border-line-strong bg-raised font-medium' : 'border-line text-dim')}>
          <Settings2 className="size-3.5" />筛选规则
        </button>
      </div>

      {rulesOpen && <section className="border-b border-line bg-panel py-3">
        {rulesLoading ? <div className="flex items-center gap-2 px-1 py-5 text-[12px] text-mute"><Loader2 className="size-3.5 animate-spin" />加载筛选规则…</div> : rulesError ? (
          <div className="flex items-center gap-3 px-1 py-3 text-[12px]"><span className="text-danger">{rulesError}</span><button onClick={() => void fetchRules()} className="text-dim underline">重试</button></div>
        ) : rules && <>
          <div className="grid gap-4 md:grid-cols-3">
            {RULE_GROUPS.map((group) => <div key={group.title}>
              <h3 className="mb-2 text-[11.5px] font-medium text-fg">{group.title}</h3>
              <div className="space-y-1.5">
                {group.items.map(([key, label]) => <RuleToggle key={key} label={label} checked={draftRules?.[key] ?? rules[key]} onChange={(value) => setBooleanRule(key, value)} />)}
              </div>
              {group.title === '基础过滤' && <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-dim">
                <label className="inline-flex items-center gap-1.5">最低月薪 (K)<input aria-label="最低月薪 K" type="number" min="0" step="1" value={draftRules?.min_salary_k ?? rules.min_salary_k} onChange={(e) => setDraftRules((current) => current && ({ ...current, min_salary_k: Math.max(0, Number(e.target.value) || 0) }))} className="h-7 w-16 rounded-[2px] border border-line bg-bg px-1.5 text-fg" /></label>
                <label className="inline-flex items-center gap-1.5">活跃天数上限<input aria-label="活跃天数上限" type="number" min="1" step="1" value={draftRules?.max_active_days ?? rules.max_active_days} onChange={(e) => setDraftRules((current) => current && ({ ...current, max_active_days: Math.max(1, Number(e.target.value) || 1) }))} className="h-7 w-16 rounded-[2px] border border-line bg-bg px-1.5 text-fg" /></label>
              </div>}
            </div>)}
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-3">
            {role === 'owner' && <><button onClick={() => void applyRules()} disabled={Boolean(rulesTask)} className="inline-flex items-center gap-1.5 rounded-[2px] bg-fg px-3 py-1.5 text-[12px] font-medium text-bg disabled:opacity-50">{rulesTask && <Loader2 className="size-3.5 animate-spin" />}应用并重算</button>
            <button onClick={discardRuleChanges} disabled={Boolean(rulesTask)} className="inline-flex items-center gap-1.5 rounded-[2px] border border-line px-2.5 py-1.5 text-[12px] text-dim disabled:opacity-50"><RotateCcw className="size-3.5" />撤销修改</button></>}
            {canSync && <button onClick={() => void sync()} disabled={Boolean(syncTask)} className="ml-auto text-[11.5px] text-mute underline decoration-line-strong underline-offset-2 disabled:opacity-50">{syncTask ? '同步中…' : '同步职港'}</button>}
          </div>
        </>}
      </section>}

      {error && <p role="alert" className="border-b border-line py-2 text-[12px] text-danger">{error}</p>}
      <div className="min-h-0 min-w-0 flex-1 overflow-x-auto">
        <table className="w-full min-w-[780px] table-fixed text-left text-[12px]">
          <colgroup><col className="w-[30%]" /><col className="w-[18%]" /><col className="w-[18%]" /><col className="w-[18%]" /><col className="w-[16%]" /></colgroup>
          <thead className="border-b border-line text-[11px] text-mute">
            <tr><th className="px-2 py-2 font-normal">岗位与公司</th><th className="px-2 py-2 font-normal">城市与薪资</th><th className="px-2 py-2 font-normal">决策打标</th><th className="px-2 py-2 font-normal">评分 / 状态</th><th className="px-2 py-2 font-normal">操作</th></tr>
          </thead>
          <tbody className="divide-y divide-line">
            {loaded && items.length === 0 ? (
              <tr><td colSpan={5} className="px-2 py-12 text-center text-dim">当前筛选下没有岗位</td></tr>
            ) : items.map((item) => {
              const task = activeTasks[`opportunity:${item.id}`]
              return <PoolRow key={item.id} item={item} busy={Boolean(task)} onLabel={() => void label(item)} onFollow={() => void follow(item)} />
            })}
          </tbody>
        </table>
        {!loaded && <div className="py-12 text-center text-[12px] text-mute">加载中…</div>}
      </div>

      <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3 text-[12px] text-dim">
        <Mono>第 {page} / {pageCount} 页 · 共 {total.toLocaleString('zh-CN')} 条{total > 0 ? ` · ${start}-${end}` : ''}</Mono>
        <div className="flex gap-1.5">
          <button disabled={page <= 1} onClick={() => setPage((n) => Math.max(1, n - 1))} className="inline-flex items-center gap-1 rounded-[2px] border border-line px-2 py-1 disabled:opacity-40"><ChevronLeft className="size-3.5" />上一页</button>
          <button disabled={page >= pageCount} onClick={() => setPage((n) => Math.min(pageCount, n + 1))} className="inline-flex items-center gap-1 rounded-[2px] border border-line px-2 py-1 disabled:opacity-40">下一页<ChevronRight className="size-3.5" /></button>
        </div>
      </footer>
    </div>
  )
}

function RuleToggle({ label, checked, onChange }: { label: string; checked: boolean; onChange: (value: boolean) => void }) {
  return <label className="flex cursor-pointer items-center gap-2 text-[11.5px] text-dim">
    <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="size-3.5 accent-accent" />
    <span>{label}</span>
  </label>
}

function PoolRow({ item, busy, onLabel, onFollow }: { item: OpportunityPoolItem; busy: boolean; onLabel: () => void; onFollow: () => void }) {
  const [expanded, setExpanded] = useState(false)
  const passedReason = item.stage_a_reasons[0]
  const summary = Object.entries(item.p9_summary)
  return <>
    <tr
      className="cursor-pointer align-top hover:bg-raised/40"
      onClick={() => setExpanded((value) => !value)}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setExpanded((value) => !value) } }}
      tabIndex={0}
    >
      <td className="px-2 py-2"><div className="truncate font-medium" title={item.title}>{item.title}</div><div className="mt-0.5 truncate text-[11px] text-dim" title={item.company}>{item.company}</div></td>
      <td className="px-2 py-2"><div className="flex items-center gap-1 truncate"><MapPin className="size-3 shrink-0 text-mute" />{item.city || '—'}</div><div className="mt-0.5 truncate text-[11px] text-dim">{item.salary_text || '薪资待定'}</div></td>
      <td className="px-2 py-2">{item.has_p9 ? <Tag className="bg-accent-soft text-accent"><TagIcon className="size-3" />已打标</Tag> : <Tag>未打标</Tag>}</td>
      <td className="px-2 py-2">{item.stage_a_passed === true ? <span className="font-mono font-semibold text-accent">{item.rank_score} 分 · {STAGE_LABEL[item.stage] ?? item.stage}</span> : item.stage_a_passed === false ? <span className="truncate text-dim" title={passedReason}>{passedReason || '未过筛'}</span> : <span className="text-mute">未评估</span>}</td>
      <td className="px-2 py-2" onClick={(e) => e.stopPropagation()}><div className="flex flex-wrap gap-1.5">{!item.has_p9 && <button disabled={busy} onClick={onLabel} className="rounded-[2px] border border-line-strong px-2 py-1 text-[11px] disabled:opacity-45">{busy ? '处理中…' : '打标'}</button>}<button disabled={busy || !!item.ticket_id} onClick={onFollow} className="rounded-[2px] border border-accent/50 px-2 py-1 text-[11px] text-accent disabled:opacity-45">{item.ticket_id ? '已跟进' : busy ? '处理中…' : '跟进'}</button></div></td>
    </tr>
    {expanded && <tr className="bg-raised/30"><td colSpan={5} className="px-3 py-2.5"><div className="grid gap-2 text-[11.5px] text-dim md:grid-cols-[minmax(0,1fr)_minmax(240px,0.7fr)]"><div><div className="mb-1 font-medium text-fg">岗位摘要</div><p className="break-words whitespace-pre-wrap leading-relaxed">{item.jd_preview || '暂无岗位摘要'}</p>{item.stage_a_reasons.length > 0 && <p className="mt-1.5"><span className="text-fg">初筛原因</span> · {item.stage_a_reasons.join('；')}</p>}</div><div>{summary.length > 0 && <><div className="mb-1 font-medium text-fg">决策标签</div><div className="flex flex-wrap gap-1.5">{summary.map(([key, value]) => <Tag key={key} title={key} className="bg-panel">{P9_LABEL[key] ?? key} {P9_VALUE[value] ?? value}</Tag>)}</div></>}{(item.risk_flags.length > 0 || item.gap_tags.length > 0) && <div className="mt-2 flex flex-wrap gap-1.5">{item.risk_flags.map((flag) => <Tag key={flag} className="bg-danger-soft text-danger">风险 · {flag}</Tag>)}{item.gap_tags.map((gap) => <Tag key={gap} className="bg-warn-soft text-warn">待补 · {gap}</Tag>)}</div>}<div className="mt-2 text-[11px] text-mute">更新于 {stamp(item.updated_at)}</div></div></div></td></tr>}
  </>
}
