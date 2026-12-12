/** 将准备包、事实与日程按业务含义呈现，默认折叠长明细减少阅读负担。 */
import type { Evidence, EvidenceValue, PrepFocusPoint } from './types'
import { Tag, stamp } from './ui'

export const SOURCE_LABEL: Record<string, string> = {
  self_stated: '个人资料', jd_text: '岗位原文', hr_said: 'HR 提供',
  user_judgment: '个人备注', verified_evidence: '资料记录',
  jd: '岗位描述', profile: '个人履历', debrief: '面试复盘', interview_exp: '面经',
  company_reg: '工商信息', audio_transcript: '录音转写', note: '笔记', fact: '事实记录',
}

const FIELD_LABEL: Record<string, string> = {
  opportunity: '岗位', company: '公司', dossier_notes: '岗位档案', requirements: '岗位要求对照',
  practice_questions: '面试练习', personal_facts: '个人档案依据', company_facts: '公司信息',
  company_checks: '公司核对点', to_confirm: '待确认事项', interview: '面试安排', sources: '引用材料',
  gap_tags: '待补技能', requirement: '岗位要求', exercise: '练习方式', material: '参考材料',
  record: '工商记录', question: '核对问题', round_label: '面试轮次', scheduled_at: '约定时间',
  source: '来源', source_kind: '来源类型', source_type: '来源类型', source_title: '来源标题',
  title: '标题', name: '名称', kind: '资料类型', content: '内容', text: '原文', summary: '摘要',
  predicate: '条目', value: '内容', subject: '关联对象', skills: '相关技能',
  category: '类别', label: '项目', status: '状态', reason: '原因', note: '说明',
  confidence: '可信度', source_label: '来源', source_name: '来源', message: '说明',
  evidence: '依据', match: '对照', gap: '缺口', available: '时间可用', date_hint: '查询时间',
  interviews: '已有面试', has_conflict: '有日程冲突', conflict: '冲突', conflicts: '冲突记录',
  start_at: '开始时间', end_at: '结束时间', fact: '事实', key: '条目',
}

const VALUE_LABEL: Record<string, string> = {
  ...SOURCE_LABEL,
  availability: '到岗时间', education: '教育经历', experience: '工作经历', projects: '项目经历',
  skills: '技能', location: '所在城市', salary: '薪资期望',
  profile: '个人档案', 'candidate-profile': '个人档案', personal: '个人档案',
  candidate: '个人档案', user: '个人档案', self: '个人档案', project: '项目经历',
  conflict: '有冲突', clear: '无冲突', no_conflict: '无冲突', unknown: '待确认',
  unchecked: '尚未核对', not_scheduled: '尚未约定', scheduled: '已约定',
  active: '有效', superseded: '已替换', cancelled: '已取消', completed: '已完成',
}

export function hasEvidence(value: EvidenceValue | undefined): boolean {
  if (value == null) return false
  if (typeof value === 'string') return value.trim().length > 0
  if (Array.isArray(value)) return value.some(hasEvidence)
  if (typeof value === 'object') return Object.values(value).some(hasEvidence)
  return true
}

export function factLabel(predicate: string) {
  return VALUE_LABEL[predicate] ?? (/^[\w.-]+$/.test(predicate) ? '条目' : predicate)
}

function recordOf(value: EvidenceValue | undefined): Record<string, EvidenceValue> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : {}
}

function itemCount(value: EvidenceValue | undefined): number {
  if (Array.isArray(value)) return value.filter(hasEvidence).length
  return hasEvidence(value) ? 1 : 0
}

export function EvidenceContent({ value, field }: { value: EvidenceValue; field?: string }) {
  if (!hasEvidence(value)) return null
  if (Array.isArray(value)) return <ul className="space-y-1.5">
    {value.filter(hasEvidence).map((entry, i) => <li key={i} className="border-l border-line-strong pl-2.5 text-[12.5px]">
      <EvidenceContent value={entry} field={field} />
    </li>)}
  </ul>
  if (typeof value === 'object' && value !== null) return <div className="space-y-1.5">
    {Object.entries(value).filter(([key, entry]) => FIELD_LABEL[key] && hasEvidence(entry)).map(([key, entry]) =>
      <div key={key} className="text-[12.5px]">
        <span className="mr-2 text-[11.5px] font-medium text-dim">{FIELD_LABEL[key]}</span>
        <EvidenceContent value={entry} field={key} />
      </div>)}
  </div>
  if (typeof value === 'boolean') return <span>{value ? '是' : '否'}</span>
  if (typeof value === 'string') {
    if (field === 'predicate') return <span>{factLabel(value)}</span>
    if (field === 'scheduled_at' || field === 'start_at' || field === 'end_at') return <time dateTime={value}>{stamp(value)}</time>
    if (field && ['source_kind', 'source_type', 'kind', 'status', 'subject'].includes(field)) {
      return <span>{VALUE_LABEL[value] ?? (/[\u4e00-\u9fff]/.test(value) ? value : '待核实')}</span>
    }
  }
  return <span className="whitespace-pre-wrap break-words">{value}</span>
}

