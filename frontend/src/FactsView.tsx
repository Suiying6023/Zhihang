import { useEffect, useState } from 'react'
import { api } from './api'
import type { Fact, GapCard, GapDecision, Notice, Role } from './types'
import { EvidenceContent, factLabel, hasEvidence } from './EvidenceContent'
import { Tag } from './ui'

const DECISIONS: { id: GapDecision; label: string }[] = [
  { id: 'approved', label: '开始补强' }, { id: 'parked', label: '稍后再说' }, { id: 'abandoned', label: '暂不补强' },
]

export function FactsView({ tick, onNotice, onChanged, role }: {
  tick: number
  onNotice: (tone: Notice['tone'], text: string) => void
  onChanged: () => void
  role: Role
}) {
  const [facts, setFacts] = useState<Fact[]>([])
  const [cards, setCards] = useState<GapCard[]>([])
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [adding, setAdding] = useState(false)

  useEffect(() => {
    let alive = true
    Promise.all([api.facts(), api.gapCards()]).then(([nextFacts, nextCards]) => {
      if (!alive) return
      setFacts(nextFacts.filter((fact) => fact.status === 'active' && ['profile', 'candidate-profile', 'personal', 'candidate', 'user', 'self', 'project'].includes(fact.subject) && hasEvidence(fact.value)))
      setCards(nextCards)
      setError('')
      setLoaded(true)
    }).catch((e: unknown) => { if (alive) { setError(e instanceof Error ? e.message : '加载失败'); setLoaded(true) } })
    return () => { alive = false }
  }, [tick])

  const add = async (form: HTMLFormElement) => {
    if (busy) return
    const data = new FormData(form)
    const predicate = String(data.get('predicate') ?? '').trim()
    const value = String(data.get('value') ?? '').trim()
    if (!predicate || !value) return
    setBusy(true)
    try {
      const fact = await api.addFact({ predicate, value })
      setFacts((current) => [fact, ...current.filter((entry) => entry.id !== fact.id)])
      form.reset()
      setAdding(false)
      onNotice('ok', '档案条目已新增，正在更新岗位匹配')
      onChanged()
    } catch (e) { onNotice('error', e instanceof Error ? e.message : '新增失败') }
    finally { setBusy(false) }
  }

  const remove = async (fact: Fact) => {
    if (busy || !window.confirm(`删除「${factLabel(fact.predicate)}」？`)) return
    setBusy(true)
    try {
      await api.deleteFact(fact.id)
      setFacts((current) => current.filter((entry) => entry.id !== fact.id))
      onNotice('ok', '档案条目已删除，正在更新岗位匹配')
      onChanged()
    } catch (e) { onNotice('error', e instanceof Error ? e.message : '删除失败') }
    finally { setBusy(false) }
  }

  const decide = async (card: GapCard, decision: GapDecision) => {
    if (busy) return
    setBusy(true)
    try {
      const updated = await api.decideGap(card.id, decision)
      setCards((current) => current.map((entry) => entry.id === updated.id ? updated : entry))
      onNotice('ok', '补强建议已更新')
      onChanged()
    } catch (e) { onNotice('error', e instanceof Error ? e.message : '保存失败') }
    finally { setBusy(false) }
  }

  return <div className="mx-auto w-full max-w-[920px] px-4 py-5 sm:px-7">
    <header className="mb-4 flex flex-wrap items-center gap-3 border-b border-line pb-3">
      <h1 className="text-[18px] font-semibold">个人档案</h1>
      <span className="text-[12px] text-dim">经历与求职偏好</span>
      {role === 'owner' && <button onClick={() => setAdding((value) => !value)} className="ml-auto min-h-10 rounded-[2px] border border-line-strong px-3 py-2 text-[12px]">{adding ? '取消' : '新增条目'}</button>}
    </header>
    {adding && <form onSubmit={(e) => { e.preventDefault(); void add(e.currentTarget) }} className="mb-4 flex flex-wrap gap-2 border border-line bg-panel p-3">
      <input name="predicate" required placeholder="条目名称，如期望城市" className="min-w-40 flex-1 rounded-[2px] border border-line bg-bg px-3 py-2" />
      <input name="value" required placeholder="内容" className="min-w-56 flex-[2] rounded-[2px] border border-line bg-bg px-3 py-2" />
      <button disabled={busy} className="rounded-[2px] bg-fg px-3 py-2 text-bg disabled:opacity-50">保存</button>
    </form>}
    {error && <p role="alert" className="mb-3 text-danger">{error}</p>}
    <ul className="divide-y divide-line border-y border-line">
      {facts.map((fact) => <li key={fact.id} className="flex items-start gap-3 py-3 sm:gap-4">
        <span className="w-28 shrink-0 break-words font-medium sm:w-36">{factLabel(fact.predicate)}</span>
        <div className="min-w-0 flex-1"><EvidenceContent value={fact.value} /></div>
        {role === 'owner' && <button disabled={busy} aria-label={`删除${factLabel(fact.predicate)}`} onClick={() => void remove(fact)} className="min-h-10 shrink-0 px-2 text-[12px] text-mute hover:text-danger disabled:opacity-40">删除</button>}
      </li>)}
      {loaded && facts.length === 0 && <li className="py-4 text-dim">添加求职偏好和经历，帮助岗位匹配。</li>}
    </ul>
    <section className="mt-6">
      <div className="mb-2 flex items-center gap-2"><h2 className="font-semibold">技能补强建议</h2><span className="text-[12px] text-dim">{loaded ? `${cards.length} 项` : '加载中…'}</span></div>
      {loaded && cards.length === 0 && <p className="py-2 text-[12px] text-dim">目前没有技能补强建议。</p>}
      <ul className="divide-y divide-line">
        {cards.map((card) => <li key={card.id} className="py-4">
          <div className="flex flex-wrap items-center gap-2"><h3 className="font-semibold">{card.display_name}</h3><Tag>{card.decision === 'pending' ? '待选择' : DECISIONS.find(({ id }) => id === card.decision)?.label}</Tag><span className="ml-auto text-[12px] text-dim">适用 {card.unlock_count} 个岗位</span></div>
          <p className="mt-1 text-[13px] text-dim">{card.intuition_plain}</p>
          {(card.gap_summary || card.action_plan.length > 0) && (
            <details className="mt-1.5 text-[12px] text-dim">
              <summary className="cursor-pointer hover:text-fg">查看具体说明与步骤（{card.action_plan.length} 步）</summary>
              {card.gap_summary && <p className="mt-1.5">{card.gap_summary}</p>}
              {card.action_plan.length > 0 && <ul className="mt-1 list-disc pl-5">{card.action_plan.map((action, i) => <li key={i}>{action}</li>)}</ul>}
            </details>
          )}
          {role === 'owner' && <div className="mt-3 flex flex-wrap gap-2">{DECISIONS.map(({ id, label }) => <button key={id} disabled={busy} aria-pressed={card.decision === id} onClick={() => void decide(card, id)} className={card.decision === id ? 'rounded-[2px] border border-fg bg-fg px-3 py-1.5 text-[12px] text-bg disabled:opacity-50' : 'rounded-[2px] border border-line-strong px-3 py-1.5 text-[12px] disabled:opacity-50'}>{label}</button>)}</div>}
        </li>)}
      </ul>
    </section>
  </div>
}
