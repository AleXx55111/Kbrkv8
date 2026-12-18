"""Incident work management: owners, resolve targets, the list's filters, the activity timeline,
the service map and similar past incidents.

Kept out of the API module so the scheduler, the pipeline and tests can use the same rules."""
from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from datetime import timedelta

from ..db import Database, now_iso, parse_ts, to_iso, utcnow
from ..redact import redact

SEVS = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]
SEV_RANK = {s: i for i, s in enumerate(SEVS)}
# Minutes from the moment the incident is opened until it should be resolved.
DEFAULT_TARGETS = {"CRITICAL": 60, "HIGH": 240, "MEDIUM": 1440, "LOW": 4320, "INFO": 10080}
MAX_TARGET = 60 * 24 * 90
SOON = 0.75  # share of the target used before a timer turns amber


# ---------------- settings ----------------
def get_targets(db: Database) -> dict[str, int]:
    out = dict(DEFAULT_TARGETS)
    saved = db.get_setting("incident_targets") or {}
    if isinstance(saved, dict):
        for k, v in saved.items():
            if k in out and isinstance(v, (int, float)) and not isinstance(v, bool) and 1 <= v <= MAX_TARGET:
                out[k] = int(v)
    return out


def get_teams(db: Database) -> list[str]:
    t = db.get_setting("incident_teams") or []
    return [x for x in t if isinstance(x, str) and x.strip()][:100] if isinstance(t, list) else []


DEP_RE = re.compile(r"^\s*([A-Za-z0-9_.:/-]{1,80})\s*(?:->|→|=>)\s*([A-Za-z0-9_.:/-]{1,80})\s*$")


def get_deps(db: Database) -> list[tuple[str, str]]:
    d = db.get_setting("service_deps") or []
    out = []
    for x in d if isinstance(d, list) else []:
        if isinstance(x, list) and len(x) == 2 and all(isinstance(v, str) and v for v in x) and x[0] != x[1]:
            out.append((x[0], x[1]))
    return out[:500]


def parse_deps(text: str) -> list[list[str]]:
    """'api-gateway -> payment-service' per line. Raises ValueError naming the bad line."""
    out: list[list[str]] = []
    for n, line in enumerate((text or "").splitlines(), 1):
        if not line.strip() or line.strip().startswith("#"):
            continue
        m = DEP_RE.match(line)
        if not m or m.group(1) == m.group(2):
            raise ValueError(f"Line {n} is not in the form 'caller -> service it calls'")
        pair = [m.group(1), m.group(2)]
        if pair not in out:
            out.append(pair)
    if len(out) > 500:
        raise ValueError("At most 500 dependencies")
    return out


# ---------------- owners ----------------
def owner_options(db: Database) -> dict:
    users = db.query("SELECT username, display_name, role FROM users WHERE disabled=0 ORDER BY username")
    return {"users": [{"name": u["username"], "label": u["display_name"] or u["username"], "role": u["role"]} for u in users],
            "teams": get_teams(db)}


def check_owner(db: Database, owner: str | None, kind: str | None) -> tuple[str | None, str | None]:
    """Normalise an owner. Empty means unassigned. Raises ValueError when it names nobody we know."""
    owner = (owner or "").strip()
    if not owner:
        return None, None
    kind = kind or ("team" if owner in get_teams(db) else "user")
    if kind == "team":
        if owner not in get_teams(db):
            raise ValueError("That team does not exist. An admin can add it under Administration › Incidents.")
        return owner, "team"
    if kind == "user":
        if not db.one("SELECT 1 FROM users WHERE username=? AND disabled=0", (owner,)):
            raise ValueError("That user does not exist or is disabled")
        return owner, "user"
    raise ValueError("Owner kind must be user or team")


def set_owner(db: Database, iid: int, owner: str | None, kind: str | None, who: str) -> None:
    db.execute("UPDATE incidents SET owner=?, owner_kind=?, assigned_at=?, assigned_by=?, updated_at=? WHERE id=?",
               (owner, kind, now_iso() if owner else None, who if owner else None, now_iso(), iid))


# ---------------- resolve targets ----------------
def deadline_sql(targets: dict[str, int]) -> tuple[str, list]:
    """SQL for the julianday() of an incident's resolve-by moment, plus its parameters."""
    expr = "(julianday(created_at) + (CASE severity " + " ".join("WHEN ? THEN ?" for _ in SEVS) + " ELSE ? END) / 1440.0)"
    params: list = []
    for s in SEVS:
        params += [s, targets[s]]
    params.append(targets["INFO"])
    return expr, params