export function FactList({ value }: { value: EvidenceValue }) {
  if (!Array.isArray(value)) return <EvidenceContent value={value} />
  const facts = value.map(recordOf).filter((fact) => hasEvidence(fact.value))
  return <ul className="divide-y divide-line">
    {facts.map((fact, i) => <li key={typeof fact.id === 'string' ? fact.id : i} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-1.5 text-[12.5px] first:pt-0 last:pb-0">
      <span className="font-medium text-fg">{typeof fact.predicate === 'string' ? factLabel(fact.predicate) : '条目'}</span>
      <span className="min-w-0 flex-1 text-dim"><EvidenceContent value={fact.value!} /></span>
      {typeof fact.source_kind === 'string' && !['self_stated', 'verified_evidence', 'user_judgment'].includes(fact.source_kind) && (
        <Tag>{SOURCE_LABEL[fact.source_kind] ?? '来源'}</Tag>
      )}
    </li>)}
  </ul>
}

function scheduleSummary(value: EvidenceValue | undefined): string {
  const schedule = recordOf(value)
  if (schedule.available === true) return '该时间暂无面试冲突'
  if (schedule.available === false) return '该时间已有面试安排（有冲突）'
  return ''
}

function Schedule({ value }: { value: EvidenceValue }) {
  const schedule = recordOf(value)
  if (!Object.keys(schedule).length) return <EvidenceContent value={value} field="status" />
  return <div className="space-y-1 text-[12.5px]">
    <p>{scheduleSummary(value) || '日程待确认'}</p>
    {hasEvidence(schedule.date_hint) && <p className="text-dim">查询时间 <EvidenceContent value={schedule.date_hint!} /></p>}
    {hasEvidence(schedule.question) && <EvidenceContent value={schedule.question!} />}
    {hasEvidence(schedule.interviews) && <EvidenceContent value={schedule.interviews!} />}
  </div>
}

