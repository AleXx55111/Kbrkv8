"""Flows: agents connected into steps, with branches and approval pauses, run on LangGraph.

A flow starts (by hand, on a new incident, on a CI/CD failure, or on a schedule) and runs up to 8 steps:
  agent        ask one of your agents (its approved version), with a prompt that can use the incident and earlier answers
  investigate  run LogFix's own root-cause investigator on the incident
  branch       pick the next step from a rule: the incident's severity, service or source, or an agent's answer field
  approval     pause until a person approves (hours later is fine: the state is saved), then carry on
  action       add an incident comment, post to Teams / Slack, or send an event to an automation tool an admin set up

Safety rules, checked when a flow is saved and again while it runs:
  - at most 8 steps, no loops, every step reachable
  - anything that leaves LogFix (Teams / Slack, outgoing events) must come after an approval on every path
  - agents run read-only with their own tools, source limits and daily caps; a token limit and a time limit per run
  - team flows need an admin's approval; a flow is switched on only after a test run of its current version
  - test runs never post anything and never wait: they show what each step would do
LangGraph keeps each run's state in its own SQLite file, so a run waiting for approval survives a restart."""
from __future__ import annotations

import hashlib
import hmac
import json
import operator
import re
import sqlite3
import threading
import time
from datetime import timedelta
from typing import Annotated, Any, TypedDict

import httpx

from ..context import AppContext
from ..db import now_iso, parse_ts, to_iso, utcnow
from ..redact import redact
from ..security import role_allows

MAX_STEPS = 8
STEP_TYPES = ("agent", "investigate", "branch", "approval", "action")
START_TYPES = ("manual", "incident", "ci_failure", "schedule")
ACTIONS = ("comment", "teams", "event")
LEAVES_LOGFIX = {"teams", "event"}
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
DEFAULT_TOKEN_CAP, MAX_TOKEN_CAP = 100_000, 1_000_000
RUN_DEADLINE_S = 900
RUNS_PER_FLOW_PER_HOUR = 20
_ID = re.compile(r"^[a-z][a-z0-9_]{0,19}$")
_VAR = re.compile(r"\{([a-z][a-z0-9_]*)(?:\.([a-z][a-z0-9_]*))?\}")


class FlowError(ValueError):
    pass


# ---------------------------------------------------------------- definition checks
def _agent_usable_by(agent: dict | None, owner: dict, scope: str) -> str | None:
    from ..agents import custom
    if not agent:
        return "agent not found"
    if not agent.get("in_use"):
        return f"agent '{agent['name']}' has no approved version yet"
    if scope == "team" and agent["scope"] != "team":
        return f"agent '{agent['name']}' is personal: a team flow can only use team agents"
    if not custom.can_use(agent, owner):
        return f"you can't use agent '{agent['name']}'"
    return None


def hooks(db) -> list[dict]:
    return list(db.get_setting("automation_hooks", None) or [])


