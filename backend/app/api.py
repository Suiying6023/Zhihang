"""HTTP endpoints, live updates and React workbench hosting."""
import asyncio
import hashlib
import selectors
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app import auth
from app import domain as d
from app.config import Settings, get_settings
from app.core.bus import EventBus, EventStream, lock_key
from app.core.dispatcher import AsyncDispatcher
from app.core.worker import ActivationWorker
from app.db import (
    ActivationRow,
    AttentionRow,
    Database,
    EventRow,
    GuestTokenRow,
    OpportunityRow,
    OutboxRow,
    SubscriptionRow,
    TicketRow,
    utcnow,
)
from app.ports.mcp_channel import McpRecruitingChannel


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    database: Database = request.app.state.database
    async with database.session_factory() as session:
        yield session


Session = Annotated[AsyncSession, Depends(get_session, scope="function")]


def ticket_query():
    activations = select(func.count()).where(ActivationRow.ticket_id == TicketRow.id)
    pending = select(func.count()).where(
        AttentionRow.ticket_id == TicketRow.id, AttentionRow.status == d.AttentionStatus.OPEN
    )
    return select(TicketRow, OpportunityRow.control, activations.scalar_subquery(),
                  pending.scalar_subquery()).outerjoin(OpportunityRow, and_(
                      TicketRow.entity_type == d.EntityType.OPPORTUNITY,
                      OpportunityRow.id == TicketRow.entity_id,
                  )).order_by(TicketRow.updated_at.desc())


def summary(ticket: TicketRow, control: str | None, count: int, pending: int) -> d.TicketSummary:
    return d.TicketSummary.model_validate({
        **vars(ticket), "control": control, "activation_count": count, "open_attentions": pending,
    })


