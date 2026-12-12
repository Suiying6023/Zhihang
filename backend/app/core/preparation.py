"""Build a concise, job-specific interview brief from cited local material."""

import re
from datetime import timedelta, timezone
from typing import Any, Literal, cast

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import domain as d
from app.core.facts import PERSONAL_SUBJECTS
from app.core.llm import LlmRouter
from app.core.memory import job_knowledge
from app.core.scorer import extract_jd_skills
from app.db import AttentionRow, InterviewRow, OpportunityRow, TicketRow, utcnow

LOCAL_TZ = timedelta(hours=8)
PREP_HEADING = "岗前准备："
HEADINGS = frozenset(
    (
        "岗位职责",
        "任职要求",
        "职位描述",
        "岗位要求",
        "工作职责",
        "加分项",
        "福利待遇",
        "优先条件",
        "职位要求",
        "工作内容",
        "岗位描述",
        "任职资格",
        "职位职责",
    )
)
PREFERENCE_SUBJECTS = frozenset(
    (
        "沟通偏好",
        "期望城市",
        "薪资底线",
        "薪资预期",
        "到岗时间",
        "工作偏好",
    )
)
GENERIC_TERMS = frozenset(
    (
        "岗位职责",
        "任职要求",
        "职位描述",
        "岗位要求",
        "工作职责",
        "处理",
        "负责",
        "能力",
        "经验",
        "相关",
        "优先",
        "熟悉",
        "掌握",
        "参与",
    )
)
ENGLISH_TECH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9+#./-]{2,}(?![A-Za-z0-9])")
CHINESE_WORD = re.compile(r"[\u4e00-\u9fff]{3,}")


class FocusPoint(BaseModel):
    topic: str
    status: Literal["matched", "partial", "gap"]
    evidence: str
    tip: str


class PrepSynthesis(BaseModel):
    focus_points: list[FocusPoint] = Field(max_length=5)
    check_items: list[str] = Field(max_length=4)


def _requirements(texts: list[str]) -> list[str]:
    lines: list[str] = []
    for text in texts:
        for line in re.split(r"[。\n；;！？!?]", text):
            value = line.strip(" \t-•·*：:")
            if len(value) >= 6 and value not in HEADINGS:
                lines.append(value)
    return list(dict.fromkeys(lines))


def _tokens(text: str, skills: list[str]) -> set[str]:
    lowered = text.casefold()
    tokens = {skill.casefold() for skill in skills if skill.casefold() in lowered}
    tokens.update(match.group().casefold() for match in ENGLISH_TECH.finditer(text))
    tokens.update(match.group() for match in CHINESE_WORD.finditer(text))
    return {token for token in tokens if token not in GENERIC_TERMS}