function PreparationBrief({ prep }: { prep: NonNullable<Evidence['prep']> }) {
  const interview = recordOf(prep.interview)
  const focusPoints: Partial<PrepFocusPoint>[] = Array.isArray(prep.focus_points) ? prep.focus_points as Partial<PrepFocusPoint>[] : []
  const legacyRequirements = Array.isArray(prep.requirements) ? prep.requirements : []
  const checks = Array.isArray(prep.check_items) ? prep.check_items.filter((x): x is string => typeof x === 'string' && !!x.trim())
    : Array.isArray(prep.to_confirm) ? prep.to_confirm.filter((x): x is string => typeof x === 'string' && !!x.trim()) : []
  const practice = Array.isArray(prep.practice_questions) ? prep.practice_questions : []
  const sources = Array.isArray(prep.sources) ? prep.sources.filter(hasEvidence) : []
  const company = typeof prep.company === 'string' ? prep.company : ''
  const opportunity = typeof prep.opportunity === 'string' ? prep.opportunity : ''

  return <section className="mt-3 rounded-[2px] border border-line bg-raised/30 p-3">
    <div className="flex flex-wrap items-center gap-2">
      <h3 className="text-[13px] font-semibold">{[company, opportunity].filter(Boolean).join(' · ') || '岗前准备'}</h3>
      {typeof interview.round_label === 'string' && <Tag>{interview.round_label}</Tag>}
      {typeof interview.scheduled_at === 'string' && <span className="font-mono text-[12px] text-dim">{stamp(interview.scheduled_at)}</span>}
    </div>

    <section className="mt-2.5 border-t border-line pt-2.5">
      <h4 className="mb-1 text-[12px] font-medium">核心考点与对标</h4>
      {focusPoints.length > 0 ? <ul className="divide-y divide-line">
        {focusPoints.map((point, index) => {
          const status = point.status === 'matched' ? '有对标' : point.status === 'partial' ? '部分匹配' : '待补口径'
          const tone = point.status === 'matched' ? 'bg-accent-soft text-accent' : point.status === 'partial' ? 'bg-raised text-dim' : 'bg-warn-soft text-warn'
          return <li key={index} className="py-1.5 first:pt-1 last:pb-1">
            <div className="flex items-center gap-2"><span className="text-[12.5px] font-medium">{String(point.topic ?? '')}</span><span className={`rounded-[2px] px-1 py-px text-[10px] ${tone}`}>{status}</span></div>
            {(typeof point.evidence === 'string' || typeof point.tip === 'string') && <p className="mt-0.5 text-[11.5px] leading-snug text-dim">{[point.evidence, point.tip].filter((x): x is string => typeof x === 'string' && !!x.trim()).join(' · ')}</p>}
          </li>
        })}
      </ul> : legacyRequirements.length > 0 ? <ul className="divide-y divide-line">
        {legacyRequirements.map((value, index) => {
          const requirement = recordOf(value)
          return <li key={index} className="py-1.5 text-[12px]">{typeof requirement.requirement === 'string' ? requirement.requirement : <EvidenceContent value={value} />}</li>
        })}
      </ul> : null}
    </section>
    {checks.length > 0 && <section className="mt-2.5 border-t border-line pt-2.5">
      <h4 className="mb-1 text-[12px] font-medium">待核对与避坑</h4>
      <ul className="space-y-0.5 text-[12px] text-dim">{checks.map((check, index) => <li key={index}>· {check}</li>)}</ul>
    </section>}
    {practice.length > 0 && <section className="mt-2.5 border-t border-line pt-2.5">
      <h4 className="mb-1 text-[12px] font-medium">面试练习</h4>
      <ul className="space-y-1 text-[12px]">{practice.map((entry, index) => {
        const question = recordOf(entry)
        return <li key={index} className="leading-snug">{typeof question.material === 'string' && <span>{question.material}</span>}{typeof question.exercise === 'string' && <span className="text-dim">{question.material ? ` · ${question.exercise}` : question.exercise}</span>}</li>
      })}</ul>
    </section>}
    {sources.length > 0 && <details className="mt-2.5 border-t border-line pt-2.5 text-[12px]">
      <summary className="cursor-pointer text-dim hover:text-fg">查看原始材料（{sources.length} 份）</summary>
      <div className="mt-2"><EvidenceContent value={sources as EvidenceValue} /></div>
    </details>}
  </section>
}

export function Background({ evidence, kind }: { evidence: Evidence; kind?: string }) {
  const brief = evidence.background_brief
  const factCount = itemCount(brief?.facts)
  const sourceCount = itemCount(brief?.sources)
  const schedule = recordOf(brief?.schedule)
  const hasDetails = factCount > 0 || sourceCount > 0 || hasEvidence(brief?.schedule)

  return <>
    {brief && <section className="mt-3 rounded-[2px] border border-line bg-raised/40 px-3 py-2.5">
      {schedule.available === true && <p className="inline-flex rounded-[2px] bg-accent-soft px-1.5 py-0.5 text-[11.5px] text-accent">日程无冲突</p>}
      {schedule.available === false && <p className="inline-flex rounded-[2px] bg-danger-soft px-1.5 py-0.5 text-[11.5px] text-danger">该时段已有面试冲突</p>}
      {hasDetails && <details className="mt-2 border-t border-line pt-2 text-[12px]">
        <summary className="cursor-pointer text-dim hover:text-fg">查看背景依据</summary>
        <div className="mt-2 space-y-2.5">
          {hasEvidence(brief.schedule) && <Schedule value={brief.schedule!} />}
          {factCount > 0 && <FactList value={brief.facts!} />}
          {sourceCount > 0 && <EvidenceContent value={brief.sources!} />}
        </div>
      </details>}
    </section>}
    {kind === 'deliverable' && evidence.prep && <PreparationBrief prep={evidence.prep} />}
    {!!evidence.prior_requests?.length && <p className="mt-2 text-[12px] text-dim">已合并 {evidence.prior_requests.length} 条同岗待决</p>}
    {!!evidence.outbox_ids?.length && <p className="mt-2 text-[12px] text-warn">{evidence.outbox_ids.length} 条消息待手动发送</p>}
  </>
}
