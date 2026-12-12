"""Import V1 evidence and cached labels, then rank public JobHarbor records."""

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import domain as d  # noqa: E402
from app.config import Settings  # noqa: E402
from app.core.bus import EventBus, EventStream, insert_event, lock_key  # noqa: E402
from app.core.decision import QUESTIONS, DecisionClient, resolve_answers, version_for_text  # noqa: E402
from app.core.scorer import personal_skills, refresh_pools, score_job, structured_filters  # noqa: E402
from app.db import (  # noqa: E402
    Base,
    Database,
    EventRow,
    FactRow,
    GapCardRow,
    GuestTokenRow,
    OpportunityRow,
    P9LabelRow,
    utcnow,
)
from app.ports.jobharbor import JobHarborSource, job_from_record  # noqa: E402

ASSET_DIR = ROOT.parent.parent / "workspace" / "个人资料整合"
MCM = re.compile(r"美赛|美国(?:大学生)?数学建模|(?<![A-Z])(?:MCM|ICM)(?![A-Z])", re.I)


async def reset_business_data(session: AsyncSession) -> None:
    tables = [t.name for t in Base.metadata.sorted_tables if t.name != GuestTokenRow.__tablename__]
    await session.execute(text("TRUNCATE " + ", ".join(tables)))
    await session.execute(
        text(
            "DROP TABLE IF EXISTS checkpoint_writes, checkpoint_blobs, "
            "checkpoints, checkpoint_migrations"
        )
    )


async def import_assets(session: AsyncSession, facts: list[dict], labels: list[dict]) -> None:
    for item in facts:
        values = dict(
            id=item["fact_id"],
            subject=item["subject_id"],
            predicate=item["predicate"],
            source_kind=item["source_kind"],
            value=item["value"],
            skills_json=item["skills"],
            status="active",
            created_at=datetime.fromisoformat(item["created_at"]),
        )
        await session.execute(
            insert(FactRow).values(**values).on_conflict_do_nothing(index_elements=[FactRow.id])
        )
    for item in labels:
        values = dict(
            canonical_id=item["canonical_id"],
            body_version_id=item["body_version_id"],
            title=item["title"],
            job_description=item["job_description"],
            model=item["model"],
            input_state_json=item["input_state"],
            questions_json=item["questions"],
            answers_json=item["answers"],
            resolved_answers_json=resolve_answers(item["answers"]),
            attempted_at=datetime.fromisoformat(item["attempted_at"]),
            error_json=item["error_json"],
        )
        await session.execute(
            insert(P9LabelRow)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=[P9LabelRow.canonical_id, P9LabelRow.body_version_id]
            )
        )


