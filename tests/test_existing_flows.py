"""Offline regression checks for recruiter wording, inbox routing, and the interview demo."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from zhihang.adapters import FakeMessageChannel, FakeClock
from zhihang.conversations import routes
from zhihang.db import init_db, jload
from zhihang.engine import ZhihangEngine, personal_fact_presentation


def verify_public_materials(path: Path) -> None:
    conn = init_db(path)
    clock = FakeClock("2026-12-12T20:30:00+08:00")
    channel = FakeMessageChannel(clock)
    engine = ZhihangEngine(conn, clock=clock, channel=channel)
    try:
        with conn:
            conn.execute("INSERT INTO organizations(org_id,name,created_at) VALUES('org','示例公司',?)", (engine.now_iso(),))
            conn.execute("INSERT INTO opportunities(opp_id,canonical_id,org_id,title,job_description,updated_at) "
                         "VALUES('opp','demo:wording','org','Python 应用开发','Python 开发',?)", (engine.now_iso(),))
        raw = "本人设计 Python 消息去重规则；编码高度依赖 AI 辅助，不熟 Redis，面试前需补熟原理。代码由 AI 辅助实现。"
        fact_id = engine.add_personal_fact(predicate="项目贡献：本地工作台", value=raw, skills=["Python", "Redis"])
        row = conn.execute("SELECT * FROM facts WHERE fact_id=?", (fact_id,)).fetchone()
        presentation = personal_fact_presentation(row)
        assert all(word in presentation["internal_notes"] for word in ("高度依赖", "不熟", "需补熟"))
        assert "AI 辅助" in presentation["public_summary"]
        for kind in ("greet", "resume_bullets"):
            material = engine.generate_tailored_material("opp", kind=kind)
            text = json.dumps(material["content"], ensure_ascii=False)
            assert all(word not in text for word in ("高度依赖", "不熟", "需补熟", "面试前")), text
            assert "本人设计 Python 消息去重规则" in text and "AI 辅助" in text
            assert material["cited_fact_ids"] == [fact_id]
            assert "独立实现" not in text
        assert conn.execute("SELECT value FROM facts WHERE fact_id=?", (fact_id,)).fetchone()[0] == raw
        # An existing ID cannot be used to smuggle in a new achievement or predicate.
        for bullet in ({"fact_id": fact_id, "text": "独立负责千万用户生产系统"},
                       {"fact_id": "missing", "text": raw}, {"text": raw}):
            try:
                engine.generate_tailored_material("opp", explicit_bullets=[bullet])
            except ValueError:
                pass
            else:
                raise AssertionError("Unsupported claim accepted")
        sanitized = engine.generate_tailored_material("opp", explicit_bullets=[
            {"fact_id": fact_id, "predicate": "独立研发负责人", "text": raw}])
        assert sanitized["content"]["bullets"][0]["predicate"] == row["predicate"]
        assert "高度依赖" not in json.dumps(sanitized, ensure_ascii=False)

        before = conn.execute("SELECT count(*) FROM outbox_queue").fetchone()[0]
        answer = engine.handle_hr_event(canonical_id="demo:wording", message_text="熟悉 Python 吗？",
                                        dedup_key="wording:1", local_only=True)
        assert answer["status"] == "draft_created" and answer["cited_fact_ids"] == [fact_id]
        assert all(word not in answer["reply_text"] for word in ("高度依赖", "不熟", "需补熟"))
        assert "AI 辅助" in answer["reply_text"]
        assert engine.handle_hr_event(canonical_id="demo:wording", message_text="熟悉 Redis 吗？",
                                      local_only=True)["status"] == "attention_created"
        engine.add_personal_fact(predicate="技能：Redis", value="不熟 Redis，需补熟缓存原理。", skills=["Redis"])
        assert engine.handle_hr_event(canonical_id="demo:wording", message_text="熟悉 Redis 吗？",
                                      local_only=True)["status"] == "attention_created"
        engine.add_personal_fact(predicate="到岗时间", value="收到录用后一周内到岗。")
        assert engine.handle_hr_event(canonical_id="demo:wording", message_text="到岗时间和期望工资？",
                                      local_only=True)["status"] == "attention_created"
        assert not channel.sent_log
        assert conn.execute("SELECT count(*) FROM outbox_queue").fetchone()[0] == before
        engine.update_personal_fact(fact_id, new_value="本人设计 Python 消息去重边界；代码由 AI 辅助实现。")
        try:
            engine.generate_tailored_material("opp", explicit_bullets=[{"fact_id": fact_id, "text": raw}])
        except ValueError:
            pass
        else:
            raise AssertionError("Superseded evidence accepted")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()
    print("PUBLIC_MATERIALS_VERIFIED: private notes, AI contribution boundary, active fact IDs, unsupported claims")


def verify_inbox_routing(path: Path) -> None:
    conn = init_db(path)
    clock = FakeClock("2026-12-12T20:30:00+08:00")
    engine = ZhihangEngine(conn, clock=clock, channel=FakeMessageChannel(clock))
    with conn:
        conn.execute("INSERT INTO organizations(org_id,name,created_at) VALUES('org','示例公司',?)", (engine.now_iso(),))
        conn.execute("INSERT INTO opportunities(opp_id,canonical_id,org_id,title,job_description,updated_at) "
                     "VALUES('opp','demo:inbox','org','Python 应用开发','Python 开发',?)", (engine.now_iso(),))
    fact_id = engine.add_personal_fact(predicate="到岗时间", value="收到录用后一周内到岗。")
    app = FastAPI()
    app.include_router(routes(path, clock=clock))
    try:
        with TestClient(app, base_url="http://127.0.0.1:8781", client=("127.0.0.1", 50000)) as client, \
                patch.object(FakeMessageChannel, "send_chat", side_effect=AssertionError("No channel call")), \
                patch.object(ZhihangEngine, "tick_outbox", side_effect=AssertionError("No queue execution")):
            prefix = "/api/conversations"
            peer = {"account_id": "demo-account", "channel_user_id": "demo-hr"}
            initial = client.post(prefix + "/local/import", json={"peer": peer, "messages": []})
            assert initial.status_code == 200, initial.text
            cid = initial.json()["conversation_id"]
            assert client.put(prefix + f"/inbox/{cid}/opportunity", json={"opp_id": "opp"}).status_code == 200

            def send(mid: str, text: str, *, account: str = "demo-account"):
                return client.post(prefix + "/local/import", json={
                    "peer": peer | {"account_id": account}, "messages": [
                        {"id": mid, "direction": "in", "text": text, "occurred_at": clock.now().isoformat()}]})

            first = send("arrival", "请问何时到岗？")
            assert first.status_code == 200, first.text
            view = client.get(prefix + f"/inbox/{cid}").json()
            assert "一周内到岗" in view["draft"]["content"] and view["draft"]["state"] == "draft"
            reply = conn.execute("SELECT payload_json FROM events WHERE event_type='HrReplyDrafted'").fetchone()
            assert jload(reply[0])["cited_fact_ids"] == [fact_id]
            incoming = conn.execute("SELECT * FROM interactions WHERE direction='in'").fetchall()
            assert len(incoming) == 1 and incoming[0]["occurred_at"] == clock.now().isoformat()
            assert incoming[0]["source_ref"].startswith("demo-conversation:")
            baseline = tuple(conn.execute("SELECT (SELECT count(*) FROM events), (SELECT count(*) FROM interactions), "
                                          "(SELECT reply_count FROM opportunities WHERE opp_id='opp')").fetchone())
            assert send("arrival", "请问何时到岗？").json()["added"] == 0
            assert tuple(conn.execute("SELECT (SELECT count(*) FROM events), (SELECT count(*) FROM interactions), "
                                      "(SELECT reply_count FROM opportunities WHERE opp_id='opp')").fetchone()) == baseline
            for mid, question in (("interview", "周四方便面试吗？"), ("salary", "期望薪资多少？"),
                                  ("unknown", "能接受长期出差吗？")):
                assert send(mid, question).status_code == 200
            assert conn.execute("SELECT count(*) FROM attentions WHERE status='open'").fetchone()[0] == 3
            assert send("interview", "周四方便面试吗？").json()["added"] == 0
            assert conn.execute("SELECT count(*) FROM attentions").fetchone()[0] == 3

            # A conflict late in the batch rolls back the earlier draft and engine event too.
            before = conn.execute("SELECT count(*) FROM events").fetchone()[0]
            conflict = client.post(prefix + "/local/import", json={"peer": peer, "messages": [
                {"id": "rollback", "direction": "in", "text": "何时到岗？"},
                {"id": "arrival", "direction": "in", "text": "篡改来信"}]})
            assert conflict.status_code == 409
            assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == before
            assert send("arrival", "请问何时到岗？", account="second-account").json()["added"] == 1
            assert conn.execute("SELECT reply_count FROM opportunities WHERE opp_id='opp'").fetchone()[0] == 4

            # Human edits and human control remain authoritative.
            draft = client.get(prefix + f"/inbox/{cid}").json()["draft"]
            edited = client.put(prefix + f"/inbox/{cid}/draft", json={"text": "本人正在核对，请稍候。", "revision": draft["revision"]})
            assert edited.status_code == 200
            assert send("preserve-human-draft", "何时到岗？").status_code == 200
            assert client.get(prefix + f"/inbox/{cid}").json()["draft"]["content"] == "本人正在核对，请稍候。"
            with conn:
                conn.execute("UPDATE opportunities SET control='human' WHERE opp_id='opp'")
            before = conn.execute("SELECT count(*) FROM events WHERE event_type='HrReplyDrafted'").fetchone()[0]
            assert send("human", "何时到岗？").status_code == 200
            assert conn.execute("SELECT count(*) FROM events WHERE event_type='HrReplyDrafted'").fetchone()[0] == before
            with conn:
                conn.execute("INSERT INTO tickets(ticket_id,kind,opp_id,goal,status,created_at,updated_at) "
                             "VALUES('cancelled','opportunity','opp','测试已取消委托','cancelled',?,?)",
                             (engine.now_iso(), engine.now_iso()))
                conn.execute("INSERT INTO subscriptions(ticket_id,subject_type,subject_id,mode) "
                             "VALUES('cancelled','opportunity','opp','own')")
                conn.execute("UPDATE opportunities SET control='agent',active_ticket_id='cancelled' WHERE opp_id='opp'")
            assert send("cancelled", "何时到岗？").status_code == 200
            assert conn.execute("SELECT count(*) FROM events WHERE event_type='HrReplyDrafted'").fetchone()[0] == before
            assert conn.execute("SELECT status FROM tickets WHERE ticket_id='cancelled'").fetchone()[0] == "cancelled"
            for endpoint in ("/phone/sync", "/platform/sync", "/desktop/open"):
                response = client.post(prefix + endpoint, json={})
                assert response.status_code == 404, (endpoint, response.text)
            assert conn.execute("SELECT count(*) FROM outbox_queue").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM interactions WHERE direction='out'").fetchone()[0] == 0
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()
    print("INBOX_ROUTING_VERIFIED: 20:30 draft, references, Attention, idempotency, rollback, account isolation, no sends")


class OriginalFlowTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "runtime").mkdir(exist_ok=True)
        self.folder = TemporaryDirectory(prefix="checks-", dir=ROOT / "runtime")
        self.root = Path(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def test_material_evidence_and_contribution_boundary(self):
        verify_public_materials(self.root / "wording.sqlite3")

    def test_inbox_atomicity_isolation_and_human_control(self):
        verify_inbox_routing(self.root / "inbox.sqlite3")
