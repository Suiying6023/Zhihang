"""Architecture boundaries and PostgreSQL workflows."""

import ast
import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from importlib.util import resolve_name
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text, update

from app import domain as d
from app.api import create_app
from app.config import Settings
from app.core.decision import QUESTIONS, DecisionClient
from app.core.dispatcher import WORK_TZ, AsyncDispatcher
from app.core.facts import personal_fact_presentation, supersede_fact
from app.core.materials import save_material
from app.core.memory import search_knowledge, upsert_memory_chunk
from app.core.policy import DecisionPlan, WorkerProposal, approved
from app.core.scorer import RED_LINES, evaluate_stage_a, evaluate_stage_b, refresh_pools
from app.core.tools import check_schedule
from app.db import (
    EventRow,
    FactRow,
    GuestTokenRow,
    InterviewRow,
    LlmLogRow,
    MaterialRow,
    MessageRow,
    OpportunityRow,
    OutboxRow,
    SegmentRow,
    TicketRow,
    utcnow,
)
from app.domain import DeliveryReceipt

Env = tuple[httpx.AsyncClient, AsyncDispatcher]


class FakeMessagingPort:
    def __init__(self) -> None:
        self.rate_limited = False
        self.sent: dict[str, DeliveryReceipt] = {}

    async def send_message(
        self, opportunity_id: str, text: str, lane: str, *, idempotency_key: str
    ) -> DeliveryReceipt:
        if idempotency_key not in self.sent:
            if self.rate_limited:
                return {"ok": False, "status_code": 429}
            self.sent[idempotency_key] = {"ok": True, "platform_msg_id": idempotency_key}
        return self.sent[idempotency_key]


@pytest.fixture
def channel() -> FakeMessagingPort:
    return FakeMessagingPort()


@pytest_asyncio.fixture
async def env(test_database_url: str, channel: FakeMessagingPort | None) -> AsyncIterator[Env]:
    app = create_app(
        Settings(
            database_url=test_database_url,
            llm_primary_api_key="",
            llm_fallback_api_key="",
            auth_trust_local=True,
            proactive_min_interval_seconds=0,
            proactive_max_interval_seconds=0,
            decision_base_url="",
            dispatcher_poll_interval=0.02,
            outbox_backoff_seconds=0.3,
        ),
        channel,
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client,
    ):
        yield client, app.state.dispatcher


def open_job(autonomy: str = "L1"):
    return {
        "company": "测试单位",
        "title": "研发",
        "autonomy": autonomy,
        "job_status": "open",
        "body_completeness": "complete",
        "jd_summary": "负责数据库研发。",
        "salary_min_k": 10,
        "recruiter_active_days": 0,
        "p9_labels": {key: {"choice": "unstated", "confidence": 1.0} for key in QUESTIONS},
    }


def test_approval_note_keeps_original_reply():
    original = DecisionPlan(outcome="draft", summary="待确认", outbox_message="草拟的回复",
                            outbox_action="reply_hr")
    assert approved(original, "确认发送", note="内部备注").outbox_message == "草拟的回复"
    revised = approved(original, "确认发送", reply_text="修改后的回复")
    assert revised.outbox_message == "修改后的回复"


async def create_job(
    client: httpx.AsyncClient, autonomy: str = "L1", job: str = "job", **fields
) -> str:
    response = await client.post(
        "/api/events?sync=true",
        json={
            "type": "job_ingested",
            "entity_type": "opportunity",
            "entity_id": job,
            "dedup_key": f"job:{job}",
            "payload": {**open_job(autonomy), **fields},
        },
    )
    assert response.status_code == 202 and response.json()["status"] == "done"
    return response.json()["routed_ticket_id"]


