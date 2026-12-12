"""Replace local personal workspace data with a fictional job-search scenario."""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app import domain as d
from app.config import Settings
from app.core.bus import owned_ticket
from app.core.memory import store_document
from app.core.preparation import prepare_interview
from app.core.scorer import ranking_key
from app.db import (
    ActivationRow,
    AttentionRow,
    Database,
    DocumentRow,
    EventRow,
    FactRow,
    GapCardRow,
    InterviewRow,
    LlmLogRow,
    MaterialRow,
    MemoryChunkRow,
    MessageRow,
    OpportunityRow,
    OrganizationRow,
    OutboxRow,
    SegmentRow,
    SubscriptionRow,
    TicketRow,
    utcnow,
)

FACTS = [
    ("期望城市", "深圳或杭州，优先双休团队", ["深圳", "杭州"]),
    ("薪资预期", "税前月薪 22k–28k，结合职责与整体待遇沟通", ["薪资沟通"]),
    ("薪资底线", "税前月薪不低于 20k，岗位职责和福利可综合评估", ["薪资沟通"]),
    ("到岗时间", "确认录用后一周内可以到岗", ["到岗"]),
    (
        "技术栈",
        "Python、FastAPI、PostgreSQL、Docker、Redis、RAG 检索与工具编排",
        ["Python", "FastAPI", "PostgreSQL", "Docker", "Redis", "RAG"],
    ),
    (
        "项目经历",
        "负责内部客服工单检索与分流服务，整合知识检索、规则路由和人工复核。",
        ["RAG", "检索", "工单路由"],
    ),
    (
        "项目经历",
        "搭建多数据源商品比价爬虫与入库管线，处理去重、重试和数据质量校验。",
        ["Python", "爬虫", "数据管线"],
    ),
    ("工作偏好", "希望参与后端服务和 AI 应用落地，重视代码评审与可观测性。", ["后端", "AI 应用"]),
    ("沟通偏好", "工作日白天方便沟通，面试时间希望提前确认。", ["沟通"]),
]


def next_wednesday() -> datetime:
    now = datetime.now(UTC).astimezone(UTC).replace(hour=7, minute=0, second=0, microsecond=0)
    days = (2 - now.weekday()) % 7 or 7
    return now + timedelta(days=days)


