"""Route structured replies and native tool calls across configured model endpoints."""

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from openai.types.chat import ChatCompletionMessageParam
from openai.types.chat.completion_create_params import CompletionCreateParamsNonStreaming
from pydantic import BaseModel, ValidationError
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db import GuestTokenRow, LlmLogRow, utcnow

logger = logging.getLogger(__name__)


class LlmSlot(NamedTuple):
    name: str
    base_url: str
    api_key: str
    model: str


@dataclass
class ToolCall:
    id: str
    name: str
    args: BaseModel


@dataclass
class LlmResult[T]:
    data: T | ToolCall
    model: str
    slot: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0


def json_object(text: str) -> str:
    start = text.find("{")
    end = text.rfind("}")
    return text[start:end + 1] if 0 <= start < end else text


async def reserve_guest_call(sessions: async_sessionmaker[AsyncSession], token_id: str) -> bool:
    stmt = (
        update(GuestTokenRow)
        .where(
            GuestTokenRow.id == token_id,
            GuestTokenRow.revoked_at.is_(None),
            GuestTokenRow.expires_at > utcnow(),
            GuestTokenRow.llm_calls_used < GuestTokenRow.llm_calls_limit,
        )
        .values(llm_calls_used=GuestTokenRow.llm_calls_used + 1)
        .returning(GuestTokenRow.id)
    )
    async with sessions.begin() as session:
        return await session.scalar(stmt) is not None