def test_core_import_boundary():
    core = Path(__file__).resolve().parents[1] / "backend" / "app" / "core"
    forbidden = ("app.api", "app.ports", "fastapi", "starlette", "uvicorn", "sse_starlette")
    for path in core.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), "app.core")
                names = [f"{base}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            else:
                continue
            for name in names:
                assert not name.startswith(forbidden), (path, name)


async def test_quiet_reply_and_fact_sources(env: Env):
    client, dispatcher = env
    tid = await create_job(client)
    for source, value in (("self_stated", "两周内可到岗"), ("hr_said", "入职日可商议")):
        res = await client.post(
            "/api/events?sync=true",
            json={
                "type": "fact_updated",
                "entity_type": "fact",
                "entity_id": "profile",
                "dedup_key": source,
                "payload": {"predicate": "availability", "value": value, "source_kind": source},
            },
        )
        assert res.status_code == 202
    msg = {"platform_msg_id": "platform-1", "sender": "HR", "text": "多久能到岗？"}
    url = "/api/opportunities/job/inbound"
    response = await client.post(url, json=msg)
    assert response.status_code == 202 and response.json()["status"] == "queued"
    assert (await client.post(url, json=msg)).json()["event_id"] == response.json()["event_id"]
    assert await dispatcher.wait_for_idle()
    detail = (await client.get(f"/api/tickets/{tid}")).json()
    history = detail["messages"]
    assert any(m["text"] == msg["text"] and m["direction"] == "inbound" for m in history)
    assert [m["sent_at"] for m in history] == sorted(m["sent_at"] for m in history)
    [reply] = [row for row in detail["outbox"] if row["action"] == "reply_hr"]
    assert reply["status"] == "sent" and "两周内可到岗" in reply["payload"]["message"]
    assert "inbound:job:platform-1" in {e["dedup_key"] for e in detail["events"]}
    assert detail["attentions"] == []
    async with dispatcher.db.session_factory() as session:
        facts = await session.execute(
            select(FactRow.source_kind, FactRow.value).filter_by(
                subject="profile", predicate="availability"
            )
        )
        assert dict(facts.all()) == {"self_stated": "两周内可到岗", "hr_said": "入职日可商议"}
        incoming = (await session.scalars(select(MessageRow).filter_by(direction="inbound"))).one()
        assert (incoming.text, incoming.sender, incoming.platform_msg_id) == (
            msg["text"],
            msg["sender"],
            msg["platform_msg_id"],
        )
        outgoing = await session.scalars(select(MessageRow.text).filter_by(direction="outbound"))
        assert reply["payload"]["message"] in outgoing.all()


@pytest.mark.parametrize("decision", ["确认发送", "暂不发送"])
async def test_atomic_approval(env: Env, decision: str):
    client, _ = env
    tid = await create_job(client, "L0")
    url = f"/api/tickets/{tid}"
    before = (await client.get(url)).json()
    [card] = before["attentions"]
    assert (before["ticket"]["status"], card["status"], before["outbox"]) == ("waiting", "open", [])
    draft = card["evidence"]["draft"]["outbox_message"]
    resolve = f"/api/inbox/{card['id']}/resolve"
    replies = await asyncio.gather(
        *(client.post(resolve, json={"decision": decision}) for _ in range(2))
    )
    assert sorted(r.status_code for r in replies) == [200, 409]
    after = (await client.get(url)).json()
    assert (after["ticket"]["status"], after["attentions"][0]["status"]) == ("open", "resolved")
    [event] = [e for e in after["events"] if e["type"] == "user_decision"]
    assert event["payload"]["decision"] == decision
    assert [row["payload"]["message"] for row in after["outbox"]] == (
        [draft] if decision == "确认发送" else []
    )


async def test_debrief_routes_to_job_and_learning(env: Env):
    client, _ = env
    tid = await create_job(client)
    res = await client.post(
        "/api/drop?sync=true",
        json={
            "opportunity_id": "job",
            "kind": "debrief",
            "title": "一面复盘",
            "content": "索引原理没答好",
        },
    )
    assert res.status_code == 202 and res.json()["status"] == "done"
    tickets = (await client.get("/api/tickets")).json()["items"]
    learn = next(t["id"] for t in tickets if t["kind"] == "learning")
    study = (await client.get(f"/api/tickets/{learn}")).json()
    [card] = study["attentions"]
    assert card["kind"] == "deliverable" and "索引" in card["prompt"]
    await client.post(
        "/api/events?sync=true",
        json={
            "type": "fact_updated",
            "entity_type": "fact",
            "entity_id": "profile",
            "dedup_key": "fact",
            "payload": {"city": "北京"},
        },
    )
    later = (await client.get(f"/api/tickets/{learn}")).json()
    assert later["activations"] == study["activations"]
    source = card["evidence"]["trigger_event_id"]
    job = (await client.get(f"/api/tickets/{tid}")).json()
    assert any(a["trigger_event_id"] == source for a in job["activations"])


async def test_backoff_and_takeover(env: Env, channel: FakeMessagingPort):
    client, dispatcher = env
    channel.rate_limited = True
    tid = await create_job(client)
    url = f"/api/tickets/{tid}"
    [row] = (await client.get(url)).json()["outbox"]
    assert row["status"] == "backoff" and row["retry_count"] >= 1 and row["scheduled_after"]
    channel.rate_limited = False
    async with asyncio.timeout(5):
        while not channel.sent:
            await asyncio.sleep(0.03)
    assert (await client.patch(url + "/control", json={"control": "human"})).status_code == 200
    incoming = await client.post(
        "/api/events",
        json={
            "type": "hr_message",
            "entity_type": "opportunity",
            "entity_id": "job",
            "dedup_key": "channel-1",
            "payload": {"message": "是否方便沟通？"},
        },
    )
    assert incoming.status_code == 202
    assert await dispatcher.wait_for_idle()
    detail = (await client.get(url)).json()
    assert detail["activations"][0]["outcome"] == "human_controlled"
    assert [r["status"] for r in detail["outbox"]] == ["sent"]
    async with dispatcher.db.session_factory() as session:
        assert await session.scalar(select(MessageRow.text).filter_by(direction="inbound")) == (
            "是否方便沟通？"
        )


@pytest.mark.parametrize("channel", [None])
async def test_manual_receipt(env: Env):
    client, dispatcher = env
    tid = await create_job(client)
    [row] = (await client.get(f"/api/tickets/{tid}")).json()["outbox"]
    assert row["status"] == "awaiting_manual"
    async with dispatcher.db.session_factory() as session:
        assert not (await session.scalars(select(MessageRow))).all()
    url = f"/api/outbox/{row['id']}/mark-sent"
    ack = {"platform_msg_id": "sent-1", "sent_at": "2026-01-02T01:02:03Z"}
    for _ in range(2):
        result = await client.post(url, json=ack)
        assert result.status_code == 200 and result.json()["status"] == "sent"
    async with dispatcher.db.session_factory() as session:
        sent = (await session.scalars(select(MessageRow))).one()
        assert (sent.direction, sent.text, sent.platform_msg_id, sent.sent_at.second) == (
            "outbound",
            row["payload"]["message"],
            "sent-1",
            3,
        )


async def test_materials_schedule_and_guest_defaults(env: Env):
    client, dispatcher = env
    tid = await create_job(client)
    async with dispatcher.db.session_factory.begin() as session:
        assert not await session.scalar(
            text("SELECT EXISTS(SELECT FROM pg_trigger WHERE NOT tgisinternal)")
        )
        opp = await session.get_one(OpportunityRow, "job")
        opp.dossier_notes = "待确认面试轮次"
        session.add(InterviewRow(opportunity_id="job", scheduled_at=utcnow(), round_label="一面"))
        version = await save_material(session, "job", "resume", 1, "初稿")
        assert await save_material(session, "job", "resume", 1, "终稿", "sent") == version
    async with dispatcher.db.session_factory.begin() as session:
        with pytest.raises(ValueError, match="已发送"):
            await save_material(session, "job", "resume", 1, "覆盖")
        assert await save_material(session, "job", "resume", 2, "新版本") != version
        assert (await session.get_one(MaterialRow, version)).content == "终稿"
        assert await session.scalar(select(InterviewRow.round_label)) == "一面"
    assert (await client.get(f"/api/tickets/{tid}")).json()["opportunity"]["dossier_notes"] == (
        "待确认面试轮次"
    )
    url = "/api/auth/guest-tokens"
    guest = (await client.post(url, json={"label": "访客"})).json()
    created = datetime.fromisoformat(guest["created_at"])
    lifetime = datetime.fromisoformat(guest["expires_at"]) - created
    assert abs(lifetime - timedelta(minutes=30)) < timedelta(seconds=1)
    assert (guest["llm_calls_used"], guest["llm_calls_limit"]) == (0, 60)
    custom = (await client.post(url, json={"label": "多人共用", "llm_calls_limit": 150})).json()
    assert custom["llm_calls_limit"] == 150
    async with dispatcher.db.session_factory() as session:
        assert (await session.get_one(GuestTokenRow, custom["id"])).llm_calls_limit == 150
    for minutes in (4, 1441):
        invalid = await client.post(url, json={"label": "访客", "ttl_minutes": minutes})
        assert invalid.status_code == 422


@pytest.mark.parametrize("control", [{"status": "cancelled"}, {"autonomy": "L0"}])
async def test_planning_releases_transaction(env: Env, monkeypatch: pytest.MonkeyPatch, control):
    client, dispatcher = env
    tid = await create_job(client)
    await dispatcher.stop()
    entered, release = asyncio.Event(), asyncio.Event()
    complete = dispatcher.worker.router.complete_structured

    async def pause(**kwargs):
        entered.set()
        await release.wait()
        return await complete(**kwargs)

    monkeypatch.setattr(dispatcher.worker.router, "complete_structured", pause)
    for msg in ("第一条", "第二条"):
        await client.post("/api/opportunities/job/inbound", json={"text": msg})
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        group.create_task(dispatcher.dispatch_one())
        await entered.wait()
        assert not await dispatcher.dispatch_one()
        async with dispatcher.db.session_factory.begin() as session:
            claimed = await session.scalar(
                select(EventRow).filter_by(status="processing").with_for_update(nowait=True)
            )
            assert claimed and claimed.payload_json["text"] == "第一条"
            assert not await session.scalar(
                text(
                    "SELECT EXISTS(SELECT FROM pg_stat_activity WHERE datname=current_database() "
                    "AND state='idle in transaction' AND pid<>pg_backend_pid())"
                )
            )
        assert (await client.patch(f"/api/tickets/{tid}/control", json=control)).status_code == 200
        release.set()
    assert await dispatcher.dispatch_one()
    detail = (await client.get(f"/api/tickets/{tid}")).json()
    assert len(detail["outbox"]) == 1
    if "autonomy" in control:
        assert detail["ticket"]["status"] == "waiting" and len(detail["attentions"]) == 1
    else:
        assert detail["ticket"]["status"] == "cancelled" and len(detail["activations"]) == 1


async def test_drop_idempotency(env: Env, monkeypatch: pytest.MonkeyPatch):
    client, dispatcher = env
    await dispatcher.stop()
    payload = {"title": "档案", "content": "更新档案", "kind": "profile"}
    now = datetime(2026, 1, 2, tzinfo=UTC)
    monkeypatch.setattr("app.api.utcnow", lambda: now)

    async def drop(key=None):
        result = await client.post(
            "/api/drop", json=payload, headers={"Idempotency-Key": key} if key else {}
        )
        assert result.status_code == 202
        return result.json()["event_id"]

    explicit = await drop("request-1")
    first = await drop()
    assert await drop() == first
    now += timedelta(minutes=2)
    assert await drop() != first and await drop("request-1") == explicit
    async with dispatcher.db.session_factory() as session:
        assert (await session.get_one(EventRow, explicit)).dedup_key == "drop:request-1"


async def test_recover_processing_event(env: Env):
    client, dispatcher = env
    tid = await create_job(client)
    await dispatcher.stop()
    async with dispatcher.db.session_factory.begin() as session:
        await session.execute(
            update(EventRow)
            .filter_by(dedup_key="job:job")
            .values(status="processing", claim_until=utcnow() - timedelta(seconds=1))
        )
    assert await dispatcher.dispatch_one()
    detail = (await client.get(f"/api/tickets/{tid}")).json()
    assert detail["events"][0]["status"] == "done"
    assert len(detail["activations"]) == len(detail["outbox"]) == 1


async def test_rate_limit_exhaustion(env: Env, channel: FakeMessagingPort):
    client, dispatcher = env
    tid = await create_job(client)
    await dispatcher.stop()
    dispatcher.settings.outbox_backoff_seconds = 0
    await client.post(
        "/api/events",
        json={
            "type": "fact_updated",
            "entity_type": "fact",
            "entity_id": "profile",
            "dedup_key": "fact",
            "payload": {
                "predicate": "availability",
                "value": "可按通知期到岗",
                "source_kind": "self_stated",
            },
        },
    )
    assert await dispatcher.dispatch_one()
    channel.rate_limited = True
    for _ in range(2):
        await client.post("/api/opportunities/job/inbound", json={"text": "方便到岗吗？"})
        assert await dispatcher.dispatch_one()
        for _ in range(5):
            assert await dispatcher.send_one()
        assert not await dispatcher.send_one()
    detail = (await client.get(f"/api/tickets/{tid}")).json()
    blocked = [r for r in detail["outbox"] if r["status"] == "blocked"]
    assert len(blocked) == 2 and all(r["retry_count"] == 5 for r in blocked)
    [card] = detail["attentions"]
    assert (card["kind"], card["status"], card["options"]) == ("blocked", "open", ["已手动处理"])
    assert set(card["evidence"]["outbox_ids"]) == {r["id"] for r in blocked}


async def test_followup_scan(env: Env, monkeypatch: pytest.MonkeyPatch):
    client, dispatcher = env
    for job in ("a", "b", "replied", "human", "cancelled", "recent", "sent"):
        await create_job(client, job=job)
    await dispatcher.stop()
    dispatcher.settings.daily_proactive_limit = 1
    now = datetime(2026, 1, 2, 0, 59, tzinfo=UTC)
    monkeypatch.setattr("app.core.dispatcher.utcnow", lambda: now)
    async with dispatcher.db.session_factory.begin() as session:
        await session.execute(update(MessageRow).values(sent_at=now - timedelta(days=1)))
        await session.execute(
            update(MessageRow).filter_by(opportunity_id="recent").values(sent_at=now)
        )
        (await session.get_one(OpportunityRow, "human")).control = "human"
        await session.execute(
            update(TicketRow).filter_by(entity_id="cancelled").values(status="cancelled")
        )
        await session.execute(
            update(OutboxRow)
            .where(OutboxRow.payload_json["opportunity_id"].astext == "sent")
            .values(action="followup_24h", receipt_json={"sent_at": now.isoformat()})
        )
        session.add(
            MessageRow(
                opportunity_id="replied", sender="HR", text="收到", direction="inbound", sent_at=now
            )
        )
    assert await dispatcher.scan_followups() == 0
    now += timedelta(minutes=1)
    assert await dispatcher.scan_followups() == 0
    dispatcher.settings.daily_proactive_limit = 2
    assert sum(await asyncio.gather(dispatcher.scan_followups(), dispatcher.scan_followups())) == 1
    assert await dispatcher.dispatch_one() and await dispatcher.send_one()
    now += timedelta(hours=10)
    assert await dispatcher.scan_followups() == 0
    now += timedelta(hours=14)
    dispatcher.settings.daily_proactive_limit = 1
    assert await dispatcher.scan_followups() == 1
    dispatcher.settings.daily_proactive_limit = 10
    async with dispatcher.db.session_factory.begin() as session:
        await session.execute(
            update(MessageRow).filter_by(opportunity_id="recent").values(sent_at=now)
        )
        keys = await session.scalars(select(EventRow.dedup_key).filter_by(type="followup_due"))
        assert set(keys) == {"followup-24h:a:r1", "followup-24h:b:r1"}
    assert await dispatcher.scan_followups() == 0


async def test_shared_auth_and_guest_quota(test_database_url: str):
    password = "test-owner"
    app = create_app(Settings(
        database_url=test_database_url,
        auth_trust_local=False,
        auth_owner_password=password,
    ))
    login_url = "/api/auth/login"
    verify_url = "/api/auth/verify"
    quota_url = "/api/auth/consume-guest-quota"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("192.0.2.10", 1234)),
            base_url="https://test",
        ) as client,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as local,
    ):
        assert (await client.get(verify_url)).status_code == 401
        assert (await client.post(login_url, json={"password_or_token": password})).is_success
        verify = await client.get(verify_url)
        assert verify.status_code == 204 and verify.content == b""
        assert verify.headers["X-Auth-Role"] == "owner"
        assert verify.headers["X-Guest-Token-Id"] == ""
        assert (await client.get("/api/auth/me")).json()["guest_quota"] is None

        guest = (await client.post("/api/auth/guest-tokens", json={"label": "访客"})).json()
        token_id = guest["id"]
        async with app.state.database.session_factory.begin() as session:
            (await session.get_one(GuestTokenRow, token_id)).llm_calls_limit = 1
        assert (await client.post(login_url, json={"password_or_token": guest["token"]})).is_success
        verify = await client.get(verify_url)
        assert verify.status_code == 204 and verify.content == b""
        assert verify.headers["X-Auth-Role"] == "guest"
        assert verify.headers["X-Guest-Token-Id"] == token_id
        assert (await client.get("/api/auth/me")).json()["guest_quota"] == {
            "used": 0, "limit": 1, "remaining": 1,
        }

        payload = {"token_id": token_id}
        assert (await client.post(quota_url, json=payload)).status_code == 403
        consumed = await local.post(quota_url, json=payload)
        quota = {"used": 1, "limit": 1, "remaining": 0}
        assert consumed.status_code == 200 and consumed.json() == {"allowed": True, **quota}
        assert (await client.get("/api/auth/me")).json()["guest_quota"] == quota
        exhausted = await local.post(quota_url, json=payload)
        assert exhausted.status_code == 429
        assert exhausted.json() == {"detail": "访客模型调用额度已用完或口令已失效"}


