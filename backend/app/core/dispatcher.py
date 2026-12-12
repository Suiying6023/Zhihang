"""Consume events and deliver outgoing messages with ticket locks and idempotent retries."""
import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import timedelta, timezone
from functools import partial
from time import perf_counter

from sqlalchemy import DateTime, case, cast, exists, func, or_, select, true, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from app import domain as d
from app.config import Settings
from app.core.bus import EventBus, insert_event, lock_key, store_fact
from app.core.decision import QUESTIONS, DecisionClient, resolve_answers
from app.core.facts import PERSONAL_SUBJECTS
from app.core.policy import WorkerProposal
from app.core.scorer import (
    evaluate_stage_a,
    job_fields,
    personal_skills,
    recompute_scores,
    refresh_pools,
    score_job,
    structured_filters,
)
from app.core.tools import ActivationState
from app.core.worker import ActivationResult, ActivationWorker, resume_approval
from app.db import (
    ActivationRow,
    AttentionRow,
    Database,
    EventRow,
    FactRow,
    MessageRow,
    OpportunityRow,
    OutboxRow,
    TicketRow,
    load_screening_rules,
    utcnow,
)

logger = logging.getLogger(__name__)
WORK_TZ = timezone(timedelta(hours=8))
UNCONSUMED = (d.EventStatus.PENDING, d.EventStatus.PROCESSING)


def latest_message(opportunity_id: str | InstrumentedAttribute[str]):
    return (select(MessageRow.direction, MessageRow.sent_at)
            .where(MessageRow.opportunity_id == opportunity_id)
            .order_by(MessageRow.sent_at.desc(), MessageRow.direction).limit(1))


def sent_followups():
    sent_at = func.coalesce(cast(OutboxRow.receipt_json["sent_at"].astext, DateTime(timezone=True)),
                            OutboxRow.created_at)
    return (select(TicketRow.entity_id.label("opportunity_id"), sent_at.label("sent_at"))
            .join_from(OutboxRow, TicketRow)
            .where(TicketRow.entity_type == d.EntityType.OPPORTUNITY,
                   OutboxRow.status == d.OutboxStatus.SENT, OutboxRow.action == "followup_24h"))


def record_sent(session: AsyncSession, row: OutboxRow, sent: d.MarkSentIn) -> None:
    row.status, row.scheduled_after = d.OutboxStatus.SENT, None
    sent_at = sent.sent_at or utcnow()
    row.receipt_json = {**(row.receipt_json or {}), "sent_at": sent_at.isoformat()}
    session.add(MessageRow(opportunity_id=row.payload_json["opportunity_id"], direction="outbound",
                           text=row.payload_json["message"], sender=sent.sender,
                           sent_at=sent_at, platform_msg_id=sent.platform_msg_id))