def validate(actx: AppContext, definition: dict, owner: dict, scope: str) -> dict:
    """A cleaned copy of the definition, or FlowError with a plain-English reason."""
    from ..agents import custom
    if not isinstance(definition, dict):
        raise FlowError("The flow definition is missing")
    start = definition.get("start") or {"type": "manual"}
    st = str(start.get("type") or "manual")
    if st not in START_TYPES:
        raise FlowError(f"Start must be one of: {', '.join(START_TYPES)}")
    cs: dict[str, Any] = {"type": st}
    if st == "incident":
        sev = [s for s in (start.get("severities") or ["CRITICAL", "HIGH"]) if s in SEVERITIES]
        if not sev:
            raise FlowError("Pick at least one severity that starts the flow")
        cs["severities"] = sev
        cs["services"] = [str(s).strip()[:80] for s in start.get("services") or [] if str(s).strip()][:20]
    if st in ("incident", "ci_failure"):
        have = {r["id"] for r in actx.db.query("SELECT id FROM sources")}
        cs["sources"] = sorted({int(s) for s in start.get("sources") or [] if int(s) in have})
    if st == "schedule":
        every = start.get("every") or "daily"
        if every not in ("daily", "hourly"):
            raise FlowError("A schedule runs daily or hourly")
        cs["every"] = every
        if every == "daily":
            at = str(start.get("at") or "09:00")
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
                raise FlowError("Daily time must look like 09:00 (UTC)")
            cs["at"] = at
    limits = definition.get("limits") or {}
    try:
        cap = int(limits.get("token_cap") or DEFAULT_TOKEN_CAP)
    except (TypeError, ValueError):
        cap = DEFAULT_TOKEN_CAP
    cap = max(10_000, min(MAX_TOKEN_CAP, cap))

    raw = definition.get("steps") or []
    if not 1 <= len(raw) <= MAX_STEPS:
        raise FlowError(f"A flow has 1 to {MAX_STEPS} steps")
    ids = [str(s.get("id") or "") for s in raw]
    for i in ids:
        if not _ID.match(i):
            raise FlowError(f"Step id '{i}': use lower-case letters, numbers and _ (up to 20)")
    if len(set(ids)) != len(ids):
        raise FlowError("Each step needs its own id")
    known = set(ids)
    hook_names = {h["name"] for h in hooks(actx.db)}

    def nxt(v, sid):
        if v in (None, "", "end"):
            return None
        if v not in known:
            raise FlowError(f"Step '{sid}' goes to '{v}', which doesn't exist")
        if v == sid:
            raise FlowError(f"Step '{sid}' can't go to itself")
        return v

    steps, by_id = [], {}
    for s in raw:
        sid, kind = s["id"], s.get("type")
        if kind not in STEP_TYPES:
            raise FlowError(f"Step '{sid}': type must be one of {', '.join(STEP_TYPES)}")
        d = {"id": sid, "type": kind, "name": str(s.get("name") or sid).strip()[:60]}
        if kind == "agent":
            try:
                aid = int(s.get("agent_id"))
            except (TypeError, ValueError):
                raise FlowError(f"Step '{sid}': choose an agent") from None
            err = _agent_usable_by(custom.get_agent(actx, aid), owner, scope)
            if err:
                raise FlowError(f"Step '{sid}': {err}")
            d["agent_id"] = aid
            d["prompt"] = str(s.get("prompt") or "{incident}").strip()[:2000]
        elif kind == "approval":
            d["message"] = str(s.get("message") or "").strip()[:1000]
            d["role"] = s.get("role") if s.get("role") in ("analyst", "admin") else "analyst"
        elif kind == "action":
            if s.get("action") not in ACTIONS:
                raise FlowError(f"Step '{sid}': action must be one of {', '.join(ACTIONS)}")
            d["action"] = s["action"]
            d["text"] = str(s.get("text") or "{last.answer}").strip()[:2000]
            if d["action"] == "event":
                if s.get("hook") not in hook_names:
                    raise FlowError(f"Step '{sid}': choose an automation hook an admin has set up")
                d["hook"] = s["hook"]
        if kind == "branch":
            on = str(s.get("on") or "")
            d["on"] = on
            cases = s.get("cases") or []
            if not 1 <= len(cases) <= 6:
                raise FlowError(f"Branch '{sid}' needs 1 to 6 cases")
            d["cases"] = [{"equals": str(c.get("equals") or "").strip()[:40], "next": nxt(c.get("next"), sid)} for c in cases]
            if any(not c["equals"] for c in d["cases"]):
                raise FlowError(f"Branch '{sid}': every case needs a value")
            d["else"] = nxt(s.get("else"), sid)
        else:
            d["next"] = nxt(s.get("next"), sid)
        steps.append(d)
        by_id[sid] = d

    # branch rules refer to real things
    for d in steps:
        if d["type"] != "branch":
            continue
        on = d["on"]
        if on in ("incident.severity", "incident.service", "incident.source"):
            continue
        m = re.fullmatch(r"([a-z][a-z0-9_]*)\.([a-z][a-z0-9_]*)", on)
        src = by_id.get(m.group(1)) if m else None
        if not src or src["type"] != "agent":
            raise FlowError(f"Branch '{d['id']}': branch on the incident's severity, service or source, or on an agent step's answer field")
        ag = custom.get_agent(actx, src["agent_id"])
        fields = {f["name"]: f for f in ((ag or {}).get("in_use") or {}).get("answer_fields") or []}
        f = fields.get(m.group(2))
        if not f:
            raise FlowError(f"Branch '{d['id']}': agent '{(ag or {}).get('name')}' has no answer field '{m.group(2)}'")
        if f["kind"] == "choice":
            bad = [c["equals"] for c in d["cases"] if c["equals"].lower() not in {x.lower() for x in f["choices"]}]
            if bad:
                raise FlowError(f"Branch '{d['id']}': {', '.join(bad)} is not one of {', '.join(f['choices'])}")

    def outs(d):
        return [c["next"] for c in d["cases"]] + [d["else"]] if d["type"] == "branch" else [d.get("next")]

    # no loops
    color: dict[str, int] = {}

    def dfs(sid):
        color[sid] = 1
        for n in outs(by_id[sid]):
            if n is None:
                continue
            if color.get(n) == 1:
                raise FlowError(f"Loop found at step '{n}': flows can't loop")
            if not color.get(n):
                dfs(n)
        color[sid] = 2
    dfs(steps[0]["id"])
    unreachable = [s["id"] for s in steps if s["id"] not in color]
    if unreachable:
        raise FlowError(f"Not reachable from the first step: {', '.join(unreachable)}")
    # anything leaving LogFix needs an approval before it, on every path
    free, todo = set(), [steps[0]["id"]]
    while todo:
        sid = todo.pop()
        if sid in free:
            continue
        free.add(sid)
        if by_id[sid]["type"] != "approval":
            todo += [n for n in outs(by_id[sid]) if n]
    for d in steps:
        if d["type"] == "action" and d["action"] in LEAVES_LOGFIX and d["id"] in free:
            raise FlowError(f"Step '{d['id']}' posts outside LogFix: put an approval step before it on every path")
    needs_incident = [d["id"] for d in steps if d["type"] == "investigate" or (d["type"] == "action" and d["action"] == "comment")
                      or (d["type"] == "branch" and d["on"].startswith("incident."))]
    if needs_incident and st == "schedule":
        raise FlowError(f"Steps {', '.join(needs_incident)} need an incident, but a scheduled flow has none")
    return {"start": cs, "steps": steps, "limits": {"token_cap": cap}}