def decorate(inc: dict, targets: dict[str, int], now=None) -> dict:
    """Adds resolve_by, target_min, target_used (0..1+) and target_state (ok | soon | past | met | missed | done)."""
    now = now or utcnow()
    start = parse_ts(inc.get("created_at")) or parse_ts(inc.get("first_seen"))
    if not start:
        return inc
    tmin = targets.get((inc.get("severity") or "").upper(), targets["INFO"])
    due = start + timedelta(minutes=tmin)
    inc["target_min"] = tmin
    inc["resolve_by"] = to_iso(due)
    if inc.get("status") == "resolved":
        end = parse_ts(inc.get("resolved_at"))
        inc["target_used"] = round(max(0.0, (end - start).total_seconds() / (tmin * 60)), 3) if end else None
        inc["target_state"] = ("met" if end <= due else "missed") if end else "done"
    else:
        used = max(0.0, (now - start).total_seconds() / (tmin * 60))
        inc["target_used"] = round(used, 3)
        inc["target_state"] = "past" if now > due else ("soon" if used >= SOON else "ok")
    return inc


# ---------------- list filters (also used by saved views) ----------------
FILTER_KEYS = {"status", "severity", "owner", "cloud", "source_id", "service", "days", "q", "folder", "past_target", "sort"}
FOLDERS = {"all", "inbox", "unseen", "archived", "trash"}
SORTS = {"priority", "newest", "deadline", "oldest"}


def clean_filters(f: dict | None) -> dict:
    out: dict = {}
    for k, v in (f or {}).items():
        if k not in FILTER_KEYS or v in (None, "", False):
            continue
        if k == "past_target":
            out[k] = bool(v)
        elif k in ("source_id", "days"):
            try:
                n = int(v)
            except (TypeError, ValueError):
                continue
            if 0 < n <= (3650 if k == "days" else 10**9):
                out[k] = n
        elif isinstance(v, (str, int)):
            out[k] = str(v)[:120]
    if out.get("folder") and not (out["folder"] in FOLDERS or re.fullmatch(r"box:\d{1,9}", out["folder"])):
        out.pop("folder")
    if out.get("sort") not in SORTS:
        out.pop("sort", None)
    if out.get("status") not in (None, "active", "open", "acknowledged", "resolved"):
        out.pop("status")
    return out


def list_where(db: Database, user: dict, f: dict) -> tuple[str, list]:
    from . import inbox  # local import: inbox imports nothing from here, keep it that way
    where, p = inbox.view_where(f.get("folder") or "all")
    where, p = [where], list(p)
    st = f.get("status")
    if st == "active":
        where.append("status!='resolved'")
    elif st in ("open", "acknowledged", "resolved"):
        where.append("status=?")
        p.append(st)
    sevs = [s for s in str(f.get("severity") or "").upper().split(",") if s in SEVS]
    if sevs:
        where.append(f"severity IN ({','.join('?' * len(sevs))})")
        p += sevs
    owner = f.get("owner")
    if owner == "me":
        where.append("owner=?")
        p.append(user["username"])
    elif owner == "none":
        where.append("(owner IS NULL OR owner='')")
    elif owner:
        where.append("owner=?")
        p.append(owner)
    if f.get("cloud"):
        where.append("source_id IN (SELECT id FROM sources WHERE cloud=?)")
        p.append(f["cloud"])
    if f.get("source_id"):
        where.append("source_id=?")
        p.append(int(f["source_id"]))
    if f.get("service"):
        where.append("service=?")
        p.append(f["service"])
    if f.get("days"):
        where.append("last_seen>=?")
        p.append(to_iso(utcnow() - timedelta(days=int(f["days"]))))
    q = str(f.get("q") or "").strip()
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(title LIKE ? ESCAPE '\\' OR service LIKE ? ESCAPE '\\' OR CAST(id AS TEXT)=?)")
        p += [like, like, q.lstrip("#")]
    if f.get("past_target"):
        expr, ep = deadline_sql(get_targets(db))
        where.append(f"status!='resolved' AND {expr} < julianday('now')")
        p += ep
    return " AND ".join(where), p


def order_sql(db: Database, sort: str | None) -> tuple[str, list]:
    if sort == "newest":
        return "last_seen DESC", []
    if sort == "oldest":
        return "created_at ASC", []
    expr, ep = deadline_sql(get_targets(db))
    if sort == "deadline":
        return f"CASE WHEN status='resolved' THEN 1 ELSE 0 END, {expr} ASC", ep
    rank = "CASE severity " + " ".join(f"WHEN '{s}' THEN {i}" for i, s in enumerate(SEVS)) + " ELSE 9 END"
    return f"CASE WHEN status='resolved' THEN 1 ELSE 0 END, {rank}, {expr} ASC", ep


