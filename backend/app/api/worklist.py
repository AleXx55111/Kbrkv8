"""Incident work management API: the filtered incident list, saved views, comments and activity,
the service map, similar incidents and the admin settings behind them (targets, teams, dependencies)."""
from __future__ import annotations

import csv
import io
import json
import threading

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..context import AppContext
from ..db import now_iso
from ..redact import redact
from ..services import incident_ops as ops
from ..services import inbox
from ..services import integrations as integ
from ..services.notify import markup_safe, untrusted_text, validate_webhook
from .deps import get_ctx, require

router = APIRouter(prefix="/api")


def _filters(request: Request) -> dict:
    return ops.clean_filters(dict(request.query_params))


def _incident(ctx: AppContext, iid: int) -> dict:
    inc = ctx.db.one("SELECT * FROM incidents WHERE id=?", (iid,))
    if not inc:
        raise HTTPException(404, "Incident not found")
    return inc


# ---------------- list ----------------
@router.get("/incident-list")
def incident_list(request: Request, limit: int = 50, offset: int = 0, user: dict = Depends(require("viewer")),
                  ctx: AppContext = Depends(get_ctx)):
    try:
        return ops.list_incidents(ctx.db, user, _filters(request), limit, offset)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


CSV_COLS = ["id", "title", "severity", "status", "owner", "service", "source_name", "created_at", "resolve_by",
            "target_state", "last_seen", "event_count", "priority", "category", "itsm_ref"]


