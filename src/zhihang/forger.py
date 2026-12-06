"""Aggregate synthetic skill gaps and record decisions; experiment execution is not implemented."""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from typing import Any, Callable

from .db import jdump, jload, transaction

def _default_catalog_entry(skill_key: str) -> dict[str, Any]:
    return {
        "display_name": skill_key,
        "tier": "T2",
        "forge_level": "待设计并验收的技能实验",
        "intuition_plain": f"围绕 {skill_key} 建立小型可复现的工程实验。",
        "pain_point": "岗位要求与已有可验证事实之间存在缺口。",
        "typical_scenario": "用固定输入、参考输出和检查命令验证技能。",
        "action_plan": ["定义问题与验收输入", "运行实验并保存结果", "本人复核后登记证据"],
        "ai_cost_text": "待设计实验后估算",
        "user_cost_text": "待本人评估",
        "energy_level": "待评估",
    }


SKILL_CATALOG: dict[str, dict[str, Any]] = {
    "Rerank": {
        **_default_catalog_entry("Rerank"),
        "display_name": "Rerank 语义重排",
        "tier": "T1",
        "intuition_plain": "对初步检索得到的候选文本再次打分，检查相关条款是否更靠前。",
        "typical_scenario": "知识库问答中的候选条款排序。",
        "action_plan": ["人工标注一组查询与相关条款", "比较关键词检索与重排结果", "记录命中数、样本量与耗时"],
        "energy_level": "需先评估实验规模",
    },
    "C++/CUDA": {
        **_default_catalog_entry("C++/CUDA"),
        "display_name": "C++ / CUDA 算子开发",
        "tier": "T3",
        "intuition_plain": "需要 C++、GPU 编程与硬件实验；示例人物尚无相关证据。",
        "typical_scenario": "GPU 内核与推理算子验证。",
        "action_plan": ["核对硬件、知识与时间条件", "决定是否投入，或暂存该方向"],
        "energy_level": "跨栈投入",
    },
}


def refresh_gap_cards(conn: sqlite3.Connection, *, now_iso: str) -> list[dict[str, Any]]:
    """Aggregate gap_pool opportunities by missing skill and refresh Gap Intuition & ROI Cards."""
    rows = conn.execute(
        """
        SELECT o.opp_id, o.canonical_id, o.title, o.salary_text, o.rank_score,
               o.gap_tags_json, o.pool_bucket, org.name AS company_name
        FROM opportunities o
        JOIN organizations org ON org.org_id = o.org_id
        WHERE o.stage_a_passed = 1 AND o.pool_bucket = 'gap_pool'
        ORDER BY o.rank_score DESC
        """
    ).fetchall()

    by_skill: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        missing = jload(r["gap_tags_json"], [])
        for sk in missing:
            by_skill.setdefault(sk, []).append({
                "opp_id": r["opp_id"],
                "canonical_id": r["canonical_id"],
                "company_name": r["company_name"],
                "title": r["title"],
                "salary_text": r["salary_text"],
                "rank_score": r["rank_score"],
            })

    cards: list[dict[str, Any]] = []
    with transaction(conn):
        for sk, previews in by_skill.items():
            meta = SKILL_CATALOG.get(sk) or _default_catalog_entry(sk)
            existing = conn.execute("SELECT card_id, decision, forged_artifact_path, digestion_pack_json FROM gap_cards WHERE skill_key = ?", (sk,)).fetchone()
            card_id = existing["card_id"] if existing else f"gap_{uuid.uuid4().hex[:10]}"
            decision = existing["decision"] if existing else "pending"
            conn.execute(
                """
                INSERT INTO gap_cards (
                    card_id, skill_key, display_name, tier, intuition_plain, pain_point,
                    typical_scenario, gap_summary, action_plan_json, ai_cost_text,
                    user_cost_text, energy_level, unlock_count, unlock_preview_json,
                    decision, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(skill_key) DO UPDATE SET
                    display_name = excluded.display_name,
                    tier = excluded.tier,
                    intuition_plain = excluded.intuition_plain,
                    pain_point = excluded.pain_point,
                    typical_scenario = excluded.typical_scenario,
                    gap_summary = excluded.gap_summary,
                    action_plan_json = excluded.action_plan_json,
                    ai_cost_text = excluded.ai_cost_text,
                    user_cost_text = excluded.user_cost_text,
                    energy_level = excluded.energy_level,
                    unlock_count = excluded.unlock_count,
                    unlock_preview_json = excluded.unlock_preview_json,
                    updated_at = excluded.updated_at
                """,
                (
                    card_id,
                    sk,
                    meta["display_name"],
                    meta["tier"],
                    meta["intuition_plain"],
                    meta["pain_point"],
                    meta["typical_scenario"],
                    f"当前个人事实库缺少「{sk}」可验证实操证据（{meta['forge_level']}）",
                    jdump(meta["action_plan"]),
                    meta["ai_cost_text"],
                    meta["user_cost_text"],
                    meta["energy_level"],
                    len(previews),
                    jdump(previews[:10]),
                    decision,
                    now_iso,
                ),
            )
            cards.append({
                "card_id": card_id,
                "skill_key": sk,
                "display_name": meta["display_name"],
                "tier": meta["tier"],
                "intuition_plain": meta["intuition_plain"],
                "pain_point": meta["pain_point"],
                "typical_scenario": meta["typical_scenario"],
                "action_plan": meta["action_plan"],
                "ai_cost_text": meta["ai_cost_text"],
                "user_cost_text": meta["user_cost_text"],
                "energy_level": meta["energy_level"],
                "unlock_count": len(previews),
                "unlock_preview": previews[:5],
                "decision": decision,
            })
    return sorted(cards, key=lambda c: (0 if c["tier"] == "T1" else 1 if c["tier"] == "T2" else 2, -c["unlock_count"]))


