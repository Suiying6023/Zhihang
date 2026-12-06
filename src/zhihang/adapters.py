"""Local clock and in-memory message channel; no external source implementation."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

UTC8 = timezone(timedelta(hours=8))

class Clock(Protocol):
    """Time provider enabling deterministic scenario replay."""

    def now(self) -> datetime:
        ...


class SystemClock:
    """Real wall-clock time in UTC+8."""

    def now(self) -> datetime:
        return datetime.now(UTC8)


class FakeClock:
    """Controllable virtual clock in UTC+8 for scenario replay."""

    def __init__(self, start_iso: str = "2026-11-18T09:05:00+08:00") -> None:
        self._now = datetime.fromisoformat(start_iso).astimezone(UTC8)

    def now(self) -> datetime:
        return self._now

    def set_iso(self, iso_str: str) -> datetime:
        self._now = datetime.fromisoformat(iso_str).astimezone(UTC8)
        return self._now

    def advance(self, *, seconds: int = 0, minutes: int = 0, hours: int = 0) -> datetime:
        self._now += timedelta(seconds=seconds, minutes=minutes, hours=hours)
        return self._now


@dataclass
class SendResult:
    ok: bool
    receipt: str = ""
    platform_limit_reached: bool = False
    error: str = ""


class MessageChannel(Protocol):
    """Thin boundary isolating simulated message platform I/O from core Zhihang business logic."""

    def send_greet(self, *, canonical_id: str, contact_channel_id: str | None, text: str) -> SendResult:
        ...

    def send_followup(self, *, canonical_id: str, contact_channel_id: str | None, text: str) -> SendResult:
        ...

    def send_chat(self, *, canonical_id: str, contact_channel_id: str | None, text: str) -> SendResult:
        ...

    def send_resume(self, *, canonical_id: str, contact_channel_id: str | None, material_id: str, summary: str) -> SendResult:
        ...


@dataclass
class RecordedAction:
    action: str
    canonical_id: str
    contact_channel_id: str | None
    text: str
    at_iso: str
    lane: str


class FakeMessageChannel:
    """In-memory simulated message channel simulator for deterministic verification."""

    def __init__(self, clock: Clock, *, fail_greet_on_limit_after: int | None = None) -> None:
        self.clock = clock
        self.fail_greet_on_limit_after = fail_greet_on_limit_after
        self.greet_sent_count = 0
        self.sent_log: list[RecordedAction] = []

    def send_greet(self, *, canonical_id: str, contact_channel_id: str | None, text: str) -> SendResult:
        if self.fail_greet_on_limit_after is not None and self.greet_sent_count >= self.fail_greet_on_limit_after:
            return SendResult(
                ok=False,
                platform_limit_reached=True,
                error="今日打招呼次数已达上限",
            )
        self.greet_sent_count += 1
        now_iso = self.clock.now().isoformat()
        self.sent_log.append(RecordedAction("greet", canonical_id, contact_channel_id, text, now_iso, "proactive_paced"))
        return SendResult(ok=True, receipt=f"fake_greet_{self.greet_sent_count}")

    def send_followup(self, *, canonical_id: str, contact_channel_id: str | None, text: str) -> SendResult:
        now_iso = self.clock.now().isoformat()
        self.sent_log.append(RecordedAction("followup", canonical_id, contact_channel_id, text, now_iso, "proactive_paced"))
        return SendResult(ok=True, receipt=f"fake_followup_{len(self.sent_log)}")

    def send_chat(self, *, canonical_id: str, contact_channel_id: str | None, text: str) -> SendResult:
        now_iso = self.clock.now().isoformat()
        self.sent_log.append(RecordedAction("chat", canonical_id, contact_channel_id, text, now_iso, "reactive_instant"))
        return SendResult(ok=True, receipt=f"fake_chat_{len(self.sent_log)}")

    def send_resume(self, *, canonical_id: str, contact_channel_id: str | None, material_id: str, summary: str) -> SendResult:
        now_iso = self.clock.now().isoformat()
        self.sent_log.append(
            RecordedAction("send_resume", canonical_id, contact_channel_id, f"[{material_id}] {summary}", now_iso, "reactive_instant")
        )
        return SendResult(ok=True, receipt=f"fake_resume_{len(self.sent_log)}")
