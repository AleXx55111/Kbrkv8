"""Incident inbox API: views, bulk actions, boxes, mutes and routing rules."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..context import AppContext
from ..db import now_iso
from ..normalize import SEVERITIES
from ..services import inbox
from .deps import get_ctx, require

router = APIRouter(prefix="/api/inbox")
COLS = ("id,title,status,severity,priority,category,service,source_id,first_seen,last_seen,event_count,"
        "inbox_state,box_id,seen,seen_by,seen_at,state_changed_at,state_changed_by,duplicate_of,itsm_ref")


def _boxes(ctx: AppContext) -> list[dict]:
    return ctx.db.query("SELECT * FROM incident_boxes ORDER BY position, id")


@router.get("")
def list_inbox(view: str = "inbox", q: str = "", severity: str = "", status: str = "", unseen: bool = False,
               limit: int = 50, offset: int = 0, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    try:
        where, p = inbox.view_where(view)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if q.strip():
        where += " AND (title LIKE ? OR service LIKE ?)"
        p += [f"%{q.strip()}%", f"%{q.strip()}%"]
    if severity.upper() in SEVERITIES:
        where += " AND severity=?"
        p.append(severity.upper())
    if status in ("open", "acknowledged", "resolved"):
        where += " AND status=?"
        p.append(status)
    if unseen:
        where += " AND seen=0"
    total = ctx.db.one(f"SELECT COUNT(*) AS n FROM incidents WHERE {where}", p)["n"]
    limit = max(1, min(limit, 200))
    items = ctx.db.query(f"SELECT {COLS} FROM incidents WHERE {where} ORDER BY seen ASC, last_seen DESC LIMIT ? OFFSET ?",
                         p + [limit, max(0, offset)])
    return {"total": total, "items": items, "counts": inbox.counts(ctx.db), "boxes": _boxes(ctx)}


class ActionIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)
    action: str
    box_id: int | None = None
    mute_hours: float | None = Field(default=None, gt=0, le=24 * 365)
    reason: str | None = Field(default=None, max_length=300)
    owner: str | None = Field(default=None, max_length=80)
    owner_kind: str | None = Field(default=None, pattern="^(user|team)$")
    status: str | None = Field(default=None, pattern="^(open|acknowledged|resolved)$")


@router.post("/actions")
def do_action(body: ActionIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    try:
        r = inbox.act(ctx.db, body.ids, body.action, user, body.box_id, body.mute_hours, body.reason,
                      owner=body.owner, owner_kind=body.owner_kind, status=body.status)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if body.action == "status" and body.status == "resolved" and ctx.grafana:
        for iid in body.ids:
            ctx.grafana.in_background(ctx.grafana.close_annotation, iid)   # end the incident markers on Grafana graphs
    return {**r, "counts": inbox.counts(ctx.db)}


@router.post("/trash/empty")
def empty_trash(admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    ids = [r["id"] for r in ctx.db.query("SELECT id FROM incidents WHERE inbox_state='trash'")]
    r = inbox.act(ctx.db, ids, "delete", admin) if ids else {"changed": 0}
    return {**r, "counts": inbox.counts(ctx.db)}


# ---- boxes ----
class BoxIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    color: str | None = Field(default=None, pattern="^#[0-9a-fA-F]{6}$")


@router.get("/boxes")
def boxes(_: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return _boxes(ctx)


@router.post("/boxes", status_code=201)
def create_box(body: BoxIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    name = body.name.strip()
    if not name or ctx.db.one("SELECT 1 FROM incident_boxes WHERE lower(name)=lower(?)", (name,)):
        raise HTTPException(400, "A box with this name already exists")
    if ctx.db.one("SELECT COUNT(*) AS n FROM incident_boxes")["n"] >= 50:
        raise HTTPException(400, "Limit of 50 boxes reached")
    pos = ctx.db.one("SELECT COALESCE(MAX(position),0)+1 AS p FROM incident_boxes")["p"]
    bid = ctx.db.execute("INSERT INTO incident_boxes(name,color,position,created_by,created_at) VALUES(?,?,?,?,?)",
                         (name, body.color, pos, user["username"], now_iso()))
    ctx.db.audit(user["username"], "inbox.box.create", str(bid), {"name": name})
    return ctx.db.one("SELECT * FROM incident_boxes WHERE id=?", (bid,))


@router.patch("/boxes/{bid}")
def rename_box(bid: int, body: BoxIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    if not ctx.db.one("SELECT 1 FROM incident_boxes WHERE id=?", (bid,)):
        raise HTTPException(404, "Box not found")
    name = body.name.strip()
    if ctx.db.one("SELECT 1 FROM incident_boxes WHERE lower(name)=lower(?) AND id!=?", (name, bid)):
        raise HTTPException(400, "A box with this name already exists")
    ctx.db.execute("UPDATE incident_boxes SET name=?, color=COALESCE(?,color) WHERE id=?", (name, body.color, bid))
    ctx.db.audit(user["username"], "inbox.box.update", str(bid), {"name": name})
    return ctx.db.one("SELECT * FROM incident_boxes WHERE id=?", (bid,))


@router.delete("/boxes/{bid}")
def delete_box(bid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    box = ctx.db.one("SELECT * FROM incident_boxes WHERE id=?", (bid,))
    if not box:
        raise HTTPException(404, "Box not found")
    moved = ctx.db.one("SELECT COUNT(*) AS n FROM incidents WHERE box_id=?", (bid,))["n"]
    ctx.db.execute("UPDATE incidents SET box_id=NULL WHERE box_id=?", (bid,))   # incidents go back to the Inbox, never lost
    for r in ctx.db.query("SELECT id,action FROM inbox_rules"):
        a = json.loads(r["action"] or "{}")
        if a.get("box_id") == bid:
            a.pop("box_id")
            ctx.db.execute("UPDATE inbox_rules SET action=?, enabled=CASE WHEN ?='{}' THEN 0 ELSE enabled END WHERE id=?",
                           (json.dumps(a), json.dumps(a), r["id"]))
    ctx.db.execute("DELETE FROM incident_boxes WHERE id=?", (bid,))
    ctx.db.audit(user["username"], "inbox.box.delete", str(bid), {"name": box["name"], "moved_to_inbox": moved})
    return {"ok": True, "moved_to_inbox": moved}


# ---- mutes ----
@router.get("/mutes")
def mutes(_: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    now = now_iso()
    rows = ctx.db.query("SELECT * FROM mute_rules ORDER BY id DESC LIMIT 300")
    return [{**r, "active": r["until"] is None or r["until"] > now} for r in rows]


@router.delete("/mutes/{mid}")
def unmute(mid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    m = ctx.db.one("SELECT * FROM mute_rules WHERE id=?", (mid,))
    if not m:
        raise HTTPException(404, "Mute not found")
    ctx.db.execute("DELETE FROM mute_rules WHERE id=?", (mid,))
    ctx.db.audit(user["username"], "inbox.unmute", str(mid), {"title": (m["title"] or "")[:120]})
    return {"ok": True}


# ---- rules ----
class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    enabled: bool = True
    match: dict = Field(default_factory=dict)
    action: dict = Field(default_factory=dict)


def _rule_out(r: dict) -> dict:
    return {**r, "match": json.loads(r["match"] or "{}"), "action": json.loads(r["action"] or "{}"), "enabled": bool(r["enabled"])}


def _clean(ctx: AppContext, body: RuleIn) -> tuple[dict, dict]:
    match = inbox.clean_match(body.match)
    try:
        action = inbox.clean_action(ctx.db, body.action)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not match:
        raise HTTPException(400, "Add at least one condition (service, title text, severity, source or category)")
    if not action:
        raise HTTPException(400, "Choose at least one action (move to a box, mark as seen or archive)")
    return match, action


@router.get("/rules")
def rules(_: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return [_rule_out(r) for r in ctx.db.query("SELECT * FROM inbox_rules ORDER BY position, id")]


@router.post("/rules", status_code=201)
def create_rule(body: RuleIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    match, action = _clean(ctx, body)
    if ctx.db.one("SELECT COUNT(*) AS n FROM inbox_rules")["n"] >= 100:
        raise HTTPException(400, "Limit of 100 rules reached")
    pos = ctx.db.one("SELECT COALESCE(MAX(position),0)+1 AS p FROM inbox_rules")["p"]
    rid = ctx.db.execute("INSERT INTO inbox_rules(name,enabled,position,match,action,created_by,created_at) VALUES(?,?,?,?,?,?,?)",
                         (body.name.strip(), int(body.enabled), pos, json.dumps(match), json.dumps(action), user["username"], now_iso()))
    ctx.db.audit(user["username"], "inbox.rule.create", str(rid), {"name": body.name, "match": match, "action": action})
    return _rule_out(ctx.db.one("SELECT * FROM inbox_rules WHERE id=?", (rid,)))


@router.patch("/rules/{rid}")
def update_rule(rid: int, body: RuleIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    if not ctx.db.one("SELECT 1 FROM inbox_rules WHERE id=?", (rid,)):
        raise HTTPException(404, "Rule not found")
    match, action = _clean(ctx, body)
    ctx.db.execute("UPDATE inbox_rules SET name=?, enabled=?, match=?, action=? WHERE id=?",
                   (body.name.strip(), int(body.enabled), json.dumps(match), json.dumps(action), rid))
    ctx.db.audit(user["username"], "inbox.rule.update", str(rid), {"name": body.name, "match": match, "action": action})
    return _rule_out(ctx.db.one("SELECT * FROM inbox_rules WHERE id=?", (rid,)))


@router.delete("/rules/{rid}")
def delete_rule(rid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    r = ctx.db.one("SELECT * FROM inbox_rules WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404, "Rule not found")
    ctx.db.execute("DELETE FROM inbox_rules WHERE id=?", (rid,))
    ctx.db.audit(user["username"], "inbox.rule.delete", str(rid), {"name": r["name"]})
    return {"ok": True}


@router.post("/rules/{rid}/apply")
def apply_rule(rid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    """Run one rule over the incidents that are active right now (new ones are handled automatically)."""
    if not ctx.db.one("SELECT 1 FROM inbox_rules WHERE id=?", (rid,)):
        raise HTTPException(404, "Rule not found")
    n = 0
    for r in ctx.db.query("SELECT id FROM incidents WHERE inbox_state='active' ORDER BY id DESC LIMIT 2000"):
        if inbox.apply_rules(ctx.db, r["id"], only_rule=rid):
            n += 1
    ctx.db.audit(user["username"], "inbox.rule.apply", str(rid), {"matched": n})
    return {"matched": n, "counts": inbox.counts(ctx.db)}