async def get_ticket(session: AsyncSession, ticket_id: str) -> d.TicketSummary:
    row = (await session.execute(ticket_query().where(TicketRow.id == ticket_id))).one_or_none()
    if row is None:
        raise HTTPException(404, "找不到该委托")
    return summary(*row)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    database, stream = Database(cfg.database_url), EventStream()
    bus, worker, channel = EventBus(stream), ActivationWorker(cfg), McpRecruitingChannel()
    dispatcher = AsyncDispatcher(database, cfg, bus, worker, channel)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            await database.init()
            await worker.start()
            await dispatcher.start()
            yield
        finally:
            await dispatcher.stop()
            await worker.close()
            await database.close()

    app = FastAPI(title="职航工作台", version="0.2.0", lifespan=lifespan)
    app.state.database, app.state.settings = database, cfg
    app.state.worker, app.state.channel, app.state.dispatcher = worker, channel, dispatcher
    app.state.bus, app.state.stream = bus, stream
    app.add_middleware(CORSMiddleware, allow_origins=cfg.cors_origins, allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])

    @app.get("/api/auth/me")
    async def me(request: Request, session: Session) -> d.AuthMeOut:
        return await auth.resolve_auth(request, session, cfg)

    async def user(ctx: d.AuthMeOut = Depends(me)) -> d.AuthMeOut:
        if not ctx.authenticated:
            raise HTTPException(401, "请先登录")
        return ctx

    async def owner(ctx: d.AuthMeOut = Depends(user)) -> None:
        if ctx.role != d.AuthRole.OWNER:
            raise HTTPException(403, "仅主人可管理访客口令")

    admin = APIRouter(prefix="/api/auth", dependencies=[Depends(owner)])
    work = APIRouter(prefix="/api", dependencies=[Depends(user)])

    @app.post("/api/auth/login")
    async def login(payload: d.LoginIn, request: Request, response: Response,
                    session: Session) -> d.LoginOut:
        return await auth.login(request, response, session, cfg, payload.password_or_token)

    @app.post("/api/auth/logout")
    async def logout(request: Request, response: Response):
        auth.set_session_cookie(request, response, cfg)
        return {"ok": True}

    @admin.get("/guest-tokens")
    async def guest_tokens(session: Session) -> d.GuestTokenListOut:
        stmt = select(GuestTokenRow).order_by(GuestTokenRow.created_at.desc())
        rows = await session.scalars(stmt)
        return d.GuestTokenListOut(items=[d.GuestTokenView.model_validate(r) for r in rows])

    @admin.post("/guest-tokens")
    async def create_guest(
        payload: d.GuestTokenCreateIn, session: Session
    ) -> d.GuestTokenCreatedOut:
        return await auth.create_guest_token(session, payload.label, payload.ttl_hours)

    @admin.delete("/guest-tokens/{token_id}")
    async def revoke(token_id: str, session: Session) -> d.GuestTokenView:
        row = await session.get(GuestTokenRow, token_id)
        if row is None:
            raise HTTPException(404, "找不到该访客口令")
        row.revoked_at = utcnow()
        await session.commit()
        return d.GuestTokenView.model_validate(row)

    @app.get("/api/health")
    async def health() -> d.HealthOut:
        return d.HealthOut(pgvector=await database.healthcheck(), llm_primary=cfg.llm_primary_model,
                           llm_fallback=cfg.llm_fallback_model, llm_mode=cfg.llm_mode,
                           virtual_now=channel.virtual_now_iso, rate_limited=channel.rate_limited)

    @work.post("/events", status_code=202)
    async def post_event(payload: d.EventIn, sync: bool = False) -> d.EventOut:
        return await dispatcher.enqueue(payload, sync=sync)

    @work.get("/inbox")
    async def inbox(session: Session, status: d.AttentionStatus | None = None) -> d.InboxOut:
        rank = case((AttentionRow.status == d.AttentionStatus.OPEN, 0), else_=1)
        stmt = select(AttentionRow, TicketRow.title).join(TicketRow).order_by(
            rank, AttentionRow.created_at.desc()
        )
        if status:
            stmt = stmt.where(AttentionRow.status == status)
        return d.InboxOut(items=[d.InboxItem.model_validate({**vars(row), "ticket_title": title})
                                 for row, title in await session.execute(stmt)])

    @work.post("/inbox/{attention_id}/resolve")
    async def resolve(attention_id: str, payload: d.ResolveIn) -> d.ResolveOut:
        try:
            return await dispatcher.resolve_attention(attention_id, payload)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @work.get("/tickets")
    async def tickets(session: Session) -> d.TicketListOut:
        rows = await session.execute(ticket_query())
        return d.TicketListOut(items=[summary(*row) for row in rows])

    @work.get("/tickets/{ticket_id}")
    async def detail(ticket_id: str, session: Session) -> d.TicketDetailOut:
        ticket = await get_ticket(session, ticket_id)
        entity = and_(EventRow.entity_type == ticket.entity_type,
                      EventRow.entity_id == ticket.entity_id)
        triggers = select(ActivationRow.trigger_event_id).filter_by(ticket_id=ticket_id)
        data = {"ticket": ticket, "opportunity": await session.get(OpportunityRow, ticket.entity_id)
                if ticket.entity_type == d.EntityType.OPPORTUNITY else None}
        for name, table in (("activations", ActivationRow), ("subscriptions", SubscriptionRow),
                            ("attentions", AttentionRow), ("outbox", OutboxRow)):
            stmt = select(table).filter_by(ticket_id=ticket_id).order_by(table.created_at.desc())
            data[name] = (await session.scalars(stmt)).all()
        events = select(EventRow).where(or_(entity, EventRow.id.in_(triggers)))
        data["events"] = (await session.scalars(events.order_by(EventRow.created_at.desc()))).all()
        return d.TicketDetailOut.model_validate(data)

    @work.patch("/tickets/{ticket_id}/control")
    async def control(
        ticket_id: str, payload: d.TicketControlIn, session: Session
    ) -> d.TicketControlOut:
        await lock_key(session, ticket_id)
        ticket = await session.get(TicketRow, ticket_id)
        if ticket is None:
            raise HTTPException(404, "找不到该委托")
        opp = (await session.get(OpportunityRow, ticket.entity_id)
               if ticket.entity_type == d.EntityType.OPPORTUNITY else None)
        if payload.control:
            if opp is None:
                raise HTTPException(422, "仅岗位委托支持人工接管")
            opp.control = payload.control
        if payload.status:
            ticket.status = payload.status
            if payload.status == d.TicketStatus.CANCELLED:
                cards = update(AttentionRow).filter_by(
                    ticket_id=ticket_id, status=d.AttentionStatus.OPEN
                )
                await session.execute(cards.values(status=d.AttentionStatus.RESOLVED,
                                                   resolution_json={"decision": "取消委托"}))
        if payload.autonomy:
            ticket.autonomy = payload.autonomy
            if opp:
                opp.autonomy = payload.autonomy
        ticket.updated_at = utcnow()
        await session.commit()
        view = d.OpportunityView.model_validate(opp) if opp else None
        return d.TicketControlOut(ticket=await get_ticket(session, ticket_id), opportunity=view)

    @work.get("/companies")
    async def companies(session: Session) -> d.CompanyListOut:
        groups: dict[str, d.CompanyView] = {}
        by_job: dict[str, d.CompanyView] = {}
        jobs = select(OpportunityRow).order_by(OpportunityRow.updated_at.desc())
        for opp in await session.scalars(jobs):
            if opp.company not in groups:
                groups[opp.company] = d.CompanyView(company=opp.company)
            by_job[opp.id] = groups[opp.company]
            by_job[opp.id].opportunities.append(d.OpportunityView.model_validate(opp))
        events = select(EventRow).filter_by(entity_type=d.EntityType.OPPORTUNITY).where(
            EventRow.entity_id.in_(by_job.keys())
        ).order_by(EventRow.created_at.desc())
        for event in await session.scalars(events):
            by_job[event.entity_id].events.append(d.EventView.model_validate(event))
        sent = select(TicketRow.entity_id, OutboxRow).join_from(TicketRow, OutboxRow).where(
            TicketRow.entity_type == d.EntityType.OPPORTUNITY,
            TicketRow.entity_id.in_(by_job.keys())
        ).order_by(OutboxRow.created_at.desc())
        for job_id, row in await session.execute(sent):
            by_job[job_id].outbox.append(d.OutboxView.model_validate(row))
        return d.CompanyListOut(items=list(groups.values()))

    @work.post("/drop", status_code=202)
    async def drop(payload: d.DropIn, session: Session, sync: bool = False) -> d.DropOut:
        if payload.opportunity_id and not await session.get(OpportunityRow, payload.opportunity_id):
            raise HTTPException(422, "关联岗位不存在")
        if payload.kind == d.DropKind.DEBRIEF:
            await bus.ensure_learning_ticket(session)
            await session.commit()
        key = f"{payload.kind}:{payload.opportunity_id or ''}:{payload.title}:{payload.content}"
        digest = hashlib.sha256(key.encode()).hexdigest()[:16]
        event = d.EventIn(type=d.EventType.USER_DROP, entity_type=d.EntityType.FACT,
                          entity_id=f"drop-{digest}", dedup_key=f"drop:{digest}",
                          payload=payload.model_dump(mode="json"))
        result = await dispatcher.enqueue(event, sync=sync)
        return d.DropOut(entity_id=event.entity_id, **result.model_dump())

    @work.get("/stream")
    async def updates(request: Request, ctx: d.AuthMeOut = Depends(user)) -> EventSourceResponse:
        async def frames():
            async for msg in stream.subscribe():
                if ctx.role == d.AuthRole.GUEST:
                    async with database.session_factory() as session:
                        current = await auth.resolve_auth(request, session, cfg)
                        if current.role != d.AuthRole.GUEST:
                            return
                yield {"event": "update", "data": msg.model_dump_json()}
        return EventSourceResponse(frames(), ping=15)

    @work.post("/demo/seed")
    async def seed() -> d.SeedOut:
        return await dispatcher.seed_workspace()

    @work.post("/sim/clock")
    async def clock(payload: d.SimClockIn, sync: bool = True) -> d.SimClockOut:
        res = await channel.advance_clock(payload.hours)
        ids = []
        for followup in res["due_followups"]:
            opp_id = followup["opportunity_id"]
            event = d.EventIn(
                type=d.EventType.FOLLOWUP_DUE, entity_type=d.EntityType.OPPORTUNITY,
                entity_id=opp_id, dedup_key=f"followup-24h:{opp_id}", payload=followup,
            )
            result = await dispatcher.enqueue(event, sync=sync)
            if not result.deduplicated:
                ids.append(result.event_id)
        msg = f"时钟已快进 {payload.hours} 小时，触发 {len(ids)} 条跟进"
        stream.publish(d.StreamEventKind.CLOCK, msg)
        return d.SimClockOut(virtual_now=res["virtual_now"], triggered_event_ids=ids, summary=msg)

    @work.post("/sim/rate-limit")
    async def rate_limit(payload: d.SimRateLimitIn) -> d.SimRateLimitOut:
        state = await channel.set_rate_limit(payload.enabled)
        return d.SimRateLimitOut(rate_limited=state["rate_limited"])

    app.include_router(admin)
    app.include_router(work)
    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
    return app


app = create_app()

if __name__ == "__main__":
    cfg = app.state.settings
    server = uvicorn.Server(uvicorn.Config(app, host=cfg.host, port=cfg.port, proxy_headers=False))
    if sys.platform == "win32":
        def selector_loop():
            return asyncio.SelectorEventLoop(selectors.SelectSelector())
        asyncio.run(server.serve(), loop_factory=selector_loop)
    else:
        asyncio.run(server.serve())
