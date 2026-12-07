"""Architecture guards and real PostgreSQL workflow verification."""

import ast
import asyncio
import json
import re
import tomllib
from collections.abc import AsyncIterator
from importlib.util import resolve_name
from ipaddress import IPv4Network
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from pydantic import BaseModel
from sqlalchemy import select, text

from app.api import create_app
from app.config import Settings
from app.core.llm import LlmRouter, strip_markdown_fences
from app.core.memory import search_memory
from app.core.tools import ActivationState, MemoryQuery
from app.db import OutboxRow, TicketRow

REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_TAILNET_HOST = str(IPv4Network("100.64.0.0/10")[1])
CORE_DIR = REPO_ROOT / "backend" / "app" / "core"
BACKEND_DIR = REPO_ROOT / "backend" / "app"
FORBIDDEN_CORE_IMPORTS = (
    "app.api",
    "app.ports",
    "fastapi",
    "starlette",
    "uvicorn",
    "sse_starlette",
    "mcp",
    "mcp_recruiting",
)


def _extract_imports(source: str, package: str) -> set[str]:
    tree = ast.parse(source)
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            imports.add(module)
            imports.update(f"{module}.{alias.name}" for alias in node.names)
    return imports


@pytest.mark.parametrize(("source", "expected"), [
    ("import app.api as api", "app.api"),
    ("from app import ports", "app.ports"),
    ("from app.ports import mcp_channel", "app.ports.mcp_channel"),
    ("from .. import api", "app.api"),
    ("from ..ports import mcp_channel", "app.ports.mcp_channel"),
    ("from . import policy", "app.core.policy"),
])
def test_architecture_import_forms(source: str, expected: str) -> None:
    assert expected in _extract_imports(source, "app.core")


def test_core_architecture_boundary() -> None:
    """Keep HTTP and platform adapters outside the core."""
    core_files = sorted(CORE_DIR.rglob("*.py"))
    assert core_files, "Expected core Python modules under backend/app/core"

    violations: list[str] = []
    for path in core_files:
        package = ".".join(path.parent.relative_to(BACKEND_DIR.parent).parts)
        for mod in _extract_imports(path.read_text(encoding="utf-8"), package):
            for forbidden in FORBIDDEN_CORE_IMPORTS:
                if mod == forbidden or mod.startswith(f"{forbidden}."):
                    violations.append(f"{path.relative_to(REPO_ROOT)} imports forbidden {mod}")

    assert not violations, "Architecture boundary violated:\n" + "\n".join(violations)


def test_non_goal_no_db_triggers() -> None:
    for path in (REPO_ROOT / "backend").rglob("*"):
        if path.suffix in {".py", ".sql"}:
            source = path.read_text(encoding="utf-8")
            assert not re.search(
                r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\b", source, re.I,
            ), f"Forbidden DB trigger found in {path}"


def test_non_goal_no_sql_sandbox_or_legacy_imports() -> None:
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = config["project"]["dependencies"] + config["dependency-groups"]["dev"]
    assert not any(re.match(r"(sqlglot|job[-_]copilot)\b", dep, re.I) for dep in dependencies)
    for root in (BACKEND_DIR, REPO_ROOT / "mcp_recruiting"):
        for path in root.rglob("*.py"):
            package = ".".join(path.parent.relative_to(root.parent).parts)
            imports = _extract_imports(path.read_text(encoding="utf-8"), package)
            assert not {name.split(".")[0] for name in imports} & {"sqlglot", "job_copilot"}, path


def test_product_copy() -> None:
    paths = [*BACKEND_DIR.rglob("*.py"), *(REPO_ROOT / "frontend" / "src").rglob("*"),
             REPO_ROOT / "frontend" / "index.html"]
    for path in paths:
        if path.suffix in {".py", ".ts", ".tsx", ".html"}:
            source = re.sub(r"\s+", "", path.read_text(encoding="utf-8"))
            for phrase in ("面试演示", "合成数据", "模型调用0次"):
                assert phrase not in source, f"Product copy in {path}: {phrase}"


