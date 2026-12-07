"""Bounded LangGraph tools for retrieval, schedule checks and feedback events."""
from typing import Any, Literal, NotRequired, TypedDict

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import domain as d
from app.core.bus import insert_event
from app.core.llm import LlmRouter
from app.core.memory import search_memory
from app.core.policy import slot_of, topics
from app.db import ActivationRow, AttentionRow, OpportunityRow

MAX_TOOL_STEPS = 4


class MemoryQuery(BaseModel):
    query: str = Field(min_length=1, max_length=240)


class ActivationState(TypedDict):
    ticket_id: str
    ticket_kind: str
    ticket_title: str
    ticket_autonomy: str
    opportunity_control: str
    opportunity_text: str
    event_id: str
    event_type: str
    event_payload: dict[str, Any]
    tool_queue: list[str]
    tool_calls: list[dict[str, Any]]
    memory_hits: list[dict[str, Any]]
    timeline: list[str]
    schedule_check: NotRequired[dict[str, Any]]
    emitted_event_id: NotRequired[str | None]
    decision: NotRequired[dict[str, Any]]
    resume_payload: NotRequired[dict[str, Any]]
    model_used: NotRequired[str]
    tokens_in: NotRequired[int]
    tokens_out: NotRequired[int]


async def tool_step(state: ActivationState, config: RunnableConfig) -> dict[str, Any]:
    session: AsyncSession = config.get("configurable", {})["session"]
    router: LlmRouter = config.get("configurable", {})["router"]
    name, *remaining = state["tool_queue"]
    payload = state["event_payload"]
    material = f"{payload.get('title', '')} {payload.get('content', '')}".strip()
    body = str(payload.get("text") or payload.get("message") or material or "到岗时间 履历")
    trace: dict[str, Any] = {"tool": name}
    patch: dict[str, Any] = {"tool_queue": remaining, "tool_calls": [*state["tool_calls"], trace]}
    if name == "search_memory":
        request = await router.complete_structured(
            tool=name, schema=MemoryQuery,
            system_prompt="根据当前任务提取检索词，查询相关履历或复盘记忆。",
            user_payload={"task": state["ticket_title"], "event": state["event_type"],
                          "material": payload},
            sandbox_fallback=lambda: MemoryQuery(query=body[:240]),
        )
        hits = await search_memory(session, request.data.query)
        patch["memory_hits"] = hits
        trace.update(query=request.data.query, hits=len(hits), **request.trace())
    elif name == "get_timeline":
        stmt = select(ActivationRow.summary).filter_by(ticket_id=state["ticket_id"])
        stmt = stmt.order_by(ActivationRow.created_at.desc()).limit(5)
        history = list(await session.scalars(stmt))
        patch["timeline"] = history
        trace.update(ticket_id=state["ticket_id"], count=len(history))
    elif name == "check_schedule":
        slot = slot_of(body)
        stmt = select(AttentionRow.resolution_json).filter_by(status=d.AttentionStatus.RESOLVED)
        conflicts = [r["decision"] for r in await session.scalars(stmt)
                     if r and slot in str(r.get("decision", ""))]
        patch["schedule_check"] = {"slot": slot, "available": not conflicts, "conflicts": conflicts}
        trace.update(available=not conflicts)
    elif name == "emit_event":
        opp_id = payload.get("opportunity_id")
        if not opp_id:
            matches = [o.id for o in await session.scalars(select(OpportunityRow))
                       if o.company and o.company in body]
            opp_id = matches[0] if len(matches) == 1 else None
        source = state["event_id"]
        material_fields = {k: payload[k] for k in ("title", "content")}
        feedback_args = await router.complete_structured(
            tool=name, schema=d.FeedbackFields,
            system_prompt="从面试复盘中提取明确需要补强的技术主题，发布给岗位和学习委托。",
            user_payload=material_fields,
            sandbox_fallback=lambda: d.FeedbackFields(weak_topics=topics(material_fields)),
        )
        weak_topics = feedback_args.data.weak_topics or topics(material_fields)
        feedback = d.EventIn(
            type=d.EventType.INTERVIEW_FEEDBACK, dedup_key=f"feedback:{source}",
            entity_type=d.EntityType.OPPORTUNITY if opp_id else d.EntityType.FACT,
            entity_id=opp_id or f"debrief-{source}",
            payload={**material_fields, "weak_topics": weak_topics,
                     "source_event_id": source},
        )
        event_id, _ = await insert_event(session, feedback)
        trace.update(type=feedback.type.value, entity_id=feedback.entity_id, event_id=event_id,
                     weak_topics=weak_topics, **feedback_args.trace())
        patch["emitted_event_id"] = event_id
    return patch


def next_step(state: ActivationState) -> Literal["tool_step", "decide_plan"]:
    if state["tool_queue"] and len(state["tool_calls"]) < MAX_TOOL_STEPS:
        return "tool_step"
    return "decide_plan"
