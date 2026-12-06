"""Core Zhihang delegation engine: Stage A/B pipeline, dual-lane pacer, own/context subscriptions, and 5 Invariants."""

from __future__ import annotations

import random
import re
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .adapters import MessageChannel, Clock, UTC8
from .db import get_runtime_state, jdump, jload, set_runtime_state, transaction
from .forger import confirm_gap_mastered, decide_gap_card, refresh_gap_cards
from .preferences import opportunity_sort_key
from .scorer import evaluate_stage_a, evaluate_stage_b, extract_jd_skills

INTERVIEW_OR_NEGOTIATION_KEYWORDS = (
    "面试", "约面", "面谈", "周几", "星期", "周四", "周五", "周一", "周二", "周三",
    "点方便", "薪资", "薪酬", "工资", "底薪", "月薪", "年薪", "待遇", "期望月薪", "最低", "加班", "单休", "大小周",
)
PERSONAL_FACT_QUESTIONS = {
    "教育背景": ("学历", "学校", "院校", "专业", "本科", "专科", "硕士", "博士"),
    "毕业状态": ("届", "毕业"),
    "到岗时间": ("到岗", "入职"),
    "工作与实习经历": ("工作经历", "工作经验", "实习经历", "做过实习"),
}
MATERIAL_PROFILE_PREDICATES = {"教育背景", "毕业状态", "工作与实习经历"}
INTERNAL_FACT_WORDS = ("求职", "薪资", "排除", "活跃要求", "学习", "偏好")
INTERNAL_ASSESSMENT = re.compile(
    r"高度依赖\s*AI|不(?:太|够)?熟|需补熟|需[要]?补齐|补强|偏弱|薄弱|遗忘|内部.*备注|"
    r"面试前|抗深挖|话术|包装|封装|自圆其说|排除|脱稿.*(?:不足|困难)", re.I
)


def personal_fact_presentation(fact: sqlite3.Row) -> dict[str, str]:
    """Separate private assessment from supported public wording without changing evidence.

    Keep concrete clauses and their qualifications. AI assistance remains explicit;
    removing an internal learning note must never turn assistance into independent work.
    This deliberately uses no model and adds no experience inferred from skill tags.
    """
    public, notes = [], []
    for match in re.finditer(r"([^，；。！？\n]+)([，；。！？\n]*)", fact["value"]):
        clause, punctuation = match.groups()
        if INTERNAL_ASSESSMENT.search(clause):
            notes.append(clause.strip())
            if re.search(r"高度依赖\s*AI", clause, re.I):
                # Preserve the contribution boundary, without the private self-rating.
                public.append("实现过程使用 AI 辅助" + (punctuation or "。"))
            continue
        clause = clause.replace("能脱稿讲清", "能够说明").replace("可脱稿讲清", "可以说明")
        clause = clause.replace("简历展示项目", "演示项目")
        public.append(clause + punctuation)
    summary = "".join(public).strip().rstrip("，；。！？\n")
    return {"public_summary": summary + "。" if summary else "", "internal_notes": "；".join(notes)}


def _technical_fact(fact: sqlite3.Row) -> bool:
    predicate = fact["predicate"]
    if predicate in PERSONAL_FACT_QUESTIONS or any(word in predicate for word in INTERNAL_FACT_WORDS):
        return False
    return bool(jload(fact["skills_json"], [])) or predicate.startswith(("技能", "项目贡献")) or fact["subject_type"] == "project"


