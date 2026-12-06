"""Offline checks for the standalone release and the retained interactive workflow."""
from pathlib import Path
from tempfile import TemporaryDirectory
import copy
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from fastapi.testclient import TestClient
from demo.seed_demo_db import (
    DEMO_TIME, hr_snapshot, read_demo_manifest, seed_demo_db,
    synthetic_jobs, validate_demo_path, verify_sent_immutable,
)
from zhihang.adapters import FakeClock
from zhihang.db import jload
from zhihang.preferences import opportunity_sort_key
from zhihang.scorer import evaluate_stage_a, evaluate_stage_b, match_blocked_company
from zhihang.web import create_app


class DemoTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "runtime").mkdir(exist_ok=True)
        self.folder = TemporaryDirectory(prefix="checks-", dir=ROOT / "runtime")
        self.path = Path(self.folder.name) / "demo.sqlite3"
        self.meta = seed_demo_db(self.path)
        self.app = create_app(self.path, clock=FakeClock(DEMO_TIME))
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8781",
                                 client=("127.0.0.1", 50000))
        self.client.__enter__()
        self.engine = self.app.state.engine
        self.db = self.engine.conn

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.folder.cleanup()

    def test_ui_and_local_assets(self):
        for path, expected in (("/", "每个机会"), ("/demo.js", "renderMaterials"),
                               ("/demo.css", ".sidebar")):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn(expected, response.text)
        state = self.client.get("/api/demo/state").json()
        self.assertTrue(state["synthetic"] and state["local_only"])
        self.assertTrue(state["db_path"].startswith("runtime/"))
        self.assertEqual(state["counts"]["opportunities"], 158)
        self.assertEqual(state["counts"]["top"], 150)

    def test_scores_risks_and_gap_aggregation(self):
        rows = {r["canonical_id"]: r for r in self.db.execute("SELECT * FROM opportunities")}
        top = rows["demo:top-agent"]
        self.assertEqual(top["rank_score"], 100)
        breakdown = jload(top["score_breakdown_json"])
        self.assertEqual([breakdown[k] for k in ("fresh_exp", "tech_overlap", "hr_active", "certainty")],
                         [35, 30, 20, 15])
        for key in ("demo:risk-workshop", "demo:risk-messy"):
            self.assertEqual(jload(rows[key]["score_breakdown_json"])["risk_penalty"], -15)
        cards = {r["skill_key"]: r for r in self.client.get("/api/gap-cards").json()}
        self.assertEqual(cards["Rerank"]["unlock_count"], 3)
        self.assertEqual(cards["C++/CUDA"]["tier"], "T3")

    def test_local_reply_deduplicates_and_cites_facts(self):
        path = "/api/conversations/local/import"
        first = self.client.post(path, json=hr_snapshot("arrival"))
        self.assertEqual(first.status_code, 200)
        self.assertIn("两周内到岗", first.json()["draft"]["content"])
        self.assertEqual(self.client.post(path, json=hr_snapshot("arrival")).json()["added"], 0)
        state = self.client.get("/api/demo/state").json()
        self.assertEqual(state["counts"]["reply_drafts"], 1)
        self.assertEqual(state["reply_drafts"][0]["payload"]["cited_fact_ids"], ["demo-fact-arrival"])
        self.assertEqual(state["counts"]["platform_sends"], 0)
        self.assertFalse(self.engine.channel.sent_log)

    def test_interview_requires_attention(self):
        response = self.client.post("/api/conversations/local/import", json=hr_snapshot("interview"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.client.get("/api/attentions").json()), 1)
        self.assertEqual(self.client.get("/api/demo/state").json()["counts"]["reply_drafts"], 0)

    def test_fact_change_rebuilds_draft_preserves_sent_version(self):
        trace = []
        self.db.set_trace_callback(trace.append)
        response = self.client.post("/api/demo/fact-change")
        self.db.set_trace_callback(None)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(any("status = 'stale'" in sql for sql in trace))
        result = response.json()
        self.assertTrue(result["sent_unchanged"])
        self.assertTrue(any(r["after_version"] > r["before_version"] and r["content_changed"]
                            for r in result["material_changes"]))
        self.assertTrue(self.client.post("/api/demo/fact-change").json()["already_applied"])
        proof = verify_sent_immutable(self.db, self.meta["sent_material_id"])
        self.assertEqual(set(proof["blocked_fields"]), {"content_json", "cited_fact_ids_json", "status"})
        self.assertTrue(proof["unchanged"])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_gap_plan_does_not_fabricate_completion(self):
        before = self.db.execute("SELECT count(*) FROM facts").fetchone()[0]
        result = self.client.post("/api/gap-cards/Rerank/decide", json={"decision": "approved"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["status"], "not_implemented")
        self.assertFalse(result.json()["artifact_generated"])
        with self.assertRaises(ValueError):
            self.engine.confirm_gap("Rerank")
        self.assertEqual(self.db.execute("SELECT count(*) FROM facts").fetchone()[0], before)

    def test_database_marker_and_runtime_boundary(self):
        self.assertTrue(read_demo_manifest(self.path)["synthetic"])
        self.assertTrue(seed_demo_db(self.path)["reused"])
        with self.assertRaises(ValueError):
            validate_demo_path(ROOT / "outside.sqlite3")
        unknown = self.path.with_name("unknown.sqlite3")
        unknown.write_bytes(b"not a demo")
        with self.assertRaises(ValueError):
            seed_demo_db(unknown, reset=True)
        self.assertEqual(unknown.read_bytes(), b"not a demo")

    def test_external_origin_and_unknown_routes_rejected(self):
        self.assertEqual(self.client.post("/api/demo/fact-change",
                         headers={"Origin": "https://example.invalid"}).status_code, 403)
        self.assertEqual(self.client.get("/api/demo/state", headers={"Host": "example.invalid"}).status_code, 403)
        self.assertEqual(self.client.post("/api/queue/tick").status_code, 404)

    def test_inbox_validates_input_and_rolls_back_conflicting_batch(self):
        endpoint = "/api/conversations/local/import"
        payload = hr_snapshot("arrival")
        self.assertEqual(self.client.post(endpoint, json=payload).status_code, 200)
        before = self.db.execute("SELECT count(*) FROM events").fetchone()[0]
        bad = copy.deepcopy(payload)
        bad["messages"].insert(0, {"id": "first-in-batch", "direction": "in", "text": "何时到岗？"})
        bad["messages"][1]["text"] = "changed text with same id"
        self.assertEqual(self.client.post(endpoint, json=bad).status_code, 409)
        self.assertEqual(self.db.execute("SELECT count(*) FROM events").fetchone()[0], before)
        self.assertEqual(self.client.post(endpoint, json={"peer": {}, "messages": []}).status_code, 422)

    def test_dual_lane_pacing_and_queue_idempotency(self):
        engine = self.engine
        self.assertEqual(engine.tick_outbox()["proactive_status"], "paused_outside_working_hours")
        row = self.db.execute("SELECT * FROM opportunities WHERE canonical_id='demo:top-agent'").fetchone()
        command = dict(opp_id=row["opp_id"], ticket_id=row["active_ticket_id"],
                       channel_lane="reactive_instant", action="chat", payload={"text": "synthetic reply"},
                       idempotency_key="test:reactive")
        self.assertTrue(engine.enqueue_outbox(**command))
        self.assertFalse(engine.enqueue_outbox(**command))
        engine.tick_outbox()
        self.assertEqual(len(engine.channel.sent_log), 1)
        self.assertEqual(engine.channel.sent_log[0].lane, "reactive_instant")
        engine.clock.set_iso("2026-12-13T09:30:00+08:00")
        self.assertEqual(engine.tick_outbox()["proactive_status"], "executed")
        self.assertTrue(engine.tick_outbox()["proactive_status"].startswith("pacing_cooldown"))
        engine.clock.advance(seconds=181)
        self.assertEqual(engine.tick_outbox(daily_quota=1)["proactive_status"], "daily_quota_reached")


class ScoringTests(unittest.TestCase):
    def test_closed_jobs_are_ineligible(self):
        job = synthetic_jobs()[0] | {"status": "closed"}
        self.assertFalse(evaluate_stage_a(job).passed)

    def test_local_synthetic_blocklist(self):
        self.assertEqual(match_blocked_company("示例外包服务公司（虚构）"), "示例外包服务公司（虚构）")

    def test_ranking_prefers_coastal_only_when_scores_equal(self):
        rows = [{"canonical_id": "a", "rank_score": 90, "city": "成都"},
                {"canonical_id": "b", "rank_score": 90, "city": "深圳"},
                {"canonical_id": "c", "rank_score": 91, "city": "成都"}]
        self.assertEqual([r["canonical_id"] for r in sorted(rows, key=opportunity_sort_key)], ["c", "b", "a"])

    def test_synthetic_labels_are_inputs_not_model_predictions(self):
        job = synthetic_jobs()[0]
        score = evaluate_stage_b(job, set())
        self.assertTrue(score.missing_skills)
        self.assertEqual(score.breakdown["fresh_exp"], 35)


if __name__ == "__main__":
    unittest.main()
