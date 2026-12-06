"""Read-only demo projections and the explicit local fact-change demonstration."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from zhihang.db import get_runtime_state, jdump, jload, set_runtime_state, transaction
from zhihang.engine import ZhihangEngine, personal_fact_presentation
from zhihang.retrieval import ensure_retrieval_schema, execute_readonly_sql, search_jobs, verify_citation

from .seed_demo_db import DEMO_MARKER, hr_snapshot, verify_sent_immutable


class SearchDemoRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=80)
    mode: Literal["hybrid", "fts_only"] = "hybrid"
    limit: int = Field(default=10, ge=1, le=50)
    compare: bool = False


class SqlDemoRequest(BaseModel):
    sql: str = Field(..., min_length=1, max_length=2000)
    max_rows: int = Field(default=200, ge=1, le=200)


def install_demo_routes(app: FastAPI, engine: ZhihangEngine, db_path: Path) -> None:
    conn = engine.conn
    ensure_retrieval_schema(conn)

    def manifest() -> dict[str, Any]:
        return jload(get_runtime_state(conn, DEMO_MARKER), {})

    def materials(opp_id: str) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM materials WHERE opp_id=? ORDER BY kind,version", (opp_id,)).fetchall()
        return [{**dict(row), "content": jload(row["content_json"], {}),
                 "cited_fact_ids": jload(row["cited_fact_ids_json"], [])} for row in rows]

    @app.get("/demo.js", include_in_schema=False)
    def demo_script():
        return FileResponse(Path(__file__).with_name("demo.js"), media_type="text/javascript")

    @app.get("/demo.css", include_in_schema=False)
    def demo_style():
        return FileResponse(Path(__file__).with_name("demo.css"), media_type="text/css")

    @app.get("/api/demo/scenarios/{scenario}")
    def scenario_snapshot(scenario: str):
        try:
            return hr_snapshot(scenario)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/demo/state")
    def demo_state():
        meta = manifest()
        opportunities = []
        for row in conn.execute("""SELECT o.*, org.name company_name,org.founded_date,org.registered_capital_wan
                                   FROM opportunities o JOIN organizations org USING(org_id)
                                   ORDER BY o.rank_score DESC,o.canonical_id"""):
            opportunities.append({**dict(row), "breakdown": jload(row["score_breakdown_json"], {}),
                                  "risk_flags": jload(row["risk_flags_json"], []),
                                  "missing_skills": jload(row["gap_tags_json"], [])})
        facts = [{**dict(row), **personal_fact_presentation(row), "skills": jload(row["skills_json"], [])}
                 for row in conn.execute("SELECT * FROM facts ORDER BY created_at,rowid")]
        replies = [{**dict(row), "payload": jload(row["payload_json"], {})}
                   for row in conn.execute("SELECT * FROM events WHERE event_type='HrReplyDrafted' ORDER BY rowid")]
        events = [{**dict(row), "payload": jload(row["payload_json"], {})}
                  for row in conn.execute("SELECT * FROM events ORDER BY rowid DESC LIMIT 30")]
        sent = dict(conn.execute("SELECT * FROM materials WHERE material_id=?", (meta["sent_material_id"],)).fetchone())
        return {
            "synthetic": True, "local_only": True, "now": engine.now_iso(),
            "db_path": db_path.relative_to(Path(__file__).resolve().parents[1]).as_posix(), "manifest": meta, "opportunities": opportunities,
            "facts": facts, "materials": materials(meta["main_opp_id"]), "reply_drafts": replies,
            "events": events, "sent_unchanged": sent == meta["sent_baseline"],
            "last_fact_change": jload(get_runtime_state(conn, "demo_last_fact_change"), None),
            "interactions": [dict(row) for row in conn.execute("SELECT * FROM interactions ORDER BY occurred_at,rowid")],
            "counts": {"opportunities": len(opportunities),
                       "top": sum(o["pool_bucket"] == "top150" for o in opportunities),
                       "gap": sum(o["pool_bucket"] == "gap_pool" for o in opportunities),
                       "reply_drafts": len(replies),
                       "open_attentions": conn.execute("SELECT COUNT(*) FROM attentions WHERE status='open'").fetchone()[0],
                       "platform_sends": conn.execute("SELECT COUNT(*) FROM interactions WHERE direction='out'").fetchone()[0]},
        }

    @app.post("/api/demo/fact-change")
    def change_project_fact():
        meta = manifest()
        previous = jload(get_runtime_state(conn, "demo_last_fact_change"), None)
        if previous:
            return {**previous, "already_applied": True}
        before = materials(meta["main_opp_id"])
        result = engine.update_personal_fact(
            meta["project_fact_id"],
            new_value="在合成岗位助手项目中实现 Python、FastAPI、SQL、LangGraph 与 RAG；增加了收件去重和事实引用校验。实现过程使用 AI 辅助。",
        )
        after = materials(meta["main_opp_id"])
        sent = dict(conn.execute("SELECT * FROM materials WHERE material_id=?", (meta["sent_material_id"],)).fetchone())
        if sent != meta["sent_baseline"]:
            raise AssertionError("修改事实后已发材料发生变化")
        proof = verify_sent_immutable(conn, meta["sent_material_id"])
        versions_before = {row["material_id"]: row for row in before}
        changes = [{"material_id": row["material_id"], "kind": row["kind"],
                    "before_version": versions_before[row["material_id"]]["version"],
                    "after_version": row["version"], "status": row["status"],
                    "content_changed": row["content_json"] != versions_before[row["material_id"]]["content_json"]}
                   for row in after if row["material_id"] in versions_before]
        response = {**result, "already_applied": False, "sent_unchanged": True,
                    "immutability_proof": proof, "material_changes": changes,
                    "draft_transition": ["draft", "stale", "draft"], "local_only": True}
        with transaction(conn):
            set_runtime_state(conn, "demo_last_fact_change", jdump(response), engine.now_iso())
        return response

    @app.post("/api/demo/search")
    def demo_search(body: SearchDemoRequest):
        result = search_jobs(conn, body.query, mode=body.mode, limit=body.limit)
        if body.compare:
            other_mode: Literal["hybrid", "fts_only"] = "fts_only" if body.mode == "hybrid" else "hybrid"
            result["comparison"] = search_jobs(conn, body.query, mode=other_mode, limit=body.limit)
        tamper_probe = None
        if result["hits"]:
            first = result["hits"][0]
            row = conn.execute(
                "SELECT title, job_description FROM opportunities WHERE opp_id=?",
                (first["opp_id"],),
            ).fetchone()
            if row is not None:
                source = row["job_description"] if first["anchor_field"] == "job_description" else row["title"]
                bad = verify_citation(source, first["start_offset"], first["end_offset"], "0" * 64)
                tamper_probe = {"rejected": not bad["verified"], "reason": bad["reason"]}
        result["tamper_check"] = tamper_probe
        return result

    @app.post("/api/demo/sql")
    def demo_sql(body: SqlDemoRequest):
        return execute_readonly_sql(conn, body.sql, max_rows=body.max_rows)