async def _wait_until(predicate: Any, timeout: float = 5.0, interval: float = 0.05) -> Any:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        val = await predicate()
        if val:
            return val
        await asyncio.sleep(interval)
    raise AssertionError("Timed out waiting for async condition")


@pytest_asyncio.fixture
async def env(test_database_url: str) -> AsyncIterator[tuple[httpx.AsyncClient, Any]]:
    """Spin up real FastAPI app + AsyncPostgresSaver + background dispatcher against PG16."""
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=test_database_url,
        auth_trust_local=True,
        auth_cookie_secure=False,
        llm_primary_api_key="",
        llm_fallback_api_key="",
        dispatcher_poll_interval=0.04,
        outbox_backoff_seconds=0.25,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with app.state.database.engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE activations, attentions, outbox, subscriptions, "
                    "tickets, events, opportunities, memory_chunks, guest_tokens CASCADE"
                )
            )
            for cp_table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                await conn.execute(text(f"DELETE FROM {cp_table}"))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
            yield http_client, app


@pytest.mark.asyncio
async def test_health_pgvector_and_llm_failover(env: tuple[httpx.AsyncClient, Any]) -> None:
    client, app = env
    async with app.state.database.engine.connect() as conn:
        assert not (await conn.execute(text(
            "SELECT tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND NOT t.tgisinternal"
        ))).all()
    resp = await client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db"] == "postgres"
    assert body["pgvector"] is True
    assert body["llm_primary"] == "ernie-5.5-flash"
    assert body["llm_fallback"] == "qwen4-35b-a3b"
    assert body["llm_mode"] == "sandbox"
    assert body["rate_limited"] is False
    assert body["virtual_now"]

    # Verify Markdown JSON fence stripping and 3-tier failover (Primary -> Fallback -> Sandbox)
    assert strip_markdown_fences('```json\n{"ok": true}\n```') == '{"ok": true}'

    class _Mini(BaseModel):
        value: str

    failover_router = LlmRouter(
        Settings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            llm_primary_base_url="http://127.0.0.1:1/v1",
            llm_primary_api_key="dead-key",
            llm_fallback_base_url="http://127.0.0.1:2/v1",
            llm_fallback_api_key="dead-local",
            llm_timeout_seconds=0.5,
        )
    )
    assert [s.name for s in failover_router.active_slots()] == ["primary", "fallback"]
    result = await failover_router.complete_structured(
        system_prompt="test",
        user_payload={"q": "ping"},
        schema=_Mini,
        sandbox_fallback=lambda: _Mini(value="safe-sandbox"),
    )
    assert result.slot == "sandbox"
    assert result.data.value == "safe-sandbox"


async def test_tool_loop_stops_after_four_steps(env: tuple[httpx.AsyncClient, Any]) -> None:
    _, app = env
    state = ActivationState(
        ticket_id="bounded-tools", ticket_kind="opportunity", ticket_title="工具上限",
        ticket_autonomy="L1", opportunity_control="agent", opportunity_text="",
        event_id="bounded-event", event_type="fact_updated", event_payload={},
        tool_queue=["get_timeline"] * 8, tool_calls=[], memory_hits=[], timeline=[],
    )
    async with app.state.database.session_factory() as session:
        result = await app.state.worker.graph.ainvoke(state, config={"configurable": {
            "thread_id": "bounded-tools", "session": session, "router": app.state.worker.router,
        }})
    assert [call["tool"] for call in result["tool_calls"]] == ["get_timeline"] * 4 + ["decide_plan"]
    assert result["tool_queue"] == ["get_timeline"] * 4
    assert "__interrupt__" not in result