LIST_COLS = ("id,title,status,severity,priority,category,service,source_id,first_seen,last_seen,event_count,created_at,"
             "resolved_at,inbox_state,box_id,seen,seen_by,seen_at,duplicate_of,itsm_ref,itsm_url,owner,owner_kind,assigned_at,updated_at")


def list_incidents(db: Database, user: dict, f: dict, limit: int = 50, offset: int = 0) -> dict:
    where, p = list_where(db, user, f)
    total = db.one(f"SELECT COUNT(*) AS n FROM incidents WHERE {where}", p)["n"]
    order, op = order_sql(db, f.get("sort"))
    rows = db.query(f"SELECT {LIST_COLS} FROM incidents WHERE {where} ORDER BY {order}, id DESC LIMIT ? OFFSET ?",
                    p + op + [max(1, min(limit, 500)), max(0, offset)])
    targets, now = get_targets(db), utcnow()
    names = {r["id"]: (r["name"], r["cloud"]) for r in db.query("SELECT id,name,cloud FROM sources")}
    for r in rows:
        decorate(r, targets, now)
        r["source_name"], r["cloud"] = names.get(r["source_id"], (None, None))
    return {"total": total, "items": rows}


def count(db: Database, user: dict, f: dict) -> int:
    where, p = list_where(db, user, f)
    return db.one(f"SELECT COUNT(*) AS n FROM incidents WHERE {where}", p)["n"]


BUILTIN_TABS = [
    {"id": "open", "name": "All open", "filters": {"status": "active"}},
    {"id": "mine", "name": "Mine", "filters": {"status": "active", "owner": "me"}},
    {"id": "unassigned", "name": "Unassigned", "filters": {"status": "active", "owner": "none"}},
    {"id": "urgent", "name": "Critical and high", "filters": {"status": "active", "severity": "CRITICAL,HIGH"}},
    {"id": "past", "name": "Past target", "filters": {"status": "active", "past_target": True}},
]


# ---------------- activity timeline ----------------
AUDIT_ACTIONS = ("incident.update", "incident.reopen", "inbox.archive", "inbox.unarchive", "inbox.trash", "inbox.restore",
                 "inbox.move", "inbox.mute", "inbox.assign", "inbox.status", "incident.ticket")
KEY_STAGES = {"classifier", "rca_correlator", "recommender", "notifier", "documenter", "servicenow"}


def _audit_text(action: str, d) -> str | None:
    d = d if isinstance(d, dict) else {}
    if action in ("incident.update", "inbox.assign", "inbox.status"):
        parts = []
        if "owner" in d:
            parts.append(f"made {d['owner']} the owner" if d.get("owner") else "removed the owner")
        if d.get("status"):
            parts.append(f"changed the status to {d['status']}")
        if "resolution_notes" in d:
            parts.append("updated the resolution notes")
        return " and ".join(parts) or None
    return {
        "incident.reopen": "The error came back, so the incident was reopened",
        "inbox.archive": "archived it",
        "inbox.unarchive": "moved it back to the inbox",
        "inbox.trash": "moved it to Trash",
        "inbox.restore": "restored it from Trash",
        "inbox.move": "moved it to another box",
        "inbox.mute": f"muted this error{' for ' + str(d.get('hours')) + ' h' if d.get('hours') else ''}",
        "incident.ticket": "created a ServiceNow ticket",
    }.get(action)


