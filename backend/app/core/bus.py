"""Persist and deduplicate events, route entity subscriptions and stream workbench updates."""
import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import domain as d
from app.core.memory import upsert_memory_chunk
from app.db import EventRow, FactRow, MessageRow, OpportunityRow, SubscriptionRow, TicketRow, utcnow


async def lock_key(session: AsyncSession, key: str) -> None:
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                          {"key": key})


class EventStream:
    def __init__(self) -> None:
        self.subscribers: dict[asyncio.Queue[d.StreamMessage | None], str | None] = {}

    def publish(self, kind: d.StreamEventKind, summary: str, ticket_id: str | None = None) -> None:
        msg = d.StreamMessage(kind=kind, ticket_id=ticket_id, summary=summary, timestamp=utcnow())
        for queue in self.subscribers:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(msg)

    @contextmanager
    def subscribe(
        self, guest_id: str | None = None,
    ) -> Iterator[asyncio.Queue[d.StreamMessage | None]]:
        queue: asyncio.Queue[d.StreamMessage | None] = asyncio.Queue(maxsize=100)
        self.subscribers[queue] = guest_id
        try:
            yield queue
        finally:
            self.subscribers.pop(queue, None)

    def revoke_guest(self, guest_id: str) -> None:
        for queue, subscriber in list(self.subscribers.items()):
            if subscriber == guest_id:
                del self.subscribers[queue]
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)


async def insert_event(
    session: AsyncSession, req: d.EventIn, *,
    created_at: datetime | None = None, guest_token_id: str | None = None,
) -> tuple[str, bool]:
    key = (f"followup-24h:{req.entity_id}:r1" if req.type == d.EventType.FOLLOWUP_DUE
           else req.dedup_key)
    stmt = insert(EventRow).values(
        type=req.type, entity_type=req.entity_type, entity_id=req.entity_id,
        dedup_key=key, payload_json=req.payload, created_at=created_at or utcnow(),
        guest_token_id=guest_token_id,
    )
    new_id = await session.scalar(stmt.on_conflict_do_nothing(
        index_elements=[EventRow.dedup_key]
    ).returning(EventRow.id))
    if new_id is not None:
        return new_id, True
    existing = await session.execute(select(EventRow.id).where(EventRow.dedup_key == key))
    return existing.scalar_one(), False


async def store_inbound(session: AsyncSession, opportunity_id: str, payload: d.InboundIn) -> str:
    fields = payload.model_dump(include={"text", "sender", "platform_msg_id", "sent_at"},
                                exclude_none=True)
    stmt = insert(MessageRow).values(opportunity_id=opportunity_id, direction="inbound", **fields)
    message_id = await session.scalar(stmt.on_conflict_do_nothing(
        index_elements=[MessageRow.opportunity_id, MessageRow.direction,
                        MessageRow.platform_msg_id]
    ).returning(MessageRow.id))
    if message_id is None:
        message_id = (await session.scalars(select(MessageRow.id).filter_by(
            opportunity_id=opportunity_id, direction="inbound",
            platform_msg_id=payload.platform_msg_id
        ))).one()
    return message_id


async def store_fact(session: AsyncSession, event: EventRow) -> None:
    key, payload = event.entity_id, event.payload_json
    title = str(payload.get("title") or f"档案事实 · {key}")
    if "predicate" in payload:
        fact = d.FactFields.model_validate(payload)
        session.add(
            FactRow(subject=key, skills_json=fact.skills, **fact.model_dump(exclude={"skills"}))
        )
        title = f"{fact.predicate} · {fact.source_kind}"
    else:
        for predicate, value in payload.items():
            if predicate not in {"ticket_id", "title"}:
                session.add(FactRow(subject=key, predicate=predicate, value=value,
                                    source_kind=d.FactSourceKind.SELF_STATED))
    content = "；".join(f"{k}: {v}" for k, v in payload.items() if v)
    await upsert_memory_chunk(session, scope="fact", entity_id=key, title=title[:240],
                              content=content or str(payload))


async def owned_ticket(session: AsyncSession, kind: d.TicketKind, entity_type: str, entity_id: str,
                       title: str, goal: str, autonomy: str) -> TicketRow:
    ticket = TicketRow(kind=kind, entity_type=entity_type, entity_id=entity_id, title=title[:240],
                       goal=goal, autonomy=autonomy)
    session.add(ticket)
    await session.flush()
    session.add(SubscriptionRow(ticket_id=ticket.id, entity_type=entity_type, entity_id=entity_id,
                                mode=d.SubscriptionMode.OWN))
    return ticket