async def test_stream_revocation_and_silent_control(env: Env):
    client, dispatcher = env
    tid = await create_job(client)
    token = (await client.post("/api/auth/guest-tokens", json={"label": "访客"})).json()
    headers = {"Authorization": f"Bearer {token['token']}"}
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        stream = group.create_task(client.get("/api/stream", headers=headers))
        while not dispatcher.stream.subscribers:
            await asyncio.sleep(0.01)
        await client.patch(f"/api/tickets/{tid}/control", json={"control": "human"})
        await client.delete(f"/api/auth/guest-tokens/{token['id']}")
    assert stream.result().status_code == 200 and "event: update" in stream.result().text
    assert "summary" not in stream.result().text
    assert (await client.get("/api/stream", headers=headers)).status_code == 401


async def test_send_releases_transaction(env: Env, channel: FakeMessagingPort, monkeypatch):
    client, dispatcher = env
    await dispatcher.stop()
    await client.post(
        "/api/events",
        json={
            "type": "job_ingested",
            "entity_type": "opportunity",
            "entity_id": "job",
            "dedup_key": "job",
            "payload": open_job(),
        },
    )
    assert await dispatcher.dispatch_one()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def send(*args, **kwargs):
        entered.set()
        await release.wait()
        return {"ok": True, "platform_msg_id": "ack"}

    monkeypatch.setattr(channel, "send_message", send)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        group.create_task(dispatcher.send_one())
        await entered.wait()
        assert not await dispatcher.send_one()
        async with dispatcher.db.session_factory.begin() as session:
            row = (await session.scalars(select(OutboxRow).with_for_update(nowait=True))).one()
            assert row.status == "sending"
            tid = row.ticket_id
            assert not await session.scalar(
                text(
                    "SELECT EXISTS(SELECT FROM pg_stat_activity WHERE datname=current_database() "
                    "AND state='idle in transaction' AND pid<>pg_backend_pid())"
                )
            )
        assert (
            await client.patch(f"/api/tickets/{tid}/control", json={"control": "human"})
        ).is_success
        release.set()
    async with dispatcher.db.session_factory() as session:
        assert await session.scalar(select(OutboxRow.status)) == "sent"
        assert await session.scalar(select(MessageRow.platform_msg_id)) == "ack"


