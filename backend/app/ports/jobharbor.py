"""Read the public job-source contract through JobHarbor's read-only CLI."""

import json
import os
import shutil
import subprocess
from contextlib import suppress
from datetime import date
from pathlib import Path
from time import perf_counter
from typing import Any

from sqlalchemy import func, select

from app import domain as d
from app.core.decision import version_for_text
from app.core.scorer import (
    apply_score,
    match_blocked_company,
    parse_capital_wan,
    personal_skills,
    refresh_pools,
)
from app.db import OpportunityRow, OrganizationRow, P9LabelRow, load_screening_rules


class JobHarborSource:
    def __init__(self, database: str | Path | None = None, executable: str | None = None):
        path = database or os.environ.get("JOBHARBOR_DB_PATH")
        if not path:
            raise ValueError("请设置 JOBHARBOR_DB_PATH 或传入来源库路径")
        self.database = Path(path).resolve(strict=True)
        cli = executable or os.environ.get("JOBHARBOR_CLI") or shutil.which("boss-data")
        if not cli:
            location = "Scripts/boss-data.exe" if os.name == "nt" else "bin/boss-data"
            cli = str(self.database.parent.parent / ".venv" / location)
        self.cli = cli

    def _read(self, *args: str) -> dict[str, Any]:
        result = subprocess.run(
            [self.cli, "--database", str(self.database), *args],
            check=True,
            capture_output=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        return json.loads(result.stdout)

    def jobs(
        self, limit: int = 150, preferred_ids: list[str] | None = None
    ) -> list[dict[str, Any]]:
        selected = {}
        if preferred_ids:
            batch = self._read(
                "list", "--with-body", "--ids", *preferred_ids[:limit], "--limit", str(limit)
            )
            selected.update((r["id"], r) for r in batch["jobs"])
        if len(selected) < limit:
            batch = self._read("list", "--with-body", "--status", "open", "--limit", str(limit))
            for record in batch["jobs"]:
                selected[record["id"]] = record
                if len(selected) == limit:
                    break
        return list(selected.values())

    def changes(self, after: int, limit: int = 100) -> dict[str, Any]:
        return self._read("changes", "--after", str(after), "--limit", str(limit), "--with-jobs")

    def all_public_jobs(self, limit: int | None = None) -> list[dict[str, Any]]:
        selected: dict[str, dict[str, Any]] = {}
        remaining = limit or 2**31 - 1
        for status in ("open", "closed", "unknown"):
            if remaining <= 0:
                break
            batch = self._read(
                "list", "--with-body", "--status", status, "--limit", str(remaining)
            )
            for record in batch["jobs"]:
                selected[record["id"]] = record
            remaining = limit - len(selected) if limit is not None else 2**31 - 1
        return list(selected.values())


def job_from_record(record: dict[str, Any], *, include_contacts: bool = False) -> d.JobFields:
    if record.get("contract_version") != "job-source/1":
        raise ValueError("只支持 JobHarbor job-source/1 公开契约")
    meta = record["metadata"]
    body = record["body"]
    activity = record["recruiter_activity"].get("last_valid") or {}
    status = record["status"].get("last_valid") or {}
    registry = meta.get("company_reg") or {}
    raw_date = registry.get("成立时间") or registry.get("establish_date")
    founded = None
    if raw_date:
        with suppress(ValueError):
            founded = date.fromisoformat(str(raw_date)[:10])
    fields = {
        "company": meta["company_name"],
        "title": meta["title"],
        "city": meta.get("city") or "",
        "jd_summary": body.get("text") or "",
        "body_version_id": body.get("version_id"),
        "body_completeness": body.get("completeness") or "unknown",
        "job_status": status.get("outcome") or "unknown",
        "job_invalid": bool(meta.get("job_invalid")),
        "recruiter_active_days": activity.get("active_days")
        if activity.get("observed_at")
        else None,
        "activity_observed_at": activity.get("observed_at"),
        "salary_text": meta.get("salary_text") or "",
        "salary_min_k": meta.get("salary_min_k"),
        "salary_max_k": meta.get("salary_max_k"),
        "job_type": meta.get("job_type"),
        "daily_rate": bool(meta.get("daily_rate")),
        "experience_text": meta.get("experience") or "",
        "company_size": meta.get("company_size") or "",
        "founded_date": founded,
        "founded_year": meta.get("company_founded_year"),
        "registered_capital_wan": parse_capital_wan(
            str(registry.get("注册资本") or registry.get("capital") or "")
        ),
    }
    if meta.get("is_proxy_job"):
        fields["relation_type"] = "agency"
    if include_contacts:
        recruiter = meta.get("recruiter_id")
        fields.update(
            channel_user_id=f"{record['namespace']}:{recruiter}" if recruiter else None,
            recruiter_name=meta.get("recruiter_name") or "",
            recruiter_title=meta.get("recruiter_title") or "",
        )
    return d.JobFields.model_validate(fields)


async def sync_jobharbor_pool(sessions, db_path: str, limit: int | None = None) -> dict:
    started = perf_counter()
    records = JobHarborSource(db_path).all_public_jobs(limit)
    imported = updated = 0
    async with sessions.begin() as session:
        existing_opps = {row.id: row for row in await session.scalars(select(OpportunityRow))}
        organizations = {row.name: row for row in await session.scalars(select(OrganizationRow))}
        cached_labels = {
            (row.canonical_id, row.body_version_id): row.resolved_answers_json
            for row in await session.scalars(select(P9LabelRow))
        }
        rules = await load_screening_rules(session)
        skills = await personal_skills(session)
        for record in records:
            job = job_from_record(record)
            version = job.body_version_id or version_for_text(job.title, job.jd_summary)
            job = job.model_copy(update={"body_version_id": version})
            opp = existing_opps.get(record["id"])
            if opp is None:
                opp = OpportunityRow(id=record["id"], company=job.company, title=job.title)
                existing_opps[opp.id] = opp
                session.add(opp)
                imported += 1
            else:
                updated += 1
            org = organizations.get(job.company)
            if org is None:
                org = OrganizationRow(
                    name=job.company,
                    founded_date=job.founded_date,
                    registered_capital_wan=job.registered_capital_wan,
                    company_size=job.company_size,
                    relation_type=job.relation_type,
                    parent_org_id=job.parent_org_id,
                    aliases_json=job.aliases,
                )
                blocked = match_blocked_company(job.company)
                if blocked:
                    org.is_blocked = True
                    org.block_reason = f"命中屏蔽名录：{blocked}"
                organizations[job.company] = org
                session.add(org)
                await session.flush()
            else:
                for field in (
                    "founded_date", "registered_capital_wan", "company_size",
                    "relation_type", "parent_org_id",
                ):
                    value = getattr(job, field)
                    if field in job.model_fields_set and value not in (None, ""):
                        setattr(org, field, value)
                org.aliases_json = list(dict.fromkeys([*org.aliases_json, *job.aliases]))
            for name in ("company", "title", "city", "salary_text", "jd_summary"):
                setattr(opp, name, getattr(job, name))
            labels = cached_labels.get((record["id"], version), {})
            apply_score(opp, org, job, labels, skills, rules)
        await session.flush()
        await refresh_pools(session, rules=rules)
    async with sessions() as session:
        total = await session.scalar(select(func.count()).select_from(OpportunityRow))
    return {
        "ok": True,
        "imported": imported,
        "updated": updated,
        "total_opportunities": total or 0,
        "duration_ms": round((perf_counter() - started) * 1000),
    }
