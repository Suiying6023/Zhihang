"""Offline tests for hybrid FTS5 + short-term LIKE retrieval, citation hashing, and AST SQL sandbox."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from fastapi.testclient import TestClient
from demo.seed_demo_db import DEMO_TIME, seed_demo_db
from zhihang.adapters import FakeClock
from zhihang.retrieval import execute_readonly_sql, search_jobs, verify_citation
from zhihang.web import create_app


class RetrievalAndSandboxTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "runtime").mkdir(exist_ok=True)
        self.folder = TemporaryDirectory(prefix="retrieval-", dir=ROOT / "runtime")
        self.path = Path(self.folder.name) / "demo.sqlite3"
        seed_demo_db(self.path)
        self.app = create_app(self.path, clock=FakeClock(DEMO_TIME))
        self.client = TestClient(
            self.app,
            base_url="http://127.0.0.1:8781",
            client=("127.0.0.1", 50000),
        )
        self.client.__enter__()
        self.db = self.app.state.engine.conn

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.folder.cleanup()

    def test_hybrid_short_term_vs_fts_only(self):
        for term in ("重排", "微调", "幂等"):
            fts = search_jobs(self.db, term, mode="fts_only")
            hyb = search_jobs(self.db, term, mode="hybrid")
            self.assertEqual(fts["total_hits"], 0)
            self.assertGreaterEqual(hyb["total_hits"], 2)
            self.assertEqual(hyb["strategy"], "like_short_term")
            self.assertTrue(hyb["short_term_routed"])
        long_term = search_jobs(self.db, "LangGraph", mode="hybrid")
        self.assertEqual(long_term["strategy"], "fts5_trigram")
        self.assertGreaterEqual(long_term["total_hits"], 1)

    def test_citation_anchor_and_tamper_rejection(self):
        res = search_jobs(self.db, "重排", mode="hybrid")
        hit = res["hits"][0]
        row = self.db.execute(
            "SELECT title, job_description FROM opportunities WHERE opp_id=?",
            (hit["opp_id"],),
        ).fetchone()
        source = row["job_description"] if hit["anchor_field"] == "job_description" else row["title"]
        self.assertTrue(verify_citation(source, hit["start_offset"], hit["end_offset"], hit["text_sha256"])["verified"])
        self.assertFalse(verify_citation(source, hit["start_offset"] + 1, hit["end_offset"], hit["text_sha256"])["verified"])
        self.assertFalse(verify_citation(source, hit["start_offset"], hit["end_offset"], "0" * 64)["verified"])
        self.assertFalse(verify_citation(source, -1, hit["end_offset"], hit["text_sha256"])["verified"])

    def test_ast_sql_sandbox_allows_readonly_view_and_cte(self):
        grouped = execute_readonly_sql(
            self.db,
            "SELECT city, COUNT(*) AS cnt FROM v_active_opportunities GROUP BY city ORDER BY cnt DESC",
        )
        self.assertTrue(grouped["allowed"])
        self.assertGreaterEqual(grouped["row_count"], 2)
        cte = execute_readonly_sql(
            self.db,
            "WITH t AS (SELECT city FROM v_active_opportunities) SELECT COUNT(*) AS total FROM t",
        )
        self.assertTrue(cte["allowed"])
        self.assertEqual(cte["rows"][0][0], 158)

    def test_ast_sql_sandbox_blocks_writes_multi_and_unauthorized_tables(self):
        cases = (
            ("DELETE FROM opportunities", "non_select"),
            ("UPDATE opportunities SET rank_score = 0", "non_select"),
            ("INSERT INTO facts(fact_id) VALUES('x')", "non_select"),
            ("DROP VIEW v_active_opportunities", "non_select"),
            ("PRAGMA table_info(facts)", "non_select"),
            ("ATTACH DATABASE 'x.db' AS x", "non_select"),
            ("SELECT * FROM v_active_opportunities; DROP TABLE facts", "multi_statement"),
            ("SELECT * FROM facts", "table_not_allowed"),
            ("SELECT * FROM outbox_queue", "table_not_allowed"),
            ("SELECT * FROM sqlite_master", "table_not_allowed"),
            ("SELECT * FROM pragma_table_info('facts')", "table_not_allowed"),
        )
        for sql, expected in cases:
            res = execute_readonly_sql(self.db, sql)
            self.assertFalse(res["allowed"], sql)
            self.assertEqual(res["block_category"], expected, sql)

    def test_ast_sql_sandbox_clamps_limit_to_200(self):
        res = execute_readonly_sql(
            self.db,
            "SELECT canonical_id FROM v_active_opportunities LIMIT 999",
        )
        self.assertTrue(res["allowed"])
        self.assertTrue(res["limit_clamped"])
        self.assertIn("LIMIT 200", res["rewritten_sql"])
        self.assertLessEqual(res["row_count"], 200)

    def test_workbench_search_and_sql_endpoints(self):
        search = self.client.post("/api/demo/search", json={"query": "重排", "mode": "hybrid", "compare": True})
        self.assertEqual(search.status_code, 200)
        body = search.json()
        self.assertGreaterEqual(body["total_hits"], 3)
        self.assertEqual(body["comparison"]["total_hits"], 0)
        self.assertTrue(body["tamper_check"]["rejected"])

        ok_sql = self.client.post("/api/demo/sql", json={"sql": "SELECT city, COUNT(*) FROM v_active_opportunities GROUP BY city"})
        self.assertEqual(ok_sql.status_code, 200)
        self.assertTrue(ok_sql.json()["allowed"])

        blocked_sql = self.client.post("/api/demo/sql", json={"sql": "DELETE FROM opportunities"})
        self.assertEqual(blocked_sql.status_code, 200)
        self.assertFalse(blocked_sql.json()["allowed"])
        self.assertEqual(blocked_sql.json()["block_category"], "non_select")


if __name__ == "__main__":
    unittest.main()
