"""HTTP endpoints, live updates and React workbench hosting."""

import asyncio
import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter
from typing import Annotated, Any, Literal

import uvicorn
from fastapi import APIRouter, Body, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app import auth
from app import domain as d
from app.config import Settings, get_settings
from app.core.bus import EventBus, EventStream, insert_event, lock_key, owned_ticket, store_inbound
from app.core.decision import version_for_text
from app.core.dispatcher import AsyncDispatcher, record_sent
from app.core.facts import outward_value
from app.core.llm import reserve_guest_call
from app.core.memory import Embedder, embed_text, search_knowledge, store_document
from app.core.preparation import prepare_interview
from app.core.scorer import (
    apply_score,
    job_fields,
    personal_skills,
    ranking_key,
    recompute_scores,
    refresh_pools,
)
from app.core.worker import ActivationWorker, close_attentions, record_interview
from app.db import (
    ActivationRow,
    AttentionRow,
    Database,
    DocumentRow,
    EventRow,
    FactRow,
    GapCardRow,
    GuestTokenRow,
    InterviewRow,
    LlmLogRow,
    MessageRow,
    OpportunityRow,
    OrganizationRow,
    OutboxRow,
    SegmentRow,
    SubscriptionRow,
    TicketRow,
    load_screening_rules,
    save_screening_rules,
    utcnow,
)
from app.ports.jobharbor import sync_jobharbor_pool
from app.ports.messaging import ManualMessagingPort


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
    return (
        select(
            TicketRow,
            OpportunityRow.control,
            OpportunityRow.rank_score,
            OpportunityRow.pool_bucket,
            OpportunityRow.stage_a_passed,
            OpportunityRow.city,
            OpportunityRow.salary_text,
            activations.scalar_subquery(),
            pending.scalar_subquery(),
        )
        .outerjoin(
            OpportunityRow,
            and_(
                TicketRow.entity_type == d.EntityType.OPPORTUNITY,
                OpportunityRow.id == TicketRow.entity_id,
            ),
        )
        .order_by(TicketRow.updated_at.desc())
    )


def summary(
    ticket: TicketRow,
    control: str | None,
    rank_score: float | None,
    pool_bucket: str | None,
    stage_a_passed: bool | None,
    city: str | None,
    salary_text: str | None,
    count: int,
    pending: int,
) -> d.TicketSummary:
    return d.TicketSummary.model_validate(
        {
            **vars(ticket),
            "control": control,
            "rank_score": rank_score,
            "pool_bucket": pool_bucket,
            "stage_a_passed": stage_a_passed,
            "city": city,
            "salary_text": salary_text,
            "activation_count": count,
            "open_attentions": pending,
        }
    )


async def get_ticket(session: AsyncSession, ticket_id: str) -> d.TicketSummary:
    row = (await session.execute(ticket_query().where(TicketRow.id == ticket_id))).one_or_none()
    if row is None:
        raise HTTPException(404, "找不到该委托")
    return summary(*row)