def activity(db: Database, inc: dict, limit: int = 200) -> list[dict]:
    iid = inc["id"]
    ev: list[dict] = []
    src = db.one("SELECT name, cloud FROM sources WHERE id=?", (inc.get("source_id"),)) if inc.get("source_id") else None
    ev.append({"ts": inc["created_at"], "kind": "event", "tone": "bad", "actor": "LogFix",
               "text": f"Opened from {src['name'] if src else 'the logs'} · {inc.get('event_count') or 0} events so far"})
    for c in db.query("SELECT id, ts, author, text, posted_to FROM incident_comments WHERE incident_id=? ORDER BY id DESC LIMIT ?", (iid, limit)):
        ev.append({"ts": c["ts"], "kind": "comment", "id": c["id"], "actor": c["author"], "text": c["text"], "posted_to": c["posted_to"]})
    marks = ",".join("?" * len(AUDIT_ACTIONS))
    for a in db.query(f"SELECT ts, actor, action, detail FROM audit WHERE target=? AND action IN ({marks}) ORDER BY id DESC LIMIT ?",
                      [str(iid), *AUDIT_ACTIONS, limit]):
        try:
            d = json.loads(a["detail"]) if a["detail"] else {}
        except json.JSONDecodeError:
            d = {}
        text = _audit_text(a["action"], d)
        if text:
            ev.append({"ts": a["ts"], "kind": "event", "tone": "info", "actor": a["actor"] or "system", "text": text})
    for i in db.query("SELECT id, status, created_by, created_at, finished_at, result, error FROM investigations WHERE incident_id=? ORDER BY id DESC LIMIT 20", (iid,)):
        ev.append({"ts": i["created_at"], "kind": "event", "tone": "ai", "actor": i["created_by"] or "LogFix",
                   "text": "started an AI investigation" if i["created_by"] else "AI investigation started automatically"})
        if i["finished_at"]:
            conf = ""
            try:
                conf = (json.loads(i["result"]) or {}).get("confidence") or "" if i["result"] else ""
            except (json.JSONDecodeError, AttributeError):
                conf = ""
            ok = i["status"] == "done"
            ev.append({"ts": i["finished_at"], "kind": "event", "tone": "ai" if ok else "bad", "actor": "LogFix AI",
                       "text": (f"AI investigation finished{' · ' + conf + ' confidence' if conf else ''}" if ok else "AI investigation failed")})
    names = {}
    try:
        from .activity import AGENTS
        names = {a["id"]: a["name"] for a in AGENTS}
    except ImportError:
        pass
    for s in db.query("SELECT agent, status, finished_at, summary FROM agent_activity WHERE incident_id=? AND finished_at IS NOT NULL "
                      "ORDER BY id DESC LIMIT 60", (iid,)):
        if s["status"] == "ok" and s["agent"] not in KEY_STAGES:
            continue
        if s["status"] not in ("ok", "failed", "error"):
            continue
        summ = (s["summary"] or "").strip()
        ev.append({"ts": s["finished_at"], "kind": "event", "tone": "ai" if s["status"] == "ok" else "bad", "actor": "LogFix AI",
                   "text": f"{names.get(s['agent'], s['agent'])}: {summ[:220] if summ else s['status']}"})
    if inc.get("status") == "resolved" and inc.get("resolved_at"):
        ev.append({"ts": inc["resolved_at"], "kind": "event", "tone": "ok", "actor": "", "text": "Resolved"})
    ev.sort(key=lambda e: e["ts"] or "", reverse=True)
    return ev[:limit]


def add_comment(db: Database, iid: int, author: str, text: str) -> int:
    clean = redact(text.strip())[:4000]
    return db.execute("INSERT INTO incident_comments(incident_id, ts, author, text) VALUES(?,?,?,?)", (iid, now_iso(), author, clean))


# ---------------- service map ----------------
DEPLOY_RE = re.compile(r"\b(deploy(?:ed|ment|ing)?|rolled out|rollout|release[ds]?)\b", re.I)
VERSION_RE = re.compile(r"\bv?\d+\.\d+(?:\.\d+)?\b")
ERR_SEVS = ("HIGH", "CRITICAL")
MAX_NODES = 24


def _stem(name: str) -> str | None:
    base = re.sub(r"[-_.]?(service|svc|api|server|app|worker|fn|function)$", "", name, flags=re.I)
    return base if len(base) >= 4 and base.lower() != name.lower() else None


def _patterns(names) -> dict[str, re.Pattern]:
    out = {}
    for n in names:
        alts = [re.escape(n)]
        st = _stem(n)
        if st:
            alts.append(re.escape(st) + r"\w*")
        out[n] = re.compile(r"(?<![\w-])(?:" + "|".join(alts) + r")", re.I)
    return out