async def test_knowledge_snapshot_and_preparation(env: Env):
    client, dispatcher = env
    tid = await create_job(client)
    body = "索引选择要解释原因。\n\n复盘时比较执行计划。"
    middle = body.index("复盘")
    doc = await client.post(
        "/api/documents",
        json={
            "kind": "audio_transcript",
            "title": "面试录音",
            "opportunity_id": "job",
            "content": body,
            "tags": ["数据库"],
            "source_ref": "录音一",
            "audio_spans": [
                {
                    "char_start": middle,
                    "char_end": len(body),
                    "audio_start_ms": 1200,
                    "audio_end_ms": 4500,
                }
            ],
        },
    )
    assert doc.status_code == 201 and doc.json()["segment_count"] == 2
    await client.post(
        "/api/documents",
        json={
            "kind": "company_reg",
            "title": "登记记录",
            "company": "测试单位",
            "content": "登记主体与签约主体待核对。",
        },
    )
    now = utcnow() + timedelta(days=1)
    async with dispatcher.db.session_factory.begin() as session:
        opp = await session.get_one(OpportunityRow, "job")
        opp.jd_summary = "维护 PostgreSQL 索引"
        opp.dossier_notes = "确认当班要求"
        session.add(
            FactRow(
                subject="profile", predicate="技能", value="PostgreSQL", source_kind="self_stated"
            )
        )
        session.add(
            FactRow(
                subject="profile",
                predicate="内部自评",
                value="私有评级",
                source_kind="user_judgment",
            )
        )
        await upsert_memory_chunk(
            session,
            scope="learning",
            entity_id="study",
            title="索引",
            content="通过执行计划复查索引选择",
        )
        for i in range(16):
            session.add(
                MessageRow(
                    opportunity_id="job",
                    direction="inbound" if i % 2 else "outbound",
                    sender=str(i),
                    text=f"原文 {i}",
                    sent_at=now + timedelta(minutes=i),
                )
            )
    async with dispatcher.db.session_factory() as session:
        spans = list(
            await session.scalars(
                select(SegmentRow)
                .filter_by(document_id=doc.json()["document_id"])
                .order_by(SegmentRow.seq)
            )
        )
        assert all(body[s.char_start : s.char_end] == s.content for s in spans)
        assert (spans[1].audio_start_ms, spans[1].audio_end_ms) == (1200, 4500)
        hits = await search_knowledge(session, "PostgreSQL 索引")
        assert {"memory", "audio_transcript", "fact"} <= {h["kind"] for h in hits}
        ticket = await session.get_one(TicketRow, tid)
        event = (await session.scalars(select(EventRow).filter_by(type="job_ingested"))).one()
        state = await dispatcher.worker.snapshot(session, ticket, event)
        assert [m["text"] for m in state.context["messages"]] == [f"原文 {i}" for i in range(1, 16)]
        assert state.context["dossier_notes"] == "确认当班要求"
    prep = await client.post("/api/opportunities/job/prep")
    assert prep.status_code == 201 and prep.json()["kind"] == "deliverable"
    pack = prep.json()["evidence"]["prep"]
    assert (
        pack["requirements"][0]["fact_ids"]
        and pack["company_checks"]
        and pack["practice_questions"]
    )
    assert "私有评级" not in str(pack)
    job = (await client.get(f"/api/tickets/{tid}")).json()["opportunity"]
    notes = job["dossier_notes"]
    assert "PostgreSQL" in notes and "确认当班要求" in notes
    assert (
        '"requirements"' not in notes and 3 <= len(notes.split("岗前准备：")[1].splitlines()) <= 5
    )
    interview = {"scheduled_at": now.isoformat(), "round_label": "一面"}
    url = "/api/opportunities/job/interviews"
    assert (await client.post(url, json=interview)).json()["evidence"]["prep"]["interview"][
        "round_label"
    ] == "一面"
    assert (await client.post(url, json=interview)).status_code == 409


