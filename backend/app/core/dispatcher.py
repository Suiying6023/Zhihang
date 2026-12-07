"""Consume events and deliver outgoing messages with ticket locks and idempotent retries."""
import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import timedelta
from typing import Any, Protocol

from sqlalchemy import exists, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app import domain as d
from app.config import Settings
from app.core.bus import SEED_JOBS, EventBus, lock_key, seed_events
from app.core.worker import ActivationResult, ActivationWorker
from app.db import (
    ActivationRow,
    AttentionRow,
    Database,
    EventRow,
    OpportunityRow,
    OutboxRow,
    TicketRow,
    utcnow,
)

logger = logging.getLogger(__name__)
UNCONSUMED = (d.EventStatus.PENDING, d.EventStatus.PROCESSING)


class OutboxChannel(Protocol):
    async def send_message(
        self, opportunity_id: str, text: str, lane: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]: ...
    async def list_open_jobs(self) -> dict[str, Any]: ...
    async def simulate_hr_reply(self, opportunity_id: str, *, text: str) -> dict[str, Any]: ...


class AsyncDispatcher:
    def __init__(self, db: Database, settings: Settings, bus: EventBus,
                 worker: ActivationWorker, channel: OutboxChannel) -> None:
        self.db, self.settings, self.bus = db, settings, bus
        self.worker, self.channel, self.stream = worker, channel, bus.stream
        self.wakeup = asyncio.Event()
        self.tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        self.tasks = [asyncio.create_task(self.consume(step)) for step in
                      (self.dispatch_one, self.dispatch_one, self.send_one)]

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()

    async def consume(self, step: Callable[[], Awaitable[bool]]) -> None:
        while True:
            self.wakeup.clear()
            try:
                if await step():
                    continue
            except Exception:
                logger.exception("Consumer failed in %s", step.__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(self.wakeup.wait(), self.settings.dispatcher_poll_interval)

    async def dispatch_one(self) -> bool:
        # Hold the claim through commit. Earlier events for the same entity must route first.
        earlier = aliased(EventRow)
        predecessor = exists().where(
            earlier.entity_type == EventRow.entity_type, earlier.entity_id == EventRow.entity_id,
            earlier.status.in_(UNCONSUMED),
            tuple_(earlier.created_at, earlier.id) < tuple_(EventRow.created_at, EventRow.id),
        )
        claim = select(EventRow).where(EventRow.status.in_(UNCONSUMED), ~predecessor)
        results: list[tuple[str, ActivationResult]] = []
        async with self.db.session_factory.begin() as session:
            event = await session.scalar(claim.order_by(EventRow.created_at, EventRow.id)
                                         .limit(1).with_for_update(skip_locked=True))
            if event is None:
                return False
            completed = set()
            if event.status == d.EventStatus.PROCESSING:
                prior = select(ActivationRow.ticket_id).filter_by(trigger_event_id=event.id)
                completed.update(await session.scalars(prior))
            event.status = d.EventStatus.PROCESSING
            targets = await self.bus.resolve_targets(session, event)
            if (event.type == d.EventType.HR_MESSAGE
                    and event.entity_type == d.EntityType.OPPORTUNITY):
                body = event.payload_json.get("text") or event.payload_json.get("message")
                await self.channel.simulate_hr_reply(event.entity_id, text=str(body or ""))
            for tid in targets:
                if tid in completed:
                    continue
                await lock_key(session, tid)
                ticket = await session.get(TicketRow, tid)
                if ticket and ticket.status != d.TicketStatus.CANCELLED:
                    results.append((tid, await self.worker.run(session, ticket, event)))
            handled = results or completed or not targets
            event.status = d.EventStatus.DONE if handled else d.EventStatus.IGNORED
            event.consumed_at = utcnow()
        for tid, result in results:
            self.stream.publish(d.StreamEventKind.ACTIVATION, result.summary, tid)
            if result.attention_id:
                self.stream.publish(d.StreamEventKind.ATTENTION, f"新增待办：{result.summary}", tid)
        self.wakeup.set()
        return True

    async def send_one(self) -> bool:
        due = select(OutboxRow).where(
            OutboxRow.status.in_((d.OutboxStatus.PENDING, d.OutboxStatus.BACKOFF)),
            or_(OutboxRow.scheduled_after.is_(None), OutboxRow.scheduled_after <= utcnow()),
        ).order_by(OutboxRow.created_at).limit(1).with_for_update(skip_locked=True)
        async with self.db.session_factory.begin() as session:
            row = await session.scalar(due)
            if row is None:
                return False
            await lock_key(session, row.ticket_id)
            ticket = await session.get(TicketRow, row.ticket_id)
            if ticket is None or ticket.status == d.TicketStatus.CANCELLED:
                row.status = d.OutboxStatus.CANCELLED
            else:
                await self.deliver(session, ticket, row)
        self.stream.publish(d.StreamEventKind.OUTBOX, f"{row.action} · {row.status}", row.ticket_id)
        return True

    async def deliver(self, session: AsyncSession, ticket: TicketRow, row: OutboxRow) -> None:
        opp = (await session.get(OpportunityRow, ticket.entity_id)
               if ticket.entity_type == d.EntityType.OPPORTUNITY else None)
        if opp and opp.control == d.OpportunityControl.HUMAN:
            row.status, row.receipt_json = d.OutboxStatus.BLOCKED, {"ok": False, "reason": "human"}
            return
        receipt = await self.channel.send_message(
            row.payload_json["opportunity_id"], row.payload_json["message"], row.lane,
            idempotency_key=row.idempotency_key,
        )
        row.receipt_json = receipt
        if receipt.get("ok"):
            row.status, row.scheduled_after = d.OutboxStatus.SENT, None
        elif receipt.get("status_code") == 429:
            row.status, row.retry_count = d.OutboxStatus.BACKOFF, row.retry_count + 1
            delay = self.settings.outbox_backoff_seconds * min(row.retry_count, 5)
            row.scheduled_after = utcnow() + timedelta(seconds=delay)
        else:
            row.status = d.OutboxStatus.BLOCKED

    async def wait_for_idle(self) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(5, 4 * self.settings.llm_timeout_seconds)
        busy = select(or_(exists().where(EventRow.status.in_(UNCONSUMED)),
                          exists().where(OutboxRow.status == d.OutboxStatus.PENDING)))
        while loop.time() < deadline:
            async with self.db.session_factory() as session:
                if not await session.scalar(busy):
                    return True
            await asyncio.sleep(0.03)
        return False

    async def enqueue(self, req: d.EventIn, *, sync: bool = False) -> d.EventOut:
        async with self.db.session_factory() as session:
            out = await self.bus.enqueue_event(session, req)
        self.wakeup.set()
        if not sync or out.deduplicated or not await self.wait_for_idle():
            return out
        async with self.db.session_factory() as session:
            stmt = select(ActivationRow).filter_by(trigger_event_id=out.event_id)
            act = await session.scalar(stmt.order_by(ActivationRow.created_at).limit(1))
            if act:
                source = AttentionRow.evidence_json["trigger_event_id"].astext
                cards = select(AttentionRow.id).filter_by(ticket_id=act.ticket_id)
                out.attention_id = await session.scalar(cards.where(source == out.event_id))
                out.routed_ticket_id, out.activation_id = act.ticket_id, act.id
                out.summary = act.summary
            else:
                out.summary = "事件已处理"
            out.status = "done"
        return out

    async def resolve_attention(self, attention_id: str, req: d.ResolveIn) -> d.ResolveOut:
        async with self.db.session_factory.begin() as session:
            tid = await session.scalar(select(AttentionRow.ticket_id).filter_by(id=attention_id))
            if tid is None:
                raise LookupError("找不到该收件箱条目")
            await lock_key(session, tid)
            att = await session.get_one(AttentionRow, attention_id)
            if att.status == d.AttentionStatus.RESOLVED:
                raise ValueError("该条目已处理")
            ticket = await session.get_one(TicketRow, tid)
            if ticket.status == d.TicketStatus.CANCELLED and att.checkpoint_thread_id:
                raise ValueError("该委托已取消")
            att.status, att.resolution_json = d.AttentionStatus.RESOLVED, req.model_dump()
            payload = {**req.model_dump(), "attention_id": att.id, "ticket_id": ticket.id}
            event = EventRow(type=d.EventType.USER_DECISION, entity_type=ticket.entity_type,
                             entity_id=ticket.entity_id, dedup_key=f"user-decision:{att.id}",
                             payload_json=payload,
                             status=d.EventStatus.DONE, consumed_at=utcnow())
            session.add(event)
            await session.flush()
            result = (await self.worker.run(session, ticket, event, att.checkpoint_thread_id)
                      if att.checkpoint_thread_id else None)
        self.wakeup.set()
        self.stream.publish(d.StreamEventKind.RESOLVED, f"已处理「{att.title}」", ticket.id)
        await self.wait_for_idle()
        return d.ResolveOut(event_id=event.id, ticket_status=d.TicketStatus(ticket.status),
                            activation_id=result.activation_id if result else None)

    async def seed_workspace(self) -> d.SeedOut:
        async with self.db.session_factory.begin() as session:
            learn = await self.bus.ensure_learning_ticket(session)
        catalog = await self.channel.list_open_jobs()
        fresh = False
        for event in seed_events(catalog["jobs"]):
            result = await self.enqueue(event, sync=True)
            fresh |= not result.deduplicated
        await self.wait_for_idle()
        async with self.db.session_factory() as session:
            ids = await session.scalars(select(TicketRow.id).where(or_(
                TicketRow.id == learn.id, TicketRow.entity_id.in_(SEED_JOBS))))
            return d.SeedOut(seeded=fresh, ticket_ids=list(ids),
                             summary="已初始化两个岗位与学习委托" if fresh else "工作台已初始化")
