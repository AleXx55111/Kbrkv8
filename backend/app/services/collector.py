"""Pull logs from a source, normalise, redact, store, then run detection."""
from __future__ import annotations

import json
from datetime import timedelta

from ..connectors.base import ConnectorError
from ..context import AppContext
from ..db import now_iso, parse_ts, to_iso, utcnow
from ..normalize import extract_service, fingerprint, parse_severity
from ..redact import redact, redact_counted
from . import activity
from .detection import detect_incidents, get_detection_settings

OVERLAP_SECONDS = 60
DEFAULT_BACKFILL_MINUTES = 30


def collect_source(actx: AppContext, source_id: int) -> dict:
    src = actx.db.one("SELECT name FROM sources WHERE id=?", (source_id,))
    with activity.Tracked(actx, "collector") as t:
        out = _collect(actx, source_id)
        name = src["name"] if src else str(source_id)
        if out.get("error"):
            t.fail(out["error"], summary=f"{name}: collection failed")
        else:
            t.ok(f"{name}: fetched {out['fetched']}, stored {out['inserted']}, {len(out['incidents'])} new incident(s)")
    return out


def _collect(actx: AppContext, source_id: int) -> dict:
    db = actx.db
    src = db.one("SELECT * FROM sources WHERE id=?", (source_id,))
    if not src:
        return {"error": "source not found"}
    until = utcnow()
    last = parse_ts(src["last_collected_at"])
    since = (last - timedelta(seconds=OVERLAP_SECONDS)) if last else until - timedelta(minutes=DEFAULT_BACKFILL_MINUTES)
    try:
        secrets = actx.secrets.decrypt(src["secrets_enc"])
        conn = actx.connector_factory({**src, "config": json.loads(src["config"] or "{}")}, secrets)
        if hasattr(conn, "known_uids"):   # GitHub Actions: skip jobs already stored (saves log downloads)
            conn.known_uids = {r["uid"] for r in db.query("SELECT uid FROM logs WHERE source_id=? AND ts>=?",
                                                          (source_id, to_iso(since - timedelta(hours=8))))}
        records = conn.fetch(since, until)
    except ConnectorError as e:
        db.execute("UPDATE sources SET last_status='error', last_error=? WHERE id=?", (f"{e.kind}: {e.message}"[:500], source_id))
        return {"error": f"{e.kind}: {e.message}", "fetched": 0, "inserted": 0, "incidents": []}
    except Exception as e:  # noqa: BLE001
        db.execute("UPDATE sources SET last_status='error', last_error=? WHERE id=?", (f"{type(e).__name__}: {e}"[:500], source_id))
        return {"error": f"{type(e).__name__}: {e}", "fetched": 0, "inserted": 0, "incidents": []}

    inserted = 0
    fixed_service = getattr(conn, "cloud", "") in ("github", "azure_devops")   # CI/CD: the repository or project is the service
    with db.connect() as c:
        for r in records:
            ci = r.raw.pop("_ci", None) if isinstance(r.raw, dict) else None
            msg, nred = redact_counted(r.message[:4000])
            # A "[service]" tag in the message wins; else the connector's hint; else "unknown".
            service = (r.service or "unknown") if fixed_service else extract_service(msg, r.service or "unknown")
            sev = parse_severity(msg, r.level)
            fp = fingerprint(service, msg)
            cur = c.execute(
                "INSERT OR IGNORE INTO logs(source_id,uid,ts,severity,service,host,message,fingerprint,raw,redactions) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (source_id, r.uid, to_iso(r.ts), sev, service, r.host, msg, fp,
                 redact(json.dumps(r.raw, default=str))[:2000], nred),
            )
            inserted += cur.rowcount
            if ci and cur.rowcount:
                save_ci_failure(c, source_id, cur.lastrowid, ci, fp, service)
    db.execute("UPDATE sources SET last_collected_at=?, last_status='ok', last_error=NULL WHERE id=?", (to_iso(until), source_id))

    new_ids = detect_incidents(actx, source_id)
    for iid in new_ids:
        maybe_auto_pipeline(actx, iid)
        start_flows(actx, iid)
        if getattr(actx, "grafana", None):
            actx.grafana.in_background(actx.grafana.annotate, iid)   # incident marker on Grafana graphs
    return {"fetched": len(records), "inserted": inserted, "incidents": new_ids, "error": None}