@pytest.mark.parametrize("autonomy", ["L1", "L2"])
async def test_confirmed_invitation_creates_preparation(env: Env, autonomy):
    client, dispatcher = env
    tid = await create_job(client, autonomy)
    stamp = utcnow() + timedelta(days=2)
    await client.post(
        "/api/opportunities/job/inbound",
        json={
            "text": "能参加面试吗？",
            "round_label": "技术面",
            "scheduled_at": stamp.isoformat(),
        },
    )
    assert await dispatcher.wait_for_idle()
    if autonomy == "L1":
        [card] = (await client.get("/api/inbox?status=open")).json()["items"]
        assert "确认约面" in card["options"]
        assert (
            await client.post(f"/api/inbox/{card['id']}/resolve", json={"decision": "确认约面"})
        ).is_success
    detail = (await client.get(f"/api/tickets/{tid}")).json()
    [prep] = [a["evidence"]["prep"] for a in detail["attentions"] if a["kind"] == "deliverable"]
    assert datetime.fromisoformat(prep["interview"]["scheduled_at"]) == stamp
    assert detail["outbox"][0]["action"] == "confirm_interview"


def use_test_model(dispatcher: AsyncDispatcher, monkeypatch: pytest.MonkeyPatch, respond):
    settings = dispatcher.settings
    settings.llm_primary_base_url = "http://127.0.0.1/v1"
    settings.llm_primary_api_key = "test"
    settings.llm_primary_model = "test"
    settings.llm_fallback_base_url = ""

    def endpoint(request):
        msg = respond(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "completion",
                "object": "chat.completion",
                "created": 1,
                "model": "test",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls" if "tool_calls" in msg else "stop",
                        "message": {"role": "assistant", **msg},
                    }
                ],
            },
        )

    def client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(endpoint), **kwargs)

    monkeypatch.setattr("app.core.llm.DefaultAsyncHttpxClient", client)


def tool_reply(name, args):
    return {
        "tool_calls": [
            {
                "type": "function",
                "id": "call",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }
        ]
    }


async def test_model_tools_and_merged_approval(env: Env, monkeypatch):
    client, dispatcher = env
    tid = await create_job(client, "L2")
    interview = {"scheduled_at": "2027-02-04T14:00:00+08:00", "round_label": "技术面"}
    assert (await client.post("/api/opportunities/job/interviews", json=interview)).is_success
    steps = [
        (
            "update_dossier",
            {"note": "岗位要求轮班", "hr_fact_predicate": "工作安排", "hr_fact_value": "需要轮班"},
        ),
        ("check_schedule", {"date_hint": interview["scheduled_at"]}),
        ("search_knowledge", {"query": "工作安排"}),
        ("search_knowledge", {"query": "面试准备"}),
    ]
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) <= len(steps):
            return tool_reply(*steps[len(calls) - 1])
        assert "tools" not in request
        return {
            "content": json.dumps(
                {
                    "summary": "收到邀请",
                    "reply_draft": "我接受报价",
                    "background_brief": "需要确认薪资和日程",
                }
            )
        }

    use_test_model(dispatcher, monkeypatch, respond)
    url = "/api/opportunities/job/inbound"
    await client.post(url, json={"text": "需要轮班，方便面试吗？", **interview})
    assert await dispatcher.wait_for_idle() and len(calls) == 5
    schedule = json.loads(calls[2]["messages"][-1]["content"])
    assert schedule["available"] is False and schedule["interviews"]
    dispatcher.settings.llm_primary_api_key = ""
    await client.post(url, json={"text": "期望薪资是多少？"})
    assert await dispatcher.wait_for_idle()
    detail = (await client.get(f"/api/tickets/{tid}")).json()
    [card] = [a for a in detail["attentions"] if a["kind"] == "need_decision"]
    assert card["evidence"]["prior_requests"] and card["evidence"]["background_brief"]
    assert any(
        f["value"] == "需要轮班" and f["source_kind"] == "hr_said"
        for f in card["evidence"]["background_brief"]["facts"]
    )
    assert len(detail["outbox"]) == 1 and "岗位要求轮班" in detail["opportunity"]["dossier_notes"]
    reply = "请先提供职责范围，我会在了解后答复。"
    result = await client.post(f"/api/inbox/{card['id']}/resolve", json={"reply_text": reply})
    assert result.status_code == 200
    detail = (await client.get(f"/api/tickets/{tid}")).json()
    assert detail["outbox"][0]["payload"]["message"] == reply