async def main() -> None:
    settings = Settings()
    db = Database(settings.database_url)
    await db.init()
    try:
        async with db.session_factory.begin() as session:
            job_count = await session.scalar(select(func.count()).select_from(OpportunityRow)) or 0
            company_count = (
                await session.scalar(select(func.count()).select_from(OrganizationRow)) or 0
            )
            if job_count < 100 or company_count < 100:
                raise RuntimeError("本地岗位库未达到演示数据脚本要求，未清理任何工作台数据")
            await session.execute(update(FactRow).values(superseded_by=None))
            for model in (
                ActivationRow,
                AttentionRow,
                OutboxRow,
                MessageRow,
                InterviewRow,
                SubscriptionRow,
                TicketRow,
                EventRow,
                MemoryChunkRow,
                SegmentRow,
                DocumentRow,
                FactRow,
                MaterialRow,
                GapCardRow,
                LlmLogRow,
            ):
                await session.execute(delete(model))
            candidates = sorted(
                await session.scalars(
                    select(OpportunityRow).where(
                        OpportunityRow.stage_a_passed.is_(True),
                    )
                ),
                key=ranking_key,
            )
            if len(candidates) < 2:
                candidates = sorted(
                    await session.scalars(
                        select(OpportunityRow).where(
                            OpportunityRow.stage.in_(("screening", "queued")),
                        )
                    ),
                    key=ranking_key,
                )
            candidate_ids = [job.id for job in candidates[:2]]
            for predicate, value, skills in FACTS:
                session.add(
                    FactRow(
                        subject="self",
                        predicate=predicate,
                        value=value,
                        skills_json=skills,
                        source_kind=d.FactSourceKind.SELF_STATED,
                    )
                )
            await session.flush()
            job_a, job_b = [
                await session.get_one(OpportunityRow, job_id) for job_id in candidate_ids
            ]
            job_b = await session.get_one(OpportunityRow, job_b.id)
            ticket_a = await owned_ticket(
                session,
                d.TicketKind.OPPORTUNITY,
                d.EntityType.OPPORTUNITY,
                job_a.id,
                f"{job_a.company} · {job_a.title}",
                f"跟进 {job_a.company} 的招聘沟通",
                d.AutonomyLevel.L1,
            )
            ticket_b = await owned_ticket(
                session,
                d.TicketKind.OPPORTUNITY,
                d.EntityType.OPPORTUNITY,
                job_b.id,
                f"{job_b.company} · {job_b.title}",
                f"准备 {job_b.company} 的面试",
                d.AutonomyLevel.L1,
            )
            now = utcnow()
            wednesday = next_wednesday()
            body = "您好，想和您确认一下目前的期望薪资范围。另外，周三下午 3 点方便安排技术面试吗？"
            reply_draft = (
                "您好，我目前期望税前月薪 22k–28k，具体可结合岗位职责和整体待遇沟通。"
                "周三下午 3 点可以参加技术一面。"
            )
            event = EventRow(
                type=d.EventType.HR_MESSAGE,
                entity_type=d.EntityType.OPPORTUNITY,
                entity_id=job_a.id,
                dedup_key=f"showcase:hr:{job_a.id}",
                payload_json={
                    "text": body,
                    "sender": "招聘顾问",
                    "round_label": "技术一面",
                    "scheduled_at": wednesday.isoformat(),
                },
                status=d.EventStatus.DONE,
                consumed_at=now,
            )
            session.add(event)
            await session.flush()
            session.add_all(
                [
                    MessageRow(
                        opportunity_id=job_a.id,
                        direction="outbound",
                        sender="本人",
                        text=f"您好，我对贵司的{job_a.title}岗位很感兴趣，想进一步了解团队和工作内容。",
                        sent_at=now - timedelta(hours=4),
                    ),
                    MessageRow(
                        opportunity_id=job_a.id,
                        direction="inbound",
                        sender="招聘顾问",
                        text=body,
                        sent_at=now,
                    ),
                    AttentionRow(
                        ticket_id=ticket_a.id,
                        kind=d.AttentionKind.NEED_DECISION,
                        title=f"确认回复 · {job_a.title}",
                        prompt="招聘顾问询问期望薪资，并提出周三 15:00 安排技术面试。",
                        options_json=["确认发送", "暂不发送"],
                        evidence_json={
                            "trigger_event_id": event.id,
                            "event_type": d.EventType.HR_MESSAGE,
                            "payload": {
                                "text": body,
                                "round_label": "技术一面",
                                "scheduled_at": wednesday.isoformat(),
                            },
                            "draft": {
                                "outcome": "escalate_attention",
                                "summary": "待确认薪资和面试时间",
                                "next_ticket_status": "waiting",
                                "requires_approval": True,
                                "outbox_action": "reply_hr",
                                "outbox_lane": "reactive",
                                "outbox_message": reply_draft,
                                "attention_kind": "need_decision",
                                "attention_title": "确认回复",
                                "attention_prompt": body,
                                "attention_options": ["确认发送"],
                                "background_brief": {},
                                "interview_at": wednesday.isoformat(),
                            },
                            "background_brief": {
                                "summary": "已记录该岗位的首次沟通，当前来信询问薪资并约技术面试。",
                                "facts": [],
                                "schedule": {"available": True},
                                "sources": [],
                            },
                        },
                    ),
                ]
            )
            interview = InterviewRow(
                opportunity_id=job_b.id,
                scheduled_at=now + timedelta(days=2, hours=7),
                round_label="技术一面",
                status="scheduled",
                notes="重点准备服务设计、检索链路与项目取舍。",
            )
            session.add(interview)
            await session.flush()
            await store_document(
                session,
                d.DocumentIn(
                    kind=d.DocumentKind.INTERVIEW_EXP,
                    title="后端与 AI 应用面试笔记",
                    content=(
                        "服务设计题先明确流量、延迟和一致性目标，再拆分 API、数据模型、缓存与"
                        "异步任务。\n\n"
                        "RAG 题说明切分、召回、重排和引用链路，使用离线样例检查召回率与"
                        "错误归因。\n\n"
                        "工具编排题补充参数校验、超时边界、幂等写入和人工接管路径。"
                        "回答项目题时交代约束、方案取舍和可量化结果。"
                    ),
                    tags=["后端", "AI 应用", "面试准备"],
                ),
            )
            org = (
                await session.get(OrganizationRow, job_b.organization_id)
                if job_b.organization_id
                else None
            )
            registration = "；".join(
                filter(
                    None,
                    [
                        f"企业名称：{job_b.company}",
                        f"成立日期：{org.founded_date}" if org and org.founded_date else "",
                        f"注册资本：{org.registered_capital_wan:g} 万元"
                        if org and org.registered_capital_wan
                        else "",
                        f"企业规模：{org.company_size}" if org and org.company_size else "",
                        "签约前建议核对劳动合同主体、实际工作地点与社保缴纳主体。",
                    ],
                )
            )
            await store_document(
                session,
                d.DocumentIn(
                    kind=d.DocumentKind.COMPANY_REG,
                    title=f"{job_b.company}工商核查备忘",
                    content=registration,
                    company=job_b.company,
                    opportunity_id=job_b.id,
                    tags=["工商信息", "签约主体"],
                ),
            )
            await prepare_interview(session, ticket_b, job_b, interview)
            for skill, tier, intuition, practice, job in (
                (
                    "Rerank",
                    "T1",
                    "按相关性重新排列检索结果，提升前几条结果的命中率。",
                    "准备一组检索样例，对比重排前后的前三条结果。",
                    job_a,
                ),
                (
                    "SSE/WebSocket",
                    "T1",
                    "通过持续连接向工作台推送任务状态和处理结果。",
                    "为一个异步任务设计事件顺序、断线重连和完成状态。",
                    job_b,
                ),
            ):
                session.add(
                    GapCardRow(
                        skill_key=skill,
                        display_name=skill,
                        tier=tier,
                        intuition_plain=intuition,
                        pain_point=f"档案中还缺少能说明 {skill} 实践的项目证据。",
                        typical_scenario=f"{job.company} · {job.title}",
                        gap_summary=f"建议围绕 {skill} 准备一项可验证的工程练习。",
                        action_plan_json=[practice, "记录方案取舍和验证结果"],
                        ai_cost_text="协助整理实验步骤与复盘问题",
                        user_cost_text="一次针对性练习",
                        energy_level="低",
                        unlock_count=1,
                        unlock_preview_json=[
                            {
                                "opportunity_id": job.id,
                                "company": job.company,
                                "title": job.title,
                                "rank_score": job.rank_score,
                                "salary_text": job.salary_text,
                            }
                        ],
                        decision="pending",
                    )
                )
            slot = (
                "primary"
                if (
                    settings.llm_primary_api_key.strip()
                    and settings.llm_primary_base_url
                    and settings.llm_primary_model
                )
                else (
                    "fallback"
                    if (
                        settings.llm_fallback_model
                        and settings.llm_fallback_api_key.strip()
                        and settings.llm_fallback_base_url
                    )
                    else "sandbox"
                )
            )
            model = (
                settings.llm_primary_model
                if slot == "primary"
                else settings.llm_fallback_model
                if slot == "fallback"
                else "zhihang-policy-v2"
            )
            for purpose, title, tokens_in, tokens_out, latency in [
                ("decision", "岗位资格与硬性要求核验", 1820, 146, 940),
                ("chat", "岗位职责与个人档案匹配", 2450, 328, 1280),
                ("tool_call", "检索技术面试准备资料", 1330, 96, 720),
                ("chat", "整理来信与回复建议", 1760, 212, 1080),
            ]:
                session.add(
                    LlmLogRow(
                        ticket_id=ticket_a.id,
                        ticket_title=ticket_a.title,
                        event_type="job_ingested",
                        purpose=purpose,
                        model=model,
                        slot=slot,
                        tokens_in=tokens_in,
                        tokens_out=tokens_out,
                        latency_ms=latency,
                        ok=True,
                        summary=title,
                        tool_calls_json=[],
                    )
                )
        print(f"已准备 {job_count} 个岗位、{company_count} 家公司，工作台包含两条求职进展。")
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
