"""Run ticket activations, persist approval checkpoints and commit their effects."""
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import domain as d
from app.config import Settings
from app.core.llm import LlmRouter
from app.core.memory import upsert_memory_chunk
from app.core.policy import INTERVIEW, DecisionPlan, StudyPlan, approval, approved, decide
from app.core.tools import ActivationState, next_step, tool_step
from app.db import (
    ActivationRow,
    AttentionRow,
    EventRow,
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
    ticket_status: d.TicketStatus


async def decide_plan(state: ActivationState, config: RunnableConfig) -> dict[str, Any]:
    router: LlmRouter = config.get("configurable", {})["router"]
    plan = decide(
        state["ticket_kind"], state["event_type"], state["event_payload"], state["ticket_title"],
        state["ticket_autonomy"], state["opportunity_control"], state["memory_hits"],
        state.get("schedule_check", {}), bool(state.get("emitted_event_id")),
    )
    if plan.outcome == "learning_plan":
        study = await router.complete_structured(
            system_prompt="把复盘中没答好的问题转成一项学习练习。标题简短，正文写出怎么练、"
                          "如何衡量结果，以及怎样用结果重答追问。",
            user_payload=state["event_payload"], schema=StudyPlan,
            sandbox_fallback=lambda: StudyPlan(title=plan.attention_title or "面试补强计划",
                                               exercise=plan.attention_prompt or plan.summary),
        )
        plan.attention_title, plan.attention_prompt = study.data.title, study.data.exercise
        plan.summary = f"已新增「{study.data.title}」"
        trace = study.trace()
    else:
        result = await router.complete_structured(
            system_prompt=(
                "依据岗位、履历和时间线处理本次事件，遵守 policy 的授权和审批选项。"
                "summary 用一句自然中文记录本次进展。给 HR 的消息用第一人称，只回答所问，"
                "不提系统或内部授权。已有履历事实可直接回复，新承诺要审批。"
                "面试复盘用一句话写出具体薄弱点。"
            ),
            user_payload={"ticket": state["ticket_title"], "opportunity": state["opportunity_text"],
                          "event": state["event_type"], "payload": state["event_payload"],
                          "memory": state["memory_hits"], "timeline": state["timeline"],
                          "schedule": state.get("schedule_check"), "policy": plan.model_dump()},
            schema=DecisionPlan,
            sandbox_fallback=lambda: plan,
        )
        proposal = result.data
        # The model may draft a permitted reply or ask for approval; only policy authorizes effects.
        if not plan.requires_approval and plan.outbox_action:
            if proposal.requires_approval:
                plan = approval(plan, proposal.attention_title or state["ticket_title"],
                                proposal.attention_prompt or proposal.summary,
                                proposal.attention_options or ["确认发送", "暂不发送"])
            elif proposal.outbox_action == plan.outbox_action and proposal.outbox_message:
                plan.outbox_message, plan.summary = proposal.outbox_message, proposal.summary
        elif (proposal.outcome == plan.outcome
              and proposal.requires_approval == plan.requires_approval):
            plan.summary = proposal.summary
            if plan.attention_kind and proposal.attention_prompt:
                plan.attention_prompt = proposal.attention_prompt
        trace = {**result.trace(), "requires_approval": proposal.requires_approval}
    calls = [*state["tool_calls"], {"tool": "decide_plan", **trace}]
    return {"decision": plan.model_dump(mode="json"), "model_used": trace["model"],
            "tool_calls": calls, "tokens_in": sum(c.get("tokens_in", 0) for c in calls),
            "tokens_out": sum(c.get("tokens_out", 0) for c in calls)}


def await_approval(state: ActivationState) -> dict[str, Any]:
    plan = DecisionPlan.model_validate(state.get("decision", {}))
    response = interrupt({
        "ticket_id": state["ticket_id"], "event_id": state["event_id"],
        "attention_title": plan.attention_title, "attention_prompt": plan.attention_prompt,
        "attention_options": plan.attention_options,
    })
    return {"resume_payload": response}


def approval_route(state: ActivationState) -> str:
    return "await_approval" if state.get("decision", {})["requires_approval"] else END


class ActivationWorker:
    def __init__(self, settings: Settings) -> None:
        self.router = LlmRouter(settings)
        self.pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
            conninfo=settings.psycopg_database_url, max_size=10, open=False,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        )
        self.graph: Any = None

    async def start(self) -> None:
        await self.pool.open()
        saver = AsyncPostgresSaver(self.pool)
        await saver.setup()
        graph = StateGraph(ActivationState)
        graph.add_node(tool_step)
        graph.add_node(decide_plan)
        graph.add_node(await_approval)
        graph.add_edge(START, "tool_step")
        graph.add_conditional_edges("tool_step", next_step)
        graph.add_conditional_edges("decide_plan", approval_route, ["await_approval", END])
        graph.add_edge("await_approval", END)
        self.graph = graph.compile(checkpointer=saver)

    async def close(self) -> None:
        await self.pool.close()

    async def run(self, session: AsyncSession, ticket: TicketRow, event: EventRow,
                  thread_id: str | None = None) -> ActivationResult:
        start = perf_counter()
        thread = thread_id or f"{ticket.id}:{event.id}"
        config = {"configurable": {"thread_id": thread, "session": session, "router": self.router}}
        opp = (await session.get(OpportunityRow, ticket.entity_id)
               if ticket.entity_type == d.EntityType.OPPORTUNITY else None)
        if thread_id:
            input_state = Command(resume={**event.payload_json, "decision_event_id": event.id})
        else:
            payload = event.payload_json
            tools = ["search_memory", "get_timeline"]
            if event.type == d.EventType.USER_DROP and ticket.kind == d.TicketKind.INGEST:
                tools = ["search_memory"]
                if payload.get("kind", "debrief") == "debrief":
                    tools.append("emit_event")
            elif event.type == d.EventType.HR_MESSAGE:
                body = str(payload.get("text") or payload.get("message") or "")
                if any(word in body for word in INTERVIEW):
                    tools.append("check_schedule")
            input_state = ActivationState(
                ticket_id=ticket.id, ticket_kind=ticket.kind, ticket_title=ticket.title,
                ticket_autonomy=ticket.autonomy,
                opportunity_control=opp.control if opp else d.OpportunityControl.AGENT.value,
                opportunity_text=" | ".join((opp.company, opp.title, opp.city, opp.salary_text))
                if opp else "",
                event_id=event.id, event_type=event.type, event_payload=payload,
                tool_queue=tools, tool_calls=[], memory_hits=[], timeline=[],
            )
        ticket.status = d.TicketStatus.RUNNING
        state = await self.graph.ainvoke(input_state, config=config)
        plan = DecisionPlan.model_validate(state.get("decision", {}))
        calls = list(state["tool_calls"])
        paused = bool(state.get("__interrupt__"))
        if thread_id:
            choice = state["resume_payload"]["decision"]
            plan = approved(plan, choice, event.payload_json.get("note", ""))
            calls = [{"tool": "resume_checkpoint", "thread_id": thread, "decision": choice}]
            if opp and choice == "转由本人接管沟通":
                opp.control = d.OpportunityControl.HUMAN
        payload = state["event_payload"]
        if event.type in (d.EventType.USER_DROP, d.EventType.INTERVIEW_FEEDBACK):
            title = str(payload.get("title") or ticket.title)
            content = str(payload.get("content") or plan.summary)
            if plan.outcome == "learning_plan":
                title = plan.attention_title or title
                content = plan.attention_prompt or plan.summary
            await upsert_memory_chunk(session, scope=ticket.kind, entity_id=ticket.entity_id,
                                      title=title[:240], content=content)
        if not paused and plan.outbox_action and plan.outbox_message:
            session.add(OutboxRow(
                ticket_id=ticket.id, action=plan.outbox_action, lane=plan.outbox_lane,
                idempotency_key=f"outbox:{ticket.id}:{event.id}:{plan.outbox_action}",
                payload_json={"opportunity_id": ticket.entity_id, "message": plan.outbox_message,
                              "trigger_event_id": event.id},
            ))
        attention = None
        if paused or plan.attention_kind:
            attention = AttentionRow(
                ticket_id=ticket.id, kind=plan.attention_kind or d.AttentionKind.NEED_DECISION,
                title=(plan.attention_title or ticket.title)[:240],
                prompt=plan.attention_prompt or plan.summary,
                options_json=plan.attention_options or ["确认执行", "暂缓处理"],
                evidence_json={"trigger_event_id": event.id, "event_type": event.type,
                               "payload": payload, "schedule_check": state.get("schedule_check")},
                checkpoint_thread_id=thread if paused else None,
            )
            session.add(attention)
            await session.flush()
        if paused and attention:
            ticket.thread_id = thread
            calls.append({"tool": "interrupt", "thread_id": thread, "attention_id": attention.id})
        status = plan.next_ticket_status
        if status == d.TicketStatus.OPEN and await session.scalar(select(AttentionRow.id).filter_by(
            ticket_id=ticket.id, status=d.AttentionStatus.OPEN, kind=d.AttentionKind.NEED_DECISION
        ).limit(1)):
            status = d.TicketStatus.WAITING
        ticket.status, ticket.updated_at = status, utcnow()
        act = ActivationRow(
            ticket_id=ticket.id, trigger_event_id=event.id,
            model="" if thread_id else state["model_used"],
            tokens_in=0 if thread_id else state["tokens_in"],
            tokens_out=0 if thread_id else state["tokens_out"], summary=plan.summary,
            latency_ms=max(1, round((perf_counter() - start) * 1000)),
            tool_calls_json=calls, outcome=plan.outcome,
        )
        session.add(act)
        await session.flush()
        return ActivationResult(act.id, attention.id if attention else None, plan.summary, status)