async def prepare_interview(
    session: AsyncSession,
    ticket: TicketRow,
    opp: OpportunityRow,
    interview: InterviewRow | None = None,
    router: LlmRouter | None = None,
) -> AttentionRow:
    sources = await job_knowledge(session, opp)
    notes = re.sub(
        r"(?m)^岗前准备：[^\n]*(?:\n  (?:练习|待确认|引用)：[^\n]*)*\n?", "", opp.dossier_notes
    ).strip()
    jd_texts = [opp.jd_summary, *(s["content"] for s in sources["segments"] if s["kind"] == "jd")]
    requirements = _requirements(jd_texts)
    jd_skills = extract_jd_skills(opp.title, "\n".join(jd_texts))
    personal = [
        fact
        for fact in sources["facts"]
        if fact["subject"] in PERSONAL_SUBJECTS and fact.get("predicate") not in PREFERENCE_SUBJECTS
    ]
    fact_text = {fact["id"]: f"{fact['predicate']} {fact['value']}" for fact in personal}
    fact_tokens = {fact_id: _tokens(value, jd_skills) for fact_id, value in fact_text.items()}
    practice: list[dict[str, Any]] = []
    for requirement in requirements:
        tokens = _tokens(requirement, jd_skills)
        if not tokens:
            continue
        evidence_ids = [fact_id for fact_id, values in fact_tokens.items() if tokens & values]
        practice.append(
            {
                "requirement": requirement,
                "fact_ids": evidence_ids,
                "exercise": "用实际项目说明做法、取舍和结果"
                if evidence_ids
                else "准备可核验的项目例子或向面试官确认要求",
            }
        )
    focus_points: list[dict[str, str]] = []
    for skill in jd_skills[:5]:
        topic = skill
        if skill == "SQL":
            database = re.search(r"PostgreSQL|Postgres|MySQL|SQLite|SQL", "\n".join(jd_texts), re.I)
            if database:
                topic = database.group()
        matching = [fact_id for fact_id, value in fact_tokens.items() if skill.casefold() in value]
        partial = any(
            skill.casefold() in _tokens(requirement, jd_skills) for requirement in requirements
        )
        focus_points.append(
            {
                "topic": topic,
                "status": "matched" if matching else ("partial" if partial else "gap"),
                "evidence": "；".join(fact_text[fact_id] for fact_id in matching[:2])
                or "档案中暂无对应项目证据",
                "tip": f"用 {topic} 相关项目说明技术选择和验证结果"
                if matching
                else f"准备 {topic} 的实际案例，并说明方案与验证方式",
            }
        )
    questions = [
        {
            "source_id": seg["id"],
            "material": seg["content"].strip(),
            "exercise": "复述材料涉及的问题，再用自己的项目回答追问。",
        }
        for seg in sources["segments"]
        if seg["kind"] in ("interview_exp", "audio_transcript", "debrief")
    ]
    if interview is None:
        upcoming = select(InterviewRow).filter_by(opportunity_id=opp.id, status="scheduled")
        interview = await session.scalar(
            upcoming.where(InterviewRow.scheduled_at >= utcnow())
            .order_by(InterviewRow.scheduled_at)
            .limit(1)
        )
    company_segments = [s for s in sources["segments"] if s["kind"] == "company_reg"]
    gaps = list(
        dict.fromkeys(
            [
                *(tag for tag in opp.gap_tags_json if tag),
                *(point["topic"] for point in focus_points if point["status"] == "gap"),
            ]
        )
    )
    check_items = []
    if gaps:
        check_items.append(f"补齐 {'、'.join(gaps[:3])} 的项目证据")
    if company_segments:
        check_items.append("签约前核对劳动合同主体、实际工作地点与社保缴纳主体")
    if router is not None:
        synthesis = await router.complete_structured(
            system_prompt=(
                "根据岗位要求和个人事实证据，提炼最多 5 条面试核心考点与最多 4 条待核对事项。"
                "只保留具体技术主题，禁止输出标题、泛词和无关偏好。工商核对只写一条。"
            ),
            user_payload={
                "opportunity": opp.title,
                "requirements": requirements,
                "skills": jd_skills,
                "personal_evidence": list(fact_text.values()),
                "rule_focus_points": focus_points,
                "rule_check_items": check_items,
            },
            schema=PrepSynthesis,
            sandbox_fallback=lambda: PrepSynthesis(
                focus_points=[FocusPoint.model_validate(item) for item in focus_points[:5]],
                check_items=check_items[:4],
            ),
            guest_token_id=None,
            tools={},
            history=[],
            ticket_id=ticket.id,
            ticket_title=ticket.title,
            event_type="prep",
        )
        synthesized = cast(PrepSynthesis, synthesis.data)
        focus_points = [point.model_dump() for point in synthesized.focus_points]
        check_items = synthesized.check_items
    checks = [
        {
            "source_id": s["id"],
            "question": "根据工商记录核对签约主体与实际工作单位。",
        }
        for s in company_segments
    ]
    pack: dict[str, Any] = {
        "opportunity": opp.title,
        "company": opp.company,
        "interview": (
            {
                "round_label": interview.round_label,
                "scheduled_at": interview.scheduled_at.isoformat(),
            }
            if interview
            else None
        ),
        "focus_points": focus_points[:5],
        "check_items": check_items[:4],
        "gap_tags": opp.gap_tags_json,
        "practice_questions": questions,
        "sources": sources["segments"],
        "requirements": practice,
        "personal_facts": personal,
        "company_facts": [f for f in sources["facts"] if f["subject"] not in PERSONAL_SUBJECTS],
        "company_checks": checks,
        "to_confirm": [
            p["requirement"]
            for p in practice
            if not p["fact_ids"] and p["requirement"] not in HEADINGS
        ],
    }
    heading = opp.title
    if interview:
        scheduled = interview.scheduled_at.astimezone(timezone(LOCAL_TZ))
        heading = f"{interview.round_label} · {scheduled:%Y-%m-%d %H:%M}（UTC+8）"
    focus = focus_points[0]["topic"] if focus_points else "结合项目经历复盘岗位匹配点"
    missing = "、".join(check_items[:2]) or "暂无待核对事项"
    source_count = len({s["document_id"] for s in sources["segments"]})
    brief = (
        f"{PREP_HEADING}{heading}\n  练习：{focus[:100]}\n  待确认：{missing[:100]}"
        f"\n  引用：{source_count} 份材料、{len(personal)} 条个人事实"
    )
    opp.dossier_notes = (notes + "\n" + brief).strip()
    summary = []
    if focus_points:
        summary.append(f"已整理 {len(focus_points)} 个核心考点")
    if check_items:
        summary.append(f"{len(check_items)} 项待核对")
    prompt = (
        "，".join(summary) + "，面试前 3 分钟过一遍。"
        if summary
        else "面试前 3 分钟过一遍岗位与项目材料。"
    )
    card = AttentionRow(
        ticket_id=ticket.id,
        kind=d.AttentionKind.DELIVERABLE,
        title=f"岗前准备 · {opp.title}"[:240],
        prompt=prompt,
        options_json=["已查看"],
        evidence_json={"prep": pack},
    )
    session.add(card)
    await session.flush()
    return card
