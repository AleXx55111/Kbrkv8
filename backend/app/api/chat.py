"""Chat sessions and the knowledge base."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..agents import custom
from ..agents.chat import create_session, send_message, stream_message
from ..context import AppContext
from ..redact import redact
from ..services import files
from .deps import get_ctx, require

router = APIRouter(prefix="/api")


class MsgIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def _own_session(ctx: AppContext, sid: int, user: dict) -> dict:
    s = ctx.db.one("SELECT * FROM chat_sessions WHERE id=?", (sid,))
    if not s or (s["user_id"] != user["id"] and user["role"] != "admin"):
        raise HTTPException(404, "Chat not found")
    return s


@router.get("/chat/sessions")
def sessions(q: str = "", agent_id: int | None = None, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    """The user's chats, newest activity first, with the agent each one uses. q searches titles and messages."""
    sql = ("SELECT s.id, s.title, s.user_id, s.agent_id, s.created_at, COALESCE(s.updated_at, s.created_at) AS updated_at, "
           "a.name AS agent_name FROM chat_sessions s LEFT JOIN custom_agents a ON a.id=s.agent_id WHERE s.user_id=?")
    p: list = [user["id"]]
    if agent_id is not None:
        if agent_id == 0:
            sql += " AND s.agent_id IS NULL"
        else:
            sql += " AND s.agent_id=?"
            p.append(agent_id)
    q = q.strip()[:100]
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        sql += (" AND (s.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM chat_messages m WHERE m.session_id=s.id "
                "AND m.content LIKE ? ESCAPE '\\'))")
        p += [like, like]
    sql += " ORDER BY COALESCE(s.updated_at, s.created_at) DESC, s.id DESC LIMIT 300"
    return ctx.db.query(sql, p)


class NewSessionIn(BaseModel):
    agent_id: int | None = None


