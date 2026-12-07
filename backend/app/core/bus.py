"""Persist and deduplicate events, route entity subscriptions and stream workbench updates."""
import asyncio
from collections.abc import AsyncIterator, Iterable

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import domain as d
from app.core.memory import upsert_memory_chunk
from app.db import EventRow, OpportunityRow, SubscriptionRow, TicketRow, utcnow

SEED_JOBS = ("opp-jlc-ai-platform", "opp-minimax-agent-infra")


def seed_events(jobs: list[dict[str, str]]) -> Iterable[d.EventIn]:
    yield d.EventIn(type=d.EventType.FACT_UPDATED, entity_type=d.EntityType.FACT,
                    entity_id="candidate-profile", dedup_key="seed:candidate-profile:v1",
                    payload={"name": "陈知航", "availability": "两周内可到岗",
                             "cities": ["北京", "上海", "深圳"], "target_salary": "45k-65k",
                             "skills": ["Python", "Go", "PostgreSQL", "pgvector", "LangGraph"]})
    catalog = {job["opportunity_id"]: job for job in jobs}
    for opp_id, stage in zip(SEED_JOBS, ("screening", "interviewing"), strict=True):
        yield d.EventIn(type=d.EventType.JOB_INGESTED, entity_type=d.EntityType.OPPORTUNITY,
                        entity_id=opp_id, dedup_key=f"seed:job:{opp_id}:v1",
                        payload={**catalog[opp_id], "stage": stage})
    for opp_id, key, message in (
        (SEED_JOBS[0], "opp-jlc-availability", "您好，最快什么时候能到岗？"),
        (SEED_JOBS[1], "opp-minimax-interview", "周二下午三点方便技术一面吗？"),
    ):
        yield d.EventIn(type=d.EventType.HR_MESSAGE, entity_type=d.EntityType.OPPORTUNITY,
                        entity_id=opp_id, dedup_key=f"seed:hr:{key}:v1",
                        payload={"sender": catalog[opp_id]["company"] + " HR", "text": message})


async def lock_key(session: AsyncSession, key: str) -> None:
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                          {"key": key})


class EventStream:
    def __init__(self) -> None:
        self.subscribers: set[asyncio.Queue[d.StreamMessage]] = set()

    def publish(self, kind: d.StreamEventKind, summary: str, ticket_id: str | None = None) -> None:
        msg = d.StreamMessage(kind=kind, ticket_id=ticket_id, summary=summary, timestamp=utcnow())
        for queue in self.subscribers:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(msg)

    async def subscribe(self) -> AsyncIterator[d.StreamMessage]:
        queue: asyncio.Queue[d.StreamMessage] = asyncio.Queue(maxsize=100)
        self.subscribers.add(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self.subscribers.discard(queue)


async def insert_event(session: AsyncSession, req: d.EventIn) -> tuple[str, bool]:
    stmt = insert(EventRow).values(
        type=req.type, entity_type=req.entity_type, entity_id=req.entity_id,
        dedup_key=req.dedup_key, payload_json=req.payload,
    )
    new_id = await session.scalar(stmt.on_conflict_do_nothing(
        index_elements=[EventRow.dedup_key]
    ).returning(EventRow.id))
    if new_id is not None:
        return new_id, True
    existing = await session.execute(select(EventRow.id).where(EventRow.dedup_key == req.dedup_key))
    return existing.scalar_one(), False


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

    async def enqueue_event(self, session: AsyncSession, req: d.EventIn) -> d.EventOut:
        event_id, fresh = await insert_event(session, req)
        await session.commit()
        if fresh:
            self.stream.publish(d.StreamEventKind.EVENT, f"收到 {req.type} 事件（{req.entity_id}）")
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
        if event.type == d.EventType.JOB_INGESTED:
            job = d.JobFields.model_validate(payload)
            if entity == d.EntityType.OPPORTUNITY:
                opp = await session.get(OpportunityRow, key)
                if opp is None:
                    fields = job.model_dump()
                    fields["title"] = job.title or key
                    session.add(OpportunityRow(id=key, **fields))
                else:
                    for field in job.model_fields_set - {"control", "autonomy"}:
                        setattr(opp, field, getattr(job, field))
            if not own and not payload.get("ticket_id"):
                title = f"{job.company} · {job.title or key}"
                goal = str(payload.get("goal") or f"跟进 {title}")
                ticket = await owned_ticket(session, d.TicketKind.OPPORTUNITY, entity, key, title,
                                            goal, job.autonomy)
                own.append(ticket.id)
        elif event.type == d.EventType.USER_DROP and not own and not payload.get("ticket_id"):
            goal = str(payload.get("goal") or "整理材料并同步相关委托")
            ticket = await owned_ticket(session, d.TicketKind.INGEST, entity, key,
                                        payload["title"], goal, d.AutonomyLevel.L2)
            own.append(ticket.id)
        elif event.type == d.EventType.FACT_UPDATED:
            title = str(payload.get("title") or f"档案事实 · {key}")
            content = "；".join(f"{k}: {v}" for k, v in payload.items() if v)
            await upsert_memory_chunk(session, scope="fact", entity_id=key, title=title[:240],
                                      content=content or str(payload))
        if not own and isinstance(payload.get("ticket_id"), str):
            own.append(payload["ticket_id"])
        keys = [key]
        if event.type in (d.EventType.INTERVIEW_FEEDBACK, d.EventType.FACT_UPDATED):
            keys.append("*")
        context = subs.filter_by(mode=d.SubscriptionMode.CONTEXT)
        context = context.where(SubscriptionRow.entity_id.in_(keys))
        return sorted(set(own).union(await session.scalars(context)))