def service_map(db: Database, inc: dict) -> dict:
    root = inc.get("service")
    start = (parse_ts(inc.get("created_at")) or utcnow()) - timedelta(minutes=30)
    end = min((parse_ts(inc.get("last_seen")) or utcnow()) + timedelta(minutes=5), start + timedelta(hours=6))
    w0, w1 = to_iso(start), to_iso(end)
    out = {"root": root, "nodes": [], "edges": [], "inferred": False, "window": {"from": w0, "to": w1}}
    if not root:
        return out
    deps = get_deps(db)
    seen_services = {r["service"] for r in db.query(
        "SELECT DISTINCT service FROM logs WHERE ts>=? AND ts<=? AND service IS NOT NULL", (w0, w1))}
    known = seen_services | {a for a, _ in deps} | {b for _, b in deps} | {root}
    errors = {r["service"]: r["n"] for r in db.query(
        "SELECT service, COUNT(*) AS n FROM logs WHERE ts>=? AND ts<=? AND severity IN ('HIGH','CRITICAL') "
        "AND service IS NOT NULL GROUP BY service", (w0, w1))}

    # A failing service whose error lines name another service depends on it ("Upstream payment-service timed out").
    pats = _patterns(known)
    hits: dict[tuple[str, str], int] = defaultdict(int)
    for r in db.query("SELECT service, message FROM logs WHERE ts>=? AND ts<=? AND severity IN ('HIGH','CRITICAL') "
                      "AND service IS NOT NULL ORDER BY ts DESC LIMIT 3000", (w0, w1)):
        msg = r["message"] or ""
        for b, p in pats.items():
            if b != r["service"] and p.search(msg):
                hits[(r["service"], b)] += 1
    edges: dict[tuple[str, str], str] = {k: "inferred" for k, n in hits.items() if n >= 2}
    for a, b in deps:
        edges[(a, b)] = "configured"

    # Keep what is connected to the incident's service, nearest first.
    fwd, back = defaultdict(set), defaultdict(set)
    for a, b in edges:
        fwd[a].add(b)
        back[b].add(a)
    layer = {root: 0}
    q = deque([root])
    while q and len(layer) < MAX_NODES:
        n = q.popleft()
        if abs(layer[n]) >= 3:
            continue
        for m in sorted(fwd[n]):
            if m not in layer and len(layer) < MAX_NODES:
                layer[m] = layer[n] + 1
                q.append(m)
        for m in sorted(back[n]):
            if m not in layer and len(layer) < MAX_NODES:
                layer[m] = layer[n] - 1
                q.append(m)

    changes: dict[str, dict] = {}
    c0 = to_iso(start - timedelta(hours=2))
    for r in db.query("SELECT ts, service, message FROM logs WHERE ts>=? AND ts<=? AND (message LIKE '%deploy%' OR "
                      "message LIKE '%release%' OR message LIKE '%rolled out%' OR message LIKE '%rollout%') ORDER BY ts DESC LIMIT 300", (c0, w1)):
        msg = r["message"] or ""
        if not DEPLOY_RE.search(msg):
            continue
        for n in layer:
            if n in changes:
                continue
            if r["service"] == n or re.search(r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", msg, re.I):
                v = VERSION_RE.search(msg)
                changes[n] = {"ts": r["ts"], "version": v.group(0) if v else None, "text": redact(msg)[:160]}

    for n, lay in layer.items():
        status = "incident" if n == root else ("failing" if errors.get(n) else "healthy")
        out["nodes"].append({"id": n, "layer": lay, "status": status, "errors": errors.get(n, 0), "change": changes.get(n)})
    for (a, b), kind in edges.items():
        if a in layer and b in layer:
            out["edges"].append({"from": a, "to": b, "kind": kind, "failing": bool(errors.get(b)) or b == root})
            out["inferred"] = out["inferred"] or kind == "inferred"
    return out


# ---------------- similar past incidents ----------------
def similar(db: Database, inc: dict, limit: int = 3) -> list[dict]:
    rows = db.query(
        "SELECT id, title, severity, service, category, created_at, resolved_at, resolution_notes, fingerprint FROM incidents "
        "WHERE id!=? AND status='resolved' AND inbox_state!='trash' AND (fingerprint=? OR service IS ? OR "
        "(category IS NOT NULL AND category=?)) "
        "ORDER BY CASE WHEN fingerprint=? THEN 0 WHEN service IS ? THEN 1 ELSE 2 END, resolved_at DESC LIMIT ?",
        (inc["id"], inc.get("fingerprint"), inc.get("service"), inc.get("category"), inc.get("fingerprint"), inc.get("service"), limit))
    out = []
    for r in rows:
        a, b = parse_ts(r["created_at"]), parse_ts(r["resolved_at"])
        out.append({"id": r["id"], "title": r["title"], "severity": r["severity"], "service": r["service"],
                    "same_error": r["fingerprint"] == inc.get("fingerprint"),
                    "minutes_to_fix": int((b - a).total_seconds() // 60) if a and b and b >= a else None,
                    "notes": (r["resolution_notes"] or "")[:200]})
    return out