def create_app(
    settings: Settings | None = None,
    channel: d.MessagingPort | None = None,
    embedder: Embedder = embed_text,
) -> FastAPI:
    cfg = settings or get_settings()
    database = Database(cfg.database_url)
    stream = EventStream()
    bus = EventBus(stream)
    worker = ActivationWorker(cfg, database.session_factory, embedder)
    if channel is None:
        channel = ManualMessagingPort()
    dispatcher = AsyncDispatcher(database, cfg, bus, worker, channel)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            await database.init()
            await dispatcher.start()
            yield
        finally:
            await dispatcher.stop()
            await database.close()

    app = FastAPI(title="职航工作台", version="0.2.0", lifespan=lifespan)
    app.state.database = database
    app.state.settings = cfg
    app.state.dispatcher = dispatcher
    app.state.worker = worker
    app.state.channel = channel
    app.state.bus = bus
    app.state.stream = stream
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/auth/me")
    async def me(request: Request) -> d.AuthMeOut:
        async with database.session_factory() as session:
            return await auth.resolve_auth(request, session, cfg)

    async def user(ctx: d.AuthMeOut = Depends(me)) -> d.AuthMeOut:
        if not ctx.authenticated:
            raise HTTPException(401, "请先登录")
        return ctx

    @app.get("/api/auth/verify", status_code=204)
    async def verify(request: Request, ctx: d.AuthMeOut = Depends(user)) -> Response:
        guest_token_id = request.state.guest_token_id if ctx.role == d.AuthRole.GUEST else ""
        return Response(status_code=204, headers={
            "X-Auth-Role": ctx.role.value,
            "X-Guest-Token-Id": guest_token_id,
        })

    @app.post("/api/auth/consume-guest-quota")
    async def consume_guest_quota(
        payload: d.ConsumeGuestQuotaIn, request: Request, session: Session
    ) -> d.ConsumeGuestQuotaOut:
        if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(403, "仅允许本机服务调用")
        if not await reserve_guest_call(database.session_factory, payload.token_id):
            raise HTTPException(429, "访客模型调用额度已用完或口令已失效")
        row = await session.get_one(GuestTokenRow, payload.token_id)
        return d.ConsumeGuestQuotaOut(used=row.llm_calls_used, limit=row.llm_calls_limit)

    async def owner(ctx: d.AuthMeOut = Depends(user)) -> None:
        if ctx.role != d.AuthRole.OWNER:
            raise HTTPException(403, "仅管理员可管理访客口令")

    admin = APIRouter(prefix="/api/auth", dependencies=[Depends(owner)])
    work = APIRouter(prefix="/api", dependencies=[Depends(user)])

    @app.post("/api/auth/login")
    async def login(
        payload: d.LoginIn, request: Request, response: Response, session: Session
    ) -> d.LoginOut:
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
        return await auth.create_guest_token(
            session, payload.label, payload.ttl_minutes, payload.llm_calls_limit
        )

    @admin.delete("/guest-tokens/{token_id}")
    async def revoke(token_id: str, session: Session) -> d.GuestTokenView:
        row = await session.get(GuestTokenRow, token_id)
        if row is None:
            raise HTTPException(404, "找不到该访客口令")
        row.revoked_at = utcnow()
        await session.commit()
        stream.revoke_guest(row.id)
        return d.GuestTokenView.model_validate(row)

    @app.get("/api/health")
    async def health() -> d.HealthOut:
        return d.HealthOut(
            pgvector=await database.healthcheck(),
            llm_primary=cfg.llm_primary_model,
            llm_fallback=cfg.llm_fallback_model,
            llm_mode=cfg.llm_mode,
        )

    @work.get("/screening-rules")
    async def get_screening_rules(session: Session) -> d.ScreeningRules:
        return await load_screening_rules(session)

    @work.patch("/screening-rules")
    async def patch_screening_rules(
        payload: dict[str, Any], session: Session, _: None = Depends(owner)
    ) -> dict[str, Any]:
        started = perf_counter()
        await lock_key(session, "opportunity-ranking")
        current = await load_screening_rules(session)
        try:
            rules = d.ScreeningRules.model_validate(current.model_dump() | payload)
        except ValidationError as exc:
            raise HTTPException(422, "筛排规则参数无效") from exc
        await save_screening_rules(session, rules)
        await recompute_scores(session)
        passed_count = await session.scalar(
            select(func.count())
            .select_from(OpportunityRow)
            .where(OpportunityRow.stage_a_passed.is_(True))
        )
        total_count = await session.scalar(select(func.count()).select_from(OpportunityRow))
        await session.commit()
        stream.publish(d.StreamEventKind.REFRESH, "")
        return {
            "rules": rules,
            "passed_count": passed_count or 0,
            "total_count": total_count or 0,
            "duration_ms": round((perf_counter() - started) * 1000),
        }

    def guest_id(request: Request) -> str | None:
        return getattr(request.state, "guest_token_id", None)

    @work.post("/events", status_code=202)
    async def post_event(payload: d.EventIn, request: Request, sync: bool = False) -> d.EventOut:
        return await dispatcher.enqueue(payload, sync=sync, guest_token_id=guest_id(request))

    @work.get("/inbox")
    async def inbox(session: Session, status: d.AttentionStatus | None = None) -> d.InboxOut:
        rank = case((AttentionRow.status == d.AttentionStatus.OPEN, 0), else_=1)
        stmt = (
            select(AttentionRow, TicketRow.title)
            .join(TicketRow)
            .order_by(rank, AttentionRow.created_at.desc())
        )
        if status:
            stmt = stmt.where(AttentionRow.status == status)
        return d.InboxOut(
            items=[
                d.InboxItem.model_validate({**vars(row), "ticket_title": title})
                for row, title in await session.execute(stmt)
            ]
        )

    @work.post("/inbox/{attention_id}/resolve")
    async def resolve(
        attention_id: str, payload: d.ResolveIn, request: Request,
        _: None = Depends(owner),
    ) -> d.ResolveOut:
        try:
            return await dispatcher.resolve_attention(attention_id, payload, guest_id(request))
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
        entity = and_(
            EventRow.entity_type == ticket.entity_type, EventRow.entity_id == ticket.entity_id
        )
        triggers = select(ActivationRow.trigger_event_id).filter_by(ticket_id=ticket_id)
        data = {
            "ticket": ticket,
            "opportunity": await session.get(OpportunityRow, ticket.entity_id)
            if ticket.entity_type == d.EntityType.OPPORTUNITY
            else None,
        }
        if ticket.entity_type == d.EntityType.OPPORTUNITY:
            messages = select(MessageRow).filter_by(opportunity_id=ticket.entity_id)
            data["messages"] = (
                await session.scalars(messages.order_by(MessageRow.sent_at, MessageRow.id))
            ).all()
        for name, table in (
            ("activations", ActivationRow),
            ("subscriptions", SubscriptionRow),
            ("attentions", AttentionRow),
            ("outbox", OutboxRow),
        ):
            stmt = select(table).filter_by(ticket_id=ticket_id).order_by(table.created_at.desc())
            data[name] = (await session.scalars(stmt)).all()
        events = select(EventRow).where(or_(entity, EventRow.id.in_(triggers)))
        data["events"] = (await session.scalars(events.order_by(EventRow.created_at.desc()))).all()
        return d.TicketDetailOut.model_validate(data)

    @work.patch("/tickets/{ticket_id}/control")
    async def control(
        ticket_id: str, payload: d.TicketControlIn, session: Session,
        _: None = Depends(owner),
    ) -> d.TicketControlOut:
        await lock_key(session, ticket_id)
        ticket = await session.get(TicketRow, ticket_id)
        if ticket is None:
            raise HTTPException(404, "找不到该委托")
        opp = (
            await session.get(OpportunityRow, ticket.entity_id)
            if ticket.entity_type == d.EntityType.OPPORTUNITY
            else None
        )
        if payload.control:
            if opp is None:
                raise HTTPException(422, "仅岗位委托支持人工接管")
            opp.control = payload.control
        if payload.status:
            ticket.status = payload.status
            if payload.status == d.TicketStatus.CANCELLED:
                await close_attentions(session, ticket_id)
        if payload.autonomy:
            ticket.autonomy = payload.autonomy
        ticket.updated_at = utcnow()
        await session.commit()
        stream.publish(d.StreamEventKind.REFRESH, "", ticket_id)
        view = d.OpportunityView.model_validate(opp) if opp else None
        return d.TicketControlOut(ticket=await get_ticket(session, ticket_id), opportunity=view)

    @work.get("/opportunities")
    async def opportunities(
        session: Session,
        page: int = 1,
        page_size: int = 30,
        q: str = "",
        bucket: Literal["all", "passed", "labelled", "unlabelled", "following"] = "all",
        sort: Literal["score", "recent", "salary"] = "score",
    ) -> d.OpportunityPoolOut:
        if page < 1 or not 1 <= page_size <= 100:
            raise HTTPException(422, "page 须大于等于 1，page_size 须为 1..100")
        filters = []
        if q.strip():
            pattern = f"%{q.strip()}%"
            filters.append(
                or_(
                    OpportunityRow.company.ilike(pattern),
                    OpportunityRow.title.ilike(pattern),
                    OpportunityRow.city.ilike(pattern),
                )
            )
        following = (
            select(TicketRow.id)
            .where(
                TicketRow.kind == d.TicketKind.OPPORTUNITY,
                TicketRow.entity_type == d.EntityType.OPPORTUNITY,
                TicketRow.entity_id == OpportunityRow.id,
            )
            .exists()
        )
        labelled = OpportunityRow.p9_labels_json != {}
        count_stmt = (
            select(
                func.count(),
                func.count().filter(OpportunityRow.stage_a_passed.is_(True)),
                func.count().filter(labelled),
                func.count().filter(~labelled),
                func.count().filter(following),
            )
            .select_from(OpportunityRow)
            .where(*filters)
        )
        all_count, passed_count, labelled_count, unlabelled_count, following_count = (
            await session.execute(count_stmt)
        ).one()
        bucket_filter = {
            "passed": OpportunityRow.stage_a_passed.is_(True),
            "labelled": labelled,
            "unlabelled": ~labelled,
            "following": following,
        }.get(bucket)
        stmt = select(
            OpportunityRow,
            select(TicketRow.id)
            .where(
                TicketRow.kind == d.TicketKind.OPPORTUNITY,
                TicketRow.entity_type == d.EntityType.OPPORTUNITY,
                TicketRow.entity_id == OpportunityRow.id,
            )
            .limit(1)
            .scalar_subquery(),
        ).where(*filters)
        if bucket_filter is not None:
            stmt = stmt.where(bucket_filter)
        order = {
            "score": (OpportunityRow.rank_score.desc(), OpportunityRow.id),
            "recent": (OpportunityRow.updated_at.desc(), OpportunityRow.id),
            "salary": (
                func.coalesce(OpportunityRow.salary_max_k, OpportunityRow.salary_min_k, 0).desc(),
                OpportunityRow.id,
            ),
        }[sort]
        rows = await session.execute(
            stmt.order_by(*order).offset((page - 1) * page_size).limit(page_size)
        )
        items = []
        for opp, ticket_id in rows:
            labels_json = opp.p9_labels_json or {}
            p9_summary = {
                key: value["choice"]
                for key, value in labels_json.items()
                if key
                in {
                    "role",
                    "primary",
                    "fresh_grad",
                    "education",
                    "schedule",
                    "overtime",
                    "labor_relation",
                }
                and isinstance(value, dict)
                and isinstance(value.get("choice"), str)
            }
            items.append(
                d.OpportunityPoolItem(
                    id=opp.id,
                    company=opp.company,
                    title=opp.title,
                    city=opp.city,
                    salary_text=opp.salary_text,
                    salary_min_k=opp.salary_min_k,
                    salary_max_k=opp.salary_max_k,
                    experience_text=opp.experience_text,
                    recruiter_active_days=opp.recruiter_active_days,
                    stage=opp.stage,
                    pool_bucket=opp.pool_bucket,
                    stage_a_passed=opp.stage_a_passed,
                    stage_a_reasons=opp.stage_a_reasons_json or [],
                    rank_score=opp.rank_score,
                    risk_flags=opp.risk_flags_json or [],
                    gap_tags=opp.gap_tags_json or [],
                    has_p9=bool(labels_json),
                    p9_summary=p9_summary,
                    ticket_id=ticket_id,
                    jd_preview=opp.jd_summary[:240],
                    updated_at=opp.updated_at,
                )
            )
        total = (
            {
                "all": all_count,
                "passed": passed_count,
                "labelled": labelled_count,
                "unlabelled": unlabelled_count,
                "following": following_count,
            }[bucket]
            if bucket != "all"
            else all_count
        )
        return d.OpportunityPoolOut(
            total=total,
            page=page,
            page_size=page_size,
            counts={
                "all": all_count,
                "passed": passed_count,
                "labelled": labelled_count,
                "unlabelled": unlabelled_count,
                "following": following_count,
            },
            items=items,
        )

    @work.post("/opportunities/{opportunity_id}/follow")
    async def follow_opportunity(opportunity_id: str, session: Session) -> d.TicketSummary:
        await lock_key(session, f"follow-opportunity:{opportunity_id}")
        opp = await session.get(OpportunityRow, opportunity_id)
        if opp is None:
            raise HTTPException(404, "找不到该岗位")
        ticket_id = await session.scalar(
            select(TicketRow.id)
            .filter_by(
                kind=d.TicketKind.OPPORTUNITY,
                entity_type=d.EntityType.OPPORTUNITY,
                entity_id=opportunity_id,
            )
            .limit(1)
        )
        if ticket_id is None:
            ticket = await owned_ticket(
                session,
                d.TicketKind.OPPORTUNITY,
                d.EntityType.OPPORTUNITY,
                opportunity_id,
                f"{opp.company} · {opp.title}",
                "跟进该岗位并准备求职材料",
                d.AutonomyLevel.L1,
            )
            ticket_id = ticket.id
        await session.commit()
        stream.publish(d.StreamEventKind.REFRESH, "", ticket_id)
        return await get_ticket(session, ticket_id)

    @work.post("/jobharbor/sync")
    async def sync_jobharbor(
        payload: d.JobHarborSyncIn = Body(default_factory=d.JobHarborSyncIn),
        _: None = Depends(owner),
    ) -> dict[str, int | bool]:
        if not cfg.jobharbor_db_path:
            raise HTTPException(400, "未配置职港来源库路径")
        try:
            return await sync_jobharbor_pool(
                database.session_factory, cfg.jobharbor_db_path, payload.limit
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(400, f"无法读取职港来源库：{exc}") from exc

    @work.post("/opportunities/{opportunity_id}/label")
    async def label_opportunity(
        opportunity_id: str, request: Request, session: Session
    ) -> d.OpportunityPoolItem:
        opp = await session.get(OpportunityRow, opportunity_id)
        if opp is None:
            raise HTTPException(404, "找不到该岗位")
        ticket_id = await session.scalar(
            select(TicketRow.id)
            .filter_by(
                kind=d.TicketKind.OPPORTUNITY,
                entity_type=d.EntityType.OPPORTUNITY,
                entity_id=opportunity_id,
            )
            .limit(1)
        )
        job = job_fields(opp, {})
        version = job.body_version_id or version_for_text(job.title, job.jd_summary)
        stream.publish(d.StreamEventKind.PROCESSING, "正在判断岗位资格", ticket_id)
        labels = await dispatcher.decisions.labels(
            database.session_factory,
            opportunity_id,
            version,
            job.title,
            job.jd_summary,
            allow_remote=True,
            guest_token_id=guest_id(request),
            ticket_id=ticket_id,
        )
        await lock_key(session, "opportunity-ranking")
        rules = await load_screening_rules(session)
        org = (
            await session.get(OrganizationRow, opp.organization_id) if opp.organization_id else None
        )
        if org is None:
            raise HTTPException(409, "岗位所属公司资料缺失")
        apply_score(opp, org, job, labels, await personal_skills(session), rules)
        await refresh_pools(session, rules=rules)
        await session.commit()
        stream.publish(d.StreamEventKind.REFRESH, "", ticket_id)
        labels_json = opp.p9_labels_json or {}
        p9_summary = {
            key: value["choice"]
            for key, value in labels_json.items()
            if key
            in {
                "role",
                "primary",
                "fresh_grad",
                "education",
                "schedule",
                "overtime",
                "labor_relation",
            }
            and isinstance(value, dict)
            and isinstance(value.get("choice"), str)
        }
        return d.OpportunityPoolItem(
            id=opp.id,
            company=opp.company,
            title=opp.title,
            city=opp.city,
            salary_text=opp.salary_text,
            salary_min_k=opp.salary_min_k,
            salary_max_k=opp.salary_max_k,
            experience_text=opp.experience_text,
            recruiter_active_days=opp.recruiter_active_days,
            stage=opp.stage,
            pool_bucket=opp.pool_bucket,
            stage_a_passed=opp.stage_a_passed,
            stage_a_reasons=opp.stage_a_reasons_json or [],
            rank_score=opp.rank_score,
            risk_flags=opp.risk_flags_json or [],
            gap_tags=opp.gap_tags_json or [],
            has_p9=bool(labels_json),
            p9_summary=p9_summary,
            ticket_id=ticket_id,
            jd_preview=opp.jd_summary[:240],
            updated_at=opp.updated_at,
        )

    @work.get("/companies")
    async def companies(
        session: Session,
        q: str = "",
        filter: Literal["all", "passed", "interaction", "blocked"] = "all",
        limit: int = 60,
    ) -> d.CompanyListOut:
        if not 1 <= limit <= 200:
            raise HTTPException(422, "limit 须为 1..200")
        rules = await load_screening_rules(session)
        interaction_exists = TicketRow.id.is_not(None)
        target = select(
            OpportunityRow.company,
            func.bool_or(interaction_exists).label("interaction"),
            func.bool_or(OpportunityRow.stage_a_passed.is_(True)).label("passed"),
            func.bool_or(OrganizationRow.is_blocked.is_(True)).label("blocked"),
        ).outerjoin(OrganizationRow, OpportunityRow.organization_id == OrganizationRow.id)
        target = target.outerjoin(
            TicketRow,
            and_(
                TicketRow.entity_type == d.EntityType.OPPORTUNITY,
                TicketRow.entity_id == OpportunityRow.id,
            ),
        )
        if q.strip():
            target = target.where(OpportunityRow.company.ilike(f"%{q.strip()}%"))
        if filter == "passed":
            target = target.where(OpportunityRow.stage_a_passed.is_(True))
        elif filter == "interaction":
            target = target.having(func.count(TicketRow.id) > 0)
        elif filter == "blocked":
            target = target.where(OrganizationRow.is_blocked.is_(True))
        target = (
            target.group_by(OpportunityRow.company)
            .order_by(
                func.bool_or(interaction_exists).desc(),
                func.bool_or(OpportunityRow.stage_a_passed.is_(True)).desc(),
                OpportunityRow.company,
            )
            .limit(limit)
        )
        companies_page = (await session.execute(target)).all()
        company_names = [row.company for row in companies_page]
        groups: dict[str, d.CompanyView] = {}
        by_job: dict[str, d.CompanyView] = {}
        if not company_names:
            return d.CompanyListOut(items=[])
        jobs = (
            select(OpportunityRow, OrganizationRow)
            .outerjoin(OrganizationRow)
            .where(OpportunityRow.company.in_(company_names))
        )
        for opp, org in sorted(
            await session.execute(jobs), key=lambda row: ranking_key(row[0], rules)
        ):
            if opp.company not in groups:
                groups[opp.company] = d.CompanyView(
                    company=opp.company,
                    organization=d.OrganizationView.model_validate(org) if org else None,
                )
            by_job[opp.id] = groups[opp.company]
            by_job[opp.id].opportunities.append(d.OpportunityView.model_validate(opp))
        if not by_job:
            return d.CompanyListOut(items=[])
        events = (
            select(EventRow)
            .filter_by(entity_type=d.EntityType.OPPORTUNITY)
            .where(EventRow.entity_id.in_(by_job.keys()))
            .order_by(EventRow.created_at.desc())
        )
        for event in await session.scalars(events):
            by_job[event.entity_id].events.append(d.EventView.model_validate(event))
        sent = (
            select(TicketRow.entity_id, OutboxRow)
            .join_from(TicketRow, OutboxRow)
            .where(
                TicketRow.entity_type == d.EntityType.OPPORTUNITY,
                TicketRow.entity_id.in_(by_job.keys()),
            )
            .order_by(OutboxRow.created_at.desc())
        )
        for job_id, row in await session.execute(sent):
            by_job[job_id].outbox.append(d.OutboxView.model_validate(row))
        return d.CompanyListOut(items=list(groups.values()))

    @work.get("/facts")
    async def facts(session: Session, ctx: d.AuthMeOut = Depends(user)) -> d.Items[d.FactView]:
        stmt = select(FactRow).filter_by(status="active").order_by(FactRow.created_at, FactRow.id)
        items = []
        for row in await session.scalars(stmt):
            value = row.value if ctx.role == d.AuthRole.OWNER else outward_value(row)
            if value != "":
                items.append(d.FactView.model_validate(row).model_copy(update={"value": value}))
        return d.Items[d.FactView](items=items)

    @work.post("/facts", status_code=201)
    async def add_fact(
        payload: d.FactCreateIn, session: Session, _: None = Depends(owner)
    ) -> d.FactView:
        row = FactRow(
            subject="self",
            predicate=payload.predicate,
            value=payload.value,
            skills_json=payload.skills,
            source_kind=d.FactSourceKind.SELF_STATED,
        )
        session.add(row)
        await lock_key(session, "opportunity-ranking")
        await recompute_scores(session)
        await session.commit()
        stream.publish(d.StreamEventKind.REFRESH, "")
        return d.FactView.model_validate(row)

    @work.delete("/facts/{fact_id}")
    async def delete_fact(
        fact_id: str, session: Session, _: None = Depends(owner)
    ) -> dict[str, bool]:
        row = await session.get(FactRow, fact_id)
        if row is None or row.status != "active":
            raise HTTPException(404, "找不到活跃档案项")
        row.status = "superseded"
        await lock_key(session, "opportunity-ranking")
        await recompute_scores(session)
        await session.commit()
        stream.publish(d.StreamEventKind.REFRESH, "")
        return {"ok": True}

    @work.get("/documents")
    async def documents(session: Session) -> dict[str, list[dict[str, object]]]:
        rows = await session.scalars(select(DocumentRow).order_by(DocumentRow.created_at.desc()))
        items = []
        for doc in rows:
            segments = list(
                await session.scalars(
                    select(SegmentRow).filter_by(document_id=doc.id).order_by(SegmentRow.seq)
                )
            )
            items.append(
                {
                    "id": doc.id,
                    "kind": doc.kind,
                    "title": doc.title,
                    "company": doc.company,
                    "opportunity_id": doc.opportunity_id,
                    "source_ref": doc.source_ref,
                    "tags": list(dict.fromkeys(tag for seg in segments for tag in seg.tags_json)),
                    "segment_count": len(segments),
                    "preview": "".join(seg.content for seg in segments)[:180],
                    "created_at": doc.created_at,
                }
            )
        return {"items": items}

    @work.get("/documents/search")
    async def search_documents(session: Session, q: str, limit: int = 8):
        return {
            "items": await search_knowledge(
                session, q, limit=max(1, min(limit, 50)), embedder=embedder
            )
        }

    @work.delete("/documents/{doc_id}")
    async def delete_document(
        doc_id: str, session: Session, _: None = Depends(owner)
    ) -> dict[str, bool]:
        doc = await session.get(DocumentRow, doc_id)
        if doc is None:
            raise HTTPException(404, "找不到资料")
        await session.delete(doc)
        await session.commit()
        return {"ok": True}

    @work.get("/interviews")
    async def interviews(session: Session) -> dict[str, list[dict[str, object]]]:
        stmt = (
            select(InterviewRow, OpportunityRow.company, OpportunityRow.title)
            .join(OpportunityRow)
            .order_by(InterviewRow.scheduled_at)
        )
        items = [
            {
                "id": row.id,
                "opportunity_id": row.opportunity_id,
                "ticket_id": await session.scalar(
                    select(TicketRow.id)
                    .filter_by(
                        entity_type=d.EntityType.OPPORTUNITY,
                        entity_id=row.opportunity_id,
                        kind=d.TicketKind.OPPORTUNITY,
                    )
                    .limit(1)
                ),
                "company": company,
                "title": title,
                "round_label": row.round_label,
                "scheduled_at": row.scheduled_at,
                "status": row.status,
                "notes": row.notes,
            }
            for row, company, title in await session.execute(stmt)
        ]
        return {"items": items}

    @work.get("/model-logs")
    async def model_logs(
        session: Session, limit: int = 100, slot: str | None = None, model: str | None = None
    ):
        stmt = select(LlmLogRow)
        if slot:
            stmt = stmt.where(LlmLogRow.slot == slot)
        if model:
            stmt = stmt.where(LlmLogRow.model == model)
        all_rows = list(await session.scalars(stmt.order_by(LlmLogRow.created_at.desc())))
        total = len(all_rows)
        grouped: dict[tuple[str, str], list[LlmLogRow]] = {}
        for row in all_rows:
            grouped.setdefault((row.model, row.slot), []).append(row)
        items = [
            {
                "id": row.id,
                "created_at": row.created_at,
                "ticket_id": row.ticket_id,
                "ticket_title": row.ticket_title,
                "event_type": row.event_type,
                "purpose": row.purpose,
                "model": row.model,
                "slot": row.slot,
                "tokens_in": row.tokens_in,
                "tokens_out": row.tokens_out,
                "latency_ms": row.latency_ms,
                "ok": row.ok,
                "error": row.error,
                "summary": row.summary,
                "tool_calls": row.tool_calls_json,
            }
            for row in all_rows[: max(1, min(limit, 500))]
        ]
        return {
            "summary": {
                "total_calls": total,
                "ok_calls": sum(row.ok for row in all_rows),
                "failed_calls": sum(not row.ok for row in all_rows),
                "tokens_in": sum(row.tokens_in for row in all_rows),
                "tokens_out": sum(row.tokens_out for row in all_rows),
                "total_tokens": sum(row.tokens_in + row.tokens_out for row in all_rows),
                "avg_latency_ms": round(sum(row.latency_ms for row in all_rows) / total)
                if total
                else 0,
                "by_model": [
                    {
                        "model": name,
                        "slot": position,
                        "calls": len(group),
                        "tokens_in": sum(row.tokens_in for row in group),
                        "tokens_out": sum(row.tokens_out for row in group),
                        "avg_latency_ms": round(sum(row.latency_ms for row in group) / len(group)),
                    }
                    for (name, position), group in grouped.items()
                ],
            },
            "items": items,
        }

    @work.get("/gap-cards")
    async def gap_cards(session: Session) -> d.Items[d.GapCardView]:
        stmt = select(GapCardRow).where(
            or_(GapCardRow.unlock_count > 0, GapCardRow.decision != "pending")
        )
        rows = await session.scalars(
            stmt.order_by(GapCardRow.tier, GapCardRow.unlock_count.desc(), GapCardRow.skill_key)
        )
        return d.Items[d.GapCardView](items=[d.GapCardView.model_validate(row) for row in rows])

    @work.post("/gap-cards/{card_id}/decide")
    async def decide_gap(card_id: str, payload: d.GapDecisionIn, session: Session) -> d.GapCardView:
        await lock_key(session, "opportunity-ranking")
        card = await session.get(GapCardRow, card_id)
        if card is None:
            raise HTTPException(404, "找不到该缺口卡")
        card.decision = payload.decision
        if payload.decision == "approved":
            await bus.ensure_learning_ticket(session)
            await insert_event(
                session,
                d.EventIn(
                    type=d.EventType.INTERVIEW_FEEDBACK,
                    entity_type=d.EntityType.FACT,
                    entity_id="career-growth",
                    dedup_key=f"gap-approved:{card.id}:{card.updated_at.isoformat()}",
                    payload={
                        "title": f"练习：{card.display_name}",
                        "weak_topics": [card.display_name],
                    },
                ),
            )
        await refresh_pools(session)
        await session.commit()
        stream.publish(d.StreamEventKind.REFRESH, "")
        if payload.decision == "approved":
            dispatcher.dispatch_wakeup.set()
        return d.GapCardView.model_validate(card)

    async def enqueue_jd(
        session: AsyncSession, opp_id: str, description: str, guest_token_id: str | None
    ) -> None:
        opp = await session.get_one(OpportunityRow, opp_id)
        version = version_for_text(opp.title, description)
        event = d.EventIn(
            type=d.EventType.JOB_INGESTED,
            entity_type=d.EntityType.OPPORTUNITY,
            entity_id=opp_id,
            dedup_key=f"jd:{opp_id}:{version}",
            payload={
                "company": opp.company,
                "title": opp.title,
                "jd_summary": description,
                "body_version_id": version,
                "body_completeness": "complete",
            },
        )
        await insert_event(session, event, guest_token_id=guest_token_id)

    @work.post("/drop", status_code=202)
    async def drop(
        payload: d.DropIn,
        request: Request,
        session: Session,
        sync: bool = False,
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
    ) -> d.DropOut:
        if payload.opportunity_id and not await session.get(OpportunityRow, payload.opportunity_id):
            raise HTTPException(422, "关联岗位不存在")
        if payload.kind == d.DropKind.JD and payload.opportunity_id:
            await enqueue_jd(session, payload.opportunity_id, payload.content, guest_id(request))
        if payload.kind == d.DropKind.DEBRIEF:
            await bus.ensure_learning_ticket(session)
        await session.commit()
        key = idempotency_key or payload.idempotency_key
        if key is None:
            content = payload.model_dump_json(exclude={"idempotency_key"})
            digest = hashlib.sha256(content.encode()).hexdigest()[:16]
            key = f"{digest}:{int(utcnow().timestamp() // 120)}"
            entity = key
        else:
            entity = hashlib.sha256(key.encode()).hexdigest()[:16]
        event = d.EventIn(
            type=d.EventType.USER_DROP,
            entity_type=d.EntityType.FACT,
            entity_id=f"drop-{entity}",
            dedup_key=f"drop:{key}",
            payload=payload.model_dump(mode="json", exclude={"idempotency_key"}),
        )
        result = await dispatcher.enqueue(event, sync=sync, guest_token_id=guest_id(request))
        return d.DropOut(entity_id=event.entity_id, **result.model_dump())

    @work.get("/stream")
    async def updates(request: Request, ctx: d.AuthMeOut = Depends(user)) -> EventSourceResponse:
        async def frames():
            loop = asyncio.get_running_loop()
            guest_id = getattr(request.state, "guest_token_id", None)
            with stream.subscribe(guest_id) as queue:
                check_at = loop.time() + 60 if ctx.role == d.AuthRole.GUEST else None
                while True:
                    if check_at is not None and loop.time() >= check_at:
                        async with database.session_factory() as session:
                            current = await auth.resolve_auth(request, session, cfg)
                        if current.role != d.AuthRole.GUEST:
                            return
                        check_at = loop.time() + 60
                    try:
                        async with asyncio.timeout_at(check_at):
                            msg = await queue.get()
                    except TimeoutError:
                        continue
                    if msg is None:
                        return
                    # An empty update refreshes the workbench without adding a notification.
                    data = "" if msg.kind == d.StreamEventKind.REFRESH else msg.model_dump_json()
                    yield {"event": "update", "data": data}

        return EventSourceResponse(frames(), ping=15)

    @work.post("/opportunities/{opportunity_id}/inbound", status_code=202)
    async def inbound(
        opportunity_id: str, payload: d.InboundIn, request: Request, session: Session
    ) -> d.EventOut:
        if not await session.get(OpportunityRow, opportunity_id):
            raise HTTPException(404, "找不到该岗位")
        message_id = await store_inbound(session, opportunity_id, payload)
        key = (
            f"inbound:{opportunity_id}:{payload.platform_msg_id}"
            if payload.platform_msg_id
            else f"inbound:{message_id}"
        )
        event = d.EventIn(
            type=d.EventType.HR_MESSAGE,
            entity_type=d.EntityType.OPPORTUNITY,
            entity_id=opportunity_id,
            dedup_key=key,
            payload={
                **payload.model_dump(mode="json", exclude_none=True),
                "message_id": message_id,
            },
        )
        result = await bus.enqueue_event(session, event, guest_id(request))
        dispatcher.dispatch_wakeup.set()
        return result

    @work.post("/documents", status_code=201)
    async def add_document(
        payload: d.DocumentIn, session: Session, request: Request,
        _: None = Depends(owner),
    ) -> d.DocumentOut:
        try:
            doc = await store_document(session, payload, embedder)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        if payload.kind == d.DocumentKind.JD and payload.opportunity_id:
            await enqueue_jd(session, payload.opportunity_id, payload.content, guest_id(request))
        await session.commit()
        if payload.kind == d.DocumentKind.JD:
            if payload.opportunity_id:
                dispatcher.dispatch_wakeup.set()
            else:
                await dispatcher.decisions.labels(
                    database.session_factory,
                    doc.document_id,
                    version_for_text(payload.title, payload.content),
                    payload.title,
                    payload.content,
                    guest_token_id=guest_id(request),
                )
        return doc

    async def active_job(opportunity_id: str, session: Session) -> tuple[TicketRow, OpportunityRow]:
        ticket_id = await session.scalar(
            select(TicketRow.id)
            .filter_by(
                kind=d.TicketKind.OPPORTUNITY,
                entity_type=d.EntityType.OPPORTUNITY,
                entity_id=opportunity_id,
            )
            .limit(1)
        )
        if ticket_id is None:
            raise HTTPException(404, "找不到岗位委托")
        await lock_key(session, ticket_id)
        ticket = await session.get_one(TicketRow, ticket_id)
        opp = await session.get(OpportunityRow, opportunity_id)
        if opp is None:
            raise HTTPException(404, "找不到岗位")
        if ticket.status == d.TicketStatus.CANCELLED:
            raise HTTPException(409, "该委托已取消")
        return ticket, opp

    @work.post("/opportunities/{opportunity_id}/prep", status_code=201)
    async def prep(opportunity_id: str, session: Session) -> d.AttentionView:
        ticket, opp = await active_job(opportunity_id, session)
        card = await prepare_interview(session, ticket, opp, router=worker.router)
        await session.commit()
        stream.publish(d.StreamEventKind.ATTENTION, card.title, ticket.id)
        return d.AttentionView.model_validate(card)

    @work.post("/opportunities/{opportunity_id}/interviews", status_code=201)
    async def add_interview(
        opportunity_id: str, payload: d.InterviewIn, session: Session
    ) -> d.AttentionView:
        ticket, opp = await active_job(opportunity_id, session)
        try:
            card = await record_interview(session, ticket, opp, payload, worker.router)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        await session.commit()
        stream.publish(d.StreamEventKind.ATTENTION, card.title, ticket.id)
        return d.AttentionView.model_validate(card)

    @work.post("/outbox/{outbox_id}/mark-sent")
    async def mark_sent(
        outbox_id: str, session: Session, payload: d.MarkSentIn | None = None
    ) -> d.OutboxView:
        row = await session.get(OutboxRow, outbox_id, with_for_update=True)
        if row is None:
            raise HTTPException(404, "找不到该出站消息")
        if row.status == d.OutboxStatus.SENT:
            return d.OutboxView.model_validate(row)
        if row.status == d.OutboxStatus.SENDING:
            raise HTTPException(409, "渠道正在发送，等待回执后再确认")
        await lock_key(session, row.ticket_id)
        ticket = await session.get_one(TicketRow, row.ticket_id)
        if ticket.status == d.TicketStatus.CANCELLED or row.status == d.OutboxStatus.CANCELLED:
            raise HTTPException(409, "该委托或消息已取消")
        sent = payload or d.MarkSentIn()
        row.receipt_json = {
            "ok": True,
            "mode": "manual",
            **sent.model_dump(mode="json", exclude_none=True),
        }
        record_sent(session, row, sent)
        try:
            await session.commit()
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == "23505":
                raise HTTPException(409, "该平台消息已登记") from exc
            raise
        stream.publish(d.StreamEventKind.OUTBOX, "已标记为人工发送", row.ticket_id)
        return d.OutboxView.model_validate(row)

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
    asyncio.run(server.serve())
