"""Versioned P9 labels from the native decision endpoint or the local cache."""

import hashlib
import json
import logging
from pathlib import Path
from time import perf_counter
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.llm import reserve_guest_call
from app.db import LlmLogRow, P9LabelRow, utcnow

DATA = Path(__file__).resolve().parents[2] / "data"
QUESTIONS: dict[str, dict[str, Any]] = json.loads((DATA / "p9_questions.json").read_text("utf-8"))
MIN_CONFIDENCE = 0.85
logger = logging.getLogger(__name__)


def version_for_text(title: str, body: str) -> str:
    return hashlib.sha256(f"{title}\n{body}".encode()).hexdigest()


def certain(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and MIN_CONFIDENCE <= value <= 1
    )


def resolve_answers(answers: dict[str, Any]) -> dict[str, dict[str, Any]]:
    resolved = {}
    for key, answer in answers.items():
        if not isinstance(answer, dict):
            raise ValueError(f"P9 答案格式有误：{key}")
        value = dict(answer)
        criteria = QUESTIONS.get(key, {}).get("criteria")
        if criteria:
            choice = answer.get("choice")
            confidence = answer.get("confidence")
            probs = answer.get("probabilities")
            unstated_prob = probs.get("unstated") if isinstance(probs, dict) else None
            valid_conf = (
                isinstance(confidence, (int, float))
                and not isinstance(confidence, bool)
                and 0 <= confidence <= 1
            )
            trusted = certain(confidence) or (choice == "unstated" and certain(unstated_prob))
            invalid = (
                not isinstance(choice, str)
                or choice not in criteria
                or not valid_conf
                or not trusted
            )
            if choice != "unclear" and invalid:
                value["raw_choice"] = choice
                value["choice"] = "unclear"
        resolved[key] = value
    return resolved


class DecisionClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    async def decide(
        self, state: dict[str, Any], questions: dict[str, Any]
    ) -> tuple[dict[str, Any], int, int]:
        cfg = self.settings
        async with httpx.AsyncClient(transport=self.transport, timeout=90) as client:
            response = await client.post(
                cfg.decision_base_url.rstrip("/") + "/decisions",
                headers={"Authorization": f"Bearer {cfg.decision_api_key}"},
                json={"model": cfg.decision_model, "state": state, "questions": questions},
            )
            response.raise_for_status()
            result = response.json()
        batch = result.get("answers") if isinstance(result, dict) else None
        if not isinstance(batch, dict) or not questions.keys() <= batch.keys():
            raise ValueError("P9 响应缺少请求的答案")
        usage = result.get("usage", {}) if isinstance(result, dict) else {}
        if not isinstance(usage, dict):
            usage = {}
        tokens_in = usage.get("prompt_tokens", usage.get("input_tokens", 0))
        tokens_out = usage.get("completion_tokens", usage.get("output_tokens", 0))
        input_count = (
            tokens_in
            if isinstance(tokens_in, int) and not isinstance(tokens_in, bool)
            else 0
        )
        output_count = (
            tokens_out
            if isinstance(tokens_out, int) and not isinstance(tokens_out, bool)
            else 0
        )
        return {key: batch[key] for key in questions}, input_count, output_count

    async def labels(
        self,
        sessions: async_sessionmaker[AsyncSession],
        canonical_id: str,
        version: str,
        title: str,
        body: str,
        *,
        allow_remote: bool = True,
        guest_token_id: str | None = None,
        ticket_id: str | None = None,
    ) -> dict[str, Any]:
        lookup = select(P9LabelRow).filter_by(canonical_id=canonical_id, body_version_id=version)
        async with sessions() as session:
            cached = await session.scalar(lookup)
        answers = dict(cached.answers_json) if cached else {}
        known = dict(cached.resolved_answers_json) if cached else {}
        missing = {k: v for k, v in QUESTIONS.items() if k not in known}
        cfg = self.settings
        if (
            not allow_remote
            or not missing
            or not body
            or not (cfg.decision_base_url and cfg.decision_api_key and cfg.decision_model)
        ):
            return known
        if guest_token_id and not await reserve_guest_call(sessions, guest_token_id):
            try:
                async with sessions.begin() as session:
                    session.add(LlmLogRow(
                        purpose="decision", model="zhihang-policy-v2", slot="sandbox",
                        ok=True, summary="访客额度用尽，使用缓存标签",
                    ))
            except Exception:
                logger.exception("Failed to persist decision call log")
            return known
        state = {
            "title": title,
            "description": body,
            "description_truncated": False,
            "qualification_basis": "用工、学历、薪资、作息等资格与事实只依据正文。",
            "responsibility_basis": "primary 依据正文职责与交付物，role 可参考技术要求和标题。",
        }
        error = None
        started = perf_counter()
        tokens_in = tokens_out = 0
        try:
            batch, tokens_in, tokens_out = await self.decide(state, missing)
            known.update(resolve_answers(batch))
            answers.update(batch)
        except (httpx.HTTPError, ValueError) as exc:
            error = {"type": type(exc).__name__, "message": str(exc)}
        try:
            async with sessions.begin() as session:
                session.add(LlmLogRow(
                    ticket_id=ticket_id, ticket_title=title,
                    event_type="job_ingested", purpose="decision",
                    model=cfg.decision_model, slot="decision",
                    tokens_in=tokens_in, tokens_out=tokens_out,
                    latency_ms=round((perf_counter() - started) * 1000), ok=error is None,
                    error="" if error is None else str(error["message"]),
                    summary="岗位资格标签已生成" if error is None else "岗位资格判断失败",
                ))
        except Exception:
            logger.exception("Failed to persist decision call log")
        fields = dict(
            canonical_id=canonical_id,
            body_version_id=version,
            title=title,
            job_description=body,
            input_state_json=state,
            questions_json=QUESTIONS,
            answers_json=answers,
            resolved_answers_json=known,
            model=cfg.decision_model,
            attempted_at=utcnow(),
            error_json=error,
        )
        stmt = insert(P9LabelRow).values(**fields)
        updates = {
            k: getattr(stmt.excluded, k)
            for k in fields
            if k not in ("canonical_id", "body_version_id")
        }
        async with sessions.begin() as session:
            writable = None
            if error:
                writable = P9LabelRow.error_json.is_not(None)
                if cached:
                    writable = writable | (P9LabelRow.attempted_at == cached.attempted_at)
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=[P9LabelRow.canonical_id, P9LabelRow.body_version_id],
                    set_=updates,
                    where=writable,
                )
            )
        return known
