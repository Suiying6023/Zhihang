"""Structured language-model calls with primary, fallback and offline policy results."""

import asyncio
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from openai.types.chat import ChatCompletionMessageParam
from openai.types.chat.completion_create_params import CompletionCreateParamsNonStreaming
from pydantic import BaseModel

from app.config import Settings

logger = logging.getLogger(__name__)
_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


class LlmSlot(NamedTuple):
    name: str
    base_url: str
    api_key: str
    model: str


@dataclass(slots=True)
class LlmResult[T: BaseModel]:
    data: T
    model: str
    slot: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    completion_id: str | None = None
    tool_call_id: str | None = None

    def trace(self) -> dict[str, Any]:
        return {"model": self.model, "slot": self.slot, "tokens_in": self.tokens_in,
                "tokens_out": self.tokens_out, "latency_ms": self.latency_ms,
                "completion_id": self.completion_id, "tool_call_id": self.tool_call_id}


def strip_markdown_fences(raw: str) -> str:
    """Strip Markdown code fences and isolate the outermost JSON object if wrapped."""
    text = raw.strip()
    match = _FENCE_RE.search(text)
    if match:
        text = match.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if 0 <= start < end else text


class LlmRouter:
    """Routes structured completions across Primary -> Fallback -> deterministic Sandbox."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def active_slots(self) -> list[LlmSlot]:
        s = self.settings
        primary, fallback = s.llm_primary_api_key.strip(), s.llm_fallback_api_key.strip()
        slots: list[LlmSlot] = []
        if primary and s.llm_primary_base_url:
            slots.append(LlmSlot("primary", s.llm_primary_base_url, primary, s.llm_primary_model))
        if (slots or fallback) and s.llm_fallback_base_url:
            slots.append(LlmSlot("fallback", s.llm_fallback_base_url, fallback or "local",
                                 s.llm_fallback_model))
        return slots

    async def _call_slot[T: BaseModel](
        self, slot: LlmSlot, system_prompt: str, user_payload: dict[str, Any], schema: type[T],
        tool: str | None,
    ) -> LlmResult[T]:
        spec = schema.model_json_schema()
        instruction = system_prompt
        if not tool:
            instruction += "\n仅返回符合此 Schema 的 JSON：" + json.dumps(spec, ensure_ascii=False)
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": instruction},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ]
        params: CompletionCreateParamsNonStreaming = {
            "model": slot.model, "messages": messages, "temperature": 0.1,
        }
        if tool:
            params["tools"] = [{"type": "function", "function": {
                "name": tool, "description": system_prompt, "parameters": spec,
            }}]
            params["tool_choice"] = {"type": "function", "function": {"name": tool}}
        total_in = total_out = 0
        started = perf_counter()
        timeout = self.settings.llm_timeout_seconds
        loopback = urlsplit(slot.base_url).hostname in {"localhost", "127.0.0.1", "::1"}
        http_client = (
            DefaultAsyncHttpxClient(trust_env=False, timeout=timeout) if loopback else None
        )
        retries = 10 if slot.name == "primary" else 2
        async with AsyncOpenAI(
            api_key=slot.api_key, base_url=slot.base_url, timeout=timeout,
            max_retries=0 if timeout <= 0.5 else retries,
            http_client=http_client,
        ) as client:
            for attempt in range(2):
                # Give short 429s more backoff attempts within the original three-request budget.
                async with asyncio.timeout(3 * timeout + 2):
                    resp = await client.chat.completions.create(**params)
                message = resp.choices[0].message
                content = message.content or ""
                call_id = None
                if resp.usage:
                    total_in += resp.usage.prompt_tokens
                    total_out += resp.usage.completion_tokens
                try:
                    if tool:
                        calls = message.tool_calls or []
                        if (len(calls) != 1 or calls[0].type != "function"
                                or calls[0].function.name != tool):
                            raise ValueError(f"请调用一次 {tool}")
                        content, call_id = calls[0].function.arguments, calls[0].id
                    data = schema.model_validate_json(strip_markdown_fences(content))
                    return LlmResult(data, resp.model, slot.name, total_in, total_out,
                                     round((perf_counter() - started) * 1000), resp.id, call_id)
                except ValueError as exc:
                    if attempt:
                        raise
                    messages.extend([{"role": "assistant", "content": content},
                                     {"role": "user", "content": f"请修复 JSON 校验错误：{exc}"}])
        raise AssertionError("unreachable")

    async def complete_structured[T: BaseModel](
        self,
        *,
        system_prompt: str,
        user_payload: dict[str, Any],
        schema: type[T],
        sandbox_fallback: Callable[[], T],
        tool: str | None = None,
    ) -> LlmResult[T]:
        for slot in self.active_slots():
            try:
                return await self._call_slot(slot, system_prompt, user_payload, schema, tool)
            except Exception as exc:
                logger.warning("LLM slot %s unavailable (%s)", slot.name, type(exc).__name__)
        return LlmResult(sandbox_fallback(), "zhihang-policy-v2", "sandbox", 0, 0)