@pytest.mark.asyncio
async def test_native_tool_rate_limit_arguments_and_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = []

    def completion(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        name = body["tools"][0]["function"]["name"]
        assert body["tool_choice"]["function"]["name"] == name == "search_memory"
        if len(requests) <= 6:
            return httpx.Response(429, headers={"retry-after-ms": "1"},
                                  json={"error": {"message": "rate limit"}})
        args = "{}" if len(requests) == 7 else '{"query":"到岗时间"}'
        call = {"id": "call-memory", "type": "function",
                "function": {"name": name, "arguments": args}}
        return httpx.Response(200, json={
            "id": "completion-2", "object": "chat.completion", "created": 1, "model": "served",
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None, "tool_calls": [call]}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
        })

    monkeypatch.setattr("app.core.llm.DefaultAsyncHttpxClient", lambda **opts:
                        httpx.AsyncClient(transport=httpx.MockTransport(completion), **opts))
    router = LlmRouter(Settings(llm_primary_base_url="http://127.0.0.1/v1",
                                llm_primary_api_key="test", llm_fallback_base_url=""))
    result = await router.complete_structured(
        tool="search_memory", system_prompt="查询履历", user_payload={"text": "何时入职？"},
        schema=MemoryQuery, sandbox_fallback=lambda: MemoryQuery(query="履历"),
    )
    assert len(requests) == 8 and "query" in requests[-1]["messages"][-1]["content"]
    assert result.data.query == "到岗时间" and result.tool_call_id == "call-memory"
    assert (result.model, result.slot) == ("served", "primary")
    assert (result.tokens_in, result.tokens_out) == (24, 8)


@pytest.mark.asyncio
async def test_scenario_1_async_quiet_passthrough(env: tuple[httpx.AsyncClient, Any]) -> None:
    """202 Accepted -> SKIP LOCKED -> pgvector search_memory -> MCP sent -> 0 inbox."""
    client, _ = env
    entity_id = "opp-e2e-async-01"

    # Seed candidate profile fact into pgvector memory_chunks
    fact_resp = await client.post(
        "/api/events?sync=true",
        json={
            "type": "fact_updated",
            "entity_type": "fact",
            "entity_id": "candidate-profile",
            "dedup_key": "s1:fact:profile",
            "payload": {"availability": "两周内可到岗", "cities": ["北京"]},
        },
    )
    assert fact_resp.status_code == 202

    job_resp = await client.post(
        "/api/events?sync=true",
        json={
            "type": "job_ingested",
            "entity_type": "opportunity",
            "entity_id": entity_id,
            "dedup_key": "s1:job:01",
            "payload": {
                "company": "星尘智能",
                "title": "高级 Agent 后端工程师",
                "city": "北京",
                "salary_text": "45k-65k",
                "jd_summary": "构建事件驱动多步 Agent 执行与状态编排平台。",
            },
        },
    )
    assert job_resp.status_code == 202
    ticket_id = job_resp.json()["routed_ticket_id"]
    assert ticket_id is not None

    # Truly asynchronous POST /api/events (no ?sync=true) returns 202 queued immediately
    hr_resp = await client.post(
        "/api/events",
        json={
            "type": "hr_message",
            "entity_type": "opportunity",
            "entity_id": entity_id,
            "dedup_key": "s1:hr:availability",
            "payload": {"sender": "HR-王女士", "text": "您好，请问最快什么时候能到岗？"},
        },
    )
    assert hr_resp.status_code == 202
    hr_data = hr_resp.json()
    assert hr_data["deduplicated"] is False
    assert hr_data["status"] == "queued"

    # Wait for background SKIP LOCKED dispatcher + MCP outbox consumer to complete
    async def _outbox_sent() -> dict[str, Any] | None:
        detail = (await client.get(f"/api/tickets/{ticket_id}")).json()
        sent = [o for o in detail["outbox"] if o["action"] == "reply_hr" and o["status"] == "sent"]
        return detail if sent else None

    detail = await _wait_until(_outbox_sent)
    assert detail["ticket"]["status"] == "open"
    reply_act = next(a for a in detail["activations"] if a["outcome"] == "silent_reply")
    assert any(
        tc.get("tool") == "search_memory" and tc.get("hits", 0) >= 1
        for tc in reply_act["tool_calls"]
    )
    sent_obx = next(o for o in detail["outbox"] if o["action"] == "reply_hr")
    assert "两周内可到岗" in sent_obx["payload"]["message"]
    assert sent_obx["receipt"]["ok"] is True
    assert sent_obx["receipt"]["status_code"] == 200

    # Quiet-First invariant: 0 inbox items created
    assert (await client.get("/api/inbox")).json()["items"] == []

    # Idempotency check
    dup_resp = await client.post(
        "/api/events",
        json={
            "type": "hr_message",
            "entity_type": "opportunity",
            "entity_id": entity_id,
            "dedup_key": "s1:hr:availability",
            "payload": {"sender": "HR-王女士", "text": "您好，请问最快什么时候能到岗？"},
        },
    )
    assert dup_resp.status_code == 202
    assert dup_resp.json()["deduplicated"] is True
    assert dup_resp.json()["status"] == "deduplicated"

    # Companies aggregation endpoint
    companies = (await client.get("/api/companies")).json()["items"]
    assert any(c["company"] == "星尘智能" and len(c["outbox"]) >= 2 for c in companies)