def def_hash(definition: dict) -> str:
    return hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- text for prompts and posts
def incident_text(db, iid: int | None) -> str:
    if not iid:
        return "(no incident)"
    i = db.one("SELECT i.*, s.name AS source_name FROM incidents i LEFT JOIN sources s ON s.id=i.source_id WHERE i.id=?", (iid,))
    if not i:
        return "(incident not found)"
    return (f"Incident #{i['id']}: {i['title']}\nService: {i['service']}, severity {i['severity']}, priority {i.get('priority') or '-'}, "
            f"{i['event_count']} events, first seen {i['first_seen']}, last seen {i['last_seen']}, source {i.get('source_name') or '-'}, "
            f"status {i['status']}.")


def digest_text(db) -> str:
    """The morning-digest facts LogFix works out itself (no AI): open urgent incidents, clocks running out, repeats."""
    from .incident_ops import decorate, get_targets
    rows = db.query("SELECT * FROM incidents WHERE status IN ('open','investigating') AND COALESCE(inbox_state,'active')='active' "
                    "ORDER BY CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1 ELSE 2 END, last_seen DESC LIMIT 60")
    urgent = [r for r in rows if r.get("priority") in ("P1", "P2") or r["severity"] in ("CRITICAL", "HIGH")][:10]
    targets = get_targets(db)
    late = [r for r in (decorate(dict(x), targets) for x in rows) if r.get("target_state") in ("soon", "past")][:10]
    day = to_iso(utcnow() - timedelta(hours=24))
    rep = db.query("SELECT service, COUNT(*) AS n FROM incidents WHERE first_seen>=? GROUP BY service HAVING n>=2 ORDER BY n DESC LIMIT 5", (day,))
    lines = [f"Open incidents: {len(rows)}. Urgent (P1/P2 or high severity): {len(urgent)}."]
    lines += [f"- #{r['id']} {r['severity']} {r['service']}: {r['title'][:120]}" for r in urgent]
    lines.append(f"Resolve-by targets about to be missed or missed: {len(late)}.")
    lines += [f"- #{r['id']} {r['service']}: {r.get('target_state')}" for r in late]
    lines.append("Services with repeated incidents in the last 24 hours: " + (", ".join(f"{r['service']} ({r['n']})" for r in rep) or "none") + ".")
    return "\n".join(lines)


def render(text: str, state: dict, db) -> str:
    out = state.get("outputs") or {}
    inc = state.get("incident") or {}

    def one(m: re.Match) -> str:
        a, b = m.group(1), m.group(2)
        if a == "incident":
            return state.get("incident_text") or "" if not b else str(inc.get({"source": "source_name"}.get(b, b)) or "")
        if a == "digest":
            return state.get("digest") or ""
        src = out.get(state.get("last")) if a == "last" else out.get(a)
        if src is None:
            return ""
        if b in (None, "answer"):
            return str(src.get("answer") or "")
        return str((src.get("fields") or {}).get(b) or "")
    return _VAR.sub(one, text or "")


# ---------------------------------------------------------------- state
def _merge(a: dict | None, b: dict | None) -> dict:
    return {**(a or {}), **(b or {})}


class FlowState(TypedDict, total=False):
    run_id: int
    incident_id: int | None
    incident: dict
    incident_text: str
    digest: str
    outputs: Annotated[dict, _merge]
    last: str
    approved: Annotated[list, operator.add]
    tokens: Annotated[int, operator.add]
    halt: dict