def _cell(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s  # stop spreadsheets running it as a formula


@router.get("/incident-list/export.csv")
def incident_export(request: Request, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    data = ops.list_incidents(ctx.db, user, _filters(request), limit=500)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLS)
    for r in data["items"]:
        w.writerow([_cell(r.get(c)) for c in CSV_COLS])
    ctx.db.audit(user["username"], "incident.export", None, {"rows": len(data["items"])})
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="logfix-incidents.csv"'})


def _views_for(ctx: AppContext, user: dict) -> list[dict]:
    rows = ctx.db.query("SELECT v.*, u.username AS owner_name FROM saved_views v LEFT JOIN users u ON u.id=v.user_id "
                        "WHERE v.user_id=? OR v.shared=1 ORDER BY v.position, v.id", (user["id"],))
    out = []
    for r in rows:
        try:
            f = ops.clean_filters(json.loads(r["filters"]))
        except json.JSONDecodeError:
            f = {}
        out.append({"id": r["id"], "name": r["name"], "filters": f, "shared": bool(r["shared"]),
                    "mine": r["user_id"] == user["id"], "owner": r["owner_name"]})
    return out


@router.get("/incident-list/tabs")
def tabs(user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    built = [{**t, "count": ops.count(ctx.db, user, t["filters"]), "builtin": True} for t in ops.BUILTIN_TABS]
    views = [{**v, "count": ops.count(ctx.db, user, v["filters"])} for v in _views_for(ctx, user)]
    return {"builtin": built, "views": views}


@router.get("/incident-meta")
def meta(_: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return {
        "owners": ops.owner_options(ctx.db),
        "targets": ops.get_targets(ctx.db),
        "services": [r["service"] for r in ctx.db.query(
            "SELECT DISTINCT service FROM incidents WHERE service IS NOT NULL ORDER BY service LIMIT 300")],
        "sources": ctx.db.query("SELECT id, name, cloud FROM sources ORDER BY name"),
        "boxes": ctx.db.query("SELECT id, name, color FROM incident_boxes ORDER BY position, id"),
        "counts": inbox.counts(ctx.db),
    }


# ---------------- saved views ----------------
class ViewIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    filters: dict = Field(default_factory=dict)
    shared: bool = False


class ViewPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    filters: dict | None = None
    shared: bool | None = None
    position: int | None = Field(default=None, ge=0, le=1000)


@router.get("/views")
def list_views(user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return _views_for(ctx, user)


@router.post("/views", status_code=201)
def create_view(body: ViewIn, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    if body.shared and user["role"] == "viewer":
        raise HTTPException(403, "Only analysts and admins can share a view with everyone")
    if ctx.db.one("SELECT COUNT(*) AS n FROM saved_views WHERE user_id=?", (user["id"],))["n"] >= 30:
        raise HTTPException(400, "You can keep at most 30 saved views. Delete one first.")
    f = ops.clean_filters(body.filters)
    vid = ctx.db.execute("INSERT INTO saved_views(user_id,name,filters,shared,position,created_at) VALUES(?,?,?,?,?,?)",
                         (user["id"], body.name.strip(), json.dumps(f), int(body.shared), 100, now_iso()))
    ctx.db.audit(user["username"], "view.create", str(vid), {"name": body.name, "shared": body.shared})
    return next(v for v in _views_for(ctx, user) if v["id"] == vid)


def _own_view(ctx: AppContext, user: dict, vid: int) -> dict:
    v = ctx.db.one("SELECT * FROM saved_views WHERE id=?", (vid,))
    if not v or (v["user_id"] != user["id"] and not v["shared"]):
        raise HTTPException(404, "View not found")
    if v["user_id"] != user["id"] and user["role"] != "admin":
        raise HTTPException(403, "Only the person who saved this view, or an admin, can change it")
    return v


@router.patch("/views/{vid}")
def update_view(vid: int, body: ViewPatch, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    _own_view(ctx, user, vid)
    if body.shared and user["role"] == "viewer":
        raise HTTPException(403, "Only analysts and admins can share a view with everyone")
    if body.name is not None:
        ctx.db.execute("UPDATE saved_views SET name=? WHERE id=?", (body.name.strip(), vid))
    if body.filters is not None:
        ctx.db.execute("UPDATE saved_views SET filters=? WHERE id=?", (json.dumps(ops.clean_filters(body.filters)), vid))
    if body.shared is not None:
        ctx.db.execute("UPDATE saved_views SET shared=? WHERE id=?", (int(body.shared), vid))
    if body.position is not None:
        ctx.db.execute("UPDATE saved_views SET position=? WHERE id=?", (body.position, vid))
    ctx.db.audit(user["username"], "view.update", str(vid), body.model_dump(exclude_none=True))
    return next(v for v in _views_for(ctx, user) if v["id"] == vid)


@router.delete("/views/{vid}", status_code=204)
def delete_view(vid: int, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    v = _own_view(ctx, user, vid)
    ctx.db.execute("DELETE FROM saved_views WHERE id=?", (vid,))
    ctx.db.audit(user["username"], "view.delete", str(vid), {"name": v["name"]})
    return Response(status_code=204)


# ---------------- activity and comments ----------------
@router.get("/incidents/{iid}/activity")
def get_activity(iid: int, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return ops.activity(ctx.db, _incident(ctx, iid))


class CommentIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    post_to_teams: bool = False


def _post_comment(ctx: AppContext, cid: int, inc: dict, author: str, text: str, transport=None) -> None:
    cfg = integ.get_secrets(ctx)["slack"]
    url = cfg.get("url") or ""
    status = "failed"
    if cfg.get("enabled") and url and not validate_webhook(url):
        base = ctx.settings.public_url
        link = f"\n{base}/#/incidents/{inc['id']}" if base else ""
        msg = (f"[LogFix] {markup_safe(author)} on #{inc['id']} {untrusted_text(redact(inc['title']))}:\n"
               f"{markup_safe(redact(text))}")[:3500] + link
        try:
            with httpx.Client(transport=transport, timeout=10) as c:
                status = "teams" if c.post(url, json={"text": msg}).status_code < 300 else "failed"
        except httpx.HTTPError:
            status = "failed"
    ctx.db.execute("UPDATE incident_comments SET posted_to=? WHERE id=?", (status, cid))


@router.post("/incidents/{iid}/comments", status_code=201)
def add_comment(iid: int, body: CommentIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    inc = _incident(ctx, iid)
    if not body.text.strip():
        raise HTTPException(400, "Write something first")
    cid = ops.add_comment(ctx.db, iid, user["username"], body.text)
    ctx.db.execute("UPDATE incidents SET updated_at=? WHERE id=?", (now_iso(), iid))
    if body.post_to_teams:
        cfg = integ.get_secrets(ctx)["slack"]
        if not (cfg.get("enabled") and cfg.get("url")):
            ctx.db.execute("UPDATE incident_comments SET posted_to='not_set_up' WHERE id=?", (cid,))
        else:
            ctx.db.execute("UPDATE incident_comments SET posted_to='sending' WHERE id=?", (cid,))
            text = ctx.db.one("SELECT text FROM incident_comments WHERE id=?", (cid,))["text"]
            if getattr(ctx.settings, "inline_jobs", False):
                _post_comment(ctx, cid, inc, user["username"], text)
            else:
                threading.Thread(target=_post_comment, args=(ctx, cid, inc, user["username"], text), daemon=True).start()
    ctx.db.audit(user["username"], "incident.comment", str(iid), {"comment": cid})
    return ctx.db.one("SELECT * FROM incident_comments WHERE id=?", (cid,))


@router.delete("/incidents/{iid}/comments/{cid}", status_code=204)
def delete_comment(iid: int, cid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    c = ctx.db.one("SELECT * FROM incident_comments WHERE id=? AND incident_id=?", (cid, iid))
    if not c:
        raise HTTPException(404, "Comment not found")
    if c["author"] != user["username"] and user["role"] != "admin":
        raise HTTPException(403, "Only the author or an admin can delete a comment")
    ctx.db.execute("DELETE FROM incident_comments WHERE id=?", (cid,))
    ctx.db.audit(user["username"], "incident.comment.delete", str(iid), {"comment": cid, "author": c["author"]})
    return Response(status_code=204)


# ---------------- map and similar ----------------
@router.get("/incidents/{iid}/map")
def incident_map(iid: int, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return ops.service_map(ctx.db, _incident(ctx, iid))


@router.get("/incidents/{iid}/similar")
def incident_similar(iid: int, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return ops.similar(ctx.db, _incident(ctx, iid))


# ---------------- admin settings ----------------
class IncidentSettingsIn(BaseModel):
    targets: dict[str, int] | None = None
    teams: list[str] | None = Field(default=None, max_length=100)
    deps_text: str | None = Field(default=None, max_length=40000)


def _settings_out(ctx: AppContext) -> dict:
    deps = ops.get_deps(ctx.db)
    return {"targets": ops.get_targets(ctx.db), "defaults": ops.DEFAULT_TARGETS, "teams": ops.get_teams(ctx.db),
            "deps": deps, "deps_text": "\n".join(f"{a} -> {b}" for a, b in deps)}


@router.get("/settings/incidents")
def get_incident_settings(_: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return _settings_out(ctx)


@router.put("/settings/incidents")
def put_incident_settings(body: IncidentSettingsIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    if body.targets is not None:
        bad = [k for k, v in body.targets.items() if k not in ops.DEFAULT_TARGETS or not 1 <= v <= ops.MAX_TARGET]
        if bad:
            raise HTTPException(400, f"Targets must be between 1 minute and 90 days, for known severities (check {', '.join(bad)})")
        ctx.db.set_setting("incident_targets", {**ops.get_targets(ctx.db), **body.targets})
    if body.teams is not None:
        teams = []
        for t in body.teams:
            t = (t or "").strip()
            if not t:
                continue
            if len(t) > 60:
                raise HTTPException(400, "Team names can be at most 60 characters")
            if t not in teams:
                teams.append(t)
        ctx.db.set_setting("incident_teams", teams)
    if body.deps_text is not None:
        try:
            ctx.db.set_setting("service_deps", ops.parse_deps(body.deps_text))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    ctx.db.audit(admin["username"], "settings.incidents", None,
                 {k: v for k, v in body.model_dump(exclude_none=True).items() if k != "deps_text"} | ({"deps": True} if body.deps_text is not None else {}))
    return _settings_out(ctx)