class LlmRouter:
    def __init__(self, settings: Settings, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.settings = settings
        self.sessions = sessions

    def active_slots(self) -> list[LlmSlot]:
        s = self.settings
        slots = []
        if s.llm_primary_api_key.strip() and s.llm_primary_base_url and s.llm_primary_model:
            slots.append(
                LlmSlot(
                    "primary", s.llm_primary_base_url, s.llm_primary_api_key, s.llm_primary_model
                )
            )
        if (
            (slots or s.llm_fallback_api_key.strip())
            and s.llm_fallback_model
            and s.llm_fallback_base_url
        ):
            slots.append(
                LlmSlot(
                    "fallback",
                    s.llm_fallback_base_url,
                    s.llm_fallback_api_key or "local",
                    s.llm_fallback_model,
                )
            )
        return slots

    async def log_call(self, **fields: Any) -> None:
        try:
            async with self.sessions.begin() as session:
                session.add(LlmLogRow(**fields))
        except Exception:
            logger.exception("Failed to persist LLM call log")

    async def complete_structured[T: BaseModel](
        self,
        *,
        system_prompt: str,
        user_payload: dict[str, Any],
        schema: type[T],
        sandbox_fallback: Callable[[], T],
        guest_token_id: str | None,
        tools: dict[str, type[BaseModel]],
        history: list[ChatCompletionMessageParam],
        ticket_id: str | None = None,
        ticket_title: str = "",
        event_type: str = "",
    ) -> LlmResult[T]:
        instruction = (
            system_prompt
            + "\n最终答复使用以下 JSON 格式：\n"
            + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        )
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": instruction},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            *history,
        ]
        repaired = False
        total_in = 0
        total_out = 0
        for slot in self.active_slots():
            params: CompletionCreateParamsNonStreaming = {
                "model": slot.model,
                "temperature": 0.1,
                "messages": messages,
            }
            effort = self.settings.llm_reasoning_effort.strip().lower()
            if effort in {"minimal", "low", "medium", "high"}:
                params["reasoning_effort"] = effort  # type: ignore[typeddict-item]
            if tools:
                params["tools"] = [
                    {
                        "type": "function",
                        "function": {
                            "name": name,
                            "description": args.__doc__ or name,
                            "parameters": args.model_json_schema(),
                        },
                    }
                    for name, args in tools.items()
                ]
                params["parallel_tool_calls"] = False
            timeout = self.settings.llm_timeout_seconds
            local = urlsplit(slot.base_url).hostname in {"localhost", "127.0.0.1", "::1"}
            client = DefaultAsyncHttpxClient(trust_env=False) if local else None
            started = perf_counter()
            try:
                # Each guest HTTP attempt consumes one call, including attempts on the fallback.
                async with AsyncOpenAI(
                    base_url=slot.base_url,
                    api_key=slot.api_key,
                    timeout=timeout,
                    max_retries=0 if guest_token_id else 2,
                    http_client=client,
                ) as api:
                    while True:
                        if guest_token_id and not await reserve_guest_call(
                            self.sessions, guest_token_id
                        ):
                            latency = round((perf_counter() - started) * 1000)
                            await self.log_call(
                                ticket_id=ticket_id, ticket_title=ticket_title,
                                event_type=event_type, purpose="chat",
                                model="zhihang-policy-v2", slot="sandbox",
                                tokens_in=total_in, tokens_out=total_out,
                                latency_ms=latency, ok=True, error="",
                                summary="访客额度用尽，使用本地策略回复",
                            )
                            return LlmResult(
                                sandbox_fallback(), "zhihang-policy-v2", "sandbox",
                                total_in, total_out, latency,
                            )
                        async with asyncio.timeout(3 * timeout):
                            response = await api.chat.completions.create(**params)
                        if response.usage:
                            call_in = response.usage.prompt_tokens
                            call_out = response.usage.completion_tokens
                            total_in += call_in
                            total_out += call_out
                        else:
                            call_in = call_out = 0
                        msg = response.choices[0].message
                        raw = msg.content or ""
                        try:
                            data: T | ToolCall
                            if msg.tool_calls:
                                call = msg.tool_calls[0]
                                if (len(msg.tool_calls) != 1 or call.type != "function"
                                        or call.function.name not in tools):
                                    raise ValueError("模型须从可用工具中选择一个")
                                raw = call.function.arguments
                                args = tools[call.function.name].model_validate_json(
                                    json_object(raw)
                                )
                                data = ToolCall(call.id, call.function.name, args)
                            else:
                                data = schema.model_validate_json(json_object(raw))
                        except ValidationError as exc:
                            await self.log_call(
                                ticket_id=ticket_id, ticket_title=ticket_title,
                                event_type=event_type, purpose="repair", model=response.model,
                                slot=slot.name, tokens_in=call_in, tokens_out=call_out,
                                latency_ms=round((perf_counter() - started) * 1000), ok=False,
                                error=str(exc), summary="结构化响应校验失败",
                            )
                            if repaired:
                                raise
                            repaired = True
                            messages.append({"role": "assistant", "content": raw})
                            messages.append(
                                {"role": "user", "content": f"请按校验信息修复 JSON：{exc}"}
                            )
                            continue
                        latency = round((perf_counter() - started) * 1000)
                        tool_calls = (
                            [{"name": data.name, "arguments": data.args.model_dump(mode="json")}]
                            if isinstance(data, ToolCall)
                            else []
                        )
                        await self.log_call(
                            ticket_id=ticket_id, ticket_title=ticket_title,
                            event_type=event_type,
                            purpose="tool_call" if tool_calls else "chat", model=response.model,
                            slot=slot.name, tokens_in=call_in, tokens_out=call_out,
                            latency_ms=latency, ok=True, error="",
                            summary=data.name if isinstance(data, ToolCall) else "结构化回复已生成",
                            tool_calls_json=tool_calls,
                        )
                        return LlmResult(data, response.model, slot.name, total_in, total_out,
                                         latency)
            except Exception as exc:
                logger.warning("LLM slot %s unavailable (%s)", slot.name, type(exc).__name__)
                await self.log_call(
                    ticket_id=ticket_id, ticket_title=ticket_title, event_type=event_type,
                    purpose="repair" if repaired else "chat", model=slot.model, slot=slot.name,
                    tokens_in=0, tokens_out=0,
                    latency_ms=round((perf_counter() - started) * 1000), ok=False,
                    error=f"{type(exc).__name__}: {exc}", summary="模型调用失败",
                )
        await self.log_call(
            ticket_id=ticket_id, ticket_title=ticket_title, event_type=event_type,
            purpose="chat", model="zhihang-policy-v2", slot="sandbox",
            tokens_in=total_in, tokens_out=total_out, latency_ms=0, ok=True,
            error="", summary="已使用本地策略回复",
        )
        return LlmResult(sandbox_fallback(), "zhihang-policy-v2", "sandbox", total_in, total_out)
