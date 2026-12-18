"""Health page and Usage & cost page."""
from __future__ import annotations

import os
import shutil
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..context import AppContext
from ..db import now_iso, parse_ts, to_iso, utcnow
from ..services import usage
from ..services.activity import STALE_RUNNING_MINUTES
from .deps import get_ctx, require

router = APIRouter(prefix="/api/system")
STARTED = utcnow()
STARTED_ISO = to_iso(STARTED)
ORDER = {"ok": 0, "off": 0, "warn": 1, "fail": 2}


def _age_s(ts: str | None) -> float | None:
    t = parse_ts(ts)
    return (utcnow() - t).total_seconds() if t else None


def _on_mounted_disk(path: Path) -> bool:
    """True when the data folder sits on its own mounted disk (a persistent volume), not the container's disk."""
    p = path
    while p != p.parent:
        if os.path.ismount(p):
            return True
        p = p.parent
    return False


def _version() -> str:
    from ..main import VERSION
    return VERSION


def build_health(ctx: AppContext) -> dict:
    db, st = ctx.db, ctx.settings
    since24 = to_iso(utcnow() - timedelta(hours=24))
    checks: list[dict] = []

    def add(cid, name, status, detail, **extra):
        checks.append({"id": cid, "name": name, "status": status, "detail": detail, **extra})

    # scheduler
    scheduled = db.one("SELECT COUNT(*) AS n FROM sources WHERE enabled=1 AND interval_seconds>0")["n"]
    sch = ctx.scheduler
    if st.disable_scheduler or sch is None:
        add("scheduler", "Scheduler", "warn" if scheduled else "off",
            "Switched off. Scheduled sources will not collect." if scheduled else "Switched off (no scheduled sources).")
    else:
        age = _age_s(sch.last_tick)
        limit = st.scheduler_tick_seconds * 3 + 30
        if not sch.alive():
            add("scheduler", "Scheduler", "fail", "The background loop has stopped. Restart the service.")
        elif age is None:
            add("scheduler", "Scheduler", "ok", "Started, waiting for the first tick.")
        elif age > limit:
            add("scheduler", "Scheduler", "fail", f"No tick for {int(age)}s (expected every {st.scheduler_tick_seconds}s).")
        else:
            add("scheduler", "Scheduler", "ok", f"Running. Last tick {int(age)}s ago.")

    # sources
    sources = []
    worst = "off"
    rank_of = {"off": 0, "ok": 1, "warn": 2, "fail": 3}
    for s in db.query("SELECT * FROM sources ORDER BY id"):
        age = _age_s(s["last_collected_at"])
        n24 = db.one("SELECT COUNT(*) AS n FROM logs WHERE source_id=? AND ts>=?", (s["id"], since24))["n"]
        if s["cloud"] == "grafana":
            gl = (db.get_setting("grafana", {}) or {}).get("last_alert_at")
            status, detail = ("off" if not s["enabled"] else "ok"), (f"Receives Grafana alerts. Last alert {gl[:16].replace('T', ' ')} UTC."
                                                                     if gl else "Receives Grafana alerts. None received yet.")
        elif not s["enabled"]:
            status, detail = "off", "Disabled."
        elif s["last_status"] == "error":
            status, detail = "fail", (s["last_error"] or "Last collection failed.")[:300]
        elif not s["interval_seconds"]:
            status, detail = "off", "Manual only: collects when someone clicks Collect now."
        elif age is None:
            status, detail = "warn", "Scheduled but has never collected."
        elif age > max(s["interval_seconds"] * 3, 300):
            status, detail = "fail", f"Stale: last collected {int(age // 60)} min ago, expected every {s['interval_seconds']}s."
        elif n24 == 0:
            status, detail = "warn", "Collecting, but no logs arrived in the last 24 hours."
        else:
            status, detail = "ok", f"Collected {int(age)}s ago."
        if rank_of[status] > rank_of[worst]:
            worst = status
        sources.append({"id": s["id"], "name": s["name"], "cloud": s["cloud"], "status": status, "detail": detail,
                        "interval_seconds": s["interval_seconds"], "last_collected_at": s["last_collected_at"], "logs_24h": n24})
    bad = [s["name"] for s in sources if s["status"] in ("fail", "warn")]
    add("sources", "Log sources", worst if sources else "warn",
        "No log sources yet." if not sources else (f"Needs attention: {', '.join(bad)}" if bad else f"{len(sources)} source(s), none failing."))

    # AI model
    llm = ctx.llm.safe_get()
    desc = llm.describe()
    u = db.one("SELECT COUNT(*) AS n, SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) AS failed, MAX(CASE WHEN ok=1 THEN ts END) AS last_ok "
               "FROM llm_usage WHERE ts>=?", (since24,))
    last3 = db.query("SELECT ok,error_kind,ts FROM llm_usage ORDER BY id DESC LIMIT 3")
    last_err = db.one("SELECT error_kind,ts FROM llm_usage WHERE ok=0 ORDER BY ts DESC LIMIT 1")
    calls, failed = u["n"] or 0, u["failed"] or 0
    if not desc["is_real"]:
        m_status, m_detail = "warn", "No AI model in use: analysis runs on fixed rules. Set one in Administration > AI model."
    elif len(last3) == 3 and all(not r["ok"] for r in last3):
        m_status, m_detail = "fail", f"The last 3 model calls failed ({last3[0]['error_kind']}). Check Administration > AI model."
    elif calls and failed / calls > 0.2:
        m_status, m_detail = "warn", f"{failed} of {calls} model calls failed in the last 24 hours."
    elif not calls:
        m_status, m_detail = "ok", "Configured. No model calls in the last 24 hours."
    else:
        m_status, m_detail = "ok", f"{calls} call(s) in the last 24 hours, {failed} failed."
    add("model", "AI model", m_status, m_detail, provider=desc["provider"], model=desc["model"], calls_24h=calls,
        failed_24h=failed, last_ok=u["last_ok"], last_error=last_err)

    # agents / pipeline
    stale = to_iso(utcnow() - timedelta(minutes=STALE_RUNNING_MINUTES))
    failed_agents = db.query("SELECT agent, COUNT(*) AS n, MAX(started_at) AS last, MAX(error) AS error FROM agent_activity "
                             "WHERE status='failed' AND started_at>=? GROUP BY agent ORDER BY n DESC", (since24,))
    stuck = db.one("SELECT COUNT(*) AS n FROM agent_activity WHERE status='running' AND started_at<?", (stale,))["n"]
    runs = db.one("SELECT COUNT(*) AS n, SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed FROM pipeline_runs WHERE created_at>=?", (since24,))
    nfail = sum(r["n"] for r in failed_agents)
    add("agents", "Agents and pipeline", "warn" if (nfail or stuck) else "ok",
        (f"{nfail} failed agent run(s) in the last 24 hours" + (f", {stuck} stuck for over {STALE_RUNNING_MINUTES} min." if stuck else "."))
        if (nfail or stuck) else f"{runs['n'] or 0} pipeline run(s) in the last 24 hours, no failures.",
        failed_by_agent=failed_agents, stuck=stuck, runs_24h=runs["n"] or 0, runs_failed_24h=runs["failed"] or 0)

    # grafana
    g = ctx.grafana
    if not g:
        add("grafana", "Metrics (Grafana)", "off", "Switched off. Set LOGFIX_GRAFANA_MODE=bundled to add metrics dashboards.")
    else:
        gh = g.health()
        last = (g.state().get("last_sync") or {})
        bad = [r["name"] for r in (last.get("sources") or {}).values() if not r.get("ok")]
        alerts = last.get("alerts") or {}
        if not gh["ok"]:
            add("grafana", "Metrics (Grafana)", "fail" if _age_s(STARTED_ISO) and _age_s(STARTED_ISO) > 300 else "warn", gh["error"])
        elif bad or (alerts and not alerts.get("ok")):
            add("grafana", "Metrics (Grafana)", "warn", "Running (version " + str(gh["version"]) + "). Needs attention: "
                + ", ".join(bad + ([] if not alerts or alerts.get("ok") else ["alert link"])) + ". See Administration > Integrations.")
        else:
            add("grafana", "Metrics (Grafana)", "ok", f"Running (version {gh['version']}). Last sync {(last.get('at') or 'never')[:16].replace('T', ' ')}.")

    # notifications
    nf = db.one("SELECT COUNT(*) AS n FROM notifications WHERE status='failed' AND created_at>=?", (since24,))["n"]
    ns = db.one("SELECT COUNT(*) AS n FROM notifications WHERE status='sent' AND created_at>=?", (since24,))["n"]
    add("notifications", "Alerts sent", "warn" if nf else "ok",
        f"{nf} alert(s) failed to send in the last 24 hours ({ns} sent)." if nf else f"{ns} sent in the last 24 hours, none failed.")

    # inbox attention
    hour = to_iso(utcnow() - timedelta(hours=1))
    waiting = db.one("SELECT COUNT(*) AS n FROM incidents WHERE inbox_state='active' AND seen=0 AND status='open' "
                     "AND severity IN ('HIGH','CRITICAL') AND created_at<?", (hour,))["n"]
    muted_firing = db.one("SELECT COUNT(*) AS n FROM mute_rules WHERE (until IS NULL OR until>?) AND last_hit>=?", (now_iso(), since24))["n"]
    add("inbox", "Incident inbox", "warn" if waiting else "ok",
        (f"{waiting} high-severity incident(s) not looked at for over an hour." if waiting else "No high-severity incident waiting over an hour.")
        + (f" {muted_firing} muted error(s) are still happening." if muted_firing else ""))

    # storage
    dbp = st.db_path
    size = sum(f.stat().st_size for f in dbp.parent.glob(dbp.name + "*") if f.is_file())
    du = shutil.disk_usage(st.data_dir)
    free_pct = 100 * du.free / du.total if du.total else 0
    mounted = _on_mounted_disk(st.data_dir)
    logs = db.one("SELECT COUNT(*) AS n, MIN(ts) AS oldest FROM logs")
    if free_pct < 5 or du.free < 200 * 1024 * 1024:
        s_status, s_detail = "fail", f"Disk almost full: {du.free // (1024 * 1024)} MB free."
    elif free_pct < 15:
        s_status, s_detail = "warn", f"Disk space is low: {free_pct:.0f}% free."
    elif not mounted:
        s_status, s_detail = "warn", ("Data is on the server's own disk. On hosts like Render this is wiped on every redeploy: "
                                      "add a persistent disk and point LOGFIX_DATA_DIR at it.")
    else:
        s_status, s_detail = "ok", f"Database {size / (1024 * 1024):.1f} MB on a mounted disk, {free_pct:.0f}% free."
    add("storage", "Storage", s_status, s_detail, db_mb=round(size / (1024 * 1024), 2), free_mb=du.free // (1024 * 1024),
        free_pct=round(free_pct, 1), data_dir=str(st.data_dir), mounted_disk=mounted, logs=logs["n"], oldest_log=logs["oldest"],
        retention_days=st.log_retention_days)

    # budget
    cfg = usage.get_settings(db)
    today0 = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    spent = usage.cost_since(db, to_iso(today0), cfg["prices"])
    budget = cfg["daily_budget_usd"]
    if not budget:
        add("budget", "AI spend today", "off", f"Estimated ${spent['cost']:.2f} today. No daily budget set.", spent=round(spent["cost"], 4))
    else:
        pct = 100 * spent["cost"] / budget
        add("budget", "AI spend today", "fail" if pct >= 100 else "warn" if pct >= 80 else "ok",
            f"Estimated ${spent['cost']:.2f} of ${budget:.2f} daily budget ({pct:.0f}%).", spent=round(spent["cost"], 4), budget=budget)

    overall = max((c["status"] for c in checks), key=lambda s: ORDER[s])
    return {
        "status": "ok" if ORDER[overall] == 0 else overall, "checked_at": now_iso(), "checks": checks, "sources": sources,
        "app": {"version": _version(), "started_at": to_iso(STARTED), "uptime_seconds": int((utcnow() - STARTED).total_seconds())},
    }


@router.get("/health")
def health(_: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return build_health(ctx)


@router.get("/usage")
def get_usage(days: int = 30, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return usage.summary(ctx.db, days)


class UsageSettingsIn(BaseModel):
    prices: list[dict] | None = None
    reset_prices: bool = False
    daily_budget_usd: float | None = Field(default=None, ge=0, le=1_000_000)


@router.put("/usage/settings")
def put_usage_settings(body: UsageSettingsIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    cur = ctx.db.get_setting("usage", {}) or {}
    if body.reset_prices:
        cur.pop("prices", None)
    elif body.prices is not None:
        try:
            cur["prices"] = usage.clean_prices(body.prices)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    if body.daily_budget_usd is not None:
        cur["daily_budget_usd"] = body.daily_budget_usd
    ctx.db.set_setting("usage", cur)
    ctx.db.audit(admin["username"], "settings.usage", None, {"budget": cur.get("daily_budget_usd"), "custom_prices": "prices" in cur})
    return usage.get_settings(ctx.db)