# ---------------------------------------------------------------- engine
class FlowEngine:
    def __init__(self, actx: AppContext):
        self.actx = actx
        self._saver = None
        self._lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(2)
        self.deadline: dict[int, float] = {}
        # runs cut off by a restart can't continue; a run waiting for approval can (its state is on disk)
        actx.db.execute("UPDATE flow_runs SET status='failed', error='the server restarted during this run', finished_at=? "
                        "WHERE status='running'", (now_iso(),))

    def saver(self):
        with self._lock:
            if self._saver is None:
                from langgraph.checkpoint.sqlite import SqliteSaver
                conn = sqlite3.connect(str(self.actx.settings.data_dir / "flows-state.sqlite"), check_same_thread=False)
                self._saver = SqliteSaver(conn)
            return self._saver

    # ----- graph -----
    def graph(self, definition: dict, flow: dict, test: bool):
        from langgraph.graph import END, START, StateGraph
        g = StateGraph(FlowState)
        steps = definition["steps"]
        for s in steps:
            g.add_node(s["id"], self._node(s, flow, definition, test))
        g.add_edge(START, steps[0]["id"])
        for s in steps:
            if s["type"] == "branch":
                targets = {c["next"] or END for c in s["cases"]} | {s["else"] or END}
                g.add_conditional_edges(s["id"], self._router(s), {t: t for t in targets})
            else:
                nxt = s.get("next") or END
                g.add_conditional_edges(s["id"], lambda st, n=nxt: END if st.get("halt") else n, {nxt: nxt, END: END})
        return g.compile(checkpointer=self.saver())

    def _router(self, s: dict):
        from langgraph.graph import END

        def route(st: dict) -> str:
            if st.get("halt"):
                return END
            return (st.get("outputs") or {}).get(s["id"], {}).get("went_to") or END
        return route

    # ----- steps -----
    def _step_row(self, run_id: int, s: dict) -> int:
        return self.actx.db.execute("INSERT INTO flow_steps(run_id,step_id,kind,name,status,started_at) VALUES(?,?,?,?,?,?)",
                                    (run_id, s["id"], s["type"], s["name"], "running", now_iso()))

    def _step_done(self, row: int, t0: float, status: str, output: Any = None, error: str | None = None, tokens: int = 0) -> None:
        self.actx.db.execute("UPDATE flow_steps SET status=?, finished_at=?, ms=?, tokens=?, output=?, error=? WHERE id=?",
                             (status, now_iso(), int((time.monotonic() - t0) * 1000), tokens,
                              json.dumps(output, default=str)[:20000] if output is not None else None,
                              redact(error)[:500] if error else None, row))

    def _node(self, s: dict, flow: dict, definition: dict, test: bool):
        from ..services import tracing
        cap = definition["limits"]["token_cap"]

        def node(st: dict) -> dict:
            run_id = st["run_id"]
            if s["type"] == "approval":
                return self._approval(st, s, flow, test)
            if time.monotonic() > self.deadline.get(run_id, float("inf")):
                return {"halt": {"status": "failed", "error": f"time limit reached before step '{s['name']}'"}}
            if s["type"] in ("agent", "investigate") and (st.get("tokens") or 0) >= cap:
                return {"halt": {"status": "failed", "error": f"token limit ({cap:,}) reached before step '{s['name']}'"}}
            row, t0 = self._step_row(run_id, s), time.monotonic()
            with tracing.span(f"Flow step · {s['name']}", "chain", {"step": s["id"], "type": s["type"]}) as sp:
                try:
                    upd = getattr(self, f"_{s['type']}")(st, s, flow, test)
                except Exception as e:  # noqa: BLE001  one failing step stops the run, with the reason on record
                    msg = str(e) if isinstance(e, FlowError) else f"{type(e).__name__}: {e}"
                    self._step_done(row, t0, "failed", error=msg)
                    sp.end(error=msg)
                    return {"halt": {"status": "failed", "error": f"step '{s['name']}' failed: {redact(msg)[:300]}"}}
                out = (upd.get("outputs") or {}).get(s["id"])
                status = "skipped" if (out or {}).get("dry_run") else "ok"
                self._step_done(row, t0, status, out, tokens=upd.get("tokens") or 0)
                sp.end(outputs=out or {})
            return upd
        return node

    def _agent(self, st: dict, s: dict, flow: dict, test: bool) -> dict:
        from ..agents import custom
        from ..agents.framework import AgentContext, run_agent
        row = custom.get_agent(self.actx, s["agent_id"])
        owner = self._owner(flow)
        err = _agent_usable_by(row, owner, flow["scope"])
        if err:
            raise FlowError(err)
        agent = custom.runtime(row)
        blocked = custom.over_cap(self.actx, agent)
        if blocked:
            raise FlowError(blocked)
        prompt = render(s.get("prompt") or "{incident}", st, self.actx.db)
        steps, tokens = custom.limits(agent, None)
        with self.slots:
            res = run_agent(custom.provider_for(self.actx, agent), custom.build_system(agent), [{"role": "user", "content": prompt}],
                            custom.agent_tools(agent), AgentContext(app=self.actx, user=owner["username"],
                                                                    extra={"allowed_sources": custom.allowed_sources(agent)}),
                            max_steps=steps, max_tokens=tokens, trace_name=f"Flow agent · {agent['name']}")
        if res.error:
            raise FlowError(f"the agent's model failed: {res.error}")
        answer, fields, problems = custom.extract_fields(agent.get("answer_fields") or [], res.text or "")
        used = int(res.usage.get("input", 0)) + int(res.usage.get("output", 0))
        return {"outputs": {s["id"]: {"answer": answer, "fields": fields, "field_problems": problems, "agent": agent["name"],
                                      "agent_version": agent.get("in_use_version")}}, "last": s["id"], "tokens": used}

    def _investigate(self, st: dict, s: dict, flow: dict, test: bool) -> dict:
        from ..agents.investigator import run_investigation
        iid = st.get("incident_id")
        if not iid:
            raise FlowError("this step needs an incident")
        inv = self.actx.db.one("SELECT * FROM investigations WHERE id=?", (run_investigation(self.actx, iid, user=flow["owner_name"],
                                                                                              tag=f"flow:{flow['id']}"),))
        if inv["status"] != "done":
            raise FlowError(f"the investigation failed: {inv.get('error')}")
        r = json.loads(inv["result"] or "{}")
        answer = f"{r.get('summary') or ''}\nRoot cause: {r.get('root_cause') or 'unknown'} (confidence {r.get('confidence') or '-'})"
        used = int((r.get("usage") or {}).get("input", 0)) + int((r.get("usage") or {}).get("output", 0))
        return {"outputs": {s["id"]: {"answer": answer.strip(), "fields": {"confidence": r.get("confidence")}, "investigation_id": inv["id"]}},
                "last": s["id"], "tokens": used}

    def _branch(self, st: dict, s: dict, flow: dict, test: bool) -> dict:
        on = s["on"]
        if on.startswith("incident."):
            inc = st.get("incident") or {}
            value = inc.get({"incident.severity": "severity", "incident.service": "service", "incident.source": "source_name"}[on])
        else:
            sid, field = on.split(".", 1)
            value = (((st.get("outputs") or {}).get(sid) or {}).get("fields") or {}).get(field)
        hit = next((c for c in s["cases"] if value is not None and str(value).lower() == c["equals"].lower()), None)
        went = (hit or {}).get("next") if hit else s.get("else")
        from langgraph.graph import END
        return {"outputs": {s["id"]: {"value": value, "matched": hit["equals"] if hit else "else", "went_to": went or END}}}

    def _approval(self, st: dict, s: dict, flow: dict, test: bool) -> dict:
        from langgraph.types import interrupt
        db, run_id = self.actx.db, st["run_id"]
        message = render(s.get("message") or "Carry on with the next step?", st, db)[:2000]
        if test:
            row, t0 = self._step_row(run_id, s), time.monotonic()
            out = {"dry_run": True, "approved": True, "note": "test run: a real run would wait here for approval", "message": message}
            self._step_done(row, t0, "skipped", out)
            return {"outputs": {s["id"]: out}, "approved": [s["id"]]}
        if not db.one("SELECT id FROM flow_approvals WHERE run_id=? AND step_id=?", (run_id, s["id"])):
            db.execute("INSERT OR IGNORE INTO flow_approvals(run_id,flow_id,step_id,title,message,role,requested_at) VALUES(?,?,?,?,?,?,?)",
                       (run_id, flow["id"], s["id"], f"{flow['name']}: {s['name']}", redact(message), s["role"], now_iso()))
            db.execute("UPDATE flow_runs SET status='waiting' WHERE id=?", (run_id,))
            db.execute("INSERT INTO flow_steps(run_id,step_id,kind,name,status,started_at) VALUES(?,?,?,?,?,?)",
                       (run_id, s["id"], "approval", s["name"], "waiting", now_iso()))
        decision = interrupt({"step": s["id"], "message": message})          # pauses here; resumed by decide()
        ok = bool((decision or {}).get("approved"))
        db.execute("UPDATE flow_steps SET status=?, finished_at=?, output=? WHERE run_id=? AND step_id=? AND status='waiting'",
                   ("ok" if ok else "rejected", now_iso(), json.dumps(decision), run_id, s["id"]))
        db.execute("UPDATE flow_runs SET status='running' WHERE id=?", (run_id,))
        self.deadline[run_id] = time.monotonic() + RUN_DEADLINE_S             # waiting time doesn't count
        upd: dict = {"outputs": {s["id"]: {"approved": ok, "by": decision.get("by"), "note": decision.get("note")}}}
        if ok:
            upd["approved"] = [s["id"]]
        else:
            upd["halt"] = {"status": "rejected", "error": f"{decision.get('by')} did not approve '{s['name']}'"
                                                         + (f": {decision.get('note')}" if decision.get("note") else "")}
        return upd

    def _action(self, st: dict, s: dict, flow: dict, test: bool) -> dict:
        from . import integrations as integ
        from .notify import markup_safe, untrusted_text, validate_webhook
        db = self.actx.db
        text = redact(render(s.get("text") or "{last.answer}", st, db)).strip()[:3000] or "(empty)"
        if s["action"] in LEAVES_LOGFIX and not st.get("approved"):
            raise FlowError("nothing was approved before this step, so it was not sent")        # defence in depth
        out = {"action": s["action"], "text": text[:1500]}
        iid = st.get("incident_id")
        problem = None                       # checked in test runs too, so a test warns before a real run fails
        if s["action"] == "comment" and not iid:
            problem = "this step needs an incident"
        elif s["action"] == "teams":
            cfg = integ.get_secrets(self.actx)["slack"]
            if not (cfg.get("enabled") and cfg.get("url")) or validate_webhook(cfg.get("url") or ""):
                problem = "Teams / Slack is not set up in Administration > Integrations"
        elif s["action"] == "event":
            hook = next((h for h in hooks(db) if h["name"] == s.get("hook")), None)
            if not hook or validate_webhook(hook["url"]):
                problem = "the automation hook is missing or not allowed"
        if test:
            note = "test run: nothing was sent" + (f". A real run would fail here: {problem}" if problem else "")
            return {"outputs": {s["id"]: {**out, "dry_run": True, "note": note, **({"warning": problem} if problem else {})}}}
        if problem:
            raise FlowError(problem)
        if s["action"] == "comment":
            db.execute("INSERT INTO incident_comments(incident_id,ts,author,text,posted_to) VALUES(?,?,?,?,?)",
                       (iid, now_iso(), f"flow: {flow['name']}"[:80], text, "flow"))
            out["posted"] = "comment"
        elif s["action"] == "teams":
            url = integ.get_secrets(self.actx)["slack"]["url"]
            base = self.actx.settings.public_url
            link = f"\n{base}/#/incidents/{iid}" if base and iid else ""
            msg = f"[LogFix flow: {markup_safe(flow['name'])}]\n{untrusted_text(text)}"[:3500] + link
            r = httpx.post(url, json={"text": msg}, timeout=10)
            if r.status_code >= 300:
                raise FlowError(f"Teams / Slack answered HTTP {r.status_code}")
            out["posted"] = "teams"
        else:
            hook = next(h for h in hooks(db) if h["name"] == s.get("hook"))
            inc = st.get("incident") or {}
            body = json.dumps({"flow": flow["name"], "flow_id": flow["id"], "run_id": st["run_id"], "text": text,
                               "incident": {k: inc.get(k) for k in ("id", "title", "service", "severity", "priority")} if inc else None,
                               "fields": {k: v.get("fields") for k, v in (st.get("outputs") or {}).items() if v.get("fields")}},
                              default=str)
            sig = hmac.new((hook.get("secret") or "").encode(), body.encode(), hashlib.sha256).hexdigest()
            r = httpx.post(hook["url"], content=body, timeout=10,
                           headers={"Content-Type": "application/json", "X-LogFix-Signature": f"sha256={sig}"})
            if r.status_code >= 300:
                raise FlowError(f"the automation tool answered HTTP {r.status_code}")
            out["posted"] = f"event:{hook['name']}"
        db.audit(f"flow:{flow['id']}", f"flow.action.{s['action']}", str(iid or ""), {"run": st["run_id"], "step": s["id"]})
        return {"outputs": {s["id"]: out}}

    def _owner(self, flow: dict) -> dict:
        u = self.actx.db.one("SELECT id,username,role FROM users WHERE id=?", (flow["owner_id"],))
        return u or {"id": -1, "username": flow.get("owner_name") or "unknown", "role": "viewer"}

    # ----- running -----
    def start(self, flow: dict, trigger: str, incident_id: int | None = None, user: str | None = None, test: bool = False,
              wait: bool = False) -> int:
        db = self.actx.db
        src = flow["definition"] if test else flow.get("in_use")
        definition = json.loads(src) if src else None
        if not definition:
            raise FlowError("This flow has no approved version yet")
        run_id = db.execute("INSERT INTO flow_runs(flow_id,flow_version,definition,test,status,trigger,incident_id,started_by,started_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?)",
                            (flow["id"], None if test else flow.get("in_use_version"), json.dumps(definition), int(test), "running",
                             trigger, incident_id, user, now_iso()))
        inc = db.one("SELECT i.*, s.name AS source_name FROM incidents i LEFT JOIN sources s ON s.id=i.source_id WHERE i.id=?",
                     (incident_id,)) if incident_id else None
        state = {"run_id": run_id, "incident_id": incident_id, "incident": dict(inc) if inc else {},
                 "incident_text": incident_text(db, incident_id), "outputs": {}, "approved": [], "tokens": 0,
                 "digest": digest_text(db) if definition["start"]["type"] == "schedule" else ""}
        args = (run_id, flow, definition, test, state)
        if wait:
            self._run(*args)
        else:
            threading.Thread(target=self._run, args=args, daemon=True, name=f"flow-run-{run_id}").start()
        return run_id

    def _run(self, run_id: int, flow: dict, definition: dict, test: bool, payload: Any) -> None:
        from ..services import tracing
        self.deadline[run_id] = time.monotonic() + RUN_DEADLINE_S
        try:
            with tracing.span(f"Flow · {flow['name']}" + (" (test)" if test else ""), "chain", {"run_id": run_id},
                              tags=["flow"], metadata={"flow_id": flow["id"], "test": test}) as sp:
                g = self.graph(definition, flow, test)
                result = g.invoke(payload, {"configurable": {"thread_id": f"flow-run-{run_id}"}, "recursion_limit": 3 * MAX_STEPS})
                self._finish(run_id, flow, definition, test, result)
                sp.end(outputs={"status": self.actx.db.one("SELECT status FROM flow_runs WHERE id=?", (run_id,))["status"]})
        except Exception as e:  # noqa: BLE001
            self.actx.db.execute("UPDATE flow_runs SET status='failed', error=?, finished_at=? WHERE id=?",
                                 (redact(f"{type(e).__name__}: {e}")[:500], now_iso(), run_id))

    def _finish(self, run_id: int, flow: dict, definition: dict, test: bool, result: dict) -> None:
        db = self.actx.db
        if result.get("__interrupt__"):
            db.execute("UPDATE flow_runs SET status='waiting', tokens=? WHERE id=?", (int(result.get("tokens") or 0), run_id))
            return
        halt = result.get("halt") or {}
        status = halt.get("status") or "done"
        last = (result.get("outputs") or {}).get(result.get("last") or "") or {}
        db.execute("UPDATE flow_runs SET status=?, error=?, finished_at=?, tokens=?, summary=? WHERE id=?",
                   (status, halt.get("error"), now_iso(), int(result.get("tokens") or 0), str(last.get("answer") or "")[:1000], run_id))
        if test and status in ("done", "rejected"):
            db.execute("UPDATE flows SET tested_hash=? WHERE id=?", (def_hash(definition), flow["id"]))
        self.deadline.pop(run_id, None)

    def decide(self, approval_id: int, user: dict, approve: bool, note: str = "") -> dict:
        db = self.actx.db
        a = db.one("SELECT * FROM flow_approvals WHERE id=?", (approval_id,))
        if not a:
            raise FlowError("Approval not found")
        if not role_allows(user["role"], a["role"]):
            raise PermissionError(f"Only {a['role']}s and above can decide this")
        n = db.execute_rowcount("UPDATE flow_approvals SET status=?, decided_by=?, decided_at=?, note=? WHERE id=? AND status='waiting'",
                                ("approved" if approve else "rejected", user["username"], now_iso(), note[:500] or None, approval_id))
        if not n:
            raise FlowError("Someone already decided this")
        run = db.one("SELECT * FROM flow_runs WHERE id=?", (a["run_id"],))
        flow = db.one("SELECT * FROM flows WHERE id=?", (run["flow_id"],))
        from langgraph.types import Command
        db.execute("UPDATE flow_runs SET status='running' WHERE id=?", (run["id"],))
        db.audit(user["username"], f"flow.approval.{'approved' if approve else 'rejected'}", flow["name"], {"run": run["id"], "step": a["step_id"]})
        threading.Thread(target=self._run, args=(run["id"], dict(flow), json.loads(run["definition"]), False,
                                                 Command(resume={"approved": approve, "by": user["username"], "note": note[:500]})),
                         daemon=True, name=f"flow-resume-{run['id']}").start()
        return {"ok": True, "run_id": run["id"]}

    # ----- automatic starts -----
    def on_new_incident(self, iid: int) -> list[int]:
        db = self.actx.db
        from .collector import is_ci_incident
        inc = db.one("SELECT * FROM incidents WHERE id=?", (iid,))
        if not inc or inc.get("duplicate_of"):
            return []
        ci, started = is_ci_incident(db, iid), []
        for f in db.query("SELECT * FROM flows WHERE enabled=1 AND in_use IS NOT NULL"):
            d = json.loads(f["in_use"])
            stt = d["start"]
            if stt["type"] not in ("incident", "ci_failure") or (stt["type"] == "ci_failure") != ci:
                continue
            if stt["type"] == "incident" and inc["severity"] not in stt.get("severities", []):
                continue
            if stt.get("services") and inc["service"] not in stt["services"]:
                continue
            if stt.get("sources") and inc["source_id"] not in stt["sources"]:
                continue
            if db.one("SELECT id FROM flow_runs WHERE flow_id=? AND incident_id=? AND test=0", (f["id"], iid)):
                continue
            hour = to_iso(utcnow() - timedelta(hours=1))
            if db.one("SELECT COUNT(*) AS n FROM flow_runs WHERE flow_id=? AND test=0 AND started_at>=?", (f["id"], hour))["n"] >= RUNS_PER_FLOW_PER_HOUR:
                db.audit("system", "flow.rate_limited", f["name"], {"incident": iid})
                continue
            started.append(self.start(dict(f), "ci_failure" if ci else "incident", iid, user="system"))
        return started

    def due_schedules(self) -> list[int]:
        db, now, started = self.actx.db, utcnow(), []
        for f in db.query("SELECT * FROM flows WHERE enabled=1 AND in_use IS NOT NULL"):
            stt = json.loads(f["in_use"])["start"]
            if stt["type"] != "schedule":
                continue
            last = db.one("SELECT max(started_at) AS t FROM flow_runs WHERE flow_id=? AND trigger='schedule'", (f["id"],))["t"]
            last_t = parse_ts(last) if last else None
            if stt["every"] == "hourly":
                due = not last_t or now - last_t >= timedelta(hours=1)
            else:
                hh, mm = map(int, stt["at"].split(":"))
                today_at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                due = now >= today_at and (not last_t or last_t < today_at)
            if due:
                started.append(self.start(dict(f), "schedule", None, user="system"))
        return started


