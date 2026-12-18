"""Flows API: build, test, approve, switch on, run, and decide approval steps.

Who can do what:
  - analysts and admins build flows; personal flows are the owner's, team flows need an admin's approval (four-eyes)
  - a flow is switched on (starts by itself) only after a test run of its current version; changing a personal flow
    switches it off until it is tested again; a team flow's change waits for approval while the approved version runs
  - approval steps are decided by people with the step's role (analyst by default)
  - automation hooks (outgoing events) are set up by admins only; flows refer to them by name"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..agents import custom
from ..context import AppContext
from ..db import now_iso
from ..security import role_allows
from ..services import flows as F
from ..services.notify import validate_webhook
from .deps import get_ctx, require

router = APIRouter(prefix="/api")


class FlowIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    category: str = Field(default="", max_length=40)
    scope: str = Field(default="personal", pattern="^(personal|team)$")
    definition: dict


def _owner_of(ctx: AppContext, f: dict) -> dict:
    return ctx.db.one("SELECT id,username,role FROM users WHERE id=?", (f["owner_id"],)) or {"id": -1, "username": f.get("owner_name"), "role": "viewer"}


def _can_edit(f: dict, user: dict) -> bool:
    return f["owner_id"] == user["id"] or user["role"] == "admin"


def _visible(f: dict, user: dict) -> bool:
    return f["owner_id"] == user["id"] or user["role"] == "admin" or (
        f["scope"] == "team" and bool(f.get("in_use")) and role_allows(user["role"], "analyst"))


def _get(ctx: AppContext, fid: int, user: dict) -> dict:
    f = ctx.db.one("SELECT * FROM flows WHERE id=?", (fid,))
    if not f or not _visible(f, user):
        raise HTTPException(404, "Flow not found")
    return dict(f)


def _tested(f: dict, which: str = "definition") -> bool:
    src = f.get(which)
    return bool(src and f.get("tested_hash") and f["tested_hash"] == F.def_hash(json.loads(src)))


def _out(ctx: AppContext, f: dict, user: dict) -> dict:
    d = dict(f)
    d["definition"] = json.loads(d["definition"])
    use = json.loads(d.pop("in_use")) if d.get("in_use") else None
    d["start_type"] = (use or d["definition"])["start"]["type"]
    d["has_version_in_use"] = use is not None
    d["tested"] = _tested(f)
    d["changed_since_approval"] = bool(use) and F.def_hash(use) != F.def_hash(d["definition"])
    d["enabled"] = bool(d["enabled"])
    d["can_edit"] = _can_edit(f, user)
    d["can_run"] = use is not None and role_allows(user["role"], "analyst") and _visible(f, user)
    d["can_review"] = user["role"] == "admin" and f["scope"] == "team" and f["status"] == "pending"
    last = ctx.db.one("SELECT id,status,trigger,started_at,finished_at,test FROM flow_runs WHERE flow_id=? ORDER BY id DESC LIMIT 1", (f["id"],))
    d["last_run"] = last
    d["runs"] = ctx.db.one("SELECT COUNT(*) AS n FROM flow_runs WHERE flow_id=? AND test=0", (f["id"],))["n"]
    d["waiting"] = ctx.db.one("SELECT COUNT(*) AS n FROM flow_approvals WHERE flow_id=? AND status='waiting'", (f["id"],))["n"]
    if not d["can_edit"] and use:
        d["definition"] = use                       # others see the version that runs
    return d


def _check(ctx: AppContext, body: FlowIn, owner: dict) -> dict:
    if body.category and body.category not in custom.categories(ctx.db):
        raise HTTPException(400, "Choose a category from the list (an admin manages the list)")
    try:
        return F.validate(ctx, body.definition, owner, body.scope)
    except F.FlowError as e:
        raise HTTPException(400, str(e)) from None


@router.get("/flows/options")
def options(user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    agents = []
    for r in ctx.db.query("SELECT * FROM custom_agents ORDER BY name"):
        a = custom.as_dict(r)
        if a.get("in_use") and custom.can_use(a, user):
            use = a["in_use"]
            agents.append({"id": a["id"], "name": use.get("name"), "scope": a["scope"], "version": a.get("in_use_version"),
                           "category": use.get("category") or "",
                           "choice_fields": [{"name": x["name"], "choices": x["choices"]} for x in use.get("answer_fields") or [] if x["kind"] == "choice"]})
    incidents = ctx.db.query("SELECT id,title,severity,service FROM incidents ORDER BY id DESC LIMIT 40")
    return {"agents": agents, "categories": custom.categories(ctx.db), "incidents": incidents,
            "hooks": [h["name"] for h in F.hooks(ctx.db)], "max_steps": F.MAX_STEPS, "severities": list(F.SEVERITIES),
            "sources": ctx.db.query("SELECT id,name,cloud FROM sources ORDER BY id"),
            "templates": [{"key": k, "name": t["name"], "description": t["description"], "category": t["category"],
                           "steps": len(t["definition"]["steps"]), "start": t["definition"]["start"]["type"]} for k, t in F.TEMPLATES.items()]}


@router.get("/flows")
def list_flows(view: str = "available", category: str = "", user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    rows = [dict(r) for r in ctx.db.query("SELECT * FROM flows ORDER BY updated_at DESC, id DESC")]
    if view == "mine":
        rows = [f for f in rows if f["owner_id"] == user["id"]]
    elif view in ("review", "all"):
        if user["role"] != "admin":
            raise HTTPException(403, "Requires admin role")
        if view == "review":
            rows = [f for f in rows if f["scope"] == "team" and f["status"] == "pending"]
    else:
        rows = [f for f in rows if _visible(f, user)]
    if category:
        rows = [f for f in rows if (f["category"] or "") == ("" if category == "none" else category)]
    return [_out(ctx, f, user) for f in rows]


@router.post("/flows", status_code=201)
def create_flow(body: FlowIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    d = _check(ctx, body, user)
    now = now_iso()
    personal = body.scope == "personal"
    fid = ctx.db.execute(
        "INSERT INTO flows(name,description,category,scope,status,definition,in_use,in_use_version,versions,owner_id,owner_name,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (body.name.strip(), body.description.strip(), body.category, body.scope, "active" if personal else "draft", json.dumps(d),
         json.dumps(d) if personal else None, 1 if personal else None, 1 if personal else 0, user["id"], user["username"], now, now))
    ctx.db.audit(user["username"], "flow.create", body.name, {"id": fid, "scope": body.scope})
    return _out(ctx, dict(ctx.db.one("SELECT * FROM flows WHERE id=?", (fid,))), user)


@router.get("/flows/{fid}")
def get_flow(fid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    return _out(ctx, _get(ctx, fid, user), user)


@router.put("/flows/{fid}")
def update_flow(fid: int, body: FlowIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    f = _get(ctx, fid, user)
    if not _can_edit(f, user):
        raise HTTPException(403, "Only the owner or an admin can change this flow")
    if body.scope != f["scope"]:
        raise HTTPException(400, "A flow can't switch between personal and team: make a new one")
    d = _check(ctx, body, _owner_of(ctx, f))
    changed = F.def_hash(d) != F.def_hash(json.loads(f["definition"]))
    if f["scope"] == "personal":
        ver = f["versions"] + 1 if changed else f["versions"]
        ctx.db.execute("UPDATE flows SET name=?,description=?,category=?,definition=?,in_use=?,in_use_version=?,versions=?,"
                       "enabled=CASE WHEN ? THEN 0 ELSE enabled END,updated_at=? WHERE id=?",
                       (body.name.strip(), body.description.strip(), body.category, json.dumps(d), json.dumps(d), ver, ver, int(changed), now_iso(), fid))
    else:
        status = ("pending" if f["status"] in ("approved", "pending") else f["status"]) if changed else f["status"]
        ctx.db.execute("UPDATE flows SET name=?,description=?,category=?,definition=?,status=?,updated_at=? WHERE id=?",
                       (body.name.strip(), body.description.strip(), body.category, json.dumps(d), status, now_iso(), fid))
    ctx.db.audit(user["username"], "flow.update", body.name, {"id": fid, "changed": changed})
    return _out(ctx, dict(ctx.db.one("SELECT * FROM flows WHERE id=?", (fid,))), user)


@router.delete("/flows/{fid}")
def delete_flow(fid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    f = _get(ctx, fid, user)
    if not _can_edit(f, user):
        raise HTTPException(403, "Only the owner or an admin can delete this flow")
    ctx.db.execute("UPDATE flow_approvals SET status='cancelled' WHERE flow_id=? AND status='waiting'", (fid,))
    ctx.db.execute("DELETE FROM flows WHERE id=?", (fid,))
    ctx.db.audit(user["username"], "flow.delete", f["name"], {"id": fid})
    return {"ok": True}


@router.post("/flows/{fid}/submit")
def submit(fid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    f = _get(ctx, fid, user)
    if not _can_edit(f, user) or f["scope"] != "team":
        raise HTTPException(400, "Only team flows are submitted for approval")
    if not _tested(f):
        raise HTTPException(400, "Run a test of this version first (Test run, on a past incident)")
    ctx.db.execute("UPDATE flows SET status='pending', submitted_at=?, review_note=NULL WHERE id=?", (now_iso(), fid))
    ctx.db.audit(user["username"], "flow.submit", f["name"], {"id": fid})
    return _out(ctx, dict(ctx.db.one("SELECT * FROM flows WHERE id=?", (fid,))), user)


class ReviewIn(BaseModel):
    note: str = Field(default="", max_length=500)


@router.post("/flows/{fid}/approve")
def approve(fid: int, body: ReviewIn | None = None, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    f = ctx.db.one("SELECT * FROM flows WHERE id=?", (fid,))
    if not f or f["scope"] != "team" or f["status"] != "pending":
        raise HTTPException(400, "Only team flows waiting for approval can be approved")
    if f["owner_id"] == admin["id"] and ctx.db.one("SELECT COUNT(*) AS n FROM users WHERE role='admin' AND disabled=0 AND id!=?", (admin["id"],))["n"]:
        raise HTTPException(403, "Another admin must approve a flow you built")
    if not _tested(dict(f)):
        raise HTTPException(400, "This version has not been test-run yet")
    try:      # agents may have changed since it was saved
        F.validate(ctx, json.loads(f["definition"]), _owner_of(ctx, dict(f)), "team")
    except F.FlowError as e:
        raise HTTPException(400, f"Can't approve: {e}") from None
    ver = f["versions"] + 1
    ctx.db.execute("UPDATE flows SET status='approved', in_use=definition, in_use_version=?, versions=?, reviewed_by=?, reviewed_at=?, "
                   "review_note=? WHERE id=?", (ver, ver, admin["username"], now_iso(), (body.note if body else "") or None, fid))
    ctx.db.audit(admin["username"], "flow.approved", f["name"], {"id": fid, "version": ver})
    return _out(ctx, dict(ctx.db.one("SELECT * FROM flows WHERE id=?", (fid,))), admin)


@router.post("/flows/{fid}/reject")
def reject(fid: int, body: ReviewIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    f = ctx.db.one("SELECT * FROM flows WHERE id=?", (fid,))
    if not f or f["status"] != "pending":
        raise HTTPException(400, "Only flows waiting for approval can be rejected")
    if not body.note.strip():
        raise HTTPException(400, "Say why it is rejected, so the owner can fix it")
    ctx.db.execute("UPDATE flows SET status='rejected', review_note=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                   (body.note.strip(), admin["username"], now_iso(), fid))
    ctx.db.audit(admin["username"], "flow.rejected", f["name"], {"id": fid})
    return _out(ctx, dict(ctx.db.one("SELECT * FROM flows WHERE id=?", (fid,))), admin)


class EnableIn(BaseModel):
    enabled: bool


@router.post("/flows/{fid}/enable")
def enable(fid: int, body: EnableIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    f = _get(ctx, fid, user)
    if not _can_edit(f, user):
        raise HTTPException(403, "Only the owner or an admin can switch this flow on or off")
    if body.enabled:
        if not f.get("in_use"):
            raise HTTPException(400, "This flow has no approved version yet")
        if not _tested(f, "in_use"):
            raise HTTPException(400, "Run a test of this version first, then switch it on")
        if json.loads(f["in_use"])["start"]["type"] == "manual":
            raise HTTPException(400, "This flow starts by hand: there is nothing to switch on")
    ctx.db.execute("UPDATE flows SET enabled=? WHERE id=?", (int(body.enabled), fid))
    ctx.db.audit(user["username"], "flow.enabled" if body.enabled else "flow.disabled", f["name"], {"id": fid})
    return _out(ctx, dict(ctx.db.one("SELECT * FROM flows WHERE id=?", (fid,))), user)


class RunIn(BaseModel):
    incident_id: int | None = None
    test: bool = False


def _needs_incident(d: dict) -> bool:
    return d["start"]["type"] in ("incident", "ci_failure") or any(
        s["type"] == "investigate" or (s["type"] == "action" and s.get("action") == "comment")
        or (s["type"] == "branch" and s["on"].startswith("incident.")) for s in d["steps"])


@router.post("/flows/{fid}/run")
def run_flow(fid: int, body: RunIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    f = _get(ctx, fid, user)
    if body.test and not _can_edit(f, user):
        raise HTTPException(403, "Only the owner or an admin can test-run this flow")
    if not body.test and not f.get("in_use"):
        raise HTTPException(400, "This flow has no approved version yet: test-run it, or get it approved")
    d = json.loads(f["definition"] if body.test else f["in_use"])
    if body.incident_id is not None and not ctx.db.one("SELECT id FROM incidents WHERE id=?", (body.incident_id,)):
        raise HTTPException(404, "Incident not found")
    if _needs_incident(d) and body.incident_id is None:
        raise HTTPException(400, "Pick an incident for this flow to work on")
    try:      # a test checks the draft against today's agents, permissions and hooks
        if body.test:
            F.validate(ctx, d, _owner_of(ctx, f), f["scope"])
        run_id = ctx.flows.start(f, "test" if body.test else "manual", body.incident_id, user["username"], test=body.test)
    except F.FlowError as e:
        raise HTTPException(400, str(e)) from None
    ctx.db.audit(user["username"], "flow.run", f["name"], {"id": fid, "run": run_id, "test": body.test})
    return {"run_id": run_id}


@router.get("/flows/{fid}/runs")
def runs(fid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    _get(ctx, fid, user)
    return ctx.db.query("SELECT id,flow_version,test,status,trigger,incident_id,started_by,started_at,finished_at,tokens,error,summary "
                        "FROM flow_runs WHERE flow_id=? ORDER BY id DESC LIMIT 50", (fid,))


@router.get("/flow-runs/{rid}")
def get_run(rid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    r = ctx.db.one("SELECT * FROM flow_runs WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404, "Run not found")
    f = _get(ctx, r["flow_id"], user)
    r = dict(r)
    r["definition"] = json.loads(r["definition"])
    r["flow"] = {"id": f["id"], "name": f["name"]}
    r["steps"] = ctx.db.query("SELECT step_id,kind,name,status,started_at,finished_at,ms,tokens,output,error FROM flow_steps WHERE run_id=? ORDER BY id", (rid,))
    for s in r["steps"]:
        s["output"] = json.loads(s["output"]) if s["output"] else None
    r["approvals"] = ctx.db.query("SELECT * FROM flow_approvals WHERE run_id=? ORDER BY id", (rid,))
    return r


@router.post("/flow-runs/{rid}/stop")
def stop_run(rid: int, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    r = ctx.db.one("SELECT * FROM flow_runs WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404, "Run not found")
    f = _get(ctx, r["flow_id"], user)
    if not _can_edit(f, user):
        raise HTTPException(403, "Only the owner or an admin can stop a run")
    if r["status"] not in ("running", "waiting"):
        raise HTTPException(400, f"The run is already {r['status']}")
    ctx.flows.deadline[rid] = 0                    # a running step finishes; the next one does not start
    ctx.db.execute("UPDATE flow_approvals SET status='cancelled', decided_by=?, decided_at=? WHERE run_id=? AND status='waiting'",
                   (user["username"], now_iso(), rid))
    ctx.db.execute("UPDATE flow_runs SET status='stopped', error=?, finished_at=? WHERE id=?", (f"stopped by {user['username']}", now_iso(), rid))
    ctx.db.audit(user["username"], "flow.stop", f["name"], {"run": rid})
    return {"ok": True}


@router.get("/flow-approvals")
def approvals(user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    out = []
    for a in ctx.db.query("SELECT a.*, r.incident_id, r.started_at AS run_started FROM flow_approvals a JOIN flow_runs r ON r.id=a.run_id "
                          "WHERE a.status='waiting' ORDER BY a.id DESC LIMIT 100"):
        f = ctx.db.one("SELECT * FROM flows WHERE id=?", (a["flow_id"],))
        if f and _visible(dict(f), user):
            out.append({**a, "can_decide": role_allows(user["role"], a["role"])})
    return out


class DecideIn(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=500)


@router.post("/flow-approvals/{aid}/decide")
def decide(aid: int, body: DecideIn, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    a = ctx.db.one("SELECT * FROM flow_approvals WHERE id=?", (aid,))
    if not a:
        raise HTTPException(404, "Approval not found")
    _get(ctx, a["flow_id"], user)
    if not body.approve and not body.note.strip():
        raise HTTPException(400, "Say why, so the flow's owner knows")
    try:
        return ctx.flows.decide(aid, user, body.approve, body.note.strip())
    except PermissionError as e:
        raise HTTPException(403, str(e)) from None
    except F.FlowError as e:
        raise HTTPException(409, str(e)) from None


@router.post("/flows/templates/{key}", status_code=201)
def from_template(key: str, user: dict = Depends(require("analyst")), ctx: AppContext = Depends(get_ctx)):
    """Make a personal copy of a ready-made flow, with the personal agents it needs."""
    t = F.TEMPLATES.get(key)
    if not t:
        raise HTTPException(404, "Template not found")
    cats = custom.categories(ctx.db)
    ids = {}
    for k, a in t["agents"].items():
        now = now_iso()
        aid = ctx.db.execute(
            "INSERT INTO custom_agents(name,description,instructions,tools,scope,status,owner_id,owner_name,created_at,updated_at,category,answer_fields,effort) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (a["name"], a["description"], a["instructions"], json.dumps(a["tools"]), "personal", "active", user["id"], user["username"], now, now,
             a["category"] if a["category"] in cats else "", json.dumps(a.get("answer_fields") or []), "low"))
        custom.new_version(ctx.db, custom.get_agent(ctx, aid), user["username"], f"from the '{t['name']}' template")
        ids[k] = aid
    d = json.loads(json.dumps(t["definition"]))
    for s in d["steps"]:
        if s.get("agent"):
            s["agent_id"] = ids[s.pop("agent")]
    body = FlowIn(name=t["name"], description=t["description"], category=t["category"] if t["category"] in cats else "",
                  scope="personal", definition=d)
    return create_flow(body, user, ctx)


class HookIn(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}$")
    url: str = Field(max_length=500)
    secret: str | None = Field(default=None, max_length=200)


class HooksIn(BaseModel):
    hooks: list[HookIn] = Field(max_length=20)


@router.get("/flow-hooks")
def get_hooks(admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    return [{"name": h["name"], "url": h["url"], "has_secret": bool(h.get("secret"))} for h in F.hooks(ctx.db)]


@router.put("/flow-hooks")
def put_hooks(body: HooksIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    old = {h["name"]: h for h in F.hooks(ctx.db)}
    out, seen = [], set()
    for h in body.hooks:
        if h.name in seen:
            raise HTTPException(400, f"Two hooks are called {h.name}")
        err = "an https address is required" if not h.url.strip() else validate_webhook(h.url)
        if err:
            raise HTTPException(400, f"{h.name}: {err}")
        secret = h.secret if h.secret else (old.get(h.name) or {}).get("secret") or ""
        out.append({"name": h.name, "url": h.url, "secret": secret})
        seen.add(h.name)
    used = set()
    for r in ctx.db.query("SELECT definition, in_use FROM flows"):
        for src in (r["definition"], r["in_use"]):
            for s in (json.loads(src)["steps"] if src else []):
                if s.get("action") == "event":
                    used.add(s.get("hook"))
    gone = used - seen
    if gone:
        raise HTTPException(400, f"Still used by a flow: {', '.join(sorted(gone))}")
    ctx.db.set_setting("automation_hooks", out)
    ctx.db.audit(admin["username"], "settings.flow_hooks", "flows", {"hooks": sorted(seen)})
    return get_hooks(admin, ctx)