@pytest.mark.asyncio
async def test_outbox_retry_after_delivery_rollback(env: tuple[httpx.AsyncClient, Any]) -> None:
    """Retry a delivered message after its database transaction rolls back."""
    client, app = env
    dispatcher, channel = app.state.dispatcher, app.state.channel
    await dispatcher.stop()
    await client.post("/api/events", json={
        "type": "job_ingested", "entity_type": "opportunity",
        "entity_id": "opp-outbox-retry", "dedup_key": "outbox-retry:job",
        "payload": {"company": "星尘智能", "title": "后端工程师"},
    })
    await dispatcher.dispatch_one()
    async with app.state.database.session_factory() as session:
        row = (await session.scalars(select(OutboxRow))).one()
        row_id = row.id
        ticket = await session.get_one(TicketRow, row.ticket_id)
        await dispatcher.deliver(session, ticket, row)
        receipt = row.receipt_json
        # The platform accepted the send, but the outbox acknowledgement was not committed.
        await session.rollback()
    await channel.set_rate_limit(True)
    await dispatcher.send_one()
    async with app.state.database.session_factory() as session:
        row = await session.get_one(OutboxRow, row_id)
        platform = await channel.get_platform_state()
        assert (row.status, row.receipt_json, platform["sent_messages_count"]) == (
            "sent", receipt, 1,
        )


