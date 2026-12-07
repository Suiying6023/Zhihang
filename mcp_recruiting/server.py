"""Simulate recruiting conversations, deduplicated sends, rate limits and a virtual clock."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from mcp.server.mcpserver import MCPServer

OPEN_JOBS: tuple[dict[str, str], ...] = (
    {
        "opportunity_id": "opp-bytedance-seed-agent",
        "company": "字节跳动 Seed",
        "title": "AI Agent 后端工程师",
        "city": "北京",
        "salary_text": "45k-70k·16薪",
        "jd_summary": "负责多步骤 Agent 异步执行引擎、状态持久化与工具编排基础设施。",
    },
    {
        "opportunity_id": "opp-minimax-agent-infra",
        "company": "MiniMax",
        "title": "Agent 基础设施工程师",
        "city": "上海",
        "salary_text": "40k-65k·15薪",
        "jd_summary": "负责长周期任务调度、事件总线、出站队列可靠性与可观测性建设。",
    },
    {
        "opportunity_id": "opp-jlc-ai-platform",
        "company": "嘉立创",
        "title": "Agent 开发工程师",
        "city": "深圳",
        "salary_text": "38k-58k·15薪",
        "jd_summary": "负责企业级 RAG、向量检索引擎优化与多 Agent 业务编排落地。",
    },
)

DEFAULT_HR_TEXTS: dict[str, str] = {
    "routine": "您好，方便确认一下您目前最快什么时间可以到岗吗？",
    "interview": "您好，技术负责人看过履历后想推进一面，周二下午三点方便技术一面吗？",
    "salary": "您好，想先了解一下您目前的薪资结构和期望年包区间？",
}


@dataclass(slots=True)
class ConversationState:
    opportunity_id: str
    last_outbound_at: datetime | None = None
    last_outbound_text: str = ""
    awaiting_hr_reply: bool = False
    followup_triggered_count: int = 0
    messages: list[dict[str, Any]] = field(default_factory=list)


class RecruitingSimulator:
    """In-memory recruiting platform state with virtual clock and 429 rate-limit simulation."""

    def __init__(self, start_time: datetime | None = None) -> None:
        self.virtual_now: datetime = start_time or datetime.now(UTC)
        self.rate_limited: bool = False
        self.conversations: dict[str, ConversationState] = {}
        self.sent_receipts: dict[str, dict[str, Any]] = {}

    def reset(self) -> None:
        self.virtual_now = datetime.now(UTC)
        self.rate_limited = False
        self.conversations.clear()
        self.sent_receipts.clear()

    def list_open_jobs(self) -> dict[str, Any]:
        return {"jobs": [dict(j) for j in OPEN_JOBS], "virtual_now": self.virtual_now.isoformat()}

    def send_message(
        self, opportunity_id: str, text: str, lane: str = "reactive",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if idempotency_key is not None and idempotency_key in self.sent_receipts:
            return self.sent_receipts[idempotency_key]
        if self.rate_limited:
            return {
                "ok": False,
                "status_code": 429,
                "error": "429 Rate Limited: platform outbound quota exceeded",
                "retry_after_seconds": 1,
                "opportunity_id": opportunity_id,
                "virtual_now": self.virtual_now.isoformat(),
            }

        conv = self.conversations.setdefault(
            opportunity_id, ConversationState(opportunity_id=opportunity_id)
        )
        msg_id = f"msg_{uuid4().hex[:10]}"
        sent_at = self.virtual_now
        record = {
            "message_id": msg_id,
            "direction": "outbound",
            "lane": lane,
            "text": text,
            "sent_at": sent_at.isoformat(),
            "delivery_status": "read",
        }
        conv.messages.append(record)
        conv.last_outbound_at = sent_at
        conv.last_outbound_text = text
        # Follow-up messages mark the conversation as already followed up (max 1 follow-up).
        if lane == "proactive" and "跟进" in text:
            conv.awaiting_hr_reply = False
            conv.followup_triggered_count = max(conv.followup_triggered_count, 1)
        else:
            conv.awaiting_hr_reply = True

        receipt = {
            "ok": True,
            "status_code": 200,
            "message_id": msg_id,
            "opportunity_id": opportunity_id,
            "lane": lane,
            "sent_at": sent_at.isoformat(),
            "delivery_status": "read",
        }
        if idempotency_key is not None:
            self.sent_receipts[idempotency_key] = receipt
        return receipt

    def get_platform_state(self) -> dict[str, Any]:
        return {
            "virtual_now": self.virtual_now.isoformat(),
            "rate_limited": self.rate_limited,
            "sent_messages_count": sum(
                1
                for c in self.conversations.values()
                for m in c.messages
                if m.get("direction") == "outbound"
            ),
            "conversations": {
                opp_id: {
                    "awaiting_hr_reply": c.awaiting_hr_reply,
                    "followup_triggered_count": c.followup_triggered_count,
                    "last_outbound_at": c.last_outbound_at.isoformat()
                    if c.last_outbound_at
                    else None,
                    "message_count": len(c.messages),
                }
                for opp_id, c in self.conversations.items()
            },
        }

    def advance_clock(self, hours: int) -> dict[str, Any]:
        self.virtual_now += timedelta(hours=hours)
        due_followups: list[dict[str, Any]] = []
        for opp_id, conv in self.conversations.items():
            if not conv.awaiting_hr_reply or conv.last_outbound_at is None:
                continue
            if conv.followup_triggered_count >= 1:
                continue
            elapsed_hours = (self.virtual_now - conv.last_outbound_at).total_seconds() / 3600.0
            if elapsed_hours >= 24.0:
                conv.followup_triggered_count += 1
                conv.awaiting_hr_reply = False
                due_followups.append(
                    {
                        "opportunity_id": opp_id,
                        "last_outbound_at": conv.last_outbound_at.isoformat(),
                        "hours_elapsed": round(elapsed_hours, 1),
                    }
                )
        return {
            "ok": True,
            "virtual_now": self.virtual_now.isoformat(),
            "advanced_hours": hours,
            "due_followups": due_followups,
        }

    def simulate_hr_reply(
        self,
        opportunity_id: str,
        kind: Literal["routine", "interview", "salary"] = "routine",
        text: str | None = None,
    ) -> dict[str, Any]:
        conv = self.conversations.setdefault(
            opportunity_id, ConversationState(opportunity_id=opportunity_id)
        )
        body = (text or "").strip() or DEFAULT_HR_TEXTS[kind]
        conv.awaiting_hr_reply = False
        conv.messages.append(
            {
                "message_id": f"hr_{uuid4().hex[:10]}",
                "direction": "inbound",
                "kind": kind,
                "text": body,
                "received_at": self.virtual_now.isoformat(),
            }
        )
        return {
            "ok": True,
            "opportunity_id": opportunity_id,
            "kind": kind,
            "sender": "平台招聘顾问",
            "text": body,
            "received_at": self.virtual_now.isoformat(),
        }

    def set_rate_limit(self, enabled: bool) -> dict[str, Any]:
        self.rate_limited = bool(enabled)
        return {"ok": True, "rate_limited": self.rate_limited}


def create_mcp_server(
    simulator: RecruitingSimulator | None = None,
) -> tuple[MCPServer, RecruitingSimulator]:
    """Expose the recruiting platform tools through MCPServer."""
    sim = simulator or RecruitingSimulator()
    server = MCPServer("zhihang-recruiting-simulator")

    @server.tool()
    def list_open_jobs() -> dict[str, Any]:
        """List open recruiting positions on the external platform."""
        return sim.list_open_jobs()

    @server.tool()
    def send_message(
        opportunity_id: str, text: str, lane: str = "reactive",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Send a candidate message; retries with the same key return the original receipt."""
        return sim.send_message(opportunity_id=opportunity_id, text=text, lane=lane,
                                idempotency_key=idempotency_key)

    @server.tool()
    def get_platform_state() -> dict[str, Any]:
        """Inspect virtual clock, rate-limit flag, and active conversation states."""
        return sim.get_platform_state()

    @server.tool()
    def advance_clock(hours: int) -> dict[str, Any]:
        """Advance virtual clock by N hours and detect read-no-reply >= 24h follow-ups."""
        return sim.advance_clock(hours=hours)

    @server.tool()
    def simulate_hr_reply(
        opportunity_id: str,
        kind: Literal["routine", "interview", "salary"] = "routine",
        text: str | None = None,
    ) -> dict[str, Any]:
        """Simulate an inbound HR reply (routine, interview, or salary)."""
        return sim.simulate_hr_reply(opportunity_id=opportunity_id, kind=kind, text=text)

    @server.tool()
    def set_rate_limit(enabled: bool) -> dict[str, Any]:
        """Enable or disable simulated HTTP 429 rate limiting on outbound sends."""
        return sim.set_rate_limit(enabled=enabled)

    return server, sim


mcp, default_simulator = create_mcp_server()


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
