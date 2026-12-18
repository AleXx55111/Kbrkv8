"""Incident inbox: boxes, seen flag, archive, trash, mutes and routing rules.

Rules of the road (kept deliberately simple and predictable):
- Inbox      = active incidents that are not in a custom box.
- A box      = active incidents the team filed there (by drag and drop or by a rule).
- Archived   = out of the way. If NEW events arrive for it, it returns to where it was, unseen.
- Trash      = hidden everywhere. Events up to the moment of deletion never recreate it; only newer
               events can open a fresh incident. An admin can delete trashed incidents for good.
- Mute       = no incident, no analysis and no alert for that error until the mute ends. Muted errors
               stay visible on the Muted list with their latest count, so nothing disappears silently.
"""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from ..db import Database, now_iso, to_iso, utcnow
from ..normalize import SEVERITIES, rank

STATES = ("active", "archived", "trash")
ACTIONS = ("seen", "unseen", "archive", "unarchive", "trash", "restore", "move", "mute", "delete", "assign", "status")
STATUSES = ("open", "acknowledged", "resolved")
MATCH_KEYS = ("service", "title_contains", "severity_min", "source_id", "category")
ACTION_KEYS = ("box_id", "mark_seen", "archive")


# ---------- cut-offs (stop old logs recreating a deleted incident) ----------
def set_cutoff(db: Database, fingerprint: str, service: str | None, ts: str | None = None) -> None:
    db.execute("INSERT INTO incident_cutoffs(fingerprint,service,cutoff) VALUES(?,?,?) "
               "ON CONFLICT(fingerprint,service) DO UPDATE SET cutoff=excluded.cutoff",
               (fingerprint, service or "", ts or now_iso()))


def get_cutoff(db: Database, fingerprint: str, service: str | None) -> str | None:
    r = db.one("SELECT cutoff FROM incident_cutoffs WHERE fingerprint=? AND service=?", (fingerprint, service or ""))
    return r["cutoff"] if r else None


# ---------- mutes ----------
def active_mute(db: Database, fingerprint: str, service: str | None) -> dict | None:
    return db.one("SELECT * FROM mute_rules WHERE fingerprint=? AND (service IS ? OR service IS NULL) "
                  "AND (until IS NULL OR until>?) ORDER BY id DESC LIMIT 1", (fingerprint, service, now_iso()))


def add_mute(db: Database, inc: dict, hours: float | None, reason: str | None, user: str | None) -> int:
    until = to_iso(utcnow() + timedelta(hours=hours)) if hours else None
    db.execute("DELETE FROM mute_rules WHERE fingerprint=? AND service IS ?", (inc["fingerprint"], inc["service"]))
    return db.execute("INSERT INTO mute_rules(fingerprint,service,title,until,reason,created_by,created_at) VALUES(?,?,?,?,?,?,?)",
                      (inc["fingerprint"], inc["service"], inc["title"], until, (reason or "")[:300] or None, user, now_iso()))


def note_mute_hit(db: Database, mute_id: int, count: int, last_seen: str) -> None:
    db.execute("UPDATE mute_rules SET last_hit=?, last_count=? WHERE id=?", (last_seen, count, mute_id))


# ---------- rules ----------
def clean_match(m: dict | None) -> dict:
    out: dict[str, Any] = {}
    m = m or {}
    for k in ("service", "title_contains", "category"):
        v = str(m.get(k) or "").strip()
        if v:
            out[k] = v[:200]
    sev = str(m.get("severity_min") or "").upper()
    if sev in SEVERITIES:
        out["severity_min"] = sev
    if m.get("source_id"):
        out["source_id"] = int(m["source_id"])
    return out


def clean_action(db: Database, a: dict | None) -> dict:
    out: dict[str, Any] = {}
    a = a or {}
    if a.get("box_id"):
        if not db.one("SELECT 1 FROM incident_boxes WHERE id=?", (int(a["box_id"]),)):
            raise ValueError("That box does not exist")
        out["box_id"] = int(a["box_id"])
    if a.get("mark_seen"):
        out["mark_seen"] = True
    if a.get("archive"):
        out["archive"] = True
    return out