async def test_guest_budget_follows_feedback(env: Env, monkeypatch):
    client, dispatcher = env
    await create_job(client)
    guest = (await client.post("/api/auth/guest-tokens", json={"label": "访客"})).json()
    async with dispatcher.db.session_factory.begin() as session:
        (await session.get_one(GuestTokenRow, guest["id"])).llm_calls_limit = 1
    calls = []

    def respond(request):
        calls.append(request)
        return tool_reply("emit_feedback", {"weak_topics": ["索引"]})

    use_test_model(dispatcher, monkeypatch, respond)
    headers = {"Authorization": f"Bearer {guest['token']}"}
    data = {"kind": "debrief", "opportunity_id": "job", "content": "索引解释不清"}
    replies = await asyncio.gather(
        *(
            client.post("/api/drop", headers=headers, json={**data, "title": title})
            for title in ("一面", "二面")
        )
    )
    assert all(r.status_code == 202 for r in replies) and await dispatcher.wait_for_idle()
    assert len(calls) == 1
    async with dispatcher.db.session_factory() as session:
        assert (await session.get_one(GuestTokenRow, guest["id"])).llm_calls_used == 1
        derived = list(await session.scalars(select(EventRow).filter_by(type="interview_feedback")))
        assert len(derived) == 2 and all(event.guest_token_id == guest["id"] for event in derived)


async def test_json_repair_uses_guest_quota(env: Env, monkeypatch):
    client, dispatcher = env
    guest = (await client.post("/api/auth/guest-tokens", json={"label": "额度"})).json()
    async with dispatcher.db.session_factory.begin() as session:
        (await session.get_one(GuestTokenRow, guest["id"])).llm_calls_limit = 3
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 2:
            assert "summary" in request["messages"][-1]["content"]
            return {"content": '说明如下：\n```json\n{"summary":"已修复"}\n```\n以上是结果。'}
        return {"content": '{"reply_draft":"缺字段"}'}

    use_test_model(dispatcher, monkeypatch, respond)

    async def complete():
        return await dispatcher.worker.router.complete_structured(
            schema=WorkerProposal,
            system_prompt="整理",
            user_payload={},
            tools={},
            history=[],
            sandbox_fallback=lambda: WorkerProposal(summary="离线"),
            guest_token_id=guest["id"],
        )

    first = await complete()
    assert isinstance(first.data, WorkerProposal) and first.data.summary == "已修复"
    assert (await complete()).slot == "sandbox"
    assert len(calls) == 3
    async with dispatcher.db.session_factory() as session:
        logs = list(await session.scalars(select(LlmLogRow)))
    assert any(row.purpose == "repair" and not row.ok for row in logs)
    assert any(row.slot == "sandbox" for row in logs)


def outgoing(tid: str, key: str, lane: str) -> OutboxRow:
    return OutboxRow(
        ticket_id=tid,
        action="reply_hr",
        lane=lane,
        idempotency_key=key,
        payload_json={"opportunity_id": "job", "message": key},
    )


async def test_unknown_send_never_retries(env: Env, channel: FakeMessagingPort, monkeypatch):
    client, dispatcher = env
    tid = await create_job(client)
    await dispatcher.stop()
    async with dispatcher.db.session_factory.begin() as session:
        session.add_all([outgoing(tid, key, "reactive") for key in ("first", "second")])

    async def timeout(*args, **kwargs):
        raise OSError("回执中断")

    monkeypatch.setattr(channel, "send_message", timeout)
    assert await dispatcher.send_one() and await dispatcher.send_one()
    assert not await dispatcher.send_one()
    detail = (await client.get(f"/api/tickets/{tid}")).json()
    rows = [r for r in detail["outbox"] if r["status"] == "blocked"]
    assert len(rows) == 2
    assert all(
        r["receipt"] == {"ok": False, "outcome": "unknown", "reason": "OSError"} for r in rows
    )
    [card] = detail["attentions"]
    assert set(card["evidence"]["outbox_ids"]) == {r["id"] for r in rows}


async def test_native_p9_cache(env: Env):
    _, dispatcher = env
    calls = []

    def respond(req: httpx.Request):
        body = json.loads(req.content)
        calls.append(body)
        assert req.url.path == "/v1/decisions" and req.headers["Authorization"] == "Bearer test"
        assert set(body["questions"]) == set(QUESTIONS) and len(QUESTIONS) == 21
        answers = {k: {"choice": "unstated", "confidence": 1} for k in QUESTIONS}
        answers["fresh_grad"] = {"choice": "reject", "confidence": 0.84}
        answers["education"] = {"choice": "master", "confidence": 0.85}
        return httpx.Response(200, json={
            "answers": answers,
            "usage": {"prompt_tokens": 12, "completion_tokens": 6},
        })

    cfg = Settings(
        decision_base_url="https://decision.test/v1",
        decision_api_key="test",
        decision_model="test-model",
    )
    client = DecisionClient(cfg, httpx.MockTransport(respond))
    for version in ("v1", "v1", "v2"):
        labels = await client.labels(dispatcher.db.session_factory, "job", version, "研发", version)
        assert labels["fresh_grad"]["choice"] == "unclear"
        assert labels["education"]["choice"] == "master"
    assert len(calls) == 2
    async with dispatcher.db.session_factory() as session:
        logs = list(await session.scalars(select(LlmLogRow).filter_by(
            model="test-model", purpose="decision")))
    assert len(logs) == 2 and all(
        (row.tokens_in, row.tokens_out) == (12, 6) for row in logs
    )