@pytest.mark.asyncio
async def test_scenario_2_checkpoint_interrupt_and_resume(
    env: tuple[httpx.AsyncClient, Any],
) -> None:
    """Interview invite triggers LangGraph interrupt() -> PG checkpoint -> resume."""
    client, app = env
    entity_id = "opp-e2e-checkpoint-02"

    job = (
        await client.post(
            "/api/events?sync=true",
            json={
                "type": "job_ingested",
                "entity_type": "opportunity",
                "entity_id": entity_id,
                "dedup_key": "s2:job:01",
                "payload": {"company": "MiniMax", "title": "Agent 基础设施工程师"},
            },
        )
    ).json()
    ticket_id = job["routed_ticket_id"]

    # Inject interview scheduling HR message -> triggers LangGraph interrupt()
    inv = await client.post(
        "/api/events?sync=true",
        json={
            "type": "hr_message",
            "entity_type": "opportunity",
            "entity_id": entity_id,
            "dedup_key": "s2:hr:interview",
            "payload": {"sender": "MiniMax HR", "text": "周二下午三点方便技术一面吗？"},
        },
    )
    assert inv.status_code == 202

    inbox = (await client.get("/api/inbox")).json()["items"]
    assert len(inbox) == 1
    card = inbox[0]
    assert card["kind"] == "need_decision"
    assert card["status"] == "open"
    assert card["checkpoint_thread_id"]
    assert "确认周二 15:00" in card["options"]

    # Verify real checkpoint row persisted in PostgreSQL checkpoints table
    async with app.state.database.engine.connect() as conn:
        cp_cnt = (
            await conn.execute(
                text("SELECT count(*) FROM checkpoints WHERE thread_id = :tid"),
                {"tid": card["checkpoint_thread_id"]},
            )
        ).scalar_one()
    assert cp_cnt >= 1

    detail_waiting = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert detail_waiting["ticket"]["status"] == "waiting"

    # Resolve -> Command(resume=...) from real Postgres checkpoint
    url = f"/api/inbox/{card['id']}/resolve"
    choice = {"decision": "确认周二 15:00", "note": "已空出日程"}
    responses = await asyncio.gather(client.post(url, json=choice), client.post(url, json=choice))
    assert sorted(r.status_code for r in responses) == [200, 409]
    res = next(r for r in responses if r.status_code == 200)
    res_data = res.json()
    assert res_data["ok"] is True
    assert res_data["ticket_status"] == "open"
    assert res_data["activation_id"] is not None

    detail_resumed = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert detail_resumed["ticket"]["status"] == "open"
    assert detail_resumed["ticket"]["open_attentions"] == 0
    resumed = next(a for a in detail_resumed["activations"] if a["id"] == res_data["activation_id"])
    assert resumed["model"] == "" and resumed["tokens_in"] == resumed["tokens_out"] == 0
    assert resumed["tool_calls"] == [{"tool": "resume_checkpoint", "decision": choice["decision"],
                                     "thread_id": card["checkpoint_thread_id"]}]
    [confirm_obx] = [o for o in detail_resumed["outbox"] if o["action"] == "confirm_decision"]
    assert confirm_obx["status"] == "sent"
    assert confirm_obx["receipt"]["ok"] is True
    assert "周二 15:00 我可以参加面试" in confirm_obx["payload"]["message"]

    # Earlier versions copied the interrupted activation's trace and usage onto the resume row.
    async with app.state.database.engine.begin() as conn:
        await conn.execute(text("""
            UPDATE activations a SET model = prior.model, tokens_in = 13, tokens_out = 7,
                tool_calls_json = prior.tool_calls_json || ((a.tool_calls_json -> 0) - 'thread_id')
            FROM activations prior WHERE a.id = :id AND prior.trigger_event_id = :original
        """), {"id": resumed["id"], "original": inv.json()["event_id"]})
    await app.state.database.init()
    upgraded = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert upgraded["activations"] == detail_resumed["activations"]