def rule_matches(match: dict, inc: dict) -> bool:
    if not match:
        return False  # an empty rule would swallow everything; refuse it
    if match.get("service") and (inc.get("service") or "").lower() != match["service"].lower():
        return False
    if match.get("title_contains") and match["title_contains"].lower() not in (inc.get("title") or "").lower():
        return False
    if match.get("category") and (inc.get("category") or "").lower() != match["category"].lower():
        return False
    if match.get("severity_min") and rank(inc.get("severity") or "INFO") < rank(match["severity_min"]):
        return False
    if match.get("source_id") and inc.get("source_id") != match["source_id"]:
        return False
    return True


def apply_rules(db: Database, incident_id: int, only_rule: int | None = None) -> dict:
    """Run enabled rules (in order) over one incident. Returns what was done, e.g. {'archived': True}."""
    inc = db.one("SELECT * FROM incidents WHERE id=?", (incident_id,))
    done: dict[str, Any] = {}
    if not inc or inc["inbox_state"] == "trash":
        return done
    sql = "SELECT * FROM inbox_rules WHERE enabled=1" + (" AND id=?" if only_rule else "") + " ORDER BY position, id"
    for r in db.query(sql, (only_rule,) if only_rule else ()):
        match, action = json.loads(r["match"] or "{}"), json.loads(r["action"] or "{}")
        if not rule_matches(match, inc):
            continue
        now = now_iso()
        if action.get("box_id") and db.one("SELECT 1 FROM incident_boxes WHERE id=?", (action["box_id"],)):
            db.execute("UPDATE incidents SET box_id=? WHERE id=?", (action["box_id"], incident_id))
            done["box_id"] = action["box_id"]
        if action.get("mark_seen"):
            db.execute("UPDATE incidents SET seen=1, seen_by=?, seen_at=? WHERE id=?", (f"rule:{r['name']}", now, incident_id))
            done["seen"] = True
        if action.get("archive"):
            db.execute("UPDATE incidents SET inbox_state='archived', state_changed_at=?, state_changed_by=? WHERE id=?",
                       (now, f"rule:{r['name']}", incident_id))
            done["archived"] = True
        db.execute("UPDATE inbox_rules SET hits=hits+1 WHERE id=?", (r["id"],))
        done.setdefault("rules", []).append(r["name"])
    return done


# ---------- views ----------
def view_where(view: str) -> tuple[str, list]:
    if view == "inbox":
        return "inbox_state='active' AND box_id IS NULL", []
    if view == "unseen":
        return "inbox_state='active' AND seen=0", []
    if view == "all":
        return "inbox_state='active'", []
    if view == "archived":
        return "inbox_state='archived'", []
    if view == "trash":
        return "inbox_state='trash'", []
    if view.startswith("box:") and view[4:].isdigit():
        return "inbox_state='active' AND box_id=?", [int(view[4:])]
    raise ValueError("Unknown view")


def counts(db: Database) -> dict:
    c = db.one("SELECT "
               "SUM(CASE WHEN inbox_state='active' AND box_id IS NULL THEN 1 ELSE 0 END) AS inbox, "
               "SUM(CASE WHEN inbox_state='active' AND box_id IS NULL AND seen=0 THEN 1 ELSE 0 END) AS inbox_unseen, "
               "SUM(CASE WHEN inbox_state='active' AND seen=0 THEN 1 ELSE 0 END) AS unseen, "
               "SUM(CASE WHEN inbox_state='active' THEN 1 ELSE 0 END) AS all_active, "
               "SUM(CASE WHEN inbox_state='archived' THEN 1 ELSE 0 END) AS archived, "
               "SUM(CASE WHEN inbox_state='trash' THEN 1 ELSE 0 END) AS trash FROM incidents") or {}
    out = {k: int(v or 0) for k, v in c.items()}
    out["boxes"] = {str(r["box_id"]): {"total": r["n"], "unseen": int(r["u"] or 0)} for r in db.query(
        "SELECT box_id, COUNT(*) AS n, SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END) AS u FROM incidents "
        "WHERE inbox_state='active' AND box_id IS NOT NULL GROUP BY box_id")}
    out["muted"] = db.one("SELECT COUNT(*) AS n FROM mute_rules WHERE until IS NULL OR until>?", (now_iso(),))["n"]
    return out


