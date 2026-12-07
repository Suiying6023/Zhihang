"""Apply ticket autonomy rules and translate user decisions into outbound actions."""
from typing import Any, Literal

from pydantic import BaseModel, Field

from app import domain as d

INTERVIEW = ("面试", "一面", "二面", "三面", "终面", "约面", "约一下", "安排时间", "技术面")
COMMITMENT = ("薪资", "谈薪", "期望薪", "报价", "offer", "签约", "承诺", "年包", "期权")
TOPICS = ("向量库", "pgvector", "RAG", "分布式", "索引", "LangGraph", "PostgreSQL", "并发")


class StudyPlan(BaseModel):
    title: str = Field(min_length=1, max_length=40)
    exercise: str = Field(min_length=1)


class DecisionPlan(BaseModel):
    outcome: Literal[
        "silent_reply", "escalate_attention", "confirm_decision", "initialized",
        "human_controlled", "debrief_broadcast", "learning_plan", "followup_sent", "noted",
    ]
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


def topics(payload: dict[str, Any]) -> list[str]:
    body = f"{payload.get('title', '')} {payload.get('content', '')}".lower()
    return payload.get("weak_topics") or [t for t in TOPICS if t.lower() in body] or ["系统设计"]


def slot_of(message: str) -> str:
    if "周二" in message and any(t in message for t in ("三点", "15:00", "15点")):
        return "周二 15:00"
    return message


def approval(plan: DecisionPlan, title: str, prompt: str, options: list[str]) -> DecisionPlan:
    return plan.model_copy(update=dict(
        outcome="escalate_attention", requires_approval=True,
        next_ticket_status=d.TicketStatus.WAITING,
        attention_kind=d.AttentionKind.NEED_DECISION, attention_title=title,
        attention_prompt=prompt, attention_options=options, summary=f"待确认：{title}",
    ))


def decide(kind: str, event: str, payload: dict[str, Any], title: str, autonomy: str, control: str,
           hits: list[dict[str, Any]], schedule: dict[str, Any], emitted: bool) -> DecisionPlan:
    subject = str(payload.get("title") or title)
    if kind == d.TicketKind.INGEST and event == d.EventType.USER_DROP:
        return DecisionPlan(outcome="debrief_broadcast" if emitted else "noted",
                            summary=f"已收录「{subject}」" + ("并广播面试复盘" if emitted else ""),
                            next_ticket_status=d.TicketStatus.DELIVERED)
    if event == d.EventType.INTERVIEW_FEEDBACK:
        weak_topics = topics(payload)
        focus = "、".join(weak_topics)
        if kind == d.TicketKind.LEARNING:
            study_title = f"{weak_topics[0].split('：', 1)[0][:32]}速通计划"
            return DecisionPlan(
                outcome="learning_plan", summary=f"已新增「{study_title}」",
                attention_kind=d.AttentionKind.DELIVERABLE, attention_title=study_title,
                attention_prompt=f"复述{focus}涉及的原理，完成一个对照实验，记录结果并重答面试追问。",
                attention_options=["收到并纳入本周计划"],
            )
        return DecisionPlan(outcome="noted", summary=f"已记录复盘「{subject}」，待补强：{focus}")
    if control == d.OpportunityControl.HUMAN:
        return DecisionPlan(outcome="human_controlled", summary="本人已接管岗位，消息已记入时间线")
    if event == d.EventType.JOB_INGESTED:
        plan = DecisionPlan(outcome="initialized", summary=f"已创建「{title}」委托并拟好首条消息",
                            outbox_action="initial_outreach", outbox_lane=d.OutboxLane.PROACTIVE,
                            outbox_message=f"您好，我对 {title} 很感兴趣，期待进一步沟通。")
    elif event == d.EventType.FOLLOWUP_DUE:
        plan = DecisionPlan(outcome="followup_sent", summary="已读未回满 24 小时，已安排跟进",
                            outbox_action="followup_24h", outbox_lane=d.OutboxLane.PROACTIVE,
                            outbox_message="您好，想跟进一下岗位进展，期待您的反馈。")
    elif event == d.EventType.HR_MESSAGE:
        message = str(payload.get("text") or payload.get("message") or "")
        phrases = ("一周内可到岗", "两周内可到岗", "随时可到岗", "一个月内可到岗")
        matches = (p for hit in hits for p in phrases if p in hit["content"])
        availability = next(matches, "到岗时间待确认")
        plan = DecisionPlan(
            outcome="silent_reply", summary=f"已查阅履历并拟好回复：{availability}",
            outbox_action="reply_hr", outbox_message=f"您好，我目前{availability}。",
        )
        meeting = any(word in message for word in INTERVIEW)
        commitment = any(word in message.lower() for word in COMMITMENT)
        if commitment:
            return approval(plan, f"确认承诺回复 · {title}", message,
                            ["按目标薪资区间回复", "暂不报价，先确认职级", "转由本人接管沟通"])
        if meeting:
            slot = slot_of(message)
            if autonomy != d.AutonomyLevel.L2 or schedule.get("available") is False:
                confirm = "确认周二 15:00" if slot == "周二 15:00" else "确认预约该时间"
                return approval(plan, f"确认面试安排 · {title}", message,
                                [confirm, "建议改约其他时间", "暂不推进该岗位"])
            plan.outbox_message, plan.summary = "您好，面试时间方便，感谢邀请。", "已确认面试邀请"
    else:
        return DecisionPlan(outcome="noted", summary=f"已归档「{subject}」上下文")
    if autonomy == d.AutonomyLevel.L0:
        return approval(plan, f"确认外发 · {title}", plan.outbox_message or "",
                        ["确认发送", "暂不发送"])
    return plan


def approved(original: DecisionPlan, decision: str, note: str) -> DecisionPlan:
    plan = DecisionPlan(outcome="confirm_decision", summary=f"已记录决定「{decision}」")
    if decision == "转由本人接管沟通" or decision in ("暂不发送", "暂不跟进", "暂缓处理"):
        return plan
    if any(word in decision for word in ("暂不推进", "拒绝", "放弃", "取消")):
        plan.next_ticket_status = d.TicketStatus.CANCELLED
        return plan
    if decision.startswith("确认发送") and original.outbox_message:
        plan.outbox_action, plan.outbox_lane = original.outbox_action, original.outbox_lane
        plan.outbox_message = original.outbox_message
    else:
        plan.outbox_action = "confirm_decision"
        reply = decision
        if decision == "确认预约该时间":
            reply = "您邀请的时间我可以参加面试，感谢安排"
        elif decision.startswith("确认周"):
            reply = f"{decision.removeprefix('确认')} 我可以参加面试，感谢安排"
        plan.outbox_message = f"您好，{reply}。" + (f" {note}" if note else "")
    return plan
