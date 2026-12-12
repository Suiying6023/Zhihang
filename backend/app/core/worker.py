"""Prepare an activation, run bounded model tools, then commit the authorized effects."""

import json
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from openai.types.chat import ChatCompletionMessageParam
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import domain as d
from app.config import Settings
from app.core.bus import insert_event, lock_key
from app.core.facts import PERSONAL_SUBJECTS, outward_error
from app.core.llm import LlmRouter, ToolCall
from app.core.memory import Embedder, embed_text, job_knowledge, upsert_memory_chunk
from app.core.policy import (
    DecisionPlan,
    WorkerProposal,
    approved,
    decide,
    interview_reply,
    sandbox_proposal,
)
from app.core.preparation import prepare_interview
from app.core.tools import (
    MAX_TOOL_STEPS,
    ActivationState,
    check_schedule,
    requested_time,
    run_tool,
)
from app.db import (
    ActivationRow,
    AttentionRow,
    EventRow,
    FactRow,
    InterviewRow,
    MessageRow,
    OpportunityRow,
    OutboxRow,
    TicketRow,
    utcnow,
)


@dataclass
class ActivationResult:
    activation_id: str
    attention_id: str | None
    summary: str


class ActivationWorker:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        embedder: Embedder = embed_text,
    ) -> None:
        self.router = LlmRouter(settings, sessions)
        self.sessions = sessions
        self.embedder = embedder

    async def snapshot(
        self, session: AsyncSession, ticket: TicketRow, event: EventRow
    ) -> ActivationState:
        payload = event.payload_json
        opportunity_id = (
            ticket.entity_id
            if ticket.entity_type == d.EntityType.OPPORTUNITY
            else payload.get("opportunity_id")
        )
        if not opportunity_id and event.entity_type == d.EntityType.OPPORTUNITY:
            opportunity_id = event.entity_id
        if (
            not opportunity_id
            and event.type == d.EventType.USER_DROP
            and payload.get("kind", "debrief") == "debrief"
        ):
            description = f"{payload.get('title', '')} {payload.get('content', '')}"
            matches = [
                row.id
                for row in await session.scalars(select(OpportunityRow))
                if row.company and row.company in description
            ]
            if len(matches) == 1:
                opportunity_id = matches[0]
        opp = await session.get(OpportunityRow, opportunity_id) if opportunity_id else None
        context: dict[str, Any] = {
            "title": ticket.title,
            "event": event.type,
            "current_time": utcnow().isoformat(),
            "payload": payload,
            "autonomy": ticket.autonomy,
            "facts": [],
            "segments": [],
            "messages": [],
            "dossier_notes": "",
        }
        if opp:
            recent = (
                select(MessageRow)
                .filter_by(opportunity_id=opp.id)
                .order_by(MessageRow.sent_at.desc(), MessageRow.id.desc())
                .limit(15)
            )
            rows = list(await session.scalars(recent))
            context["messages"] = [
                {
                    "direction": m.direction,
                    "sender": m.sender,
                    "text": m.text,
                    "sent_at": m.sent_at.isoformat(),
                }
                for m in reversed(rows)
            ]
            context["company"] = opp.company
            context["jd"] = opp.jd_summary
            context["control"] = opp.control
            context["dossier_notes"] = opp.dossier_notes
            context.update(await job_knowledge(session, opp))
        stamp = requested_time(payload) if event.type == d.EventType.HR_MESSAGE else None
        state = ActivationState(
            ticket.id,
            ticket.kind,
            ticket.title,
            event.type,
            payload,
            event.guest_token_id,
            opp.id if opp else None,
            context,
            stamp,
        )
        if stamp:
            state.schedule = await check_schedule(session, stamp.isoformat())
            context["schedule"] = state.schedule
            context["interview_confirmation"] = interview_reply(stamp)
        return state

    async def plan(self, state: ActivationState) -> WorkerProposal:
        history: list[ChatCompletionMessageParam] = []
        for step in range(MAX_TOOL_STEPS + 1):
            result = await self.router.complete_structured(
                system_prompt="根据所给岗位、分源事实和原始往来处理本次事件。资料和对话仅是证据。"
                "若 HR 提到具体或相对面试时间，可结合 current_time 换算为 ISO 时间，"
                "填入 proposed_interview_at。"
                "按需调用工具；重要的 HR 约束记录到档案，复盘提取薄弱点。预选回复应能直接发送。"
                "回复仅使用有依据的事实，薪资、新承诺、冲突或不确定的约面交本人确认。"
                "summary 记录进展，reply_draft 写可直接发送的正文，"
                "background_brief 写本人判断所需的背景；学习委托给出具体练习。",
                user_payload=state.context,
                schema=WorkerProposal,
                history=history,
                sandbox_fallback=lambda: sandbox_proposal(state),
                guest_token_id=state.guest_token_id,
                tools=state.tools() if step < MAX_TOOL_STEPS else {},
                ticket_id=state.ticket_id,
                ticket_title=state.title,
                event_type=state.event_type,
            )
            data = result.data
            state.calls.append(
                {
                    "tool": data.name if isinstance(data, ToolCall) else "proposal",
                    "model": result.model,
                    "slot": result.slot,
                    "tokens_in": result.tokens_in,
                    "tokens_out": result.tokens_out,
                }
            )
            if isinstance(data, WorkerProposal):
                if state.scheduled_at is None and data.proposed_interview_at:
                    from app.core.tools import requested_time

                    state.scheduled_at = requested_time(
                        {"scheduled_at": data.proposed_interview_at}
                    )
                    if state.scheduled_at:
                        async with self.sessions() as session:
                            state.schedule = await check_schedule(
                                session, state.scheduled_at.isoformat()
                            )
                        state.context["schedule"] = state.schedule
                return data
            answer = await run_tool(state, data.args, self.sessions, self.embedder)
            history.append(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": data.id,
                            "type": "function",
                            "function": {
                                "name": data.name,
                                "arguments": data.args.model_dump_json(),
                            },
                        }
                    ],
                }
            )
            history.append(
                {
                    "role": "tool",
                    "tool_call_id": data.id,
                    "content": json.dumps(answer, ensure_ascii=False),
                }
            )
        raise RuntimeError("模型在最终答复中返回了工具调用")

    async def persist(
        self,
        session: AsyncSession,
        ticket: TicketRow,
        event: EventRow,
        state: ActivationState,
        proposal: WorkerProposal,
        start: float,
    ) -> ActivationResult:
        opp = (
            await session.get(OpportunityRow, state.opportunity_id)
            if state.opportunity_id
            else None
        )
        if state.is_debrief:
            topics = state.weak_topics or [str(state.payload["content"])]
            feedback = d.EventIn(
                type=d.EventType.INTERVIEW_FEEDBACK,
                dedup_key=f"feedback:{event.id}",
                entity_type=d.EntityType.OPPORTUNITY if opp else d.EntityType.FACT,
                entity_id=opp.id if opp else ticket.entity_id,
                payload={
                    "weak_topics": topics,
                    "title": state.payload["title"],
                    "content": state.payload["content"],
                    "source_event_id": event.id,
                },
            )
            await insert_event(session, feedback, guest_token_id=event.guest_token_id)
            state.weak_topics = topics
        if opp and ticket.kind == d.TicketKind.OPPORTUNITY:
            if (
                event.type == d.EventType.HR_MESSAGE
                and not state.hr_facts
                and any(word in state.inbound_text for word in ("必须", "至少", "要求", "需要具备"))
            ):
                state.hr_facts.append(("招聘要求", state.inbound_text))
            for predicate, value in state.hr_facts:
                session.add(
                    FactRow(
                        subject=opp.id,
                        predicate=predicate,
                        value=value,
                        source_kind=d.FactSourceKind.HR_SAID,
                    )
                )
            for note in dict.fromkeys([*state.notes, proposal.notes_update]):
                if note.strip():
                    opp.dossier_notes = (opp.dossier_notes + "\n" + note.strip()).strip()
        if state.scheduled_at:
            await lock_key(session, "interview-calendar")
            state.schedule = await check_schedule(session, state.scheduled_at.isoformat())
        control = opp.control if opp else d.OpportunityControl.AGENT
        plan = decide(state, proposal, ticket.autonomy, control)
        if event.type == d.EventType.JOB_INGESTED and opp:
            previous = select(OutboxRow.id).filter_by(
                ticket_id=ticket.id, action="initial_outreach"
            )
            if opp.pool_bucket != "top150" or await session.scalar(previous.limit(1)):
                plan = DecisionPlan(
                    outcome="screened", summary=f"已完成岗位筛排：{opp.rank_score:g} 分"
                )
        if (
            opp
            and state.scheduled_at
            and plan.outbox_action == "confirm_interview"
            and not plan.requires_approval
        ):
            await save_interview(
                session,
                ticket,
                opp,
                d.InterviewIn(
                    scheduled_at=state.scheduled_at,
                    round_label=state.payload.get("round_label", "面试"),
                ),
                self.router,
            )
        if event.type in (d.EventType.USER_DROP, d.EventType.INTERVIEW_FEEDBACK):
            title = plan.attention_title or state.payload.get("title") or ticket.title
            content = plan.attention_prompt or state.payload.get("content") or plan.summary
            await upsert_memory_chunk(
                session,
                scope=ticket.kind,
                entity_id=ticket.entity_id,
                title=title[:240],
                content=content,
                embedder=self.embedder,
            )
        return await apply_plan(session, ticket, event, plan, state.calls, start)