class ZhihangEngine:
    """Event-driven SuperAgent delegation engine enforcing all 5 Phase-1 invariants."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        clock: Clock,
        channel: MessageChannel,
        forge_dir: Path | None = None,
        rng_seed: int = 42,
    ) -> None:
        self.conn = conn
        self.clock = clock
        self.channel = channel
        self.forge_dir = forge_dir or (Path(__file__).resolve().parents[2] / "runtime" / "forged")
        self.rng = random.Random(rng_seed)

    def now_iso(self) -> str:
        return self.clock.now().isoformat()

    def today_utc8(self) -> str:
        return self.clock.now().astimezone(UTC8).strftime("%Y-%m-%d")

    # ------------------------------------------------------------------
    # Facts & Materials (Iron Law 5)
    # ------------------------------------------------------------------
    def add_personal_fact(
        self,
        *,
        fact_id: str | None = None,
        subject_type: str = "person",
        subject_id: str = "self",
        predicate: str,
        value: str,
        skills: list[str] | None = None,
        source_kind: str = "self_stated",
        source_ref: str = "user_confirmed",
    ) -> str:
        fid = fact_id or f"fact_{uuid.uuid4().hex[:10]}"
        with transaction(self.conn):
            self.conn.execute(
                """
                INSERT INTO facts (
                    fact_id, subject_type, subject_id, predicate, value, skills_json,
                    source_kind, source_ref, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                """,
                (fid, subject_type, subject_id, predicate, value, jdump(skills or []), source_kind, source_ref, self.now_iso()),
            )
        return fid

    def add_company_fact(
        self,
        *,
        org_id: str,
        predicate: str,
        value: str,
        source_kind: str = "user_judgment",
        source_ref: str = "workbench_note",
    ) -> str:
        fid = f"fact_{uuid.uuid4().hex[:10]}"
        with transaction(self.conn):
            self.conn.execute(
                """
                INSERT INTO facts (
                    fact_id, subject_type, subject_id, predicate, value, skills_json,
                    source_kind, source_ref, status, created_at
                ) VALUES (?, 'organization', ?, ?, ?, '[]', ?, ?, 'active', ?)
                """,
                (fid, org_id, predicate, value, source_kind, source_ref, self.now_iso()),
            )
        return fid

    def get_active_user_skills(self) -> set[str]:
        skills: set[str] = set()
        for fact in self._active_personal_facts():
            if _technical_fact(fact):
                skills.update(str(skill) for skill in jload(fact["skills_json"], []))
        return skills

    def _active_personal_facts(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            """
            SELECT * FROM facts
            WHERE status = 'active' AND source_kind IN ('self_stated', 'verified_evidence')
              AND ((subject_type = 'person' AND subject_id = 'self') OR
                   (subject_type = 'project' AND subject_id IN ('demo-project')))
            ORDER BY created_at ASC
            """
        ).fetchall()

    def _material_personal_facts(self) -> list[sqlite3.Row]:
        return [fact for fact in self._active_personal_facts()
                if (fact["predicate"] in MATERIAL_PROFILE_PREDICATES or _technical_fact(fact))
                and personal_fact_presentation(fact)["public_summary"]]

    def _routine_reply_facts(self, message: str) -> list[sqlite3.Row] | None:
        """Select facts for supported topics; unknown or missing evidence needs Attention."""
        facts = self._active_personal_facts()
        lowered = message.casefold()
        selected = {}
        topic_words = [word for words in PERSONAL_FACT_QUESTIONS.values() for word in words]
        technical_words = ("技术栈", "有哪些技能", "掌握哪些", "擅长什么", "编程语言")
        topic_words.extend((*technical_words, "项目", "实战", "简历"))
        for clause in re.split(r"[，,。！？!?；;\n]+|以及|另外|还有", lowered):
            clause = clause.strip()
            if clause and clause not in ("你好", "您好", "请问", "麻烦了", "谢谢"):
                if not any(word in clause for word in topic_words) and not extract_jd_skills("", clause):
                    return None
        # Unknown named technologies in a mixed question must not be silently omitted.
        for word in re.findall(r"[a-z][a-z0-9+#./-]*", lowered):
            if not extract_jd_skills("", word):
                return None
        for predicate, words in PERSONAL_FACT_QUESTIONS.items():
            if any(word in lowered for word in words):
                matches = [fact for fact in facts if fact["predicate"] == predicate]
                if len({fact["value"] for fact in matches}) != 1:
                    return None
                selected[matches[0]["fact_id"]] = matches[0]
        technical = [fact for fact in facts if _technical_fact(fact)]
        requested_skills = {skill.casefold() for skill in extract_jd_skills("", message)}
        for skill in requested_skills:
            matches = []
            for fact in technical:
                tags = {str(tag).casefold() for tag in jload(fact["skills_json"], [])}
                if fact["predicate"].startswith("技能"):
                    tags.update(tag.casefold() for tag in extract_jd_skills(fact["predicate"], fact["value"]))
                # A tag may also describe a private knowledge gap. Only public evidence
                # mentioning this technology can support an automatic skill answer.
                summary = personal_fact_presentation(fact)["public_summary"]
                supported = {tag.casefold() for tag in extract_jd_skills("", summary)}
                if skill in tags and skill in supported:
                    matches.append(fact)
            if not matches:
                return None
            selected.update((fact["fact_id"], fact) for fact in matches)
        if any(word in lowered for word in technical_words) and not requested_skills:
            if not technical:
                return None
            selected.update((fact["fact_id"], fact) for fact in technical)
        if "项目" in lowered or "实战" in lowered:
            projects = [fact for fact in technical
                        if fact["subject_type"] == "project" or fact["predicate"].startswith("项目贡献")]
            if not projects:
                return None
            selected.update((fact["fact_id"], fact) for fact in projects)
        if "简历" in lowered and not self._material_personal_facts():
            return None
        if any(not personal_fact_presentation(fact)["public_summary"] for fact in selected.values()):
            return None
        return list(selected.values()) if selected or "简历" in lowered else None

    def generate_tailored_material(
        self,
        opp_id: str,
        *,
        kind: str = "resume_bullets",
        explicit_bullets: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Generate tailored greet or resume bullets strictly grounded in active fact_ids (Iron Law 5)."""
        opp = self.conn.execute(
            """
            SELECT o.*, org.name AS company_name
            FROM opportunities o JOIN organizations org ON org.org_id = o.org_id
            WHERE o.opp_id = ?
            """,
            (opp_id,),
        ).fetchone()
        if not opp:
            raise KeyError(f"Opportunity not found: {opp_id}")

        active_facts = self._material_personal_facts()
        active_by_id = {f["fact_id"]: f for f in active_facts}
        if not active_by_id:
            raise ValueError("Iron Law 5: 缺少可用于材料的本人教育、经历或项目事实")

        jd_skills = jload(opp["score_breakdown_json"], {}).get("jd_skills") or []
        if not jd_skills:
            jd_skills = extract_jd_skills(opp["title"], opp["job_description"])

        if explicit_bullets is not None:
            bullets = explicit_bullets
        else:
            matched_facts: list[sqlite3.Row] = []
            jd_norm = {s.casefold() for s in jd_skills}
            for f in active_facts:
                f_skills = {str(s).casefold() for s in jload(f["skills_json"], [])}
                if f_skills & jd_norm:
                    matched_facts.append(f)
            if not matched_facts:
                matched_facts = active_facts[:2]
            bullets = [
                {
                    "fact_id": f["fact_id"],
                    "predicate": f["predicate"],
                    "text": personal_fact_presentation(f)["public_summary"],
                }
                for f in matched_facts[:3]
            ]

        # A valid ID alone cannot authorize arbitrary claims supplied in explicit_bullets.
        cited_ids: list[str] = []
        public_bullets = []
        for b in bullets:
            fid = b.get("fact_id")
            if not fid or fid not in active_by_id:
                raise ValueError(f"Iron Law 5 violation: invalid or missing fact_id={fid!r}")
            fact = active_by_id[fid]
            summary = personal_fact_presentation(fact)["public_summary"]
            if b.get("text") not in (fact["value"], summary):
                raise ValueError(f"Iron Law 5 violation: text is not supported by fact_id={fid!r}")
            predicate = "事实摘要" if INTERNAL_ASSESSMENT.search(fact["predicate"]) else fact["predicate"]
            public_bullets.append({"fact_id": fid, "predicate": predicate, "text": summary})
            cited_ids.append(fid)
        bullets = public_bullets
        if not bullets:
            raise ValueError("Iron Law 5: 缺少可用于材料的本人教育、经历或项目事实")

        if kind == "greet":
            highlights = "；".join(b["text"].rstrip("。；") for b in bullets[:2])
            content = {
                "greeting": (
                    f"您好，我对贵司「{opp['title']}」感兴趣。"
                    f"{highlights}。方便进一步沟通吗？"
                ),
                "bullets": bullets,
            }
        else:
            content = {
                "target_title": opp["title"],
                "company_name": opp["company_name"],
                "bullets": bullets,
                "missing_skills": jload(opp["gap_tags_json"], []),
            }

        now_iso = self.now_iso()
        with transaction(self.conn):
            existing = self.conn.execute(
                """
                SELECT material_id, version, status FROM materials
                WHERE opp_id = ? AND kind = ?
                ORDER BY version DESC LIMIT 1
                """,
                (opp_id, kind),
            ).fetchone()

            if existing and existing["status"] == "sent":
                # Iron Law 5: never overwrite sent; create a new draft version only if explicitly requested
                new_ver = existing["version"] + 1
                mat_id = f"mat_{uuid.uuid4().hex[:10]}"
                self.conn.execute(
                    """
                    INSERT INTO materials (material_id, opp_id, kind, content_json, cited_fact_ids_json, version, status, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'draft', ?)
                    """,
                    (mat_id, opp_id, kind, jdump(content), jdump(cited_ids), new_ver, now_iso),
                )
            elif existing and existing["status"] in ("draft", "stale"):
                new_ver = existing["version"] + (1 if existing["status"] == "stale" else 0)
                mat_id = existing["material_id"]
                self.conn.execute(
                    """
                    UPDATE materials
                    SET content_json = ?, cited_fact_ids_json = ?, version = ?, status = 'draft', updated_at = ?
                    WHERE material_id = ? AND status != 'sent'
                    """,
                    (jdump(content), jdump(cited_ids), new_ver, now_iso, mat_id),
                )
            else:
                new_ver = 1
                mat_id = f"mat_{uuid.uuid4().hex[:10]}"
                self.conn.execute(
                    """
                    INSERT INTO materials (material_id, opp_id, kind, content_json, cited_fact_ids_json, version, status, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'draft', ?)
                    """,
                    (mat_id, opp_id, kind, jdump(content), jdump(cited_ids), new_ver, now_iso),
                )

        return {"material_id": mat_id, "opp_id": opp_id, "kind": kind, "version": new_ver, "cited_fact_ids": cited_ids, "content": content}

    def mark_material_sent(self, material_id: str) -> None:
        now_iso = self.now_iso()
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE materials SET status = 'sent', sent_at = ?, updated_at = ? WHERE material_id = ? AND status != 'sent'",
                (now_iso, now_iso, material_id),
            )

    def update_personal_fact(
        self,
        fact_id: str,
        *,
        new_value: str,
        new_skills: list[str] | None = None,
    ) -> dict[str, Any]:
        """Supersede a personal fact and propagate FactChanged via context subscriptions."""
        old = self.conn.execute("SELECT * FROM facts WHERE fact_id = ?", (fact_id,)).fetchone()
        if not old:
            raise KeyError(f"Fact not found: {fact_id}")
        now_iso = self.now_iso()
        new_fact_id = f"fact_{uuid.uuid4().hex[:10]}"
        skills = new_skills if new_skills is not None else jload(old["skills_json"], [])
        with transaction(self.conn):
            self.conn.execute(
                """
                INSERT INTO facts (
                    fact_id, subject_type, subject_id, predicate, value, skills_json,
                    source_kind, source_ref, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                """,
                (
                    new_fact_id,
                    old["subject_type"],
                    old["subject_id"],
                    old["predicate"],
                    new_value,
                    jdump(skills),
                    old["source_kind"],
                    f"updated_from:{fact_id}",
                    now_iso,
                ),
            )
            self.conn.execute(
                "UPDATE facts SET status = 'superseded', superseded_by = ? WHERE fact_id = ?",
                (new_fact_id, fact_id),
            )
        prop = self.handle_fact_changed(new_fact_id)
        return {"old_fact_id": fact_id, "new_fact_id": new_fact_id, "propagation": prop}

    def handle_fact_changed(self, trigger_fact_id: str, *, daily_quota: int = 150) -> dict[str, Any]:
        """Propagate FactChanged across context-subscribed tickets: refresh drafts (never sent) & re-rank."""
        now_iso = self.now_iso()
        event_id = f"evt_{uuid.uuid4().hex[:12]}"
        with transaction(self.conn):
            self.conn.execute(
                """
                INSERT INTO events (event_id, event_type, subject_type, subject_id, payload_json, dedup_key, occurred_at)
                VALUES (?, 'FactChanged', 'facts', 'personal', ?, ?, ?)
                """,
                (event_id, jdump({"fact_id": trigger_fact_id}), f"fact_changed:{trigger_fact_id}:{now_iso}", now_iso),
            )

        # Find all context-subscribed opportunities whose ticket is active (not cancelled/done)
        sub_rows = self.conn.execute(
            """
            SELECT DISTINCT t.opp_id
            FROM subscriptions s
            JOIN tickets t ON t.ticket_id = s.ticket_id
            WHERE s.subject_type = 'facts' AND s.subject_id = 'personal' AND s.mode = 'context'
              AND t.status NOT IN ('cancelled', 'failed') AND t.opp_id IS NOT NULL
            """
        ).fetchall()

        refreshed_drafts: list[str] = []
        untouched_sent: list[str] = []
        for sr in sub_rows:
            opp_id = sr["opp_id"]
            sent_rows = self.conn.execute(
                "SELECT material_id FROM materials WHERE opp_id = ? AND status = 'sent'", (opp_id,)
            ).fetchall()
            untouched_sent.extend(r["material_id"] for r in sent_rows)

            draft_rows = self.conn.execute(
                "SELECT material_id, kind FROM materials WHERE opp_id = ? AND status IN ('draft', 'stale')", (opp_id,)
            ).fetchall()
            if draft_rows:
                with transaction(self.conn):
                    self.conn.execute(
                        "UPDATE materials SET status = 'stale', updated_at = ? WHERE opp_id = ? AND status = 'draft'",
                        (now_iso, opp_id),
                    )
                for dr in draft_rows:
                    res = self.generate_tailored_material(opp_id, kind=dr["kind"])
                    refreshed_drafts.append(res["material_id"])

        recompute_summary = self.recompute_rankings(daily_quota=daily_quota)
        return {
            "event_id": event_id,
            "refreshed_drafts": refreshed_drafts,
            "untouched_sent": untouched_sent,
            "recompute": recompute_summary,
        }

    # ------------------------------------------------------------------
    # Scouting, Stage A/B Ranking & Gap Pool (Phase 1 Core)
    # ------------------------------------------------------------------
    def ingest_and_rank_jobs(self, jobs: list[dict[str, Any]], *, daily_quota: int = 150) -> dict[str, Any]:
        """Import jobs into organizations/contacts/opportunities and run Stage A + Stage B ranking."""
        now_iso = self.now_iso()
        user_skills = self.get_active_user_skills()
        ref_date = self.clock.now().astimezone(UTC8).date()

        inserted = 0
        stage_a_rejected = 0
        with transaction(self.conn):
            for job in jobs:
                cname = (job.get("company_name") or "未知公司").strip()
                org_row = self.conn.execute("SELECT org_id FROM organizations WHERE name = ?", (cname,)).fetchone()
                if org_row:
                    org_id = org_row["org_id"]
                else:
                    org_id = f"org_{uuid.uuid4().hex[:10]}"
                    self.conn.execute(
                        """
                        INSERT INTO organizations (
                            org_id, name, founded_date, registered_capital_wan, company_size, is_blocked, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            org_id,
                            cname,
                            job.get("founded_date"),
                            job.get("registered_capital_wan"),
                            job.get("company_size") or "",
                            1 if job.get("is_blocked") else 0,
                            now_iso,
                        ),
                    )

                ch_uid = job.get("recruiter_channel_id") or f"demo-contact:{job['canonical_id']}"
                c_row = self.conn.execute("SELECT contact_id FROM contacts WHERE channel_user_id = ?", (ch_uid,)).fetchone()
                if c_row:
                    contact_id = c_row["contact_id"]
                else:
                    contact_id = f"ct_{uuid.uuid4().hex[:10]}"
                    self.conn.execute(
                        """
                        INSERT INTO contacts (contact_id, org_id, channel_user_id, name, title, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (contact_id, org_id, ch_uid, job.get("recruiter_name") or "HR", job.get("recruiter_title") or "", now_iso),
                    )

                existing = self.conn.execute(
                    "SELECT opp_id, stage FROM opportunities WHERE canonical_id = ?",
                    (job["canonical_id"],),
                ).fetchone()
                existing_stage = existing["stage"] if existing else None

                sa = evaluate_stage_a(job, existing_stage=existing_stage)
                if not sa.passed:
                    stage_a_rejected += 1
                    sb_score = 0.0
                    breakdown: dict[str, Any] = {}
                    risk_flags: list[str] = []
                    missing_skills: list[str] = []
                else:
                    sb = evaluate_stage_b(job, user_skills, ref_date=ref_date)
                    sb_score = sb.rank_score
                    breakdown = {**sb.breakdown, "jd_skills": sb.jd_skills, "matched_skills": sb.matched_skills, "gap_eligible": sb.gap_eligible}
                    risk_flags = sb.risk_flags
                    missing_skills = sb.missing_skills
                if job.get("source"):
                    breakdown["source"] = job["source"]

                if existing:
                    opp_id = existing["opp_id"]
                    if existing_stage == "queued":
                        self.conn.execute(
                            """
                            UPDATE opportunities
                            SET p9_labels_json = ?, rank_score = ?, score_breakdown_json = ?,
                                risk_flags_json = ?, gap_tags_json = ?, stage_a_passed = ?,
                                stage_a_reasons_json = ?, updated_at = ?, org_id = ?, contact_id = ?,
                                title = ?, city = ?, salary_text = ?, salary_min_k = ?, salary_max_k = ?,
                                experience_text = ?, recruiter_active_days = ?, job_description = ?
                            WHERE opp_id = ?
                            """,
                            (
                                jdump(job.get("p9_labels") or {}),
                                sb_score,
                                jdump(breakdown),
                                jdump(risk_flags),
                                jdump(missing_skills),
                                1 if sa.passed else 0,
                                jdump(sa.reasons),
                                now_iso,
                                org_id, contact_id, job["title"], job.get("city"), job.get("salary_text"),
                                job.get("salary_min_k"), job.get("salary_max_k"), job.get("experience"),
                                job.get("recruiter_active_days"), job["job_description"],
                                opp_id,
                            ),
                        )
                else:
                    opp_id = f"opp_{uuid.uuid4().hex[:10]}"
                    inserted += 1
                    self.conn.execute(
                        """
                        INSERT INTO opportunities (
                            opp_id, canonical_id, org_id, contact_id, title, city, salary_text,
                            salary_min_k, salary_max_k, experience_text, recruiter_active_days,
                            job_description, p9_labels_json, rank_score, score_breakdown_json,
                            risk_flags_json, pool_bucket, gap_tags_json, stage_a_passed,
                            stage_a_reasons_json, stage, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'rejected', ?, ?, ?, 'queued', ?)
                        """,
                        (
                            opp_id,
                            job["canonical_id"],
                            org_id,
                            contact_id,
                            job["title"],
                            job.get("city") or "",
                            job.get("salary_text") or "",
                            job.get("salary_min_k"),
                            job.get("salary_max_k"),
                            job.get("experience") or "",
                            job.get("recruiter_active_days"),
                            job["job_description"],
                            jdump(job.get("p9_labels") or {}),
                            sb_score,
                            jdump(breakdown),
                            jdump(risk_flags),
                            jdump(missing_skills),
                            1 if sa.passed else 0,
                            jdump(sa.reasons),
                            now_iso,
                        ),
                    )

        bucket_res = self._assign_buckets_and_queue(daily_quota=daily_quota)
        return {
            "total_input": len(jobs),
            "inserted": inserted,
            "stage_a_rejected": stage_a_rejected,
            **bucket_res,
        }

    def recompute_rankings(self, *, daily_quota: int = 150) -> dict[str, Any]:
        """Re-evaluate Stage B scores for queued jobs after facts change (e.g. Forger confirm)."""
        now_iso = self.now_iso()
        user_skills = self.get_active_user_skills()
        ref_date = self.clock.now().astimezone(UTC8).date()
        rows = self.conn.execute(
            """
            SELECT o.*, org.founded_date, org.registered_capital_wan
            FROM opportunities o JOIN organizations org ON org.org_id = o.org_id
            WHERE o.stage_a_passed = 1 AND o.stage = 'queued'
            """
        ).fetchall()

        with transaction(self.conn):
            for r in rows:
                p9 = jload(r["p9_labels_json"], {})
                job_dict = {
                    "title": r["title"],
                    "job_description": r["job_description"],
                    "experience": r["experience_text"],
                    "recruiter_active_days": r["recruiter_active_days"],
                    "salary_min_k": r["salary_min_k"],
                    "founded_date": r["founded_date"],
                    "registered_capital_wan": r["registered_capital_wan"],
                    "p9_labels": p9,
                }
                sb = evaluate_stage_b(job_dict, user_skills, ref_date=ref_date)
                breakdown = {**sb.breakdown, "jd_skills": sb.jd_skills, "matched_skills": sb.matched_skills, "gap_eligible": sb.gap_eligible}
                prior = jload(r["score_breakdown_json"], {})
                if "source" in prior:
                    breakdown["source"] = prior["source"]
                self.conn.execute(
                    """
                    UPDATE opportunities
                    SET rank_score = ?, score_breakdown_json = ?, risk_flags_json = ?,
                        gap_tags_json = ?, updated_at = ?
                    WHERE opp_id = ?
                    """,
                    (sb.rank_score, jdump(breakdown), jdump(sb.risk_flags), jdump(sb.missing_skills), now_iso, r["opp_id"]),
                )

        return self._assign_buckets_and_queue(daily_quota=daily_quota)

    def _assign_buckets_and_queue(self, *, daily_quota: int = 150) -> dict[str, Any]:
        now_iso = self.now_iso()
        queued = self.conn.execute(
            """
            SELECT o.*, org.name AS company_name
            FROM opportunities o JOIN organizations org ON org.org_id = o.org_id
            WHERE o.stage_a_passed = 1 AND o.stage = 'queued'
            ORDER BY o.rank_score DESC, o.canonical_id ASC
            """
        ).fetchall()

        top150_ids: list[str] = []
        gap_ids: list[str] = []
        reserve_ids: list[str] = []
        queued.sort(key=opportunity_sort_key)

        abandoned_skills = {
            r["skill_key"]
            for r in self.conn.execute("SELECT skill_key FROM gap_cards WHERE decision = 'abandoned'").fetchall()
        }

        with transaction(self.conn):
            self.conn.execute("UPDATE opportunities SET pool_bucket='rejected' WHERE stage='queued' AND stage_a_passed=0")
            for idx, r in enumerate(queued):
                bd = jload(r["score_breakdown_json"], {})
                missing = jload(r["gap_tags_json"], [])
                if idx < daily_quota:
                    bucket = "top150"
                    top150_ids.append(r["opp_id"])
                elif bd.get("gap_eligible") and any(sk not in abandoned_skills for sk in missing):
                    bucket = "gap_pool"
                    gap_ids.append(r["opp_id"])
                else:
                    bucket = "reserve_pool"
                    reserve_ids.append(r["opp_id"])

                self.conn.execute(
                    "UPDATE opportunities SET pool_bucket = ?, updated_at = ? WHERE opp_id = ?",
                    (bucket, now_iso, r["opp_id"]),
                )
            self.conn.execute("""
                UPDATE outbox_queue SET status='blocked', block_reason='ranking_changed'
                WHERE action='greet' AND status='pending' AND opp_id IN
                    (SELECT opp_id FROM opportunities WHERE pool_bucket!='top150' OR stage!='queued')
            """)
            self.conn.execute("""
                UPDATE outbox_queue SET status='pending', block_reason=NULL
                WHERE action='greet' AND status='blocked' AND block_reason='ranking_changed' AND opp_id IN
                    (SELECT opp_id FROM opportunities WHERE pool_bucket='top150' AND stage='queued'
                     AND stage_a_passed=1 AND control='agent')
            """)

        # Ensure tickets, subscriptions, materials, and outbox queue entries exist for Top 150
        for opp_id in top150_ids:
            self._ensure_opportunity_ticket_and_greet(opp_id)

        gap_cards = refresh_gap_cards(self.conn, now_iso=now_iso)
        return {
            "top150_count": len(top150_ids),
            "gap_pool_count": len(gap_ids),
            "reserve_pool_count": len(reserve_ids),
            "gap_cards_count": len(gap_cards),
        }

    def _ensure_opportunity_ticket_and_greet(self, opp_id: str) -> str:
        opp = self.conn.execute("SELECT * FROM opportunities WHERE opp_id = ?", (opp_id,)).fetchone()
        now_iso = self.now_iso()
        ticket_id = opp["active_ticket_id"]
        if not ticket_id:
            ticket_id = f"tkt_{uuid.uuid4().hex[:10]}"
            with transaction(self.conn):
                self.conn.execute(
                    """
                    INSERT INTO tickets (ticket_id, kind, opp_id, goal, status, autonomy_mode, created_at, updated_at)
                    VALUES (?, 'opportunity', ?, ?, 'open', ?, ?, ?)
                    """,
                    (ticket_id, opp_id, f"推进机会：{opp['title']}", opp["autonomy_mode"], now_iso, now_iso),
                )
                self.conn.execute(
                    "UPDATE opportunities SET active_ticket_id = ?, updated_at = ? WHERE opp_id = ?",
                    (ticket_id, now_iso, opp_id),
                )
                # Register own + context subscriptions
                subs = [
                    (ticket_id, "opportunity", opp_id, "own"),
                    (ticket_id, "organization", opp["org_id"], "context"),
                    (ticket_id, "facts", "personal", "context"),
                ]
                if opp["contact_id"]:
                    subs.append((ticket_id, "contact", opp["contact_id"], "own"))
                for t_id, s_type, s_id, mode in subs:
                    self.conn.execute(
                        """
                        INSERT OR IGNORE INTO subscriptions (ticket_id, subject_type, subject_id, mode)
                        VALUES (?, ?, ?, ?)
                        """,
                        (t_id, s_type, s_id, mode),
                    )

        # Ensure initial greet & resume drafts exist without touching already-sent materials
        greet_text = f"您好，我对贵司「{opp['title']}」很感兴趣，方便进一步沟通吗？"
        if self._material_personal_facts():
            existing_greet = self.conn.execute(
                "SELECT content_json FROM materials WHERE opp_id = ? AND kind = 'greet' ORDER BY version DESC LIMIT 1",
                (opp_id,),
            ).fetchone()
            if existing_greet:
                greet_text = jload(existing_greet["content_json"], {}).get("greeting", greet_text)
            else:
                greet_mat = self.generate_tailored_material(opp_id, kind="greet")
                greet_text = greet_mat["content"]["greeting"]

            existing_resume = self.conn.execute(
                "SELECT 1 FROM materials WHERE opp_id = ? AND kind = 'resume_bullets' LIMIT 1",
                (opp_id,),
            ).fetchone()
            if not existing_resume:
                self.generate_tailored_material(opp_id, kind="resume_bullets")

        # Enqueue greet in proactive_paced outbox (idempotent)
        self.enqueue_outbox(
            opp_id=opp_id,
            ticket_id=ticket_id,
            channel_lane="proactive_paced",
            action="greet",
            payload={"text": greet_text},
            idempotency_key=f"greet:{opp_id}",
        )
        return ticket_id

    # ------------------------------------------------------------------
    # Outbox Dual-Lane Queue, Quota, Pacing & Followup (Iron Laws 1, 2, 3, 4)
    # ------------------------------------------------------------------
    def enqueue_outbox(
        self,
        *,
        opp_id: str,
        ticket_id: str | None,
        channel_lane: str,
        action: str,
        payload: dict[str, Any],
        idempotency_key: str,
        scheduled_after: str | None = None,
    ) -> bool:
        """Insert an outbox command idempotently; duplicate idempotency_key is ignored."""
        now_iso = self.now_iso()
        with transaction(self.conn):
            cur = self.conn.execute(
                """
                INSERT OR IGNORE INTO outbox_queue (
                    outbox_id, opp_id, ticket_id, channel_lane, action, payload_json,
                    idempotency_key, status, scheduled_after, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    f"out_{uuid.uuid4().hex[:10]}",
                    opp_id,
                    ticket_id,
                    channel_lane,
                    action,
                    jdump(payload),
                    idempotency_key,
                    scheduled_after,
                    now_iso,
                ),
            )
            return cur.rowcount > 0

    def scan_read_followups(self) -> int:
        """Iron Law 3: Enqueue at most ONE followup for greeted + peer_read + reply_count=0 after 24h."""
        now = self.clock.now()
        rows = self.conn.execute(
            """
            SELECT o.*, org.name AS company_name
            FROM opportunities o JOIN organizations org ON org.org_id = o.org_id
            WHERE o.stage = 'greeted' AND o.peer_read = 1 AND o.reply_count = 0
              AND o.followup_count = 0 AND o.control = 'agent' AND o.greeted_at IS NOT NULL
            """
        ).fetchall()
        enqueued = 0
        for r in rows:
            greeted_dt = datetime.fromisoformat(r["greeted_at"]).astimezone(UTC8)
            if (now - greeted_dt).total_seconds() >= 86400:
                text = f"您好，看到消息已读，冒昧再跟进一下「{r['title']}」岗位，随时可发完整简历供您评估。"
                inserted = self.enqueue_outbox(
                    opp_id=r["opp_id"],
                    ticket_id=r["active_ticket_id"],
                    channel_lane="proactive_paced",
                    action="followup",
                    payload={"text": text},
                    idempotency_key=f"followup:{r['opp_id']}",
                )
                if inserted:
                    enqueued += 1
        return enqueued

    def _today_greet_count(self) -> int:
        today = self.today_utc8()
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM outbox_queue
            WHERE action = 'greet' AND status = 'executed'
              AND substr(executed_at, 1, 10) = ?
            """,
            (today,),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def _execute_item(self, item: sqlite3.Row) -> dict[str, Any]:
        now_iso = self.now_iso()
        opp = self.conn.execute(
            """
            SELECT o.*, c.channel_user_id
            FROM opportunities o LEFT JOIN contacts c ON c.contact_id = o.contact_id
            WHERE o.opp_id = ?
            """,
            (item["opp_id"],),
        ).fetchone()
        ticket = (
            self.conn.execute("SELECT status FROM tickets WHERE ticket_id = ?", (item["ticket_id"],)).fetchone()
            if item["ticket_id"]
            else None
        )

        # Iron Law 4: human control or cancelled ticket immediately blocks execution
        if opp["control"] == "human":
            with transaction(self.conn):
                self.conn.execute(
                    "UPDATE outbox_queue SET status = 'blocked', block_reason = 'control=human' WHERE outbox_id = ?",
                    (item["outbox_id"],),
                )
            return {"outbox_id": item["outbox_id"], "status": "blocked", "reason": "control=human"}

        if ticket and ticket["status"] == "cancelled":
            with transaction(self.conn):
                self.conn.execute(
                    "UPDATE outbox_queue SET status = 'blocked', block_reason = 'ticket=cancelled' WHERE outbox_id = ?",
                    (item["outbox_id"],),
                )
            return {"outbox_id": item["outbox_id"], "status": "blocked", "reason": "ticket=cancelled"}

        payload = jload(item["payload_json"], {})
        action = item["action"]
        ch_id = opp["channel_user_id"]

        if ((action == "greet" and (opp["stage"] != "queued" or not opp["stage_a_passed"] or opp["pool_bucket"] != "top150"))
                or (action == "followup" and (opp["stage"] != "greeted" or not opp["peer_read"]
                                               or opp["reply_count"] or opp["followup_count"]))):
            with transaction(self.conn):
                self.conn.execute("UPDATE outbox_queue SET status='blocked', block_reason='eligibility_changed' WHERE outbox_id=?",
                                  (item["outbox_id"],))
            return {"outbox_id": item["outbox_id"], "status": "blocked", "reason": "eligibility_changed"}

        if action == "greet":
            res = self.channel.send_greet(canonical_id=opp["canonical_id"], contact_channel_id=ch_id, text=payload["text"])
        elif action == "followup":
            res = self.channel.send_followup(canonical_id=opp["canonical_id"], contact_channel_id=ch_id, text=payload["text"])
        elif action == "chat":
            res = self.channel.send_chat(canonical_id=opp["canonical_id"], contact_channel_id=ch_id, text=payload["text"])
        elif action == "send_resume":
            res = self.channel.send_resume(
                canonical_id=opp["canonical_id"],
                contact_channel_id=ch_id,
                material_id=payload["material_id"],
                summary=payload.get("summary", ""),
            )
        else:
            raise ValueError(f"Unknown outbox action: {action}")

        if res.platform_limit_reached:
            with transaction(self.conn):
                set_runtime_state(self.conn, "platform_greet_paused_date", self.today_utc8(), now_iso)
            return {"outbox_id": item["outbox_id"], "status": "platform_limit_paused", "reason": res.error}

        if not res.ok:
            with transaction(self.conn):
                self.conn.execute(
                    "UPDATE outbox_queue SET status = 'failed', block_reason = ? WHERE outbox_id = ?",
                    (res.error, item["outbox_id"]),
                )
            return {"outbox_id": item["outbox_id"], "status": "failed", "reason": res.error}

        # Mark executed & record company timeline interaction
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE outbox_queue SET status = 'executed', executed_at = ? WHERE outbox_id = ?",
                (now_iso, item["outbox_id"]),
            )
            self.conn.execute(
                """
                INSERT INTO interactions (
                    interaction_id, opp_id, org_id, contact_id, direction, kind, content, source_ref, occurred_at
                ) VALUES (?, ?, ?, ?, 'out', ?, ?, ?, ?)
                """,
                (
                    f"int_{uuid.uuid4().hex[:10]}",
                    opp["opp_id"],
                    opp["org_id"],
                    opp["contact_id"],
                    action,
                    payload.get("text") or payload.get("summary") or "[发送简历]",
                    res.receipt,
                    now_iso,
                ),
            )
            if action == "greet":
                self.conn.execute(
                    "UPDATE opportunities SET stage = 'greeted', greeted_at = ?, updated_at = ? WHERE opp_id = ?",
                    (now_iso, now_iso, opp["opp_id"]),
                )
                if item["ticket_id"]:
                    self.conn.execute(
                        "UPDATE tickets SET status = 'waiting', waiting_on = 'hr_reply', updated_at = ? WHERE ticket_id = ?",
                        (now_iso, item["ticket_id"]),
                    )
            elif action == "followup":
                self.conn.execute(
                    "UPDATE opportunities SET stage = 'followed_up', followup_count = followup_count + 1, updated_at = ? WHERE opp_id = ?",
                    (now_iso, opp["opp_id"]),
                )
            elif action == "send_resume" and payload.get("material_id"):
                self.conn.execute(
                    "UPDATE materials SET status = 'sent', sent_at = ?, updated_at = ? WHERE material_id = ? AND status != 'sent'",
                    (now_iso, now_iso, payload["material_id"]),
                )

            if item["channel_lane"] == "proactive_paced":
                set_runtime_state(self.conn, "last_proactive_sent_at", now_iso, now_iso)
                next_gap = self.rng.randint(120, 180)
                set_runtime_state(self.conn, "next_proactive_gap_sec", str(next_gap), now_iso)

        return {"outbox_id": item["outbox_id"], "status": "executed", "action": action, "lane": item["channel_lane"]}

    def tick_outbox(self, *, daily_quota: int = 150) -> dict[str, Any]:
        """Process all eligible reactive_instant messages (24/7) and at most one proactive_paced message (09:00-18:00)."""
        now = self.clock.now().astimezone(UTC8)
        results: list[dict[str, Any]] = []

        # 1. Reactive Instant Lane: 24/7, NO 120-180s throttling!
        reactive_rows = self.conn.execute(
            """
            SELECT * FROM outbox_queue
            WHERE status = 'pending' AND channel_lane = 'reactive_instant'
            ORDER BY created_at ASC
            """
        ).fetchall()
        for item in reactive_rows:
            results.append(self._execute_item(item))

        # 2. Proactive Paced Lane (greet & followup): strictly 09:00-18:00 + 120-180s interval + daily quota
        proactive_status = "idle"
        in_work_hours = 9 <= now.hour < 18
        if not in_work_hours:
            proactive_status = "paused_outside_working_hours"
            return {"reactive_processed": len(reactive_rows), "proactive_status": proactive_status, "results": results}

        paused_date = get_runtime_state(self.conn, "platform_greet_paused_date")
        if paused_date == self.today_utc8():
            proactive_status = "platform_limit_paused"
            return {"reactive_processed": len(reactive_rows), "proactive_status": proactive_status, "results": results}

        last_sent_iso = get_runtime_state(self.conn, "last_proactive_sent_at")
        req_gap = int(get_runtime_state(self.conn, "next_proactive_gap_sec", "120") or "120")
        req_gap = max(120, req_gap)
        if last_sent_iso:
            elapsed = (now - datetime.fromisoformat(last_sent_iso).astimezone(UTC8)).total_seconds()
            if elapsed < req_gap:
                proactive_status = f"pacing_cooldown_remaining_{int(req_gap - elapsed)}s"
                return {"reactive_processed": len(reactive_rows), "proactive_status": proactive_status, "results": results}

        # Pick next pending proactive item (prioritize followups ready, then top150 greets)
        proactive_candidates = self.conn.execute(
            """
            SELECT q.* FROM outbox_queue q
            JOIN opportunities o ON o.opp_id = q.opp_id
            WHERE q.status = 'pending' AND q.channel_lane = 'proactive_paced'
            ORDER BY CASE q.action WHEN 'followup' THEN 0 ELSE 1 END, o.rank_score DESC, q.created_at ASC
            """
        ).fetchall()

        greet_count = self._today_greet_count()
        for item in proactive_candidates:
            if item["action"] == "greet" and greet_count >= daily_quota:
                proactive_status = "daily_quota_reached"
                continue
            exec_res = self._execute_item(item)
            results.append(exec_res)
            if exec_res["status"] == "blocked":
                continue
            proactive_status = exec_res["status"]
            break

        return {"reactive_processed": len(reactive_rows), "proactive_status": proactive_status, "results": results}

    # ------------------------------------------------------------------
    # Incoming HR Messages & Subscriptions (own / handback / Attention)
    # ------------------------------------------------------------------
    def handle_hr_event(
        self,
        *,
        canonical_id: str | None = None,
        contact_channel_id: str | None = None,
        message_text: str,
        dedup_key: str | None = None,
        local_only: bool = False,
        source_ref: str | None = None,
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        """Route HR text; inbox callers use local_only to record drafts without any channel action."""
        now_iso = self.now_iso()
        opp: sqlite3.Row | None = None
        if canonical_id:
            opp = self.conn.execute("SELECT * FROM opportunities WHERE canonical_id = ?", (canonical_id,)).fetchone()
        elif contact_channel_id:
            opp = self.conn.execute(
                """
                SELECT o.* FROM opportunities o
                JOIN contacts c ON c.contact_id = o.contact_id
                WHERE c.channel_user_id = ?
                ORDER BY o.updated_at DESC LIMIT 1
                """,
                (contact_channel_id,),
            ).fetchone()
        if not opp:
            raise KeyError("Cannot route HR event: matching opportunity not found")

        opp_id = opp["opp_id"]
        dk = dedup_key or f"hr_msg:{opp_id}:{uuid.uuid4().hex[:8]}"
        if self.conn.execute("SELECT 1 FROM events WHERE dedup_key = ?", (dk,)).fetchone():
            return {"status": "duplicate_ignored", "opp_id": opp_id}

        event_id = f"evt_{uuid.uuid4().hex[:12]}"
        with transaction(self.conn):
            self.conn.execute(
                """
                INSERT INTO events (event_id, event_type, subject_type, subject_id, payload_json, dedup_key, occurred_at)
                VALUES (?, 'HrMessageReceived', 'opportunity', ?, ?, ?, ?)
                """,
                (event_id, opp_id, jdump({"text": message_text, "source_ref": source_ref}), dk, occurred_at or now_iso),
            )
            self.conn.execute(
                """
                INSERT INTO interactions (
                    interaction_id, opp_id, org_id, contact_id, direction, kind, content, source_ref, occurred_at
                ) SELECT ?, ?, ?, ?, 'in', 'chat', ?, ?, ?
                WHERE NOT EXISTS (SELECT 1 FROM interactions WHERE source_ref = ?)
                """,
                (f"int_{uuid.uuid4().hex[:10]}", opp_id, opp["org_id"], opp["contact_id"], message_text,
                 source_ref or event_id, occurred_at or now_iso, source_ref or event_id),
            )
            self.conn.execute(
                "UPDATE opportunities SET reply_count = reply_count + 1, peer_read = 1, "
                "stage = CASE WHEN stage = 'closed' THEN stage ELSE 'chatting' END, updated_at = ? WHERE opp_id = ?",
                (now_iso, opp_id),
            )
            self.conn.execute(
                "UPDATE outbox_queue SET status='blocked', block_reason='hr_replied' "
                "WHERE opp_id=? AND status='pending' AND action IN ('greet','followup')", (opp_id,),
            )

        # Find own-subscribed ticket
        sub = self.conn.execute(
            """
            SELECT t.* FROM subscriptions s
            JOIN tickets t ON t.ticket_id = s.ticket_id
            WHERE s.subject_type = 'opportunity' AND s.subject_id = ? AND s.mode = 'own'
            LIMIT 1
            """,
            (opp_id,),
        ).fetchone()

        if sub and sub["status"] in ("cancelled", "failed"):
            # Cancelled ticket rule: write timeline only, NEVER revive or auto-reply!
            return {"status": "ignored_late_cancelled", "opp_id": opp_id, "ticket_id": sub["ticket_id"]}

        if opp["control"] == "human":
            return {"status": "recorded_human_control", "opp_id": opp_id}
        if opp["stage"] == "closed":
            return {"status": "recorded_closed", "opp_id": opp_id}

        ticket_id = sub["ticket_id"] if sub else opp["active_ticket_id"]
        # Commitments and unanswered fact questions use Attention in every autonomy mode.
        lowered = message_text.lower()
        is_scheduling_or_pay = any(kw in lowered for kw in INTERVIEW_OR_NEGOTIATION_KEYWORDS)
        reply_facts = self._routine_reply_facts(message_text)
        if is_scheduling_or_pay or reply_facts is None:
            att_id = f"att_{uuid.uuid4().hex[:10]}"
            with transaction(self.conn):
                self.conn.execute(
                    """
                    INSERT INTO attentions (
                        attention_id, ticket_id, opp_id, kind, title, question, options_json, basis_json, status, created_at
                    ) VALUES (?, ?, ?, 'need_decision', ?, ?, ?, ?, 'open', ?)
                    """,
                    (
                        att_id,
                        ticket_id,
                        opp_id,
                        f"HR 回复需确认：{opp['title']}",
                        f"对方发来：「{message_text}」。" + ("涉及约面或待遇，请确认回复口径。" if is_scheduling_or_pay
                                                                          else "缺少对应的本人事实，请补充回复内容。"),
                        jdump(["填写本地回复草稿", "我来接手聊天"]),
                        jdump({"event_id": event_id, "message": message_text}),
                        now_iso,
                    ),
                )
                if ticket_id:
                    self.conn.execute(
                        "UPDATE tickets SET status = 'waiting', waiting_on = 'user_decision', updated_at = ? WHERE ticket_id = ?",
                        (now_iso, ticket_id),
                    )
            return {"status": "attention_created", "attention_id": att_id, "opp_id": opp_id}

        reply_text = ("您好！" + "；".join(personal_fact_presentation(fact)["public_summary"].rstrip("。；")
                                        for fact in reply_facts) + "。"
                      if reply_facts else "您好，附上当前个人资料供您参考。")
        cited_ids = [fact["fact_id"] for fact in reply_facts]

        if local_only:
            material = self.generate_tailored_material(opp_id, kind="resume_bullets") if "简历" in message_text else None
            if material:
                cited_ids = list(dict.fromkeys(cited_ids + material["cited_fact_ids"]))
                if not reply_facts:
                    reply_text = "您好，已整理个人资料供您参考。"
            result = {"status": "draft_created", "opp_id": opp_id, "event_id": event_id,
                      "reply_text": reply_text, "cited_fact_ids": cited_ids, "local_only": True}
            if material:
                result["material_id"] = material["material_id"]
            with transaction(self.conn):
                self.conn.execute(
                    "INSERT INTO events(event_id,event_type,subject_type,subject_id,payload_json,dedup_key,occurred_at) "
                    "VALUES (?, 'HrReplyDrafted', 'opportunity', ?, ?, ?, ?)",
                    (f"evt_{uuid.uuid4().hex[:12]}", opp_id, jdump(result), f"hr_draft:{event_id}", now_iso),
                )
            return result

        self.enqueue_outbox(
            opp_id=opp_id,
            ticket_id=ticket_id,
            channel_lane="reactive_instant",
            action="chat",
            payload={"text": reply_text, "cited_fact_ids": cited_ids},
            idempotency_key=f"chat:{event_id}",
        )
        if "简历" in message_text:
            mat = self.generate_tailored_material(opp_id, kind="resume_bullets")
            self.enqueue_outbox(
                opp_id=opp_id,
                ticket_id=ticket_id,
                channel_lane="reactive_instant",
                action="send_resume",
                payload={"material_id": mat["material_id"], "summary": "定制简历要点已附送"},
                idempotency_key=f"resume:{event_id}",
            )

        tick_res = self.tick_outbox()
        return {"status": "replied_reactive", "opp_id": opp_id, "reply_text": reply_text, "tick": tick_res}

    # ------------------------------------------------------------------
    # Control, Attention Resolution, Forger Integration & Company Dossier
    # ------------------------------------------------------------------
    def cancel_ticket(self, ticket_id: str) -> None:
        now_iso = self.now_iso()
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE tickets SET status = 'cancelled', updated_at = ? WHERE ticket_id = ?",
                (now_iso, ticket_id),
            )
            self.conn.execute(
                "UPDATE outbox_queue SET status = 'blocked', block_reason = 'ticket=cancelled' WHERE ticket_id = ? AND status = 'pending'",
                (ticket_id,),
            )

    def set_human_control(self, opp_id: str, control: str) -> None:
        if control not in ("agent", "human"):
            raise ValueError("control must be agent or human")
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE opportunities SET control = ?, updated_at = ? WHERE opp_id = ?",
                (control, self.now_iso(), opp_id),
            )

    def resolve_attention(self, attention_id: str, answer_text: str) -> dict[str, Any]:
        att = self.conn.execute("SELECT * FROM attentions WHERE attention_id = ?", (attention_id,)).fetchone()
        if not att:
            raise KeyError(f"Attention not found: {attention_id}")
        now_iso = self.now_iso()
        with transaction(self.conn):
            self.conn.execute(
                """
                UPDATE attentions SET status = 'resolved', resolution_text = ?, resolved_at = ?
                WHERE attention_id = ?
                """,
                (answer_text, now_iso, attention_id),
            )
        if att["opp_id"]:
            self.enqueue_outbox(
                opp_id=att["opp_id"],
                ticket_id=att["ticket_id"],
                channel_lane="reactive_instant",
                action="chat",
                payload={"text": answer_text},
                idempotency_key=f"att_reply:{attention_id}",
            )
            tick = self.tick_outbox()
            return {"attention_id": attention_id, "status": "resolved", "tick": tick}
        return {"attention_id": attention_id, "status": "resolved"}

    def decide_gap(self, skill_key: str, decision: str) -> dict[str, Any]:
        res = decide_gap_card(
            self.conn,
            skill_key=skill_key,
            decision=decision,
            forge_dir=self.forge_dir,
            now_iso=self.now_iso(),
        )
        if decision == "abandoned":
            self.recompute_rankings()
        return res

    def confirm_gap(self, skill_key: str, *, daily_quota: int = 150) -> dict[str, Any]:
        return confirm_gap_mastered(
            self.conn,
            skill_key=skill_key,
            on_fact_changed=lambda fid: self.handle_fact_changed(fid, daily_quota=daily_quota),
            now_iso=self.now_iso(),
        )

    def get_company_dossier(self, org_id: str) -> dict[str, Any]:
        """Return full company history: org, contacts, opportunities, timeline, facts, materials."""
        org = self.conn.execute("SELECT * FROM organizations WHERE org_id = ?", (org_id,)).fetchone()
        if not org:
            raise KeyError(f"Organization not found: {org_id}")
        contacts = [dict(r) for r in self.conn.execute("SELECT * FROM contacts WHERE org_id = ?", (org_id,)).fetchall()]
        opps = [dict(r) for r in self.conn.execute("SELECT * FROM opportunities WHERE org_id = ? ORDER BY updated_at DESC", (org_id,)).fetchall()]
        interactions = [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM interactions WHERE org_id = ? ORDER BY occurred_at ASC", (org_id,)
            ).fetchall()
        ]
        org_facts = [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM facts WHERE subject_type = 'organization' AND subject_id = ? ORDER BY created_at ASC",
                (org_id,),
            ).fetchall()
        ]
        opp_ids = [o["opp_id"] for o in opps]
        materials: list[dict[str, Any]] = []
        if opp_ids:
            ph = ",".join("?" for _ in opp_ids)
            materials = [
                dict(r)
                for r in self.conn.execute(
                    f"SELECT * FROM materials WHERE opp_id IN ({ph}) ORDER BY updated_at ASC", tuple(opp_ids)
                ).fetchall()
            ]
        return {
            "organization": dict(org),
            "contacts": contacts,
            "opportunities": opps,
            "interactions": interactions,
            "facts": org_facts,
            "materials": materials,
        }