class EventBus:
    def __init__(self, stream: EventStream) -> None:
        self.stream = stream

    async def enqueue_event(self, session: AsyncSession, req: d.EventIn,
                            guest_token_id: str | None = None) -> d.EventOut:
        event_id, fresh = await insert_event(session, req, guest_token_id=guest_token_id)
        await session.commit()
        return d.EventOut(event_id=event_id, deduplicated=not fresh,
                          status="queued" if fresh else "deduplicated",
                          summary="事件已入队" if fresh else "已收录相同事件")

    async def ensure_learning_ticket(self, session: AsyncSession) -> TicketRow:
        await lock_key(session, "learning:career-growth")
        existing = await session.scalar(select(TicketRow).filter_by(kind=d.TicketKind.LEARNING,
                                                                    entity_id="career-growth"))
        if existing:
            return existing
        ticket = await owned_ticket(session, d.TicketKind.LEARNING, d.EntityType.LEARNING,
                                    "career-growth", "核心技术与面试补强", "根据复盘制定学习计划",
                                    d.AutonomyLevel.L2)
        for entity in (d.EntityType.OPPORTUNITY, d.EntityType.FACT):
            session.add(SubscriptionRow(ticket_id=ticket.id, entity_type=entity, entity_id="*",
                                        mode=d.SubscriptionMode.CONTEXT))
        return ticket

    async def resolve_targets(self, session: AsyncSession, event: EventRow) -> list[str]:
        entity, key, payload = event.entity_type, event.entity_id, event.payload_json
        await lock_key(session, f"entity:{entity}:{key}")
        subs = select(SubscriptionRow.ticket_id).where(SubscriptionRow.entity_type == entity)
        owners = subs.filter_by(entity_id=key, mode=d.SubscriptionMode.OWN)
        own = list(await session.scalars(owners))
        if event.status == d.EventStatus.PENDING:
            await self.prepare_event(session, event, own)
        if not own and isinstance(payload.get("ticket_id"), str):
            own.append(payload["ticket_id"])
        keys = [key]
        if event.type == d.EventType.INTERVIEW_FEEDBACK:
            keys.append("*")
        elif key == "*":
            keys.clear()
        context = subs.filter_by(mode=d.SubscriptionMode.CONTEXT)
        context = context.where(SubscriptionRow.entity_id.in_(keys))
        return sorted(set(own).union(await session.scalars(context)))

    async def prepare_event(self, session: AsyncSession, event: EventRow, own: list[str]) -> None:
        entity, key, payload = event.entity_type, event.entity_id, event.payload_json
        if event.type == d.EventType.JOB_INGESTED:
            job = d.JobFields.model_validate(payload)
            if entity == d.EntityType.OPPORTUNITY:
                opp = await session.get(OpportunityRow, key)
                if opp is None:
                    fields = job.model_dump(include=set(d.OpportunityFields.model_fields))
                    fields["title"] = job.title or key
                    session.add(OpportunityRow(id=key, **fields))
                else:
                    for field in (
                        job.model_fields_set & d.OpportunityFields.model_fields.keys()
                    ) - {"control"}:
                        setattr(opp, field, getattr(job, field))
            if not own and not payload.get("ticket_id"):
                title = f"{job.company} · {job.title or key}"
                goal = str(payload.get("goal") or f"跟进 {title}")
                ticket = await owned_ticket(session, d.TicketKind.OPPORTUNITY, entity, key, title,
                                            goal, job.autonomy)
                own.append(ticket.id)
        elif event.type == d.EventType.HR_MESSAGE and entity == d.EntityType.OPPORTUNITY:
            recorded = select(MessageRow.id).filter_by(opportunity_id=key, direction="inbound")
            if platform_id := payload.get("platform_msg_id"):
                recorded = recorded.filter_by(platform_msg_id=platform_id)
            else:
                message_id = payload.get("message_id") or event.dedup_key.removeprefix("inbound:")
                recorded = recorded.filter_by(id=message_id)
            if not await session.scalar(recorded) and await session.get(OpportunityRow, key):
                await store_inbound(session, key, d.InboundIn.model_validate(payload))
        elif event.type == d.EventType.USER_DROP and not own and not payload.get("ticket_id"):
            goal = str(payload.get("goal") or "整理材料并同步相关委托")
            ticket = await owned_ticket(session, d.TicketKind.INGEST, entity, key,
                                        payload["title"], goal, d.AutonomyLevel.L2)
            own.append(ticket.id)
