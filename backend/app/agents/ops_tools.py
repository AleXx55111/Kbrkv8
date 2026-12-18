"""Read-only tools the operations agents can call. All of them only SELECT."""
from __future__ import annotations

import json
from datetime import timedelta

from ..db import parse_ts, to_iso
from ..llm.base import ToolSpec
from ..normalize import SEVERITIES, rank
from .framework import AgentContext, Tool

MSG_MAX = 400


def _since(actx: AgentContext, minutes) -> str:
    try:
        m = max(1, min(int(minutes or 60), 1440))
    except (TypeError, ValueError):
        m = 60
    return to_iso(actx.anchor - timedelta(minutes=m))


def _until(actx: AgentContext) -> str:
    return to_iso(actx.anchor + timedelta(seconds=1))


def _sev_in(min_sev: str | None) -> list[str]:
    if not min_sev or min_sev.upper() not in SEVERITIES:
        return SEVERITIES[:]
    r = rank(min_sev.upper())
    return [s for s in SEVERITIES if rank(s) >= r]


def _row(r: dict) -> dict:
    return {"id": r["id"], "ts": r["ts"], "severity": r["severity"], "service": r["service"],
            "host": r["host"], "message": r["message"][:MSG_MAX]}


def _src(actx, col: str = "source_id") -> tuple[str, list]:
    """SQL filter for an agent that may only read some sources (Agent builder). Empty when unrestricted."""
    allowed = actx.extra.get("allowed_sources")
    if allowed is None:
        return "", []
    ids = sorted(int(x) for x in allowed) or [-1]
    return f" AND {col} IN ({','.join('?' * len(ids))})", ids


def _src_ok(actx, source_id) -> bool:
    allowed = actx.extra.get("allowed_sources")
    return allowed is None or source_id in allowed


def list_sources(args, actx):
    f, fp = _src(actx, "id")
    rows = actx.app.db.query("SELECT id,name,cloud,last_collected_at,last_status FROM sources WHERE enabled=1" + f, fp)
    return {"sources": rows}