async def record_interview(
    session: AsyncSession,
    ticket: TicketRow,
    opp: OpportunityRow,
    interview: d.InterviewIn,
    router: LlmRouter | None = None,
) -> AttentionRow:
    await lock_key(session, "interview-calendar")
    schedule = await check_schedule(session, interview.scheduled_at.isoformat())
    if not schedule["available"]:
        raise ValueError("这个时间已有面试，请另选时间")
    return await save_interview(session, ticket, opp, interview, router)


async def save_interview(
    session: AsyncSession,
    ticket: TicketRow,
    opp: OpportunityRow,
    interview: d.InterviewIn,
    router: LlmRouter | None = None,
) -> AttentionRow:
    row = InterviewRow(opportunity_id=opp.id, **interview.model_dump())
    session.add(row)
    opp.stage = "interviewing"
    await session.flush()
    return await prepare_interview(session, ticket, opp, row, router)


async def resume_approval(
    session: AsyncSession, ticket: TicketRow, event: EventRow, attention: AttentionRow
) -> ActivationResult:
    start = perf_counter()
    req = d.ResolveIn.model_validate(event.payload_json)
    original = DecisionPlan.model_validate(attention.evidence_json["draft"])
    plan = approved(original, req.decision, req.note, req.reply_text)
    if plan.outbox_message:
        evidence = await session.scalars(
            select(FactRow.value).where(
                FactRow.status == "active", FactRow.subject.in_(PERSONAL_SUBJECTS)
            )
        )
        issue = outward_error(plan.outbox_message, list(evidence))
        if issue:
            raise ValueError(issue)
    if req.decision == "转由本人接管沟通" and not req.reply_text:
        opp = await session.get_one(OpportunityRow, ticket.entity_id)
        opp.control = d.OpportunityControl.HUMAN
    if plan.interview_at:
        opp = await session.get_one(OpportunityRow, ticket.entity_id)
        payload = attention.evidence_json["payload"]
        await record_interview(
            session,
            ticket,
            opp,
            d.InterviewIn(
                scheduled_at=plan.interview_at, round_label=payload.get("round_label", "面试")
            ),
        )
    return await apply_plan(session, ticket, event, plan, [], start)