def decide_gap_card(
    conn: sqlite3.Connection,
    *,
    skill_key: str,
    decision: str,
    forge_dir: Path,
    now_iso: str,
) -> dict[str, Any]:
    """Execute user's 3-choice decision gate (approved / parked / abandoned) on a gap card."""
    if decision not in ("approved", "parked", "abandoned"):
        raise ValueError(f"Unsupported decision: {decision}")

    card = conn.execute("SELECT * FROM gap_cards WHERE skill_key = ?", (skill_key,)).fetchone()
    if not card:
        raise KeyError(f"Gap card not found for skill_key={skill_key}")

    if decision in ("abandoned", "parked"):
        with transaction(conn):
            conn.execute(
                "UPDATE gap_cards SET decision = ?, updated_at = ? WHERE skill_key = ?",
                (decision, now_iso, skill_key),
            )
            conn.execute(
                """
                INSERT INTO events (event_id, event_type, subject_type, subject_id, payload_json, dedup_key, occurred_at)
                VALUES (?, 'GapCardDecision', 'gap_card', ?, ?, ?, ?)
                """,
                (
                    f"evt_{uuid.uuid4().hex[:12]}",
                    skill_key,
                    jdump({"decision": decision}),
                    f"gap_dec:{skill_key}:{decision}:{now_iso}",
                    now_iso,
                ),
            )
        return {
            "skill_key": skill_key,
            "decision": decision,
            "artifact_generated": False,
            "message": "已战略放弃该方向，未生成任何代码；同类缺口不再打扰。" if decision == "abandoned" else "已暂存观望。",
        }

    # No skill-specific experiment generator is implemented yet.
    digestion_pack = {
        "skill_key": skill_key,
        "status": "not_implemented",
        "message": f"已批准补齐「{card['display_name']}」。该技能的实验生成与结果核验尚未实现，未生成代码或指标。",
    }

    with transaction(conn):
        conn.execute(
            """
            UPDATE gap_cards
            SET decision = 'approved',
                forged_artifact_path = NULL,
                digestion_pack_json = ?,
                updated_at = ?
            WHERE skill_key = ?
            """,
            (jdump(digestion_pack), now_iso, skill_key),
        )
    return {
        "skill_key": skill_key,
        "decision": "approved",
        "status": "not_implemented",
        "message": digestion_pack["message"],
        "artifact_generated": False,
        "artifact_path": None,
        "digestion_pack": digestion_pack,
        "facts_written": False,
    }


def confirm_gap_mastered(
    conn: sqlite3.Connection,
    *,
    skill_key: str,
    on_fact_changed: Callable[[str], dict[str, Any]],
    now_iso: str,
) -> dict[str, Any]:
    """Reject confirmation until a skill-specific experiment can be verified."""
    card = conn.execute("SELECT * FROM gap_cards WHERE skill_key = ?", (skill_key,)).fetchone()
    if not card:
        raise KeyError(f"Gap card not found: {skill_key}")
    if card["decision"] != "approved":
        raise ValueError("请先批准该技能的补齐计划。")
    artifact = card["forged_artifact_path"]
    if not artifact or not Path(artifact).is_file():
        raise ValueError("尚无该技能的实验产物，无法确认实验完成。")
    raise ValueError("该技能的实验结果核验尚未实现；文件存在或本人确认不会自动写为验证证据。")