def search_logs(args, actx):
    db = actx.app.db
    sql = ["SELECT id,ts,severity,service,host,message FROM logs WHERE ts>=? AND ts<?"]
    p: list = [_since(actx, args.get("minutes")), _until(actx)]
    sevs = _sev_in(args.get("min_severity"))
    sql.append(f"AND severity IN ({','.join('?' * len(sevs))})")
    p += sevs
    if args.get("service"):
        sql.append("AND lower(service)=lower(?)")
        p.append(str(args["service"]))
    if args.get("source_id"):
        sql.append("AND source_id=?")
        p.append(int(args["source_id"]))
    f, fp = _src(actx)
    if f:
        sql.append(f.strip())
        p += fp
    for w in str(args.get("query") or "").split()[:6]:
        sql.append("AND message LIKE ? ESCAPE '\\'")
        p.append("%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    try:
        limit = max(1, min(int(args.get("limit") or 20), 50))
    except (TypeError, ValueError):
        limit = 20
    sql.append("ORDER BY ts DESC LIMIT ?")
    p.append(limit)
    rows = db.query(" ".join(sql), p)
    for r in rows:
        actx.seen_log_ids.add(r["id"])
    return {"count": len(rows), "logs": [_row(r) for r in rows]}


def get_log_context(args, actx):
    db = actx.app.db
    base = db.one("SELECT * FROM logs WHERE id=?", (int(args.get("log_id", 0)),))
    if not base or not _src_ok(actx, base["source_id"]):
        return {"error": "log not found"}
    w = max(5, min(int(args.get("window_seconds") or 60), 600))
    t = parse_ts(base["ts"])
    rows = db.query(
        "SELECT id,ts,severity,service,host,message FROM logs WHERE source_id=? AND ts>=? AND ts<=? ORDER BY ts LIMIT 40",
        (base["source_id"], to_iso(t - timedelta(seconds=w)), to_iso(t + timedelta(seconds=w))),
    )
    for r in rows:
        actx.seen_log_ids.add(r["id"])
    return {"center_log_id": base["id"], "logs": [_row(r) for r in rows]}


def top_error_patterns(args, actx):
    db = actx.app.db
    sevs = _sev_in(args.get("min_severity") or "MEDIUM")
    f, fp = _src(actx)
    rows = db.query(
        f"""SELECT fingerprint, service, COUNT(*) AS cnt, MIN(ts) AS first_seen, MAX(ts) AS last_seen,
                   MAX(id) AS sample_id
            FROM logs WHERE ts>=? AND ts<? AND severity IN ({','.join('?' * len(sevs))}){f}
            GROUP BY fingerprint, service ORDER BY cnt DESC LIMIT ?""",
        [_since(actx, args.get("minutes")), _until(actx), *sevs, *fp, max(1, min(int(args.get("limit") or 8), 20))],
    )
    out = []
    for r in rows:
        s = db.one("SELECT id,message,severity FROM logs WHERE id=?", (r["sample_id"],))
        actx.seen_log_ids.add(s["id"])
        out.append({"fingerprint": r["fingerprint"], "service": r["service"], "count": r["cnt"],
                    "severity": s["severity"], "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                    "sample": s["message"][:MSG_MAX], "sample_log_id": s["id"]})
    return {"patterns": out}


def error_timeline(args, actx):
    minutes = max(5, min(int(args.get("minutes") or 60), 1440))
    bucket = max(1, min(int(args.get("bucket_minutes") or 5), 60))
    sql = "SELECT ts, service FROM logs WHERE ts>=? AND ts<? AND severity IN ('HIGH','CRITICAL')"
    p: list = [_since(actx, minutes), _until(actx)]
    if args.get("service"):
        sql += " AND lower(service)=lower(?)"
        p.append(str(args["service"]))
    f, fp = _src(actx)
    sql += f
    p += fp
    start = actx.anchor - timedelta(minutes=minutes)
    counts: dict[int, int] = {}
    for r in actx.app.db.query(sql, p):
        idx = int((parse_ts(r["ts"]) - start).total_seconds() // (bucket * 60))
        counts[idx] = counts.get(idx, 0) + 1
    n = minutes // bucket + 1
    return {"bucket_minutes": bucket,
            "buckets": [{"start": to_iso(start + timedelta(minutes=i * bucket)), "errors": counts.get(i, 0)} for i in range(n)]}


def get_incident(args, actx):
    r = actx.app.db.one("SELECT * FROM incidents WHERE id=?", (int(args.get("incident_id", 0)),))
    if not r or not _src_ok(actx, r["source_id"]):
        return {"error": "incident not found"}
    return r


def find_similar_incidents(args, actx):
    db = actx.app.db
    fp = None
    f, fps = _src(actx)
    if args.get("incident_id"):
        inc = db.one("SELECT fingerprint, source_id FROM incidents WHERE id=?", (int(args["incident_id"]),))
        fp = inc["fingerprint"] if inc and _src_ok(actx, inc["source_id"]) else None
    rows = []
    if fp:
        rows = db.query("SELECT id,title,service,status,resolution_notes,updated_at FROM incidents "
                        f"WHERE fingerprint=? AND id!=?{f} ORDER BY updated_at DESC LIMIT 5", (fp, int(args["incident_id"]), *fps))
    q = str(args.get("query") or "").strip()
    if q and len(rows) < 5:
        for w in q.split()[:3]:
            rows += db.query("SELECT id,title,service,status,resolution_notes,updated_at FROM incidents "
                             f"WHERE title LIKE ?{f} ORDER BY updated_at DESC LIMIT 3", (f"%{w}%", *fps))
    seen, out = set(), []
    for r in rows:
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append(r)
    return {"incidents": out[:5]}


def get_ci_failure(args, actx):
    """GitHub Actions failure behind an incident: failing step, log excerpt, what changed since the last passing run."""
    db = actx.app.db
    row = None
    if args.get("incident_id"):
        inc = db.one("SELECT fingerprint, service FROM incidents WHERE id=?", (int(args["incident_id"]),))
        if inc:
            row = db.one("SELECT * FROM ci_failures WHERE fingerprint=? AND service IS ? ORDER BY completed_at DESC, id DESC LIMIT 1",
                         (inc["fingerprint"], inc["service"]))
    elif args.get("job_id"):
        row = db.one("SELECT * FROM ci_failures WHERE job_id=? ORDER BY id DESC LIMIT 1", (int(args["job_id"]),))
    if not row:
        return {"error": "No CI/CD failure is stored for this incident. It probably comes from cloud logs, not a pipeline."}
    if not _src_ok(actx, row["source_id"]):
        return {"error": "This agent is not allowed to read that source."}
    try:
        d = json.loads(row["details"] or "{}")
    except json.JSONDecodeError:
        d = {}
    if row.get("log_id"):
        actx.seen_log_ids.add(row["log_id"])
    hist = db.one("SELECT COUNT(*) AS n, COUNT(DISTINCT branch) AS branches, MIN(completed_at) AS first FROM ci_failures "
                  "WHERE fingerprint=? AND service IS ?", (row["fingerprint"], row["service"]))
    return {
        "log_id": row.get("log_id"), "repo": row["repo"], "workflow": row["workflow"], "workflow_path": d.get("workflow_path"),
        "job": row["job_name"], "failed_step": row["step"], "conclusion": row["conclusion"], "category": row["category"],
        "branch": row["branch"], "commit": (row["sha"] or "")[:12], "commit_message": d.get("commit_message"), "actor": d.get("actor"),
        "event": d.get("event"), "error": row["error"], "job_url": row["html_url"],
        "stage": d.get("stage") or "build", "provider": d.get("provider") or "github_actions", "stage_name": d.get("stage_name"),
        "environments": d.get("environments"), "reviewers": d.get("reviewers"), "waiting_minutes": d.get("waiting_minutes"),
        "log_excerpt": (d.get("excerpt") or "")[-4000:],
        "last_passing_commit": (d.get("last_success_sha") or "")[:12] or None,
        "files_changed_since_last_pass": (d.get("changed_files") or [])[:30],
        "commits_since_last_pass": (d.get("commits") or [])[:10],
        "workflow_file": (d.get("workflow_file") or "")[:2500] or None,
        "times_this_failure_was_seen": hist["n"], "branches_with_this_failure": hist["branches"], "first_seen": hist["first"],
    }


def search_runbooks(args, actx):
    kb = actx.app.kb
    hits = kb.search(str(args.get("query") or ""), k=3) if kb else []
    return {"results": hits}


def _spec(name, desc, props, required=None):
    return ToolSpec(name, desc, {"type": "object", "properties": props, "required": required or []})


_MIN = {"type": "integer", "description": "Look back this many minutes (default 60, max 1440)"}
_SEVP = {"type": "string", "enum": SEVERITIES, "description": "Minimum severity"}

OPS_TOOLS: list[Tool] = [
    Tool(_spec("list_sources", "List connected log sources.", {}), list_sources),
    Tool(_spec("search_logs", "Search collected logs. All words in 'query' must appear. Returns newest first with log ids.",
               {"query": {"type": "string"}, "service": {"type": "string"}, "source_id": {"type": "integer"},
                "min_severity": _SEVP, "minutes": _MIN, "limit": {"type": "integer", "description": "max 50"}}), search_logs),
    Tool(_spec("get_log_context", "Logs from the same source shortly before/after one log id.",
               {"log_id": {"type": "integer"}, "window_seconds": {"type": "integer"}}, ["log_id"]), get_log_context),
    Tool(_spec("top_error_patterns", "Group recent errors by pattern; shows count, first/last seen and a sample log id.",
               {"minutes": _MIN, "min_severity": _SEVP, "limit": {"type": "integer"}}), top_error_patterns),
    Tool(_spec("error_timeline", "Count of HIGH/CRITICAL logs per time bucket, to see when a problem started.",
               {"minutes": _MIN, "bucket_minutes": {"type": "integer"}, "service": {"type": "string"}}), error_timeline),
    Tool(_spec("get_incident", "Get one incident by id.", {"incident_id": {"type": "integer"}}, ["incident_id"]), get_incident),
    Tool(_spec("find_similar_incidents", "Past incidents with the same pattern or similar title, with resolution notes.",
               {"incident_id": {"type": "integer"}, "query": {"type": "string"}}), find_similar_incidents),
    Tool(_spec("search_runbooks", "Search runbooks and documentation (keyword/BM25 ranking).",
               {"query": {"type": "string"}}, ["query"]), search_runbooks),
    Tool(_spec("get_ci_failure", "For an incident from GitHub Actions: the failing workflow, job and step, the log excerpt around "
               "the error, the files and commits changed since the last passing run, and the workflow file.",
               {"incident_id": {"type": "integer"}, "job_id": {"type": "integer"}}), get_ci_failure),
]