@pytest.mark.asyncio
async def test_scenario_3_cross_ticket_context_broadcast(
    env: tuple[httpx.AsyncClient, Any],
) -> None:
    """/api/drop debrief -> ingest emits interview_feedback -> wakes opp + learning."""
    client, app = env
    opp_id = "opp-jlc-ai-platform"

    seeded = await client.post("/api/demo/seed")
    assert seeded.status_code == 200
    initial = (await client.get("/api/tickets")).json()["items"]
    opp_ticket_id = next(t["id"] for t in initial
                         if t["entity_id"] == opp_id and "嘉立创" in t["title"])

    drop_resp = await client.post(
        "/api/drop?sync=true",
        json={
            "title": "嘉立创一面复盘",
            "content": (
                "今天嘉立创一面整体不错，但面试官深挖了向量库 HNSW 索引原理和召回调优，"
                "感觉向量库基础比较薄弱。"
            ),
            "kind": "debrief",
            "opportunity_id": opp_id,
        },
    )
    assert drop_resp.status_code == 202

    tickets = (await client.get("/api/tickets")).json()["items"]
    learning_tkt = next(t for t in tickets if t["kind"] == "learning")
    ingest_tkt = next(t for t in tickets if t["kind"] == "ingest")
    assert ingest_tkt["status"] == "delivered"
    assert ingest_tkt["entity_id"] == drop_resp.json()["entity_id"]
    ingest = (await client.get(f"/api/tickets/{ingest_tkt['id']}")).json()
    source = next(a for a in ingest["activations"]
                  if a["trigger_event_id"] == drop_resp.json()["event_id"])
    feedback = next(tc["event_id"] for tc in source["tool_calls"] if tc["tool"] == "emit_event")

    opp_detail = (await client.get(f"/api/tickets/{opp_ticket_id}")).json()
    assert any(a["trigger_event_id"] == feedback for a in opp_detail["activations"])

    learn_detail = (await client.get(f"/api/tickets/{learning_tkt['id']}")).json()
    assert any(s["mode"] == "context" for s in learn_detail["subscriptions"])
    assert any(
        a["trigger_event_id"] == feedback and a["outcome"] == "learning_plan"
        and "向量库" in a["summary"]
        for a in learn_detail["activations"]
    )

    # Verify study plan persisted into pgvector memory_chunks and retrievable via <=>
    async with app.state.database.session_factory() as session:
        hits = await search_memory(session, "向量库速通计划", scope="learning", limit=3)
    assert any("向量库" in h["title"] for h in hits)
    assert hits[0]["title"] == learn_detail["attentions"][0]["title"]
    assert len(hits[0]["title"]) <= 40
    assert hits[0]["content"] == learn_detail["attentions"][0]["prompt"]


@pytest.mark.asyncio
async def test_scenario_4_control_backoff_clock_and_cancel(
    env: tuple[httpx.AsyncClient, Any],
) -> None:
    """control=human, 429 backoff retry, +24h max-1 followup, cancelled ignores late."""
    client, _ = env
    opp_id = "opp-e2e-controls-04"

    job = (
        await client.post(
            "/api/events?sync=true",
            json={
                "type": "job_ingested",
                "entity_type": "opportunity",
                "entity_id": opp_id,
                "dedup_key": "s4:job:01",
                "payload": {"company": "深思考", "title": "大模型后端工程师"},
            },
        )
    ).json()
    ticket_id = job["routed_ticket_id"]

    # 1) control=human prevents automatic outbound reply
    patch_human = await client.patch(
        f"/api/tickets/{ticket_id}/control",
        json={"control": "human"},
    )
    assert patch_human.status_code == 200
    assert patch_human.json()["opportunity"]["control"] == "human"

    before_outbox = len((await client.get(f"/api/tickets/{ticket_id}")).json()["outbox"])
    await client.post(
        "/api/events?sync=true",
        json={
            "type": "hr_message",
            "entity_type": "opportunity",
            "entity_id": opp_id,
            "dedup_key": "s4:hr:under-human",
            "payload": {"sender": "HR", "text": "方便发下最新简历和到岗时间吗？"},
        },
    )
    detail_human = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert len(detail_human["outbox"]) == before_outbox
    assert any(a["outcome"] == "human_controlled" for a in detail_human["activations"])

    # 2) Switch back to agent + enable 429 -> outbox enters backoff -> recovers when disabled
    await client.patch(f"/api/tickets/{ticket_id}/control", json={"control": "agent"})
    rl_on = await client.post("/api/sim/rate-limit", json={"enabled": True})
    assert rl_on.status_code == 200 and rl_on.json()["rate_limited"] is True

    await client.post(
        "/api/events?sync=true",
        json={
            "type": "hr_message",
            "entity_type": "opportunity",
            "entity_id": opp_id,
            "dedup_key": "s4:hr:rate-limited",
            "payload": {"sender": "HR", "text": "你目前大概多久可以到岗？"},
        },
    )
    detail_rl = (await client.get(f"/api/tickets/{ticket_id}")).json()
    backoff_obx = next(o for o in detail_rl["outbox"] if o["action"] == "reply_hr")
    assert backoff_obx["status"] == "backoff"
    assert backoff_obx["retry_count"] >= 1
    assert backoff_obx["scheduled_after"] is not None

    rl_off = await client.post("/api/sim/rate-limit", json={"enabled": False})
    assert rl_off.status_code == 200 and rl_off.json()["rate_limited"] is False

    async def _recovered() -> bool:
        d = (await client.get(f"/api/tickets/{ticket_id}")).json()
        return any(o["id"] == backoff_obx["id"] and o["status"] == "sent" for o in d["outbox"])

    assert await _wait_until(_recovered)

    # 3) Advance virtual clock +24h -> max 1 followup_24h; second +24h triggers 0
    clk1 = await client.post("/api/sim/clock?sync=true", json={"hours": 24})
    assert clk1.status_code == 200
    assert len(clk1.json()["triggered_event_ids"]) == 1

    clk2 = await client.post("/api/sim/clock?sync=true", json={"hours": 24})
    assert clk2.status_code == 200
    assert len(clk2.json()["triggered_event_ids"]) == 0

    detail_clk = (await client.get(f"/api/tickets/{ticket_id}")).json()
    followups = [o for o in detail_clk["outbox"] if o["action"] == "followup_24h"]
    assert len(followups) == 1
    assert followups[0]["status"] == "sent"

    # 4) Cancel ticket -> late HR message recorded in timeline (status=ignored), 0 new activations
    acts_before_cancel = len(detail_clk["activations"])
    await client.patch(f"/api/tickets/{ticket_id}/control", json={"status": "cancelled"})
    late_resp = await client.post(
        "/api/events?sync=true",
        json={
            "type": "hr_message",
            "entity_type": "opportunity",
            "entity_id": opp_id,
            "dedup_key": "s4:hr:late-after-cancel",
            "payload": {"sender": "HR", "text": "不好意思刚看到消息，还能聊吗？"},
        },
    )
    assert late_resp.status_code == 202
    detail_cancel = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert len(detail_cancel["activations"]) == acts_before_cancel
    late_ev = next(
        e for e in detail_cancel["events"] if e["dedup_key"] == "s4:hr:late-after-cancel"
    )
    assert late_ev["status"] == "ignored"


