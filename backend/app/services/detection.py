"""Incident detection: group recent logs by fingerprint and open/refresh incidents."""
from __future__ import annotations

from datetime import timedelta

from ..context import AppContext
from ..db import now_iso, to_iso, utcnow, parse_ts
from ..normalize import SEVERITIES, rank
from . import inbox

DEFAULTS = {
    "lookback_minutes": 60,
    "thresholds": {"CRITICAL": 1, "HIGH": 2, "MEDIUM": 5},
    "auto_investigate": False,
    "auto_pipeline": True,
    "auto_per_hour": 5,
    "ci_auto_per_hour": 5,     # separate budget for GitHub Actions failures
    "webhook_url": "",
}
MAX_NEW_PER_CALL = 25
REOPEN_MINUTES = 30


def get_detection_settings(db) -> dict:
    s = dict(DEFAULTS)
    stored = db.get_setting("detection", {}) or {}
    s.update({k: v for k, v in stored.items() if k in DEFAULTS})
    s["thresholds"] = {**DEFAULTS["thresholds"], **(stored.get("thresholds") or {})}
    return s


def detect_incidents(actx: AppContext, source_id: int | None = None) -> list[int]:
    """Returns ids of NEWLY created or reopened incidents (not mere refreshes)."""
    db = actx.db
    cfg = get_detection_settings(db)
    since = to_iso(utcnow() - timedelta(minutes=int(cfg["lookback_minutes"])))
    sql = ("SELECT fingerprint, service, source_id, COUNT(*) AS cnt, MIN(ts) AS first_seen, MAX(ts) AS last_seen, "
           "MAX(CASE severity WHEN 'CRITICAL' THEN 4 WHEN 'HIGH' THEN 3 WHEN 'MEDIUM' THEN 2 WHEN 'LOW' THEN 1 ELSE 0 END) AS sev_rank, "
           "MAX(id) AS sample_id FROM logs WHERE ts>=? AND severity IN ('MEDIUM','HIGH','CRITICAL') "
           "AND source_id NOT IN (SELECT id FROM sources WHERE cloud='grafana')")   # Grafana alerts make their own incidents
    params: list = [since]
    if source_id:
        sql += " AND source_id=?"
        params.append(source_id)
    sql += " GROUP BY fingerprint, service, source_id"
    ci_sources = {r["id"] for r in db.query("SELECT id FROM sources WHERE cloud IN ('github','azure_devops')")}
    changed: list[int] = []
    now = now_iso()
    for g in db.query(sql, params):
        sev = SEVERITIES[g["sev_rank"]]
        # one failed CI job is already a real failure; cloud logs need repeated errors
        threshold = 1 if g["source_id"] in ci_sources else int(cfg["thresholds"].get(sev, 5))
        if g["cnt"] < threshold:
            continue
        mute = inbox.active_mute(db, g["fingerprint"], g["service"])
        if mute:   # muted: no incident, no analysis, no alert. The Muted list still shows it is happening.
            inbox.note_mute_hit(db, mute["id"], g["cnt"], g["last_seen"])
            continue
        sample = db.one("SELECT id,message FROM logs WHERE id=?", (g["sample_id"],))
        existing = db.one(
            "SELECT * FROM incidents WHERE fingerprint=? AND service IS ? AND status IN ('open','acknowledged') "
            "AND inbox_state!='trash'", (g["fingerprint"], g["service"]),
        )
        if existing:
            new_sev = sev if rank(sev) > rank(existing["severity"]) else existing["severity"]
            db.execute(
                "UPDATE incidents SET last_seen=?, event_count=?, severity=?, updated_at=? WHERE id=?",
                (g["last_seen"], max(g["cnt"], existing["event_count"]), new_sev, now, existing["id"]),
            )
            if g["last_seen"] > existing["last_seen"] and (existing["seen"] or existing["inbox_state"] == "archived"):
                # new events on something already looked at: bring it back, unseen (like a reply in Gmail)
                db.execute("UPDATE incidents SET seen=0, seen_by=NULL, seen_at=NULL, inbox_state='active' WHERE id=?", (existing["id"],))
            continue
        cut = inbox.get_cutoff(db, g["fingerprint"], g["service"])
        if cut:   # resolved or deleted before: only events AFTER that moment count (one is enough to reopen)
            fresh = db.one("SELECT COUNT(*) AS n, MIN(ts) AS first_seen FROM logs WHERE fingerprint=? AND service IS ? AND ts>? AND ts>=?",
                           (g["fingerprint"], g["service"], cut, since))
            if fresh["n"] == 0:
                continue
            g = {**g, "cnt": fresh["n"], "first_seen": fresh["first_seen"]}
        cutoff = to_iso(utcnow() - timedelta(minutes=REOPEN_MINUTES))
        recent = db.one(
            "SELECT * FROM incidents WHERE fingerprint=? AND service IS ? AND status='resolved' AND inbox_state!='trash' AND updated_at>=? "
            "ORDER BY updated_at DESC LIMIT 1", (g["fingerprint"], g["service"], cutoff))
        if recent:
            db.execute("UPDATE incidents SET status='open', inbox_state='active', seen=0, last_seen=?, event_count=?, updated_at=? WHERE id=?",
                       (g["last_seen"], g["cnt"], now, recent["id"]))
            db.audit("system", "incident.reopen", str(recent["id"]))
            changed.append(recent["id"])
            continue
        if cut and g["cnt"] < threshold:
            continue   # a brand-new incident needs the full threshold of fresh events
        if len(changed) >= MAX_NEW_PER_CALL:
            continue
        msg = sample["message"] or ""
        if len(msg) > 110:   # cut at a word, not in the middle of one
            msg = msg[:110].rsplit(" ", 1)[0].rstrip(" :,;-") + "…"
        title = f"{g['service'] or 'unknown'}: {msg}"
        iid = db.execute(
            "INSERT INTO incidents(title,status,severity,fingerprint,service,source_id,first_seen,last_seen,event_count,"
            "sample_log_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (title, "open", sev, g["fingerprint"], g["service"], g["source_id"], g["first_seen"], g["last_seen"],
             g["cnt"], sample["id"], now, now),
        )
        done = inbox.apply_rules(db, iid)
        if done.get("archived"):
            continue   # a rule filed it away on arrival: no automatic analysis and no alert
        changed.append(iid)
    return changed
