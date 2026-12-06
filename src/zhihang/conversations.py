"""Local synthetic inbox, deduplication, drafts, and opportunity linking."""
import json
import sqlite3
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from .adapters import Clock, FakeMessageChannel, SystemClock, UTC8
from .db import connect, jdump
from .engine import ZhihangEngine

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
Identity = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


class Peer(BaseModel):
    company: Identity | None = None
    contact: Identity | None = None
    title: Identity | None = None
    canonical_id: Identity | None = None
    account_id: Identity | None = None
    channel_user_id: Identity | None = None

    @model_validator(mode="after")
    def identity_complete(self):
        if bool(self.account_id) != bool(self.channel_user_id):
            raise ValueError("账号 ID 和联系人 ID 需要同时提供")
        if not self.account_id and not (self.company and self.contact):
            raise ValueError("没有稳定 ID 时，需要公司与联系人名称")
        return self


class Message(BaseModel):
    id: Identity
    direction: Literal["in", "out"]
    text: Text
    platform_status: Literal["sending", "failed", "delivered", "read"] | None = None
    occurred_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def outgoing_status(self):
        if self.platform_status and self.direction != "out":
            raise ValueError("平台发送状态只能关联本人的外发消息")
        return self


class Snapshot(BaseModel):
    peer: Peer
    messages: list[Message] = Field(default_factory=list, max_length=150)


class Draft(BaseModel):
    text: Text
    revision: int = Field(ge=0)


class Prepare(BaseModel):
    snapshot: Snapshot
    revision: int = Field(gt=0)


class LinkOpportunity(BaseModel):
    opp_id: Identity | None


SELECT_OPP = """
    SELECT o.opp_id, o.canonical_id, o.title, o.control, o.active_ticket_id,
           o.org_id, o.contact_id, org.name company, c.name contact,
           o.stage, o.pool_bucket, o.rank_score, o.score_breakdown_json,
           t.status ticket_status
    FROM opportunities o JOIN organizations org USING(org_id)
    LEFT JOIN contacts c ON c.contact_id=o.contact_id
    LEFT JOIN tickets t ON t.ticket_id=o.active_ticket_id
"""