@pytest.mark.asyncio
async def test_scenario_5_guest_token_auth_and_revocation(
    env: tuple[httpx.AsyncClient, Any],
) -> None:
    """External IP -> 401; guest token -> read/run OK, admin 403; revoked -> 401."""
    client, app = env
    ext_headers = {"X-Forwarded-For": "203.0.113.42"}
    tailnet_headers = {"X-Forwarded-For": TEST_TAILNET_HOST}

    # External anonymous request -> 401
    me_ext = await client.get("/api/auth/me", headers=ext_headers)
    assert me_ext.status_code == 200
    assert me_ext.json() == {
        "authenticated": False,
        "role": "anonymous",
        "local_trusted": False,
    }
    assert (await client.get("/api/tickets", headers=ext_headers)).status_code == 401

    # Tailnet 100.64.0.0/10 trusted as owner when AUTH_TRUST_LOCAL=true
    me_tail = await client.get("/api/auth/me", headers=tailnet_headers)
    assert me_tail.json() == {"authenticated": True, "role": "owner", "local_trusted": True}

    # Owner issues 24h guest token
    created = await client.post(
        "/api/auth/guest-tokens",
        json={"label": "字节面试官临时访问", "ttl_hours": 24},
    )
    assert created.status_code == 200
    tok_data = created.json()
    guest_token = tok_data["token"]
    token_id = tok_data["id"]

    # External guest can read workbench and trigger demo events, but gets 403 on admin endpoints
    guest_headers = {**ext_headers, "Authorization": f"Bearer {guest_token}"}
    assert (await client.get("/api/auth/me", headers=guest_headers)).json()["role"] == "guest"
    assert (await client.get("/api/tickets", headers=guest_headers)).status_code == 200
    assert (
        await client.post(
            "/api/events",
            headers=guest_headers,
            json={
                "type": "fact_updated",
                "entity_type": "fact",
                "entity_id": "guest-check",
                "dedup_key": "s5:guest:evt",
                "payload": {"note": "guest rehearsal"},
            },
        )
    ).status_code == 202
    assert (await client.get("/api/auth/guest-tokens", headers=guest_headers)).status_code == 403
    assert (
        await client.post(
            "/api/auth/guest-tokens",
            headers=guest_headers,
            json={"label": "unauthorized", "ttl_hours": 1},
        )
    ).status_code == 403

    # Separate external client tests cookie login + immediate revocation
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://test") as guest_client:
        login_resp = await guest_client.post(
            "/api/auth/login",
            headers=ext_headers,
            json={"password_or_token": guest_token},
        )
        assert login_resp.status_code == 200
        assert login_resp.json()["role"] == "guest"
        cookie = login_resp.headers["set-cookie"].lower()
        assert all(flag in cookie for flag in ("httponly", "secure", "samesite=lax", "path=/"))
        assert 0 < int(cookie.split("max-age=")[1].split(";")[0]) <= 24 * 3600
        assert (await guest_client.get("/api/tickets", headers=ext_headers)).status_code == 200
        assert (
            await guest_client.get("/api/auth/guest-tokens", headers=ext_headers)
        ).status_code == 403

        # Owner revokes token -> immediately 401 for both Bearer and Cookie
        rev = await client.delete(f"/api/auth/guest-tokens/{token_id}")
        assert rev.status_code == 200
        assert rev.json()["revoked_at"] is not None
        assert (await client.get("/api/tickets", headers=guest_headers)).status_code == 401
        assert (await guest_client.get("/api/tickets", headers=ext_headers)).status_code == 401
        await guest_client.post("/api/auth/logout")