class AsyncDispatcher:
    def __init__(self, db: Database, settings: Settings, bus: EventBus,
                 worker: ActivationWorker, channel: d.MessagingPort) -> None:
        self.db = db
        self.settings = settings
        self.decisions = DecisionClient(settings)
        self.bus = bus
        self.worker = worker
        self.channel = channel
        self.stream = bus.stream
        self.dispatch_wakeup = asyncio.Event()
        self.outbox_wakeup = asyncio.Event()
        self.tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        self.tasks = [
            asyncio.create_task(self.consume(step, wakeup))
            for step, wakeup in (
                (self.dispatch_one, self.dispatch_wakeup),
                (self.dispatch_one, self.dispatch_wakeup),
                (partial(self.send_one, d.OutboxLane.REACTIVE), self.outbox_wakeup),
                (partial(self.send_one, d.OutboxLane.PROACTIVE), self.outbox_wakeup),
            )
        ]
        self.tasks.append(asyncio.create_task(self.followup_loop()))

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()

    async def consume(self, step: Callable[[], Awaitable[bool]], wakeup: asyncio.Event) -> None:
        while True:
            wakeup.clear()
            try:
                if await step():
                    continue
            except Exception:
                logger.exception("Consumer failed in %s", step)
            with suppress(TimeoutError):
                await asyncio.wait_for(wakeup.wait(), self.settings.dispatcher_poll_interval)

    async def dispatch_one(self) -> bool:
        earlier = aliased(EventRow)
        predecessor = exists().where(
            earlier.entity_type == EventRow.entity_type, earlier.entity_id == EventRow.entity_id,
            earlier.status.in_(UNCONSUMED),
            tuple_(earlier.created_at, earlier.id) < tuple_(EventRow.created_at, EventRow.id),
        )
        claim = select(EventRow).where(EventRow.status.in_(UNCONSUMED), ~predecessor,
                                       or_(EventRow.claim_until.is_(None),
                                           EventRow.claim_until <= utcnow()))
        results: list[tuple[str, ActivationResult]] = []
        async with self.db.session_factory.begin() as session:
            rules = await load_screening_rules(session)
            event = await session.scalar(claim.order_by(EventRow.created_at, EventRow.id)
                                         .limit(1).with_for_update(skip_locked=True))
            if event is None:
                return False
            targets = await self.bus.resolve_targets(session, event)
            job = None
            if (
                event.type == d.EventType.JOB_INGESTED
                and event.entity_type == d.EntityType.OPPORTUNITY
            ):
                opp = await session.get_one(OpportunityRow, event.entity_id)
                job = job_fields(opp, event.payload_json)
            completed = set(await session.scalars(select(ActivationRow.ticket_id).filter_by(
                trigger_event_id=event.id)))
            states: list[ActivationState] = []
            for tid in targets:
                ticket = await session.get(TicketRow, tid)
                if tid not in completed and ticket and ticket.status != d.TicketStatus.CANCELLED:
                    states.append(await self.worker.snapshot(session, ticket, event))
            lease = utcnow() + timedelta(seconds=120)
            event.status = d.EventStatus.PROCESSING
            event.claim_until = lease
        labels_by_event: dict[str, str] = {
            d.EventType.HR_MESSAGE: "正在分析来信并拟定回复",
            d.EventType.USER_DROP: "正在整理资料并关联岗位",
            d.EventType.INTERVIEW_FEEDBACK: "正在生成复盘练习",
            d.EventType.JOB_INGESTED: "正在分析岗位",
        }
        for state in states:
            self.stream.publish(
                d.StreamEventKind.PROCESSING,
                labels_by_event.get(event.type, "正在处理"),
                state.ticket_id,
            )
        try:
            labels = {}
            reasons = []
            if job and job.body_version_id:
                labels = resolve_answers(job.p9_labels)
                cached = await self.decisions.labels(
                    self.db.session_factory,
                    event.entity_id,
                    job.body_version_id,
                    job.title,
                    job.jd_summary,
                    allow_remote=not structured_filters(job, rules=rules)
                    and not QUESTIONS.keys() <= labels.keys(),
                    guest_token_id=event.guest_token_id,
                    ticket_id=states[0].ticket_id if states else None,
                )
                labels.update(cached)
                reasons = evaluate_stage_a(job, labels, rules=rules)
            plans = []
            for state in states:
                start = perf_counter()
                if reasons:
                    plan = WorkerProposal(summary="；".join(reasons))
                else:
                    plan = await self.worker.plan(state)
                plans.append((state, plan, start))
            async with self.db.session_factory.begin() as session:
                current = await session.get_one(EventRow, event.id, with_for_update=True)
                if current.claim_until != lease or current.status != d.EventStatus.PROCESSING:
                    return True
                if job:
                    await lock_key(session, "opportunity-ranking")
                    opp = await session.get_one(OpportunityRow, current.entity_id)
                    await score_job(
                        session, opp, job, labels, await personal_skills(session), rules
                    )
                    await refresh_pools(session, rules=rules)
                for state, plan, start in plans:
                    tid = state.ticket_id
                    await lock_key(session, tid)
                    ticket = await session.get(TicketRow, tid)
                    if ticket and ticket.status != d.TicketStatus.CANCELLED:
                        result = await self.worker.persist(
                            session, ticket, current, state, plan, start)
                        results.append((tid, result))
                if (current.type == d.EventType.USER_DROP
                        and current.payload_json.get("kind") == d.DropKind.PROFILE):
                    session.add(FactRow(
                        subject="self",
                        predicate=str(current.payload_json["title"]),
                        value=str(current.payload_json["content"]),
                        source_kind=d.FactSourceKind.SELF_STATED,
                    ))
                    await lock_key(session, "opportunity-ranking")
                    await recompute_scores(session)
                if current.type == d.EventType.FACT_UPDATED:
                    await store_fact(session, current)
                    if current.entity_id in PERSONAL_SUBJECTS:
                        await lock_key(session, "opportunity-ranking")
                        await recompute_scores(session)
                current.status = (d.EventStatus.DONE if results or completed or not targets
                                  else d.EventStatus.IGNORED)
                current.consumed_at, current.claim_until = utcnow(), None
        except (Exception, asyncio.CancelledError):
            for tid in (state.ticket_id for state in states):
                self.stream.publish(d.StreamEventKind.ERROR, "处理失败，请稍后重试", tid)
            async with self.db.session_factory.begin() as session:
                await session.execute(update(EventRow).filter_by(id=event.id, claim_until=lease)
                                      .values(claim_until=None))
            raise
        for tid, result in results:
            self.stream.publish(d.StreamEventKind.ACTIVATION, result.summary, tid)
            if result.attention_id:
                self.stream.publish(d.StreamEventKind.ATTENTION, f"新增待办：{result.summary}", tid)
        self.dispatch_wakeup.set()
        self.outbox_wakeup.set()
        return True

    async def followup_loop(self) -> None:
        while True:
            try:
                await self.scan_followups()
            except Exception:
                logger.exception("Follow-up scan failed")
            await asyncio.sleep(self.settings.followup_scan_interval)

    async def scan_followups(self) -> int:
        now = utcnow().astimezone(WORK_TZ)
        if not 9 <= now.hour < 19:
            return 0
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        latest = latest_message(OpportunityRow.id).lateral()
        active = exists().where(
            TicketRow.entity_id == OpportunityRow.id,
            TicketRow.entity_type == d.EntityType.OPPORTUNITY,
            TicketRow.status.in_((d.TicketStatus.OPEN, d.TicketStatus.RUNNING,
                                  d.TicketStatus.WAITING)),
        )
        followups = (select(EventRow.entity_id.label("opportunity_id"),
                            EventRow.created_at.label("occurred_at"))
                     .where(EventRow.type == d.EventType.FOLLOWUP_DUE,
                            EventRow.entity_type == d.EntityType.OPPORTUNITY)
                     .union_all(sent_followups()).subquery())
        prior = exists().where(followups.c.opportunity_id == OpportunityRow.id)
        queued = 0
        async with self.db.session_factory.begin() as session:
            await lock_key(session, f"followup:{day.date()}")
            count = await session.scalar(select(func.count(followups.c.opportunity_id.distinct()))
                                         .where(followups.c.occurred_at >= day,
                                                followups.c.occurred_at < day + timedelta(days=1)))
            remaining = self.settings.daily_proactive_limit - (count or 0)
            if remaining <= 0:
                return 0
            jobs = (select(OpportunityRow.id)
                    .join(latest, true())
                    .where(active, ~prior, OpportunityRow.control == d.OpportunityControl.AGENT,
                           latest.c.direction == "outbound",
                           latest.c.sent_at <= now - timedelta(days=1))
                    .order_by(latest.c.sent_at, OpportunityRow.id).limit(remaining))
            for job in await session.scalars(jobs):
                origin = (select(EventRow.guest_token_id)
                          .join(OutboxRow,
                                OutboxRow.payload_json["trigger_event_id"].astext == EventRow.id)
                          .where(OutboxRow.payload_json["opportunity_id"].astext == job,
                                 OutboxRow.status == d.OutboxStatus.SENT)
                          .order_by(OutboxRow.created_at.desc()).limit(1))
                guest_token_id = await session.scalar(origin)
                _, fresh = await insert_event(session, d.EventIn(
                    type=d.EventType.FOLLOWUP_DUE, entity_type=d.EntityType.OPPORTUNITY,
                    entity_id=job, dedup_key=f"followup-24h:{job}:r1",
                ), created_at=now, guest_token_id=guest_token_id)
                queued += int(fresh)
        if queued:
            self.dispatch_wakeup.set()
        return queued

    async def send_one(self, lane: d.OutboxLane | None = None) -> bool:
        now = utcnow()
        due = select(OutboxRow).where(
            OutboxRow.status.in_((d.OutboxStatus.PENDING, d.OutboxStatus.BACKOFF,
                                  d.OutboxStatus.SENDING)),
            or_(OutboxRow.scheduled_after.is_(None), OutboxRow.scheduled_after <= now),
        )
        if lane is not None:
            due = due.where(OutboxRow.lane == lane)
        priority = case((OutboxRow.lane == d.OutboxLane.REACTIVE, 0), else_=1)
        due = (
            due.order_by(priority, OutboxRow.created_at, OutboxRow.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        async with self.db.session_factory.begin() as session:
            await lock_key(session, "outbox-claim")
            row = await session.scalar(due)
            if row is None:
                return False
            await lock_key(session, row.ticket_id)
            ticket = await session.get_one(TicketRow, row.ticket_id)
            if row.status == d.OutboxStatus.SENDING:
                row.receipt_json = {"ok": False, "outcome": "unknown", "reason": "lease_expired"}
                await self.block_outbox(
                    session, row, "unknown", "发送回执缺失，请到渠道核对是否已发出。"
                )
            elif await self.can_send(session, ticket, row):
                lease = now + timedelta(seconds=120)
                row.status = d.OutboxStatus.SENDING
                row.scheduled_after = lease
        if row.status == d.OutboxStatus.SENDING:
            receipt: d.DeliveryReceipt
            try:
                receipt = await self.channel.send_message(
                    row.payload_json["opportunity_id"], row.payload_json["message"], row.lane,
                    idempotency_key=row.idempotency_key,
                )
            except Exception as exc:
                receipt = {"ok": False, "outcome": "unknown", "reason": type(exc).__name__}
            async with self.db.session_factory.begin() as session:
                await lock_key(session, "outbox-claim")
                current = await session.get_one(OutboxRow, row.id, with_for_update=True)
                if (current.status != d.OutboxStatus.SENDING
                        or current.scheduled_after != row.scheduled_after):
                    return True
                await lock_key(session, current.ticket_id)
                ticket = await session.get_one(TicketRow, current.ticket_id)
                current.scheduled_after = None
                current.receipt_json = dict(receipt)
                if receipt.get("ok"):
                    sent = d.MarkSentIn(platform_msg_id=receipt.get("platform_msg_id"))
                    record_sent(session, current, sent)
                elif receipt.get("outcome") == "unknown":
                    await self.block_outbox(
                        session, current, "unknown", "请先到渠道核对是否已发出，再处理这条消息。"
                    )
                elif (
                    receipt.get("reason") == "daily_limit"
                    and current.lane == d.OutboxLane.PROACTIVE
                ):
                    tomorrow = utcnow().astimezone(WORK_TZ) + timedelta(days=1)
                    opening = tomorrow.replace(hour=9, minute=0, second=0, microsecond=0)
                    current.proactive_after = opening
                    current.scheduled_after = opening
                    current.status = d.OutboxStatus.BACKOFF
                    pending = update(OutboxRow).where(
                        OutboxRow.lane == d.OutboxLane.PROACTIVE,
                        OutboxRow.status.in_((d.OutboxStatus.PENDING, d.OutboxStatus.BACKOFF)),
                        or_(
                            OutboxRow.scheduled_after.is_(None), OutboxRow.scheduled_after < opening
                        ),
                    )
                    await session.execute(
                        pending.values(status=d.OutboxStatus.BACKOFF, scheduled_after=opening)
                    )
                elif await self.control_allows_send(session, ticket, current):
                    await self.apply_failure(session, current, receipt)
                row = current
        self.stream.publish(d.StreamEventKind.OUTBOX, f"{row.action} · {row.status}", row.ticket_id)
        return True

    async def control_allows_send(self, session: AsyncSession, ticket: TicketRow,
                                  row: OutboxRow) -> bool:
        if ticket.status == d.TicketStatus.CANCELLED:
            row.status = d.OutboxStatus.CANCELLED
            return False
        opp = await session.get(OpportunityRow, row.payload_json["opportunity_id"])
        if opp and row.action == "initial_outreach" and opp.pool_bucket not in ("", "top150"):
            row.status = d.OutboxStatus.BLOCKED
            row.receipt_json = {"ok": False, "reason": "ranking_changed"}
            return False
        if opp and opp.control == d.OpportunityControl.HUMAN:
            row.status = d.OutboxStatus.BLOCKED
            row.receipt_json = {"ok": False, "reason": "human"}
            return False
        return True

    async def can_send(self, session: AsyncSession, ticket: TicketRow, row: OutboxRow) -> bool:
        if not await self.control_allows_send(session, ticket, row):
            return False
        if row.action == "followup_24h":
            now = utcnow().astimezone(WORK_TZ)
            day = now.replace(hour=0, minute=0, second=0, microsecond=0)
            opening = day.replace(hour=9)
            latest = (await session.execute(latest_message(ticket.entity_id))).one_or_none()
            if (not latest or latest.direction != "outbound"
                    or latest.sent_at > now - timedelta(days=1)):
                row.status = d.OutboxStatus.CANCELLED
                return False
            await lock_key(session, f"followup:{day.date()}")
            delivered = sent_followups().subquery()
            sent = await session.scalar(select(func.count()).select_from(delivered).where(
                delivered.c.sent_at >= day, delivered.c.sent_at < day + timedelta(days=1)))
            sending = await session.scalar(select(func.count()).select_from(OutboxRow).where(
                OutboxRow.status == d.OutboxStatus.SENDING, OutboxRow.action == "followup_24h",
                OutboxRow.id != row.id, OutboxRow.scheduled_after > now))
            at_limit = (sent or 0) + (sending or 0) >= self.settings.daily_proactive_limit
            if not 9 <= now.hour < 19 or at_limit:
                row.status = d.OutboxStatus.BACKOFF
                tomorrow = now >= opening or at_limit
                row.scheduled_after = opening + timedelta(days=int(tomorrow))
                return False
        if row.lane == d.OutboxLane.PROACTIVE:
            now = utcnow()
            available = await session.scalar(select(func.max(OutboxRow.proactive_after)))
            if available and available > now:
                row.scheduled_after = available
                row.status = d.OutboxStatus.BACKOFF
                return False
            delay = random.uniform(self.settings.proactive_min_interval_seconds,
                                   self.settings.proactive_max_interval_seconds)
            row.proactive_after = now + timedelta(seconds=delay)
        return True

    async def apply_failure(self, session: AsyncSession, row: OutboxRow,
                            receipt: d.DeliveryReceipt) -> None:
        if receipt.get("reason") == "manual":
            row.status = d.OutboxStatus.AWAITING_MANUAL
        elif receipt.get("status_code") == 429:
            row.retry_count += 1
            if row.retry_count >= self.settings.outbox_max_retries:
                prompt = f"连续 {row.retry_count} 次限流。请手动发送待发消息，并标记已发。"
                await self.block_outbox(session, row, "rate_limit", prompt)
                return
            row.status = d.OutboxStatus.BACKOFF
            delay = self.settings.outbox_backoff_seconds * min(row.retry_count, 5)
            row.scheduled_after = utcnow() + timedelta(seconds=delay)
        else:
            row.status = d.OutboxStatus.BLOCKED

    async def block_outbox(self, session: AsyncSession, row: OutboxRow,
                           reason: str, prompt: str) -> None:
        row.status = d.OutboxStatus.BLOCKED
        row.scheduled_after = None
        stmt = select(AttentionRow).filter_by(ticket_id=row.ticket_id, kind=d.AttentionKind.BLOCKED,
                                              status=d.AttentionStatus.OPEN)
        card = await session.scalar(
            stmt.where(AttentionRow.evidence_json["reason"].astext == reason)
        )
        if card is None:
            title = "请核对发送结果" if reason == "unknown" else "渠道持续限流，待人工发送"
            card = AttentionRow(ticket_id=row.ticket_id, kind=d.AttentionKind.BLOCKED, title=title)
            session.add(card)
        evidence = card.evidence_json or {}
        ids = list(evidence.get("outbox_ids", []))
        if row.id not in ids:
            ids.append(row.id)
        card.evidence_json = {"reason": reason, "outbox_ids": ids}
        card.options_json = ["已手动处理"]
        card.prompt = prompt

    async def wait_for_idle(self) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(5, 4 * self.settings.llm_timeout_seconds)
        busy = select(or_(exists().where(EventRow.status.in_(UNCONSUMED)),
                          exists().where(OutboxRow.status.in_((d.OutboxStatus.PENDING,
                                                               d.OutboxStatus.SENDING)))))
        while loop.time() < deadline:
            async with self.db.session_factory() as session:
                if not await session.scalar(busy):
                    return True
            await asyncio.sleep(0.03)
        return False

    async def enqueue(self, req: d.EventIn, *, sync: bool = False,
                      guest_token_id: str | None = None) -> d.EventOut:
        async with self.db.session_factory() as session:
            out = await self.bus.enqueue_event(session, req, guest_token_id)
        self.dispatch_wakeup.set()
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

    async def resolve_attention(self, attention_id: str, req: d.ResolveIn,
                                guest_token_id: str | None = None) -> d.ResolveOut:
        async with self.db.session_factory.begin() as session:
            tid = await session.scalar(select(AttentionRow.ticket_id).filter_by(id=attention_id))
            if tid is None:
                raise LookupError("找不到该收件箱条目")
            await lock_key(session, tid)
            att = await session.get_one(AttentionRow, attention_id)
            if att.status == d.AttentionStatus.RESOLVED:
                raise ValueError("该条目已处理")
            ticket = await session.get_one(TicketRow, tid)
            needs_decision = att.kind == d.AttentionKind.NEED_DECISION
            if ticket.status == d.TicketStatus.CANCELLED and needs_decision:
                raise ValueError("该委托已取消")
            att.status, att.resolution_json = d.AttentionStatus.RESOLVED, req.model_dump()
            payload = {**req.model_dump(), "attention_id": att.id, "ticket_id": ticket.id}
            event = EventRow(type=d.EventType.USER_DECISION, entity_type=ticket.entity_type,
                             entity_id=ticket.entity_id, dedup_key=f"user-decision:{att.id}",
                             payload_json=payload, guest_token_id=guest_token_id,
                             status=d.EventStatus.DONE, consumed_at=utcnow())
            session.add(event)
            await session.flush()
            result = (await resume_approval(session, ticket, event, att)
                      if needs_decision else None)
        self.outbox_wakeup.set()
        self.stream.publish(d.StreamEventKind.RESOLVED, f"已处理「{att.title}」", ticket.id)
        await self.wait_for_idle()
        return d.ResolveOut(event_id=event.id, ticket_status=d.TicketStatus(ticket.status),
                            activation_id=result.activation_id if result else None)
