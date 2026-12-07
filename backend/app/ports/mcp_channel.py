"""Adapt recruiting channel operations to simulator tools through the MCP SDK."""

from typing import Any, Literal

from mcp.types import CallToolResult
from mcp_recruiting.server import RecruitingSimulator, create_mcp_server


class McpRecruitingChannel:
    """In-process MCP tool client wrapping mcp_recruiting.server.MCPServer."""

    def __init__(self, simulator: RecruitingSimulator | None = None) -> None:
        self.server, self.simulator = create_mcp_server(simulator)

    @property
    def virtual_now_iso(self) -> str:
        return self.simulator.virtual_now.isoformat()

    @property
    def rate_limited(self) -> bool:
        return self.simulator.rate_limited

    async def _call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        res = await self.server.call_tool(tool_name, arguments)
        if not isinstance(res, CallToolResult) or res.is_error or res.structured_content is None:
            raise RuntimeError(f"招聘平台工具 {tool_name} 未返回有效回执")
        return res.structured_content

    async def list_open_jobs(self) -> dict[str, Any]:
        return await self._call("list_open_jobs", {})

    async def send_message(
        self, opportunity_id: str, text: str, lane: str = "reactive",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return await self._call(
            "send_message",
            {"opportunity_id": opportunity_id, "text": text, "lane": lane,
             "idempotency_key": idempotency_key},
        )

    async def get_platform_state(self) -> dict[str, Any]:
        return await self._call("get_platform_state", {})

    async def advance_clock(self, hours: int) -> dict[str, Any]:
        return await self._call("advance_clock", {"hours": hours})

    async def simulate_hr_reply(
        self,
        opportunity_id: str,
        kind: Literal["routine", "interview", "salary"] = "routine",
        text: str | None = None,
    ) -> dict[str, Any]:
        return await self._call("simulate_hr_reply", {"opportunity_id": opportunity_id,
                                                      "kind": kind, "text": text})

    async def set_rate_limit(self, enabled: bool) -> dict[str, Any]:
        return await self._call("set_rate_limit", {"enabled": enabled})