@router.post("/chat/sessions", status_code=201)
def new_session(body: NewSessionIn | None = None, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    agent_id = body.agent_id if body else None
    if agent_id:
        a = custom.get_agent(ctx, agent_id)
        if not a or not custom.can_use(a, user):
            raise HTTPException(404, "Agent not found or not available to you")
    return {"id": create_session(ctx, user["id"], agent_id=agent_id)}


def _agent_brief(ctx: AppContext, agent_id: int | None) -> dict | None:
    a = custom.get_agent(ctx, agent_id) if agent_id else None
    if not a:
        return None
    return {"id": a["id"], "name": a["name"], "description": a["description"], "conversation_starter": a["conversation_starter"],
            "starter_prompts": a["starter_prompts"], "scope": a["scope"], "status": a["status"]}


@router.get("/chat/sessions/{sid}")
def get_session(sid: int, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    s = _own_session(ctx, sid, user)
    msgs = ctx.db.query("SELECT id,role,content,trace,fields,created_at FROM chat_messages WHERE session_id=? ORDER BY id", (sid,))
    for m in msgs:
        m["trace"] = json.loads(m["trace"]) if m["trace"] else None
        m["fields"] = json.loads(m["fields"]) if m["fields"] else None
        m["attachments"] = ctx.db.query("SELECT id,name,kind,media_type,size FROM chat_attachments WHERE message_id=? ORDER BY id", (m["id"],))
    return {**s, "agent": _agent_brief(ctx, s.get("agent_id")), "messages": msgs}


@router.post("/chat/sessions/{sid}/messages")
def post_message(sid: int, body: MsgIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    _own_session(ctx, sid, user)
    return send_message(ctx, sid, body.text, user["username"], user)


def incident_context(ctx: AppContext, iid: int, allowed: set[int] | None) -> files.Extracted:
    """An incident attached to a chat message, as a text file the model reads as data."""
    inc = ctx.db.one("SELECT * FROM incidents WHERE id=?", (iid,))
    if not inc or (allowed is not None and inc["source_id"] not in allowed):
        raise HTTPException(404, f"Incident #{iid} not found or not readable by this agent")
    lines = [f"Incident #{inc['id']}: {inc['title']}",
             f"Service: {inc['service']}  Severity: {inc['severity']}  Status: {inc['status']}  Priority: {inc.get('priority') or 'n/a'}  "
             f"Category: {inc.get('category') or 'n/a'}",
             f"First seen: {inc['first_seen']}  Last seen: {inc['last_seen']}  Events: {inc['event_count']}"]
    if inc.get("summary"):
        lines.append(f"Summary: {inc['summary']}")
    inv = ctx.db.one("SELECT result FROM investigations WHERE incident_id=? AND status='done' ORDER BY id DESC LIMIT 1", (iid,))
    if inv and inv["result"]:
        try:
            r = json.loads(inv["result"])
            lines.append(f"Root cause from the last AI investigation ({r.get('confidence', '?')} confidence): {r.get('root_cause', '')}")
            for rec in (r.get("recommendations") or [])[:5]:
                lines.append(f"- {rec}")
        except json.JSONDecodeError:
            pass
    if inc.get("resolution_notes"):
        lines.append(f"Resolution notes: {inc['resolution_notes']}")
    logs = ctx.db.query("SELECT id,ts,severity,message FROM logs WHERE fingerprint=? AND service IS ? ORDER BY ts DESC LIMIT 5",
                        (inc["fingerprint"], inc["service"]))
    if logs:
        lines.append("Recent logs:")
        lines += [f"(log #{l['id']}) {l['ts']} {l['severity']} {l['message'][:300]}" for l in logs]
    text = redact("\n".join(lines))
    return files.Extracted(kind="text", name=f"incident-{iid}.txt", text=text, media_type="text/plain")


class AttIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    data: str = Field(min_length=1)


class StreamIn(BaseModel):
    text: str | None = Field(default=None, max_length=4000)
    regenerate: bool = False
    attachments: list[AttIn] = Field(default_factory=list, max_length=4)
    mode: str | None = Field(default=None, pattern="^(auto|quick|standard|deep)$")   # how hard to dig (tool rounds)
    source_ids: list[int] | None = Field(default=None, max_length=50)                 # only read these log sources
    incident_ids: list[int] = Field(default_factory=list, max_length=5)               # incidents attached as context


@router.post("/chat/sessions/{sid}/stream")
def stream(sid: int, body: StreamIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    sess = _own_session(ctx, sid, user)
    if not body.regenerate and not (body.text and body.text.strip()) and not body.attachments and not body.incident_ids:
        raise HTTPException(422, "text or an attachment is required")
    atts, total = [], 0
    for a in body.attachments:
        try:
            raw = files.decode_b64(a.data, files.MAX_DOC_BYTES)
            total += len(raw)
            if total > 15 * 1024 * 1024:
                raise files.FileError("attachments are larger than 15 MB in total")
            ex = files.extract(a.name, raw, allow_images=True)
            if ex.kind == "text":
                ex.text = redact(ex.text)
            atts.append(ex)
        except files.FileError as e:
            raise HTTPException(400, f"{a.name}: {e}") from e
    if body.incident_ids and not body.regenerate:
        agent = custom.get_agent(ctx, sess["agent_id"]) if sess.get("agent_id") else None
        allowed = custom.allowed_sources(agent, body.source_ids)
        atts += [incident_context(ctx, int(i), allowed) for i in dict.fromkeys(body.incident_ids)]
    text = body.text.strip() if body.text and body.text.strip() else "(see attached files)"
    mode = None if body.mode in (None, "auto") else body.mode
    gen = stream_message(ctx, sid, None if body.regenerate else text, user["username"], body.regenerate, atts,
                         user_row=user, mode=mode, source_ids=body.source_ids or None)
    return StreamingResponse(gen, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=80)


@router.patch("/chat/sessions/{sid}")
def rename_session(sid: int, body: RenameIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    _own_session(ctx, sid, user)
    ctx.db.execute("UPDATE chat_sessions SET title=? WHERE id=?", (body.title.strip(), sid))
    return {"ok": True}


@router.delete("/chat/sessions/{sid}")
def delete_session(sid: int, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    _own_session(ctx, sid, user)
    ctx.db.execute("DELETE FROM chat_sessions WHERE id=?", (sid,))
    return {"ok": True}


# ---- knowledge base ----
class DocIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=10, max_length=200_000)


@router.get("/kb/docs")
def docs(_: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return ctx.kb.list_docs()


@router.get("/kb/docs/{did}")
def doc(did: int, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    d = ctx.kb.get_doc(did)
    if not d:
        raise HTTPException(404, "Document not found")
    return d


@router.post("/kb/docs", status_code=201)
def add_doc(body: DocIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    did = ctx.kb.add_doc(body.title, body.content, source=f"upload:{user['username']}")
    ctx.db.audit(user["username"], "kb.add", body.title)
    return {"id": did}


class UploadIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    data: str = Field(min_length=1)
    title: str | None = Field(default=None, max_length=200)


@router.post("/kb/upload", status_code=201)
def upload_doc(body: UploadIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    try:
        ex = files.extract(body.name, files.decode_b64(body.data, files.MAX_DOC_BYTES))
    except files.FileError as e:
        raise HTTPException(400, f"{body.name}: {e}") from e
    if len(ex.text.strip()) < 10:
        raise HTTPException(400, f"{body.name}: the file has almost no text")
    title = (body.title or ex.name.rsplit(".", 1)[0])[:200]
    for old in ctx.db.query("SELECT id FROM kb_docs WHERE source=?", (f"file:{ex.name}",)):   # re-uploading a file replaces it
        ctx.kb.delete_doc(old["id"])
    did = ctx.kb.add_doc(title, ex.text, source=f"file:{ex.name}")
    ctx.db.audit(user["username"], "kb.upload", title, {"file": ex.name, "chars": len(ex.text)})
    return {"id": did, "title": title, "chars": len(ex.text), "truncated": ex.truncated}


@router.delete("/kb/docs/{did}")
def del_doc(did: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    ctx.kb.delete_doc(did)
    ctx.db.audit(user["username"], "kb.delete", str(did))
    return {"ok": True}


@router.get("/kb/search")
def kb_search(q: str, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return {"method": "BM25 keyword ranking (not vector embeddings)", "results": ctx.kb.search(q, k=5)}
