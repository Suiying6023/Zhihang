"""Apply authorization and turn approved text into a delivery plan."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app import domain as d
from app.core.facts import PERSONAL_SUBJECTS, outward_error
from app.core.tools import INTERVIEW, ActivationState

SALARY_OFFER = (
    "薪",
    "报价",
    "offer",
    "签约",
    "年包",
    "期权",
    "待遇",
    "工资",
    "入职协议",
    "salary",
    "compensation",
)
PROMISE = (
    "承诺",
    "保证",
    "可以加班",
    "搬迁",
    "出差",
    "担保",
    "长期驻场",
    "接受调岗",
    "我答应",
)


class WorkerProposal(BaseModel):
    summary: str = Field(min_length=1)
    reply_draft: str = ""
    need_human: bool = False
    question: str = ""
    background_brief: str = ""
    suggested_options: list[str] = Field(default_factory=list)
    notes_update: str = ""
    proposed_interview_at: str | None = None


class DecisionPlan(BaseModel):
    outcome: str
    summary: str
    next_ticket_status: d.TicketStatus = d.TicketStatus.OPEN
    requires_approval: bool = False
    outbox_action: str | None = None
    outbox_lane: d.OutboxLane = d.OutboxLane.REACTIVE
    outbox_message: str | None = None
    attention_kind: d.AttentionKind | None = None
    attention_title: str | None = None
    attention_prompt: str | None = None
    attention_options: list[str] = Field(default_factory=list)
    background_brief: dict[str, Any] = Field(default_factory=dict)
    interview_at: datetime | None = None


def interview_reply(stamp: datetime) -> str:
    return f"我可以参加 {stamp:%Y-%m-%d %H:%M}（UTC+8）的面试。"


def personal_facts(state: ActivationState) -> list[dict[str, Any]]:
    return [
        f
        for f in state.context["facts"]
        if f["subject"] in PERSONAL_SUBJECTS
        and f["source_kind"] in (d.FactSourceKind.SELF_STATED, d.FactSourceKind.VERIFIED_EVIDENCE)
    ]


def sandbox_proposal(state: ActivationState) -> WorkerProposal:
    body = state.inbound_text
    if state.event_type == d.EventType.JOB_INGESTED:
        return WorkerProposal(
            summary="已拟好岗位沟通草案", reply_draft=f"想了解一下{state.title}的岗位要求。"
        )
    if state.event_type == d.EventType.FOLLOWUP_DUE:
        return WorkerProposal(
            summary="已拟好跟进消息", reply_draft=f"请问{state.title}目前的招聘进展如何？"
        )
    if state.event_type == d.EventType.HR_MESSAGE:
        if state.scheduled_at:
            return WorkerProposal(
                summary="收到面试时间",
                reply_draft=interview_reply(state.scheduled_at),
            )
        for fact in personal_facts(state):
            predicate = fact["predicate"]
            matches = predicate in body or (predicate == "availability" and "到岗" in body)
            if matches and isinstance(fact["value"], str) and fact["value"].strip():
                return WorkerProposal(
                    summary=f"已根据个人档案拟好{predicate}回复", reply_draft=fact["value"]
                )
        return WorkerProposal(summary="来信需要本人答复", need_human=True, question=body)
    subject = str(state.payload.get("title") or state.title)
    if (
        state.event_type == d.EventType.INTERVIEW_FEEDBACK
        and state.ticket_kind == d.TicketKind.LEARNING
    ):
        focus = "、".join(state.payload.get("weak_topics") or [subject])
        return WorkerProposal(
            summary=f"练习：{focus}",
            background_brief=f"重答「{focus}」，用一次实验或项目结果检验答案。",
        )
    return WorkerProposal(summary=f"已记录「{subject}」")


def decide(
    state: ActivationState, proposal: WorkerProposal, autonomy: str, control: str
) -> DecisionPlan:
    plan = DecisionPlan(outcome="noted", summary=proposal.summary)
    if state.event_type == d.EventType.USER_DROP:
        plan.outcome = "debrief_broadcast" if state.weak_topics else "noted"
        plan.next_ticket_status = d.TicketStatus.DELIVERED
        return plan
    if state.event_type == d.EventType.INTERVIEW_FEEDBACK:
        if state.ticket_kind == d.TicketKind.LEARNING:
            plan.outcome = "learning_plan"
            plan.attention_kind = d.AttentionKind.DELIVERABLE
            plan.attention_title = proposal.summary
            plan.attention_prompt = proposal.background_brief or proposal.summary
            plan.attention_options = ["已查看"]
        return plan
    if control == d.OpportunityControl.HUMAN:
        return DecisionPlan(outcome="human_controlled", summary="本人已接管，消息已记入档案")
    if state.ticket_kind != d.TicketKind.OPPORTUNITY:
        return plan
    if state.event_type == d.EventType.HR_MESSAGE:
        plan.outcome = "silent_reply"
        plan.outbox_action = "reply_hr"
    elif state.event_type in (d.EventType.JOB_INGESTED, d.EventType.FOLLOWUP_DUE):
        plan.outbox_lane = d.OutboxLane.PROACTIVE
        if state.event_type == d.EventType.JOB_INGESTED:
            plan.outcome = "initialized"
            plan.outbox_action = "initial_outreach"
        else:
            plan.outcome = "followup_sent"
            plan.outbox_action = "followup_24h"
    else:
        return plan
    draft = proposal.reply_draft.strip()
    issue = outward_error(draft, [f["value"] for f in personal_facts(state)])
    if issue:
        draft = ""
        proposal = proposal.model_copy(
            update={
                "question": issue,
                "need_human": True,
                "suggested_options": [],
                "background_brief": issue,
            }
        )
    plan.outbox_message = draft
    text = (state.inbound_text + " " + draft).casefold()
    commercial = any(term in text for term in SALARY_OFFER)
    meeting = state.scheduled_at is not None or any(term in text for term in INTERVIEW)
    ungrounded = draft
    for fact in personal_facts(state):
        if isinstance(fact["value"], str) and fact["value"]:
            ungrounded = ungrounded.replace(fact["value"], "")
    if state.scheduled_at:
        plan.interview_at = state.scheduled_at
        if draft == interview_reply(state.scheduled_at):
            plan.outbox_action = "confirm_interview"
            ungrounded = ""
    consent = ("加班", "搬迁", "出差", "担保", "长期驻场", "接受调岗", "承诺", "保证")
    promise = any(term in ungrounded for term in PROMISE) or any(term in text for term in consent)
    appointment_review = meeting and (
        autonomy != d.AutonomyLevel.L2
        or not state.schedule.get("available")
        or plan.outbox_action != "confirm_interview"
        or any(word in state.inbound_text for word in ("取消", "推迟", "改期", "无法"))
    )
    needs_approval = (
        autonomy == d.AutonomyLevel.L0
        or commercial
        or promise
        or not draft
        or proposal.need_human
        or appointment_review
    )
    if not needs_approval:
        return plan
    plan.outcome = "escalate_attention"
    plan.requires_approval = True
    plan.next_ticket_status = d.TicketStatus.WAITING
    plan.attention_kind = d.AttentionKind.NEED_DECISION
    plan.attention_title = proposal.question or f"确认回复 · {state.title}"
    plan.attention_prompt = proposal.question or state.inbound_text or draft
    options = [option for option in proposal.suggested_options
               if not outward_error(option, [f["value"] for f in personal_facts(state)])]
    if state.scheduled_at and state.schedule.get("available"):
        options.append("确认约面")
    if draft:
        options.append("确认发送")
    options.append("暂不发送")
    plan.attention_options = list(dict.fromkeys(options))
    plan.background_brief = {
        "summary": proposal.background_brief or plan.attention_prompt,
        "facts": state.context["facts"],
        "schedule": state.schedule,
        "sources": [{"id": s["id"], "title": s["title"]} for s in state.context["segments"]],
    }
    return plan


def approved(
    original: DecisionPlan, decision: str, note: str = "", reply_text: str | None = None
) -> DecisionPlan:
    plan = DecisionPlan(outcome="confirm_decision", summary="已记录回复决定")
    if decision in ("暂不推进该岗位", "取消委托", "关闭委托") and not reply_text:
        plan.next_ticket_status = d.TicketStatus.CANCELLED
        return plan
    if decision in ("暂不发送", "暂不跟进", "暂缓处理", "转由本人接管沟通") and not reply_text:
        return plan
    confirm = decision in ("确认发送", "确认执行", "确认约面", "确认预约该时间")
    if reply_text:
        plan.outbox_message = reply_text
    elif decision == "确认约面" and original.interview_at:
        plan.outbox_message = interview_reply(original.interview_at)
    elif confirm:
        if not original.outbox_message:
            raise ValueError("没有可发送的草案，请填写回复")
        plan.outbox_message = original.outbox_message
    else:
        plan.outbox_message = decision
    plan.outbox_action = "confirm_decision"
    if confirm and original.outbox_action:
        plan.outbox_action = original.outbox_action
    if original.interview_at and (
        decision == "确认约面" or plan.outbox_message == interview_reply(original.interview_at)
    ):
        plan.interview_at = original.interview_at
        plan.outbox_action = "confirm_interview"
    plan.outbox_lane = original.outbox_lane
    return plan