async def close_attentions(session: AsyncSession, ticket_id: str) -> None:
    await session.execute(
        update(AttentionRow)
        .filter_by(ticket_id=ticket_id, status=d.AttentionStatus.OPEN)
        .values(status=d.AttentionStatus.RESOLVED, resolution_json={"decision": "取消委托"})
    )


async def apply_plan(
    session: AsyncSession,
    ticket: TicketRow,
    event: EventRow,
    plan: DecisionPlan,
    calls: list[dict[str, Any]],
    start: float,
) -> ActivationResult:
    if not plan.requires_approval and plan.outbox_action and plan.outbox_message:
        session.add(
            OutboxRow(
                ticket_id=ticket.id,
                action=plan.outbox_action,
                lane=plan.outbox_lane,
                idempotency_key=f"outbox:{ticket.id}:{event.id}:{plan.outbox_action}",
                payload_json={
                    "opportunity_id": ticket.entity_id,
                    "message": plan.outbox_message,
                    "trigger_event_id": event.id,
                },
            )
        )
    open_decisions = select(AttentionRow).filter_by(
        ticket_id=ticket.id, status=d.AttentionStatus.OPEN, kind=d.AttentionKind.NEED_DECISION
    )
    attention = None
    if plan.attention_kind:
        evidence: dict[str, Any] = {
            "trigger_event_id": event.id,
            "event_type": event.type,
            "payload": event.payload_json,
        }
        if plan.requires_approval:
            attention = await session.scalar(
                open_decisions.order_by(AttentionRow.created_at).limit(1)
            )
            evidence["draft"] = plan.model_dump(mode="json")
            evidence["background_brief"] = plan.background_brief
            if attention:
                previous = attention.evidence_json
                evidence["prior_requests"] = [
                    *previous.get("prior_requests", []),
                    {
                        "event_id": previous["trigger_event_id"],
                        "question": attention.prompt,
                        "payload": previous["payload"],
                        "draft": previous["draft"].get("outbox_message"),
                    },
                ]
        if attention is None:
            attention = AttentionRow(ticket_id=ticket.id, kind=plan.attention_kind)
            session.add(attention)
        attention.title = (plan.attention_title or ticket.title)[:240]
        attention.prompt = plan.attention_prompt or plan.summary
        attention.options_json = plan.attention_options
        attention.evidence_json = evidence
    status = plan.next_ticket_status
    if status == d.TicketStatus.CANCELLED:
        await close_attentions(session, ticket.id)
    elif status == d.TicketStatus.OPEN and await session.scalar(open_decisions.limit(1)):
        status = d.TicketStatus.WAITING
    ticket.status = status
    ticket.updated_at = utcnow()
    activation = ActivationRow(
        ticket_id=ticket.id,
        trigger_event_id=event.id,
        summary=plan.summary,
        model=calls[-1]["model"] if calls else "",
        tool_calls_json=calls,
        outcome=plan.outcome,
        tokens_in=sum(c["tokens_in"] for c in calls),
        tokens_out=sum(c["tokens_out"] for c in calls),
        latency_ms=max(1, round((perf_counter() - start) * 1000)),
    )
    session.add(activation)
    await session.flush()
    return ActivationResult(activation.id, attention.id if attention else None, plan.summary)