# ---------- bulk actions ----------
def act(db: Database, ids: list[int], action: str, user: dict, box_id: int | None = None,
        mute_hours: float | None = None, reason: str | None = None, owner: str | None = None,
        owner_kind: str | None = None, status: str | None = None) -> dict:
    if action not in ACTIONS:
        raise ValueError("Unknown action")
    if action == "assign":
        from .incident_ops import check_owner  # lazy: incident_ops imports this module
        owner, owner_kind = check_owner(db, owner, owner_kind)
    if action == "status" and status not in STATUSES:
        raise ValueError("Status must be open, acknowledged or resolved")
    if action == "delete" and user["role"] != "admin":
        raise PermissionError("Only an admin can delete incidents for good")
    if action == "move" and box_id is not None and not db.one("SELECT 1 FROM incident_boxes WHERE id=?", (box_id,)):
        raise ValueError("That box does not exist")
    now, who, n = now_iso(), user["username"], 0
    for iid in dict.fromkeys(int(i) for i in ids):
        inc = db.one("SELECT * FROM incidents WHERE id=?", (iid,))
        if not inc:
            continue
        if action == "seen":
            db.execute("UPDATE incidents SET seen=1, seen_by=?, seen_at=? WHERE id=?", (who, now, iid))
        elif action == "unseen":
            db.execute("UPDATE incidents SET seen=0, seen_by=NULL, seen_at=NULL WHERE id=?", (iid,))
        elif action == "archive":
            if inc["inbox_state"] == "trash":
                continue
            db.execute("UPDATE incidents SET inbox_state='archived', seen=1, seen_by=COALESCE(seen_by,?), seen_at=COALESCE(seen_at,?), "
                       "state_changed_at=?, state_changed_by=? WHERE id=?", (who, now, now, who, iid))
        elif action in ("unarchive", "restore"):
            db.execute("UPDATE incidents SET inbox_state='active', state_changed_at=?, state_changed_by=? WHERE id=?", (now, who, iid))
        elif action == "trash":
            db.execute("UPDATE incidents SET inbox_state='trash', state_changed_at=?, state_changed_by=? WHERE id=?", (now, who, iid))
            set_cutoff(db, inc["fingerprint"], inc["service"], now)
        elif action == "move":
            if inc["inbox_state"] == "trash":
                continue
            db.execute("UPDATE incidents SET box_id=?, inbox_state='active', state_changed_at=?, state_changed_by=? WHERE id=?",
                       (box_id, now, who, iid))
        elif action == "mute":
            add_mute(db, inc, mute_hours, reason, who)
            if inc["inbox_state"] == "active":
                db.execute("UPDATE incidents SET inbox_state='archived', seen=1, seen_by=COALESCE(seen_by,?), seen_at=COALESCE(seen_at,?), "
                           "state_changed_at=?, state_changed_by=? WHERE id=?", (who, now, now, who, iid))
        elif action == "assign":
            if (inc.get("owner") or None) == owner:
                continue
            db.execute("UPDATE incidents SET owner=?, owner_kind=?, assigned_at=?, assigned_by=?, updated_at=? WHERE id=?",
                       (owner, owner_kind, now if owner else None, who if owner else None, now, iid))
        elif action == "status":
            if inc["status"] == status:
                continue
            db.execute("UPDATE incidents SET status=?, resolved_at=?, updated_at=? WHERE id=?",
                       (status, now if status == "resolved" else None, now, iid))
            if status == "resolved":
                set_cutoff(db, inc["fingerprint"], inc["service"], now)
        elif action == "delete":
            if inc["inbox_state"] != "trash":
                continue  # two steps on purpose: move to Trash first, then delete for good
            set_cutoff(db, inc["fingerprint"], inc["service"], now)
            db.execute("DELETE FROM incidents WHERE id=?", (iid,))
        n += 1
        db.audit(who, f"inbox.{action}", str(iid),
                 {"title": inc["title"][:120], **({"box_id": box_id} if action == "move" else {}),
                  **({"hours": mute_hours, "reason": reason} if action == "mute" else {}),
                  **({"owner": owner} if action == "assign" else {}), **({"status": status} if action == "status" else {})})
    return {"changed": n}