# ---------------------------------------------------------------- templates
TEMPLATES = {
    "triage": {
        "name": "Incident triage", "category": "Triage",
        "description": "New high and critical incidents get a label (database, deploy, network or other) and go to a specialist; "
                       "the summary goes to Teams after a person approves it.",
        "agents": {
            "triage": {"name": "Triage (flow)", "description": "Labels an incident so a flow can route it.", "tools": ["top_error_patterns", "search_logs", "error_timeline"],
                       "instructions": "Read the incident and its logs. Decide what kind of problem it is. Give a two-line reason.",
                       "answer_fields": [{"name": "label", "kind": "choice", "choices": ["database", "deploy", "network", "other"]},
                                         {"name": "confidence", "kind": "confidence"}], "category": "Triage"},
            "db": {"name": "Database helper (flow)", "description": "Database and connection pool problems.", "tools": ["search_logs", "get_log_context", "error_timeline", "search_runbooks"],
                   "instructions": "Check connection pools, slow queries, locks and recent config changes. Give 3 checks to run, most likely first.", "category": "Database"},
            "deploy": {"name": "Deploy helper (flow)", "description": "Release and pipeline problems.", "tools": ["search_logs", "error_timeline", "get_ci_failure", "find_similar_incidents"],
                       "instructions": "Find the release or pipeline change behind the errors. Say whether a rollback is the fastest fix and how to verify it.", "category": "Deploy & CI"},
        },
        "definition": {"start": {"type": "incident", "severities": ["CRITICAL", "HIGH"]}, "steps": [
            {"id": "triage", "type": "agent", "name": "Triage", "agent": "triage", "prompt": "{incident}", "next": "route"},
            {"id": "route", "type": "branch", "name": "What kind of problem?", "on": "triage.label",
             "cases": [{"equals": "database", "next": "db"}, {"equals": "deploy", "next": "deploy"}], "else": "rca"},
            {"id": "db", "type": "agent", "name": "Database checks", "agent": "db", "prompt": "{incident}\nTriage said: {triage.answer}", "next": "ok"},
            {"id": "deploy", "type": "agent", "name": "Deploy checks", "agent": "deploy", "prompt": "{incident}\nTriage said: {triage.answer}", "next": "ok"},
            {"id": "rca", "type": "investigate", "name": "Full investigation", "next": "ok"},
            {"id": "ok", "type": "approval", "name": "Approve the Teams update", "message": "Post this to Teams?\n\n{last.answer}", "next": "post"},
            {"id": "post", "type": "action", "name": "Post to Teams", "action": "teams", "text": "{incident.title}\n\n{last.answer}"},
        ]},
    },
    "deploy_failure": {
        "name": "Deploy failure helper", "category": "Deploy & CI",
        "description": "A failed build or deploy is investigated (failing step, error, what changed); a note is added to the incident "
                       "and, after approval, the team is told in Teams.",
        "agents": {},
        "definition": {"start": {"type": "ci_failure"}, "steps": [
            {"id": "rca", "type": "investigate", "name": "Investigate the failure", "next": "note"},
            {"id": "note", "type": "action", "name": "Add a note to the incident", "action": "comment", "text": "{rca.answer}", "next": "ok"},
            {"id": "ok", "type": "approval", "name": "Approve the Teams message", "message": "Tell the team?\n\n{rca.answer}", "next": "post"},
            {"id": "post", "type": "action", "name": "Post to Teams", "action": "teams", "text": "{incident.title}\n\n{rca.answer}"},
        ]},
    },
    "digest": {
        "name": "Morning digest", "category": "Reporting",
        "description": "Every day at 09:00 UTC: open urgent incidents, resolve-by targets about to be missed, and services with "
                       "repeated incidents, written up and sent to Teams after approval.",
        "agents": {
            "writer": {"name": "Digest writer (flow)", "description": "Writes the morning digest.", "tools": ["top_error_patterns", "error_timeline"],
                       "instructions": "Write a short morning digest from the facts given: what needs attention first, then the rest. "
                                       "Use bullet points. Do not invent incidents.", "category": "Reporting"},
        },
        "definition": {"start": {"type": "schedule", "every": "daily", "at": "09:00"}, "steps": [
            {"id": "write", "type": "agent", "name": "Write the digest", "agent": "writer", "prompt": "Facts for today's digest:\n{digest}", "next": "ok"},
            {"id": "ok", "type": "approval", "name": "Approve the digest", "message": "{write.answer}", "next": "post"},
            {"id": "post", "type": "action", "name": "Post to Teams", "action": "teams", "text": "Morning digest\n\n{write.answer}"},
        ]},
    },
}
