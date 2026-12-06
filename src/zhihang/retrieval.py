"""Hybrid FTS5 + short-term LIKE retrieval, offset-hash citation verification, and AST read-only SQL sandbox."""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

import sqlglot
from sqlglot import exp

ALLOWED_VIEWS = frozenset({"v_active_opportunities"})
MAX_SQL_ROWS = 200
_FORBIDDEN_AST = (
    exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter,
    exp.Command, exp.Pragma, exp.Attach, exp.Transaction, exp.Commit, exp.Rollback,
)
VIEW_SQL = """CREATE VIEW IF NOT EXISTS v_active_opportunities AS
SELECT o.opp_id, o.canonical_id, org.name AS company_name, o.title, o.city,
       o.salary_text, o.salary_min_k, o.salary_max_k, o.rank_score,
       o.pool_bucket, o.stage, o.job_description, o.updated_at
FROM opportunities o JOIN organizations org ON org.org_id = o.org_id
WHERE o.stage_a_passed = 1;"""
FTS_TABLE_SQL = """CREATE VIRTUAL TABLE IF NOT EXISTS opportunities_fts USING fts5(
    opp_id UNINDEXED, canonical_id UNINDEXED, title, job_description, tokenize = 'trigram'
);"""


def _is_query_only(conn: sqlite3.Connection) -> bool:
    row = conn.execute("PRAGMA query_only").fetchone()
    return bool(row and row[0])


def ensure_retrieval_schema(conn: sqlite3.Connection, *, rebuild: bool = False) -> int:
    """Create the read-only view and FTS5 trigram index, syncing rows when out of date."""
    if _is_query_only(conn):
        row = conn.execute("SELECT COUNT(*) FROM opportunities_fts").fetchone()
        return int(row[0]) if row else 0
    conn.execute(VIEW_SQL)
    conn.execute(FTS_TABLE_SQL)
    opp_count = int(conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0])
    fts_count = int(conn.execute("SELECT COUNT(*) FROM opportunities_fts").fetchone()[0])
    if rebuild or fts_count != opp_count:
        with conn:
            conn.execute("DELETE FROM opportunities_fts")
            conn.execute(
                "INSERT INTO opportunities_fts(opp_id, canonical_id, title, job_description) "
                "SELECT opp_id, canonical_id, title, job_description FROM opportunities"
            )
    return opp_count