async def run(args: argparse.Namespace) -> dict:
    fact_file = "v1-active-facts-public.json" if args.mode == "public" else "v1-active-facts.json"
    facts = []
    for fact in json.loads((args.assets_dir / fact_file).read_text("utf-8-sig")):
        if fact["status"] != "active" or MCM.search(f"{fact['predicate']} {fact['fact_id']}"):
            continue
        if MCM.search(fact["value"]):
            clauses = re.findall(r"[^，；。！？\n]+[，；。！？\n]*", fact["value"])
            fact["value"] = "".join(clause for clause in clauses if not MCM.search(clause)).strip()
            if not fact["value"]:
                continue
        facts.append(fact)
    labels = json.loads((args.assets_dir / "v1-p9-labels-cache.json").read_text("utf-8-sig"))
    jobs = {}
    sequences = {}
    next_after = None
    if args.public_jobs:
        with args.public_jobs.open(encoding="utf-8-sig") as stream:
            for line in stream:
                record = json.loads(line)
                job_id = record.pop("id")
                for field in ("channel_user_id", "recruiter_name", "recruiter_title"):
                    record.pop(field, None)
                jobs[job_id] = d.JobFields.model_validate(record)
                if len(jobs) == args.limit:
                    break
    elif args.jobharbor_db:
        source = JobHarborSource(args.jobharbor_db)
        if args.after is None:
            records = source.jobs(args.limit, [r["canonical_id"] for r in labels])
        else:
            batch = source.changes(args.after, args.limit)
            records = batch["jobs"]
            sequences = {c["canonical_id"]: c["sequence"] for c in batch["changes"]}
            next_after = batch["next_after"]
        for record in records:
            jobs[record["id"]] = job_from_record(record, include_contacts=args.mode == "self")
    settings = Settings()
    db = Database(settings.database_url)
    decisions = DecisionClient(settings)
    try:
        await db.init()
        unlabelled = []
        async with db.session_factory.begin() as session:
            await lock_key(session, "opportunity-ranking")
            if args.reset_db:
                await reset_business_data(session)
            await import_assets(session, facts, labels)
            skills = await personal_skills(session)
            bus = EventBus(EventStream())
            for job_id, job in jobs.items():
                version = job.body_version_id or version_for_text(job.title, job.jd_summary)
                key = f"jobharbor:{job_id}:{version}"
                if job_id in sequences:
                    key = f"jobharbor:{job_id}:change:{sequences[job_id]}"
                event = d.EventIn(
                    type=d.EventType.JOB_INGESTED,
                    entity_type=d.EntityType.OPPORTUNITY,
                    entity_id=job_id,
                    dedup_key=key,
                    payload=job.model_dump(mode="json", exclude_unset=True),
                )
                event_id, _ = await insert_event(session, event)
                row = await session.get_one(EventRow, event_id)
                if row.status == d.EventStatus.PENDING:
                    await bus.resolve_targets(session, row)
                    row.status = d.EventStatus.DONE
                    row.consumed_at = utcnow()
                opp = await session.get_one(OpportunityRow, job_id)
                for field in ("company", "city", "title", "jd_summary", "salary_text"):
                    setattr(opp, field, getattr(job, field))
                job.body_version_id = version
                saved = await session.scalar(
                    select(P9LabelRow).filter_by(canonical_id=job_id, body_version_id=version)
                )
                known = saved.resolved_answers_json if saved else {}
                await score_job(session, opp, job, known, skills)
                if not QUESTIONS.keys() <= known.keys() and not structured_filters(job):
                    unlabelled.append((job_id, version, job))

            await refresh_pools(session)
        if settings.decision_base_url and settings.decision_api_key and settings.decision_model:
            enriched = []
            for job_id, version, job in unlabelled:
                known = await decisions.labels(
                    db.session_factory, job_id, version, job.title, job.jd_summary
                )
                if known:
                    enriched.append((job_id, version, job, known))
            if enriched:
                async with db.session_factory.begin() as session:
                    await lock_key(session, "opportunity-ranking")
                    skills = await personal_skills(session)
                    for job_id, version, job, known in enriched:
                        opp = await session.get_one(OpportunityRow, job_id)
                        if opp.body_version_id == version:
                            await score_job(session, opp, job, known, skills)
                    await refresh_pools(session)
        async with db.session_factory() as session:
            pools = await session.execute(
                select(OpportunityRow.pool_bucket, func.count()).group_by(
                    OpportunityRow.pool_bucket
                )
            )
            gaps = await session.scalar(
                select(func.count()).select_from(GapCardRow).where(GapCardRow.unlock_count > 0)
            )
            return {
                "mode": args.mode,
                "next_after": next_after,
                "input_facts": len(facts),
                "input_labels": len(labels),
                "jobs": len(jobs),
                "pools": dict(pools.all()),
                "gap_cards": gaps,
            }
    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("self", "public"), required=True)
    parser.add_argument("--assets-dir", type=Path, default=ASSET_DIR)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--jobharbor-db", type=Path, default=os.environ.get("JOBHARBOR_DB_PATH"))
    source.add_argument("--public-jobs", type=Path, help="从公开岗位 JSONL 批次导入")
    parser.add_argument("--after", type=int, help="从指定 JobHarbor 变化序号读取一批")
    parser.add_argument("--limit", type=int, default=150)
    parser.add_argument("--reset-db", action="store_true", help="替换职航业务数据，保留登录口令")
    args = parser.parse_args()
    if args.public_jobs and args.mode != "public":
        parser.error("--public-jobs 只用于 public 模式")
    if args.after is not None and (args.after < 0 or not args.jobharbor_db or args.public_jobs):
        parser.error("--after 需要来源库路径和非负序号")
    if args.limit <= 0:
        parser.error("--limit 须大于 0")
    print(json.dumps(asyncio.run(run(args)), ensure_ascii=False))


if __name__ == "__main__":
    main()
