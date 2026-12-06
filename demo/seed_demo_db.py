"""Build an isolated synthetic database using the real scoring and material engine."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from zhihang.adapters import FakeMessageChannel, FakeClock
from zhihang.db import init_db, jdump, jload, set_runtime_state, transaction
from zhihang.engine import ZhihangEngine
from zhihang.retrieval import ensure_retrieval_schema

DEFAULT_DEMO_DB = PROJECT_ROOT / "runtime" / "demo.sqlite3"
DEMO_TIME = "2026-12-12T20:30:00+08:00"
DEMO_MARKER = "zhihang_interview_demo_v1"
DEMO_ACCOUNT = "demo-account"
DEMO_CONVERSATION = "demo-conversation"
PROJECT_FACT = "demo-fact-project"
MAIN_CANONICAL_ID = "demo:top-agent"


def validate_demo_path(db_path: Path | str) -> Path:
    """Reject production paths and aliases before opening or creating any database."""
    path = Path(db_path).resolve()
    runtime = PROJECT_ROOT / "runtime"
    if runtime.is_symlink() or runtime.resolve() != runtime or path == runtime or runtime not in path.parents:
        raise ValueError("演示数据库必须位于仓库 runtime/ 内")
    if path.exists() and path.stat().st_nlink > 1:
        raise ValueError("演示数据库不能使用硬链接")
    return path


def read_demo_manifest(db_path: Path | str) -> dict[str, Any]:
    """Read and validate the marker without initializing or modifying an existing file."""
    path = validate_demo_path(db_path)
    if not path.is_file():
        raise ValueError("请先用 seed_demo_db 创建隔离演示库")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            row = conn.execute("SELECT value FROM runtime_state WHERE key=?", (DEMO_MARKER,)).fetchone()
            manifest = jload(row[0], {}) if row else {}
    except (sqlite3.DatabaseError, ValueError) as exc:
        raise ValueError("文件不是已标记的职航演示库，拒绝打开或覆盖") from exc
    if manifest.get("marker") != DEMO_MARKER or manifest.get("synthetic") is not True:
        raise ValueError("文件不是已标记的职航演示库，拒绝打开或覆盖")
    return manifest


def verify_sent_immutable(conn: sqlite3.Connection, material_id: str) -> dict[str, Any]:
    """Attempt protected changes under savepoints; require the actual SQLite trigger."""
    row = conn.execute("SELECT * FROM materials WHERE material_id=?", (material_id,)).fetchone()
    if row is None or row["status"] != "sent":
        raise ValueError("演示不可变性检查需要已发材料")
    before = dict(row)
    blocked = []
    for column, value in (("content_json", '{"demo_probe":true}'),
                          ("cited_fact_ids_json", '[]'), ("status", "draft")):
        conn.execute("SAVEPOINT demo_immutability")
        try:
            conn.execute(f"UPDATE materials SET {column}=? WHERE material_id=?", (value, material_id))
        except sqlite3.IntegrityError as exc:
            if "sent material is immutable" not in str(exc):
                raise
            blocked.append(column)
        else:
            raise AssertionError(f"SQLite 触发器未拒绝修改 {column}")
        finally:
            conn.execute("ROLLBACK TO demo_immutability")
            conn.execute("RELEASE demo_immutability")
    after = dict(conn.execute("SELECT * FROM materials WHERE material_id=?", (material_id,)).fetchone())
    if before != after:
        raise AssertionError("已发材料发生变化")
    return {"material_id": material_id, "trigger": "trg_materials_immutable_sent",
            "blocked_fields": blocked, "unchanged": True}


def synthetic_jobs() -> list[dict[str, Any]]:
    """Keep >150 fully matched jobs so genuine missing-skill jobs enter Gap Pool."""
    labels = {
        "employment": "fulltime", "labor_relation": "direct", "onsite_requirement": "not_required",
        "schedule": "two_days_off", "overtime": "minimal", "fresh_grad": "accept",
        "grad_year": "2026", "education": "bachelor", "school": "unstated",
        "role": "ai_app", "primary": "development", "stage": "building",
    }

    def job(key: str, company: str, **changes: Any) -> dict[str, Any]:
        return {
            "canonical_id": f"demo:{key}", "company_name": company + "（虚构）",
            "title": "AI Agent 应用开发工程师", "city": "杭州", "salary_text": "12–18K · 双休",
            "salary_min_k": 12.0, "salary_max_k": 18.0, "experience": "经验不限",
            "recruiter_name": "林女士（演示）", "recruiter_channel_id": f"demo-hr-{key}",
            "recruiter_active_days": 0, "status": "open", "founded_date": "2018-05-01",
            "registered_capital_wan": 500.0, "company_size": "100–499人",
            "job_description": "面向2026届：使用 Python、FastAPI、SQL 和 LangGraph 构建 Agent 与 RAG 应用，双休。",
            "p9_labels": dict(labels), **changes,
        }

    jobs = [job("top-agent", "示例星舟科技",
                job_description="面向2026届：使用 Python、FastAPI、SQL 和 LangGraph 构建 Agent 与 RAG 应用，保障队列幂等与可观测性，双休。"),
            job("top-audit", "示例澄川数智", title="RAG 企业知识库开发工程师", city="深圳",
                job_description="面向2026届：使用 Python、FastAPI、SQL 和 LangGraph 构建企业知识库 RAG 与轻量化微调评测，保障接口幂等，双休。")]
    cities = ("杭州", "杭州", "上海", "深圳", "杭州")
    jobs.extend(job(f"zz-matched-{i:03}", f"示例企业{i:03}", city=cities[i % len(cities)]) for i in range(150))
    jobs.extend([
        job("risk-workshop", "示例小微工作室", founded_date="2026-06-01", registered_capital_wan=50.0),
        job("risk-messy", "示例多职科技", p9_labels={**labels, "stage": "unstated"},
            job_description="使用 Python、FastAPI、SQL、LangGraph 开发 Agent 与 RAG，同时负责前端、后端、产品经理与新媒体运营。"),
        job("gap-cuda", "示例算力研究", title="C++ / CUDA 推理算子工程师", city="北京",
            job_description="C++、CUDA 内核、TensorRT 算子优化与模型微调推理加速，欢迎2026届，双休。",
            p9_labels={**labels, "role": "algorithm"}),
    ])
    for key, company, city in (("knowledge", "示例知序科技", "上海"),
                               ("search", "示例云帆检索", "北京"),
                               ("service", "示例青禾服务", "深圳")):
        jobs.append(job("gap-rerank-" + key, company, title="RAG / Rerank 应用工程师", city=city,
                        job_description="使用 Python、RAG、Agent 与 Rerank 语义重排优化知识检索，双休。"))
    return jobs


def hr_snapshot(scenario: str) -> dict[str, Any]:
    """Stable message IDs deliberately exercise the real inbox import deduplication."""
    messages = {"arrival": "你好，请问什么时候可以到岗？", "interview": "周一下午三点方便面试吗？"}
    if scenario not in messages:
        raise ValueError("未知演示场景")
    return {
        "peer": {"account_id": DEMO_ACCOUNT, "channel_user_id": "demo-hr-top-agent",
                 "company": "示例星舟科技（虚构）", "contact": "林女士（演示）",
                 "canonical_id": MAIN_CANONICAL_ID, "title": "AI Agent 应用开发工程师"},
        "messages": [{"id": "demo-" + scenario, "direction": "in", "text": messages[scenario],
                      "occurred_at": DEMO_TIME}],
    }


def seed_demo_db(db_path: Path | str = DEFAULT_DEMO_DB, *, reset: bool = False) -> dict[str, Any]:
    """Create a new isolated demo, or retain a recognized demo; unknown files always fail."""
    path = validate_demo_path(db_path)
    if path.exists():
        manifest = read_demo_manifest(path)
        if not reset:
            return {**manifest, "db_path": path.relative_to(PROJECT_ROOT).as_posix(), "reused": True}
        # Explicit reset is limited to this already-identified synthetic database and its sidecars.
        for suffix in ("-wal", "-shm", "-journal", ""):
            target = Path(str(path) + suffix)
            if target.is_symlink() or target.resolve().parent != path.parent:
                raise ValueError("演示库附属文件路径异常，拒绝重置")
        for suffix in ("-wal", "-shm", "-journal", ""):
            Path(str(path) + suffix).unlink(missing_ok=True)
    elif any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise FileExistsError("隔离路径存在未知 SQLite 附属文件，拒绝覆盖")

    conn = init_db(path)
    clock = FakeClock(DEMO_TIME)
    channel = FakeMessageChannel(clock)
    engine = ZhihangEngine(conn, clock=clock, channel=channel, forge_dir=path.parent / "forged")
    try:
        engine.add_personal_fact(fact_id=PROJECT_FACT, predicate="项目贡献：岗位助手",
            value="在合成求职项目中实现 Python、FastAPI、SQL 存储、LangGraph 编排与 RAG 检索。内部掌握度备注：高度依赖 AI，底层原理不熟，需补熟。",
            skills=["Python", "FastAPI", "SQL", "HTTP/API", "Agent", "LangGraph", "RAG"],
            source_ref="demo:synthetic-project")
        engine.add_personal_fact(fact_id="demo-fact-education", predicate="教育背景",
            value="示例大学计算机本科（合成人物）", source_ref="demo:synthetic-person")
        engine.add_personal_fact(fact_id="demo-fact-graduation", predicate="毕业状态",
            value="2026届本科毕业生", source_ref="demo:synthetic-person")
        engine.add_personal_fact(fact_id="demo-fact-arrival", predicate="到岗时间",
            value="可以在收到录用通知后两周内到岗", source_ref="demo:synthetic-person")
        ranking = engine.ingest_and_rank_jobs(synthetic_jobs())
        ensure_retrieval_schema(conn, rebuild=True)
        opp_id = conn.execute("SELECT opp_id FROM opportunities WHERE canonical_id=?", (MAIN_CANONICAL_ID,)).fetchone()[0]
        sent = engine.generate_tailored_material(opp_id, kind="resume_bullets")
        engine.mark_material_sent(sent["material_id"])
        draft = engine.generate_tailored_material(opp_id, kind="resume_bullets")
        proof = verify_sent_immutable(conn, sent["material_id"])
        sent_row = dict(conn.execute("SELECT * FROM materials WHERE material_id=?", (sent["material_id"],)).fetchone())
        manifest = {
            "marker": DEMO_MARKER, "synthetic": True, "demo_time": DEMO_TIME,
            "main_opp_id": opp_id, "main_canonical_id": MAIN_CANONICAL_ID,
            "conversation_id": DEMO_CONVERSATION, "project_fact_id": PROJECT_FACT,
            "sent_material_id": sent["material_id"], "draft_material_id": draft["material_id"],
            "sent_baseline": sent_row, "immutability_proof": proof, "initial_ranking": ranking,
            "featured_canonical_ids": [MAIN_CANONICAL_ID, "demo:top-audit", "demo:risk-workshop", "demo:risk-messy"],
        }
        with transaction(conn):
            conn.execute("""INSERT INTO conversations(conversation_id,account_id,channel_user_id,company,contact,
                          title,canonical_id,opp_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                         (DEMO_CONVERSATION, DEMO_ACCOUNT, "demo-hr-top-agent", "示例星舟科技（虚构）",
                          "林女士（演示）", "AI Agent 应用开发工程师", MAIN_CANONICAL_ID, opp_id, DEMO_TIME, DEMO_TIME))
            set_runtime_state(conn, DEMO_MARKER, jdump(manifest), DEMO_TIME)
        if channel.sent_log:
            raise AssertionError("演示初始化不应调用任何发送通道")
        return {**manifest, "db_path": path.relative_to(PROJECT_ROOT).as_posix(), "reused": False}
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="创建全合成、隔离的职航演示库")
    parser.add_argument("--reset", action="store_true", help="只重置已标记的演示库，请先停止演示服务")
    args = parser.parse_args()
    result = seed_demo_db(reset=args.reset)
    print(("保留已有演示库：" if result["reused"] else "已创建演示库：") + result["db_path"])