def routes(db_path: str | Path, *, clock: Clock | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/conversations")
    clock = clock or SystemClock()

    def require_local(request: Request, *, require_origin: bool = False):
        port = request.url.port or 80
        origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        origin = request.headers.get("origin")
        if (not request.client or request.client.host not in {"127.0.0.1", "::1"} or
                str(request.base_url).rstrip("/") not in origins or
                (origin is not None and origin not in origins) or (require_origin and origin is None)):
            raise HTTPException(403, "请从本机职航沟通页执行此操作")

    def connection():
        db = connect(db_path)
        try:
            yield db
        finally:
            db.close()

    def get_opp(db, opp_id):
        row = db.execute(SELECT_OPP + " WHERE o.opp_id=?", (opp_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "岗位不存在")
        return row

    def match(db, peer):
        if peer.account_id:
            row = db.execute("SELECT opp_id FROM conversations WHERE account_id=? AND channel_user_id=?",
                             (peer.account_id, peer.channel_user_id)).fetchone()
            if row and row["opp_id"]:
                return get_opp(db, row["opp_id"])
            raise HTTPException(409, "此联系人会话尚未关联岗位，请在收件箱中关联")
        sql = SELECT_OPP + " WHERE org.name=? AND c.name=?"
        args = [peer.company, peer.contact]
        for column, value in (("o.canonical_id", peer.canonical_id), ("o.title", peer.title)):
            if value:
                sql += " AND " + column + "=?"
                args.append(value)
        rows = db.execute(sql, args).fetchall()
        if len(rows) != 1:
            raise HTTPException(409, "当前公司、联系人和岗位未能唯一匹配，请在工作台核对岗位")
        return rows[0]

    def current_draft(db, opp_id):
        row = db.execute("SELECT * FROM conversation_drafts WHERE opp_id=?", (opp_id,)).fetchone()
        return dict(row) if row else None

    def get_inbox(db, conversation_id):
        row = db.execute("SELECT * FROM conversations WHERE conversation_id=?", (conversation_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "会话不存在")
        return row

    def inbox_draft(row):
        if row["draft_content"] is None:
            return None
        return {"content": row["draft_content"], "revision": row["draft_revision"], "state": "draft"}

    def inbox_messages(db, conversation_id):
        rows = db.execute("SELECT * FROM events WHERE subject_type='conversation' AND subject_id=? "
                          "AND event_type='ConversationMessage' ORDER BY occurred_at,rowid", (conversation_id,))
        messages = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            messages.append({"id": payload["message_id"], "direction": payload["direction"],
                             "content": payload["text"], "kind": "chat", "source_ref": row["dedup_key"],
                             "occurred_at": payload.get("occurred_at") or row["occurred_at"],
                             "observed_at": row["occurred_at"], "time_kind": "platform" if payload.get("occurred_at") else "observed",
                             "platform_status": payload.get("platform_status"), "source": payload["source"]})
        return sorted(messages, key=lambda m: m["occurred_at"])

    def project_message(db, opp, key, payload, observed_at):
        db.execute("""INSERT INTO interactions(interaction_id,opp_id,org_id,contact_id,direction,kind,content,source_ref,occurred_at)
                      SELECT ?,?,?,?,?,'chat',?,?,? WHERE NOT EXISTS(SELECT 1 FROM interactions WHERE source_ref=?)""",
                   (uuid4().hex, opp["opp_id"], opp["org_id"], opp["contact_id"], payload["direction"],
                    payload["text"], key, payload.get("occurred_at") or observed_at, key))

    def process_inbox_message(db, conversation_id, opp, key, payload, observed_at):
        project_message(db, opp, key, payload, observed_at)
        if payload["direction"] != "in":
            return
        engine = ZhihangEngine(db, clock=clock, channel=FakeMessageChannel(clock))
        result = engine.handle_hr_event(
            canonical_id=opp["canonical_id"], message_text=payload["text"],
            # The key follows the source message, including after opportunity reassociation.
            dedup_key=f"hr-inbox:{key}", source_ref=key,
            occurred_at=payload.get("occurred_at") or observed_at, local_only=True,
        )
        if result["status"] == "draft_created":
            # Keep any existing draft, including human edits. Every generated reply remains in its event.
            db.execute("UPDATE conversations SET draft_content=?,draft_revision=draft_revision+1 "
                       "WHERE conversation_id=? AND draft_content IS NULL",
                       (result["reply_text"], conversation_id))

    def ingest_inbox(db, snapshot, source):
        peer = snapshot.peer
        now = clock.now().isoformat()
        db.execute("""INSERT INTO conversations(conversation_id,account_id,channel_user_id,company,contact,title,
                      canonical_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)
                      ON CONFLICT(account_id,channel_user_id) DO UPDATE SET
                      company=COALESCE(excluded.company,conversations.company),
                      contact=COALESCE(excluded.contact,conversations.contact),
                      title=COALESCE(excluded.title,conversations.title),
                      canonical_id=COALESCE(excluded.canonical_id,conversations.canonical_id),updated_at=excluded.updated_at""",
                   (uuid4().hex, peer.account_id, peer.channel_user_id, peer.company, peer.contact, peer.title,
                    peer.canonical_id, now, now))
        conversation = db.execute("SELECT * FROM conversations WHERE account_id=? AND channel_user_id=?",
                                  (peer.account_id, peer.channel_user_id)).fetchone()
        cid = conversation["conversation_id"]
        opp = get_opp(db, conversation["opp_id"]) if conversation["opp_id"] else None
        added = 0
        for msg in snapshot.messages:
            key = f"demo-conversation:{cid}:{msg.id}"
            prior = db.execute("SELECT payload_json,occurred_at FROM events WHERE dedup_key=?", (key,)).fetchone()
            payload = json.loads(prior["payload_json"]) if prior else {
                "message_id": msg.id, "text": msg.text, "direction": msg.direction, "source": source}
            if (payload["text"], payload["direction"]) != (msg.text, msg.direction):
                raise HTTPException(409, "同一消息 ID 的文字或方向发生变化，请核对原会话")
            previous_status = payload.get("platform_status")
            if msg.platform_status and (previous_status not in ("delivered", "read") or msg.platform_status == "read"):
                payload["platform_status"] = msg.platform_status
            if msg.occurred_at and not payload.get("occurred_at"):
                payload["occurred_at"] = msg.occurred_at.astimezone(UTC8).isoformat()
            if prior:
                if jdump(payload) != prior["payload_json"]:
                    db.execute("UPDATE events SET payload_json=? WHERE dedup_key=?", (jdump(payload), key))
            else:
                db.execute("INSERT INTO events(event_id,event_type,subject_type,subject_id,payload_json,dedup_key,occurred_at) "
                           "VALUES(?,'ConversationMessage','conversation',?,?,?,?)",
                           (uuid4().hex, cid, jdump(payload), key, now))
                added += 1
            if opp:
                process_inbox_message(db, cid, opp, key, payload, prior["occurred_at"] if prior else now)
        return {"conversation_id": cid, "opp_id": conversation["opp_id"], "added": added,
                "control": opp["control"] if opp else None, "draft": inbox_draft(get_inbox(db, cid)), "read_only": True}

    @router.get("/inbox")
    def inbox(q: str = Query("", max_length=200), account_id: str | None = Query(None, max_length=256), db=Depends(connection)):
        pattern = "%" + q.strip() + "%"
        rows = db.execute("""SELECT * FROM conversations WHERE
                          (COALESCE(company,'') LIKE ? OR COALESCE(contact,'') LIKE ? OR COALESCE(title,'') LIKE ?
                           OR channel_user_id LIKE ?) AND (? IS NULL OR account_id=?)
                          ORDER BY updated_at DESC,conversation_id LIMIT 200""",
                          (pattern, pattern, pattern, pattern, account_id, account_id)).fetchall()
        result = []
        for row in rows:
            messages = inbox_messages(db, row["conversation_id"])
            result.append({k: row[k] for k in ("conversation_id", "account_id", "channel_user_id", "company", "contact",
                                              "title", "canonical_id", "opp_id")} | {
                "message_count": len(messages), "last_message": messages[-1]["content"] if messages else None,
                "last_at": messages[-1]["occurred_at"] if messages else row["updated_at"]})
        return result

    @router.get("/inbox/{conversation_id}")
    def inbox_conversation(conversation_id: str, db=Depends(connection)):
        row = get_inbox(db, conversation_id)
        opp = get_opp(db, row["opp_id"]) if row["opp_id"] else None
        return {"conversation_id": conversation_id, "opp_id": row["opp_id"], "read_only": True,
                "peer": {k: row[k] for k in ("account_id", "channel_user_id", "company", "contact", "title", "canonical_id")},
                "control": opp["control"] if opp else None, "messages": inbox_messages(db, conversation_id),
                "draft": inbox_draft(row)}

    @router.put("/inbox/{conversation_id}/draft")
    def save_inbox_draft(conversation_id: str, body: Draft, db=Depends(connection)):
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = get_inbox(db, conversation_id)
            if row["draft_revision"] != body.revision:
                raise HTTPException(409, "草稿已更新，请刷新后继续")
            db.execute("UPDATE conversations SET draft_content=?,draft_revision=draft_revision+1 WHERE conversation_id=?",
                       (body.text, conversation_id))
            return inbox_draft(get_inbox(db, conversation_id))

    @router.put("/inbox/{conversation_id}/opportunity")
    def link_opportunity(conversation_id: str, body: LinkOpportunity, db=Depends(connection)):
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = get_inbox(db, conversation_id)
            opp = get_opp(db, body.opp_id) if body.opp_id else None
            if row["opp_id"] != body.opp_id:
                # These are projections of retained message events, not the source messages.
                db.execute("DELETE FROM interactions WHERE source_ref IN (SELECT dedup_key FROM events "
                           "WHERE subject_type='conversation' AND subject_id=? AND event_type='ConversationMessage')",
                           (conversation_id,))
                db.execute("UPDATE conversations SET opp_id=? WHERE conversation_id=?", (body.opp_id, conversation_id))
            if opp:
                for msg in inbox_messages(db, conversation_id):
                    process_inbox_message(db, conversation_id, opp, msg["source_ref"],
                                          {"direction": msg["direction"], "text": msg["content"],
                                           "occurred_at": msg["occurred_at"]}, msg["observed_at"])
            return {"conversation_id": conversation_id, "opp_id": body.opp_id}

    @router.post("/local/import")
    def import_local(body: Snapshot, request: Request, db=Depends(connection)):
        require_local(request)
        if not body.peer.account_id:
            raise HTTPException(422, "本地消息导入需要账号 ID 和联系人 ID")
        with db:
            db.execute("BEGIN IMMEDIATE")
            return ingest_inbox(db, body, "synthetic_local")

    return router