def _redact_obj(v):
    if isinstance(v, str):
        return redact(v)
    if isinstance(v, list):
        return [_redact_obj(x) for x in v]
    if isinstance(v, dict):
        return {k: _redact_obj(x) for k, x in v.items()}
    return v


def save_ci_failure(c, source_id: int, log_id: int, ci: dict, fp: str, service: str) -> None:
    """Full context for one failed CI/CD job (GitHub Actions or Azure DevOps) (log excerpt, changed files, workflow file), redacted."""
    d = _redact_obj(ci)
    c.execute(
        "INSERT OR IGNORE INTO ci_failures(source_id,log_id,job_id,run_id,repo,workflow,job_name,step,branch,sha,conclusion,category,"
        "error,fingerprint,service,html_url,details,completed_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (source_id, log_id, int(d.get("job_id") or 0), d.get("run_id"), d.get("repo"), d.get("workflow"), d.get("job_name"),
         d.get("step"), d.get("branch"), d.get("sha"), d.get("conclusion"), d.get("category"), (d.get("error") or "")[:500],
         fp, service, d.get("html_url"), json.dumps(d, default=str)[:60000], d.get("completed_at"), now_iso()))


def is_ci_incident(db, iid: int) -> bool:
    r = db.one("SELECT s.cloud FROM incidents i JOIN sources s ON s.id=i.source_id WHERE i.id=?", (iid,))
    return bool(r and r["cloud"] in ("github", "azure_devops"))


def start_flows(actx: AppContext, iid: int) -> None:
    """Flows switched on for new incidents (or CI/CD failures). Never lets a flow problem stop collection."""
    if getattr(actx, "flows", None) is None:
        return
    try:
        actx.flows.on_new_incident(iid)
    except Exception as e:  # noqa: BLE001
        actx.db.audit("system", "flow.start_failed", str(iid), f"{type(e).__name__}: {e}"[:300])


def maybe_auto_pipeline(actx: AppContext, iid: int) -> bool:
    """Start the agent pipeline for a new incident unless switched off or over the hourly cap.
    CI failures have their own cap so a noisy repository cannot use up the analysis meant for production."""
    db = actx.db
    cfg = get_detection_settings(db)
    if not cfg.get("auto_pipeline", True):
        return False
    hour_ago = to_iso(utcnow() - timedelta(hours=1))
    ci = is_ci_incident(db, iid)
    used = db.one("SELECT COUNT(*) AS n FROM pipeline_runs pr LEFT JOIN incidents i ON i.id=pr.incident_id "
                  "LEFT JOIN sources s ON s.id=i.source_id WHERE pr.trigger='auto' AND pr.created_at>=? "
                  "AND (COALESCE(s.cloud,'') IN ('github','azure_devops'))=?", (hour_ago, int(ci)))["n"]
    if used >= int(cfg.get("ci_auto_per_hour" if ci else "auto_per_hour", 5)):
        db.audit("system", "pipeline.rate_limited", str(iid), "hourly auto-pipeline cap reached")
        return False
    from ..pipeline import start_pipeline
    start_pipeline(actx, iid, user="system", trigger="auto")
    return True


def purge_old_logs(actx: AppContext) -> int:
    cutoff = to_iso(utcnow() - timedelta(days=actx.settings.log_retention_days))
    with actx.db.connect() as c:
        c.execute("DELETE FROM agent_activity WHERE started_at<?", (cutoff,))
        c.execute("DELETE FROM llm_usage WHERE ts<?", (to_iso(utcnow() - timedelta(days=365)),))
        c.execute("DELETE FROM mute_rules WHERE until IS NOT NULL AND until<?", (to_iso(utcnow() - timedelta(days=30)),))
        return c.execute("DELETE FROM logs WHERE ts<?", (cutoff,)).rowcount