@pytest.mark.asyncio
async def test_demo_seed_idempotent_with_learning_and_pgvector(
    env: tuple[httpx.AsyncClient, Any],
) -> None:
    client, app = env
    first = await client.post("/api/demo/seed")
    assert first.status_code == 200
    assert first.json()["seeded"] is True
    assert len(first.json()["ticket_ids"]) == 3

    tickets = (await client.get("/api/tickets")).json()["items"]
    assert len(tickets) == 3
    assert any(t["kind"] == "learning" for t in tickets)
    assert len((await client.get("/api/inbox")).json()["items"]) == 1

    async with app.state.database.session_factory() as session:
        hits = await search_memory(session, "什么时候能到岗", limit=2)
    assert hits and "两周内可到岗" in hits[0]["content"]

    second = await client.post("/api/demo/seed")
    assert second.status_code == 200
    assert second.json()["seeded"] is False
    assert len(second.json()["ticket_ids"]) == 3


async def test_proxy_trust_uses_socket_peer(env: tuple[httpx.AsyncClient, Any]) -> None:
    local, app = env
    public = "203.0.113.42"
    transport = httpx.ASGITransport(app=app, client=(public, 45000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as remote:
        for header in ("X-Forwarded-For", "X-Real-IP"):
            for address in ("127.0.0.1", "::1", TEST_TAILNET_HOST):
                response = await remote.get("/api/tickets", headers={header: address})
                assert response.status_code == 401
    for chain in ("127.0.0.1, 203.0.113.42", "bad-address", ""):
        response = await local.get("/api/tickets", headers={"X-Forwarded-For": chain})
        assert response.status_code == 401
    conflict = {"X-Forwarded-For": "127.0.0.1", "X-Real-IP": public}
    assert (await local.get("/api/tickets", headers=conflict)).status_code == 401
    tailnet = {"X-Real-IP": TEST_TAILNET_HOST}
    assert (await local.get("/api/tickets", headers=tailnet)).status_code == 200
    app.state.settings.auth_trust_local = False
    assert (await local.get("/api/tickets", headers=tailnet)).status_code == 401
