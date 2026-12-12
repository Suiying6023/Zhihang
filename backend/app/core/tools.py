"""Tools available to a ticket activation. Writes are staged until the event commits."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import domain as d
from app.core.memory import Embedder, search_knowledge
from app.db import InterviewRow

INTERVIEW = ("面试", "约面", "一面", "二面", "终面", "约个时间", "安排时间")
MAX_TOOL_STEPS = 4
LOCAL_TZ = timezone(timedelta(hours=8))


class SearchKnowledge(BaseModel):
    """检索个人事实、复盘记忆与带来源的知识片段。"""

    query: str = Field(min_length=1, max_length=500)


class CheckSchedule(BaseModel):
    """查询指定 ISO 日期或时间的面试安排。未给时区时采用 UTC+8。"""

    date_hint: str = Field(min_length=1, max_length=64)


class UpdateDossier(BaseModel):
    """向当前岗位追加档案记录。HR 约束的值须引用本次来信原文。"""

    note: str = Field(min_length=1, max_length=2000)
    hr_fact_predicate: str | None = Field(default=None, min_length=1, max_length=200)
    hr_fact_value: str | None = Field(default=None, min_length=1, max_length=2000)

    @model_validator(mode="after")
    def fact_pair(self):
        if bool(self.hr_fact_predicate) != bool(self.hr_fact_value):
            raise ValueError("请同时提供事实字段和原文")
        return self


class EmitFeedback(BaseModel):
    """从本次面试复盘提取需要练习的主题，通知岗位和学习委托。"""

    weak_topics: list[str] = Field(min_length=1, max_length=16)


@dataclass
class ActivationState:
    ticket_id: str
    ticket_kind: str
    title: str
    event_type: str
    payload: dict[str, Any]
    guest_token_id: str | None
    opportunity_id: str | None
    context: dict[str, Any]
    scheduled_at: datetime | None
    schedule: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    hr_facts: list[tuple[str, str]] = field(default_factory=list)
    weak_topics: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_debrief(self) -> bool:
        return (
            self.ticket_kind == d.TicketKind.INGEST
            and self.event_type == d.EventType.USER_DROP
            and self.payload.get("kind", "debrief") == "debrief"
        )

    @property
    def inbound_text(self) -> str:
        return str(self.payload.get("text") or self.payload.get("message") or "")

    def tools(self) -> dict[str, type[BaseModel]]:
        available: dict[str, type[BaseModel]] = {
            "search_knowledge": SearchKnowledge,
            "check_schedule": CheckSchedule,
        }
        if self.opportunity_id and self.ticket_kind == d.TicketKind.OPPORTUNITY:
            available["update_dossier"] = UpdateDossier
        if self.is_debrief:
            available["emit_feedback"] = EmitFeedback
        return available


def requested_time(payload: dict[str, Any]) -> datetime | None:
    value = payload.get("scheduled_at")
    if not value:
        text = str(payload.get("text") or payload.get("message") or "")
        if not any(word in text for word in INTERVIEW):
            return None
        match = re.search(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?", text)
        if not match:
            return None
        value = match.group()
    try:
        stamp = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return stamp.astimezone(LOCAL_TZ) if stamp.tzinfo else stamp.replace(tzinfo=LOCAL_TZ)


async def check_schedule(session: AsyncSession, date_hint: str) -> dict[str, Any]:
    try:
        if len(date_hint) == 10:
            start = datetime.combine(date.fromisoformat(date_hint), time.min, LOCAL_TZ)
            when = (InterviewRow.scheduled_at >= start) & (
                InterviewRow.scheduled_at < start + timedelta(days=1)
            )
        else:
            stamp = datetime.fromisoformat(date_hint)
            start = stamp if stamp.tzinfo else stamp.replace(tzinfo=LOCAL_TZ)
            when = (InterviewRow.scheduled_at > start - timedelta(minutes=60)) & (
                InterviewRow.scheduled_at < start + timedelta(minutes=60)
            )
    except ValueError:
        return {"available": None, "question": "需要具体面试日期或时间"}
    stmt = select(InterviewRow).where(when, InterviewRow.status == "scheduled")
    booked = [
        {
            "opportunity_id": row.opportunity_id,
            "round_label": row.round_label,
            "scheduled_at": row.scheduled_at.isoformat(),
        }
        for row in await session.scalars(stmt.order_by(InterviewRow.scheduled_at))
    ]
    return {"date_hint": date_hint, "available": not booked, "interviews": booked}


async def run_tool(
    state: ActivationState,
    args: BaseModel,
    sessions: async_sessionmaker[AsyncSession],
    embedder: Embedder,
) -> Any:
    if isinstance(args, SearchKnowledge):
        async with sessions() as session:
            return await search_knowledge(session, args.query, embedder=embedder)
    if isinstance(args, CheckSchedule):
        async with sessions() as session:
            return await check_schedule(session, args.date_hint)
    if isinstance(args, EmitFeedback) and state.is_debrief:
        state.weak_topics = args.weak_topics
        return {"weak_topics": state.weak_topics}
    if isinstance(args, UpdateDossier) and state.opportunity_id:
        if args.hr_fact_predicate and args.hr_fact_value:
            if (
                state.event_type != d.EventType.HR_MESSAGE
                or args.hr_fact_value not in state.inbound_text
            ):
                return {"error": "HR 事实需引用本次来信"}
            fact = (args.hr_fact_predicate, args.hr_fact_value)
            if fact not in state.hr_facts:
                state.hr_facts.append(fact)
        if args.note not in state.notes:
            state.notes.append(args.note)
        return {"note": args.note}
    raise ValueError("当前委托没有该工具")