async def test_scoring_gap_cards_and_views(env: Env):
    client, dispatcher = env
    labels = open_job()["p9_labels"]
    for key, value in (
        ("fresh_grad", "accept"),
        ("role", "ai_app"),
        ("primary", "development"),
        ("stage", "building"),
        ("schedule", "two_days_off"),
    ):
        labels[key] = {"choice": value, "confidence": 1}
    fields = {**open_job(), "jd_summary": "Python", "salary_min_k": 12, "p9_labels": labels}
    job = d.JobFields.model_validate(fields)
    today = utcnow().date()
    assert evaluate_stage_a(job, labels) == []
    assert evaluate_stage_b(job, labels, {"Python"}, today)[0] == 100
    for key, (values, reason) in RED_LINES.items():
        assert reason in evaluate_stage_a(job, {**labels, key: {"choice": sorted(values)[0]}})
    risky = job.model_copy(
        update={
            "founded_date": today,
            "registered_capital_wan": 50,
            "jd_summary": "Python 前端 后端 算法 运维",
        }
    )
    score, parts, flags, _ = evaluate_stage_b(
        risky, {**labels, "mismatch": {"noul": 0.9}}, {"Python"}, today
    )
    assert (score, parts["risk_penalty"], len(flags)) == (70, -30, 2)
    for key, city in (("a", "成都"), ("z", "苏州")):
        await create_job(
            client,
            job=key,
            city=city,
            registered_capital_wan=200,
            channel_user_id="recruiter",
            recruiter_name="招聘",
            **fields,
        )
    async with dispatcher.db.session_factory.begin() as session:
        await refresh_pools(session, shortlist_size=1)
    company = (await client.get("/api/companies")).json()["items"][0]
    assert company["organization"]["registered_capital_wan"] == 200
    assert [(r["id"], r["pool_bucket"]) for r in company["opportunities"]] == [
        ("z", "top150"),
        ("a", "gap_pool"),
    ]
    [card] = (await client.get("/api/gap-cards")).json()["items"]
    assert card["skill_key"] == "Python" and card["unlock_count"] == 1
    result = await client.post(f"/api/gap-cards/{card['id']}/decide", json={"decision": "parked"})
    assert result.json()["decision"] == "parked"


async def test_opportunity_pool_follow_label_and_company_filters(env: Env):
    client, _dispatcher = env
    await create_job(client, job="pool-a", company="搜索甲公司", title="后端工程师")
    await create_job(client, job="pool-b", company="搜索乙公司", title="测试工程师")
    page = (await client.get("/api/opportunities", params={"page": 1, "page_size": 1})).json()
    assert page["total"] == 2 and len(page["items"]) == 1
    search = (await client.get("/api/opportunities", params={"q": "甲公司"})).json()
    assert search["total"] == 1 and search["items"][0]["id"] == "pool-a"
    follow = await client.post("/api/opportunities/pool-a/follow")
    assert follow.status_code == 200 and follow.json()["entity_id"] == "pool-a"
    repeated = await client.post("/api/opportunities/pool-a/follow")
    assert repeated.json()["id"] == follow.json()["id"]
    label = await client.post("/api/opportunities/pool-a/label")
    assert label.status_code == 200 and label.json()["id"] == "pool-a"
    companies = (await client.get("/api/companies", params={"q": "甲公司", "limit": 1})).json()
    assert [company["company"] for company in companies["items"]] == ["搜索甲公司"]
    interaction = (await client.get(
        "/api/companies", params={"q": "甲公司", "filter": "interaction", "limit": 1}
    )).json()
    assert [company["company"] for company in interaction["items"]] == ["搜索甲公司"]


async def test_guest_permissions_and_default_screening(env: Env):
    client, _dispatcher = env
    await create_job(client, job="guest-job")
    guest = (await client.post("/api/auth/guest-tokens", json={"label": "权限验收"})).json()
    headers = {"Authorization": f"Bearer {guest['token']}"}
    assert (await client.get("/api/facts", headers=headers)).status_code == 200
    assert (await client.get("/api/documents", headers=headers)).status_code == 200
    assert (await client.get("/api/opportunities", headers=headers)).status_code == 200
    label = await client.post("/api/opportunities/guest-job/label", headers=headers)
    assert label.status_code == 200
    assert (await client.delete("/api/facts/missing", headers=headers)).status_code == 403
    assert (await client.patch("/api/screening-rules", headers=headers, json={})).status_code == 403
    assert (await client.post("/api/jobharbor/sync", headers=headers, json={})).status_code == 403
    assert d.ScreeningRules().require_open_job is False
    assert d.ScreeningRules().check_active_days is False


async def test_jobharbor_sync_accepts_empty_owner_body(env: Env):
    client, _dispatcher = env
    response = await client.post("/api/jobharbor/sync", json={})
    assert response.status_code != 422


async def test_screening_rules_patch_recomputes_pool(env: Env):
    client, _dispatcher = env
    fields = open_job()
    fields["p9_labels"]["labor_relation"] = {
        "choice": "outsourced", "confidence": 1.0,
    }
    await create_job(client, job="rules-job", **fields)
    before = (await client.get("/api/opportunities")).json()
    assert before["counts"]["passed"] == 0
    saved = await client.get("/api/screening-rules")
    assert saved.json()["exclude_outsourced"] is True
    result = await client.patch("/api/screening-rules", json={"exclude_outsourced": False})
    assert result.status_code == 200
    assert result.json()["rules"]["exclude_outsourced"] is False
    assert result.json()["passed_count"] == result.json()["total_count"] == 1
    assert (await client.get("/api/screening-rules")).json()["exclude_outsourced"] is False
    after = (await client.get("/api/opportunities")).json()
    assert after["counts"]["passed"] == 1