def compute_citation_anchor(text: str, query: str, window: int = 120) -> dict[str, Any]:
    """Compute a deterministic slice anchor (start_offset, end_offset, text_sha256) around query."""
    if not text:
        return {"excerpt": "", "start_offset": 0, "end_offset": 0, "text_sha256": ""}
    q = query.strip()
    idx = text.casefold().find(q.casefold()) if q else -1
    if idx < 0:
        start, end = 0, min(len(text), window)
    else:
        start = max(0, idx - max(0, (window - len(q)) // 2))
        end = min(len(text), start + window)
        if end == len(text):
            start = max(0, end - window)
    excerpt = text[start:end]
    return {
        "excerpt": excerpt,
        "start_offset": start,
        "end_offset": end,
        "text_sha256": hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
    }


def verify_citation(text: str, start_offset: int, end_offset: int, expected_sha256: str) -> dict[str, Any]:
    """Verify an excerpt against original text offsets and SHA-256 digest; reject any tampering."""
    valid_ints = (isinstance(text, str)
                  and type(start_offset) is int and type(end_offset) is int)
    if not valid_ints or start_offset < 0 or end_offset > len(text) or start_offset >= end_offset:
        length = len(text) if isinstance(text, str) else 0
        return {"verified": False, "reason": f"偏移范围 [{start_offset}:{end_offset}] 超出正文长度 {length}",
                "excerpt": "", "actual_sha256": ""}
    excerpt = text[start_offset:end_offset]
    actual = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
    expected = (expected_sha256 or "").strip().lower()
    if len(expected) != 64 or not hmac.compare_digest(actual, expected):
        return {"verified": False, "reason": f"SHA-256 校验不匹配（期望 {expected[:12] or '空'}，实算 {actual[:12]}）",
                "excerpt": excerpt, "actual_sha256": actual}
    return {"verified": True, "reason": "ok", "excerpt": excerpt, "actual_sha256": actual}


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_jobs(conn: sqlite3.Connection, query: str, mode: Literal["hybrid", "fts_only"] = "hybrid", limit: int = 10) -> dict[str, Any]:
    """Search opportunities using FTS5 trigram, routing <3-char terms to parameterized LIKE in hybrid mode."""
    if mode not in ("hybrid", "fts_only"):
        raise ValueError(f"不支持的检索模式: {mode}")
    q_clean = (query or "").strip()
    safe_limit = max(1, min(int(limit), 50))
    started = time.perf_counter()
    ensure_retrieval_schema(conn)

    if not q_clean:
        return {"query": "", "mode": mode, "strategy": "fts5_trigram",
                "short_term_routed": False, "elapsed_ms": 0.0, "total_hits": 0, "hits": []}

    use_short_like = mode == "hybrid" and len(q_clean) < 3
    if use_short_like:
        pattern = f"%{_escape_like(q_clean)}%"
        rows = conn.execute(
            """SELECT o.opp_id, o.canonical_id, org.name AS company_name, o.title, o.city,
                      o.salary_text, o.rank_score, o.pool_bucket, o.job_description, 0.0 AS bm25_rank
               FROM opportunities o JOIN organizations org ON org.org_id = o.org_id
               WHERE o.title LIKE ? ESCAPE '\\' OR o.job_description LIKE ? ESCAPE '\\'
               ORDER BY o.rank_score DESC, o.canonical_id ASC LIMIT ?""",
            (pattern, pattern, safe_limit),
        ).fetchall()
        strategy = "like_short_term"
    else:
        fts_phrase = '"' + q_clean.replace('"', '""') + '"'
        rows = conn.execute(
            """SELECT o.opp_id, o.canonical_id, org.name AS company_name, o.title, o.city,
                      o.salary_text, o.rank_score, o.pool_bucket, o.job_description,
                      bm25(opportunities_fts) AS bm25_rank
               FROM opportunities_fts f
               JOIN opportunities o ON o.opp_id = f.opp_id
               JOIN organizations org ON org.org_id = o.org_id
               WHERE opportunities_fts MATCH ?
               ORDER BY bm25_rank ASC, o.rank_score DESC, o.canonical_id ASC LIMIT ?""",
            (fts_phrase, safe_limit),
        ).fetchall()
        strategy = "fts5_trigram"

    hits: list[dict[str, Any]] = []
    for row in rows:
        jd, title = row["job_description"] or "", row["title"] or ""
        anchor_field = "job_description" if (q_clean.casefold() in jd.casefold() or not title) else "title"
        source = jd if anchor_field == "job_description" else title
        anchor = compute_citation_anchor(source, q_clean)
        check = verify_citation(source, anchor["start_offset"], anchor["end_offset"], anchor["text_sha256"])
        hits.append({
            "opp_id": row["opp_id"], "canonical_id": row["canonical_id"],
            "company_name": row["company_name"], "title": title, "city": row["city"],
            "salary_text": row["salary_text"], "rank_score": row["rank_score"],
            "pool_bucket": row["pool_bucket"], "anchor_field": anchor_field,
            **anchor, "citation_verified": check["verified"],
            "bm25_score": round(abs(float(row["bm25_rank"])), 4),
        })

    return {
        "query": q_clean, "mode": mode, "strategy": strategy,
        "short_term_routed": use_short_like,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
        "total_hits": len(hits), "hits": hits,
    }


def _blocked_sql(category: str, reason: str, started: float) -> dict[str, Any]:
    return {
        "allowed": False, "status": "blocked", "block_category": category,
        "blocked_reason": reason, "rewritten_sql": None, "limit_clamped": False,
        "columns": [], "rows": [], "row_count": 0,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
    }


def _validate_and_clamp_sql(sql: str, max_rows: int) -> tuple[str | None, bool, tuple[str, str] | None]:
    raw = (sql or "").strip()
    if not raw:
        return None, False, ("syntax_error", "SQL 查询不能为空")
    try:
        statements = [stmt for stmt in sqlglot.parse(raw, read="sqlite") if stmt is not None]
    except Exception as exc:
        return None, False, ("syntax_error", f"SQL 语法解析失败：{exc}")
    if len(statements) != 1:
        return None, False, ("multi_statement", f"AST 沙箱仅允许单条 SQL 语句（检测到 {len(statements)} 条）")

    ast = statements[0]
    if not isinstance(ast, exp.Select):
        return None, False, ("non_select", f"AST 仅允许只读 SELECT 查询，已拦截 {type(ast).__name__} 语句")
    for forbidden in _FORBIDDEN_AST:
        if ast.find(forbidden) is not None:
            return None, False, ("non_select", f"AST 检测到禁止的 {forbidden.__name__} 节点，已拦截")
    for fn in ast.find_all(exp.Anonymous):
        fname = (fn.name or "").lower()
        if fname.startswith("pragma_") or fname == "load_extension":
            return None, False, ("table_not_allowed", f"AST 禁止调用敏感函数 '{fn.name}'")

    ctes = {
        cte.alias_or_name.lower()
        for with_expr in ast.find_all(exp.With)
        for cte in with_expr.expressions
        if cte.alias_or_name
    }
    for table in ast.find_all(exp.Table):
        t_name = (table.name or "").lower()
        if table.db or not t_name or (t_name not in ctes and t_name not in ALLOWED_VIEWS):
            display = f"{table.db}.{table.name}" if table.db else (table.name or table.sql(dialect="sqlite"))
            allowed_list = ", ".join(sorted(ALLOWED_VIEWS))
            return None, False, ("table_not_allowed", f"白名单拦截：禁止访问表/视图 '{display}'，仅允许只读视图 {allowed_list}")

    limit_clamped = False
    outer_limit = ast.args.get("limit")
    if outer_limit is None:
        ast = ast.limit(max_rows)
    else:
        expr = outer_limit.expression
        val = int(expr.this) if (isinstance(expr, exp.Literal) and not expr.is_string and str(expr.this).isdigit()) else max_rows + 1
        if val > max_rows:
            outer_limit.set("expression", exp.Literal.number(max_rows))
            limit_clamped = True

    return ast.sql(dialect="sqlite"), limit_clamped, None


def _run_readonly_query(conn: sqlite3.Connection, sql: str) -> tuple[list[str], list[list[Any]]]:
    db_row = conn.execute("PRAGMA database_list").fetchone()
    db_file = db_row[2] if db_row and len(db_row) > 2 else ""
    if db_file and not conn.in_transaction:
        uri = Path(db_file).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as ro_conn:
            ro_conn.execute("PRAGMA query_only = ON;")
            cur = ro_conn.execute(sql)
            return ([d[0] for d in cur.description] if cur.description else []), [list(r) for r in cur.fetchall()]

    was_ro = _is_query_only(conn)
    if not was_ro:
        conn.execute("PRAGMA query_only = ON;")
    try:
        cur = conn.execute(sql)
        return ([d[0] for d in cur.description] if cur.description else []), [list(r) for r in cur.fetchall()]
    finally:
        if not was_ro:
            conn.execute("PRAGMA query_only = OFF;")


def execute_readonly_sql(conn: sqlite3.Connection, sql: str, max_rows: int = MAX_SQL_ROWS) -> dict[str, Any]:
    """Validate SQL via sqlglot AST whitelist, clamp LIMIT <= 200, and execute in read-only mode."""
    started = time.perf_counter()
    ensure_retrieval_schema(conn)
    effective_max = max(1, min(int(max_rows), MAX_SQL_ROWS))
    rewritten, clamped, error = _validate_and_clamp_sql(sql, effective_max)
    if error is not None or rewritten is None:
        return _blocked_sql(*(error or ("syntax_error", "SQL 校验失败")), started)
    try:
        cols, rows = _run_readonly_query(conn, rewritten)
    except sqlite3.Error as exc:
        return _blocked_sql("execution_error", f"只读查询执行失败：{exc}", started)
    return {
        "allowed": True, "status": "executed", "block_category": None, "blocked_reason": None,
        "rewritten_sql": rewritten, "limit_clamped": clamped,
        "columns": cols, "rows": rows, "row_count": len(rows),
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
    }