async def test_fact_revision_invalidates_only_drafts(env: Env):
    client, dispatcher = env
    await create_job(client)
    source = "完成接口联调，高度依赖 AI，面试前需补强。"
    presentation = personal_fact_presentation(source)
    assert (
        "AI 辅助" in presentation["public_summary"] and "补强" not in presentation["public_summary"]
    )
    async with dispatcher.db.session_factory.begin() as session:
        old = FactRow(subject="self", predicate="项目", value=source, source_kind="self_stated")
        session.add(old)
        await session.flush()
        draft = await save_material(
            session, "job", "resume", 1, "完成接口联调", cited_fact_ids=[old.id]
        )
        sent = await save_material(session, "job", "greeting", 1, "完成接口联调", "sent", [old.id])
        with pytest.raises(ValueError, match="协作边界"):
            await save_material(
                session, "job", "resume", 2, "全程独立手写", cited_fact_ids=[old.id]
            )
        new = await supersede_fact(session, old.id, "与 AI 协作完成联调及验证", skills=["Python"])
        assert old.superseded_by == new.id
        for fid in (old.id, "missing"):
            with pytest.raises(ValueError, match="引用"):
                await save_material(session, "job", "resume", 2, "草案", cited_fact_ids=[fid])
        assert (await session.get_one(MaterialRow, draft)).status == "stale"
        assert (await session.get_one(MaterialRow, sent)).status == "sent"
    assert [f["id"] for f in (await client.get("/api/facts")).json()["items"]] == [new.id]


async def test_profile_document_interview_and_model_log_routes(env: Env):
    client, dispatcher = env
    tid = await create_job(client)
    created_fact = await client.post(
        "/api/facts",
        json={
            "predicate": "工作偏好",
            "value": "优先双休团队",
            "skills": ["沟通"],
        },
    )
    assert created_fact.status_code == 201
    fact_id = created_fact.json()["id"]
    assert (await client.delete(f"/api/facts/{fact_id}")).json() == {"ok": True}

    created_doc = await client.post(
        "/api/documents",
        json={
            "kind": "note",
            "title": "检索笔记",
            "content": "PostgreSQL 索引与查询计划。",
            "tags": ["数据库"],
        },
    )
    assert created_doc.status_code == 201
    doc_id = created_doc.json()["document_id"]
    listed = (await client.get("/api/documents")).json()["items"]
    assert listed[0]["id"] == doc_id and listed[0]["preview"].startswith("PostgreSQL")
    assert (
        await client.get(
            "/api/documents/search",
            params={
                "q": "PostgreSQL 索引",
            },
        )
    ).json()["items"]
    assert (await client.delete(f"/api/documents/{doc_id}")).json() == {"ok": True}

    await client.post("/api/drop?sync=true", json={
        "kind": "profile", "title": "到岗安排", "content": "确认录用后一周内可以到岗。",
    })
    async with dispatcher.db.session_factory() as session:
        profile_fact = await session.scalar(select(FactRow).filter_by(
            subject="self", predicate="到岗安排", source_kind="self_stated"))
        assert profile_fact is not None and profile_fact.value == "确认录用后一周内可以到岗。"

    stamp = (utcnow() + timedelta(days=2)).isoformat()
    await client.post(
        "/api/opportunities/job/interviews",
        json={
            "scheduled_at": stamp,
            "round_label": "技术一面",
        },
    )
    interview = (await client.get("/api/interviews")).json()["items"][0]
    assert interview["ticket_id"] == tid and interview["round_label"] == "技术一面"
    job = (await client.get(f"/api/tickets/{tid}")).json()["opportunity"]
    assert job["stage"] == "interviewing"
    async with dispatcher.db.session_factory() as session:
        assert not (
            await check_schedule(
                session, (datetime.fromisoformat(stamp) + timedelta(minutes=30)).isoformat()
            )
        )["available"]
        assert (
            await check_schedule(
                session, (datetime.fromisoformat(stamp) + timedelta(minutes=61)).isoformat()
            )
        )["available"]

    async with dispatcher.db.session_factory.begin() as session:
        session.add(
            LlmLogRow(
                model="unit-model",
                slot="primary",
                purpose="chat",
                tokens_in=11,
                tokens_out=7,
                latency_ms=20,
                ok=True,
                summary="结构化回复已生成",
            )
        )
    logs = (await client.get("/api/model-logs", params={"model": "unit-model"})).json()
    assert logs["summary"]["total_tokens"] == 18 and logs["items"][0]["model"] == "unit-model"


async def test_proactive_spacing_and_daily_limit(env: Env, channel: FakeMessagingPort, monkeypatch):
    client, dispatcher = env
    tid = await create_job(client)
    await dispatcher.stop()
    now = utcnow() + timedelta(seconds=1)
    monkeypatch.setattr("app.core.dispatcher.utcnow", lambda: now)
    dispatcher.settings.proactive_min_interval_seconds = 120
    dispatcher.settings.proactive_max_interval_seconds = 120
    async with dispatcher.db.session_factory.begin() as session:
        first = outgoing(tid, "first", "proactive")
        second = outgoing(tid, "second", "proactive")
        session.add_all([first, second])
    assert await dispatcher.send_one() and await dispatcher.send_one()
    async with dispatcher.db.session_factory.begin() as session:
        assert (await session.get_one(OutboxRow, first.id)).status == "sent"
        assert (await session.get_one(OutboxRow, second.id)).scheduled_after == now + timedelta(
            seconds=120
        )
        session.add(outgoing(tid, "reply", "reactive"))
    assert await dispatcher.send_one() and "reply" in channel.sent
    now += timedelta(seconds=120)
    send = channel.send_message

    async def limited(opportunity_id, text, lane, *, idempotency_key):
        if lane == "proactive":
            return {"ok": False, "reason": "daily_limit", "status_code": 429}
        return await send(opportunity_id, text, lane, idempotency_key=idempotency_key)

    monkeypatch.setattr(channel, "send_message", limited)
    async with dispatcher.db.session_factory.begin() as session:
        third = outgoing(tid, "third", "proactive")
        session.add(third)
    assert await dispatcher.send_one()
    async with dispatcher.db.session_factory.begin() as session:
        due = (await session.get_one(OutboxRow, second.id)).scheduled_after
        assert due == (await session.get_one(OutboxRow, third.id)).scheduled_after
        assert due and due.astimezone(WORK_TZ) == (
            now.astimezone(WORK_TZ) + timedelta(days=1)
        ).replace(hour=9, minute=0, second=0, microsecond=0)
        session.add(outgoing(tid, "daily-reply", "reactive"))
    assert await dispatcher.send_one() and "daily-reply" in channel.sent
