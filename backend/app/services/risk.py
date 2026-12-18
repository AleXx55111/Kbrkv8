"""Risk dashboard: a small set of risk indicators with targets, service status, trends and ageing.

Definitions (shown on the page so nobody has to guess):
- Critical = priority P1, or severity CRITICAL when the incident has no priority yet.
- High     = priority P2, or severity HIGH when it has no priority yet.
- Open     = not resolved. Trashed incidents are left out everywhere.
- Time to first look = created -> first marked seen by a person (rules do not count).
- Time to resolve    = created -> resolved.
- Repeat             = the same error on the same service had another incident in the 30 days before.
"""
from __future__ import annotations

from datetime import timedelta
from statistics import median
from typing import Any

from ..context import AppContext
from ..db import Database, now_iso, parse_ts, to_iso, utcnow

DEFAULT_TARGETS = {
    "open_critical_max": 0,      # open critical incidents allowed
    "open_high_max": 3,          # open high incidents allowed
    "first_look_minutes": 30,    # a person should look at a new critical/high incident within this
    "resolve_hours": 24,         # incidents should be resolved within this
    "repeat_pct_max": 20,        # share of new incidents that are repeats
    "aged_days": 7,              # an open incident older than this is "aged"
}
LIMITS = {"open_critical_max": (0, 1000), "open_high_max": (0, 1000), "first_look_minutes": (1, 10080),
          "resolve_hours": (1, 8760), "repeat_pct_max": (0, 100), "aged_days": (1, 365)}
CRIT = "(priority='P1' OR (priority IS NULL AND severity='CRITICAL'))"
HIGH = "(priority='P2' OR (priority IS NULL AND severity='HIGH'))"
LIVE = "inbox_state!='trash'"
RANK = {"ok": 0, "nodata": 0, "warn": 1, "breach": 2}


def get_targets(db: Database) -> dict:
    stored = db.get_setting("risk_targets", {}) or {}
    return {k: stored.get(k, v) for k, v in DEFAULT_TARGETS.items()}


def clean_targets(data: dict) -> dict:
    out = {}
    for k, (lo, hi) in LIMITS.items():
        if data.get(k) is None:
            continue
        try:
            v = float(data[k])
        except (TypeError, ValueError):
            raise ValueError(f"{k} must be a number") from None
        if not lo <= v <= hi:
            raise ValueError(f"{k} must be between {lo} and {hi}")
        out[k] = int(v) if v == int(v) else v
    return out


def _grade(value: float | None, target: float, zero_tolerance: bool = False) -> str:
    """ok within target, warn up to 25% over, breach beyond. Count targets of 0 breach at the first one."""
    if value is None:
        return "nodata"
    if value <= target:
        return "ok"
    if zero_tolerance or target == 0:
        return "breach"
    return "warn" if value <= target * 1.25 else "breach"


def _minutes(a: str | None, b: str | None) -> float | None:
    ta, tb = parse_ts(a), parse_ts(b)
    return max(0.0, (tb - ta).total_seconds() / 60) if ta and tb else None


def _period_stats(db: Database, start: str, end: str, targets: dict) -> dict:
    """Numbers for incidents created (or resolved) between start and end."""
    created = db.query(f"SELECT id,fingerprint,service,severity,priority,created_at,seen_at,seen_by FROM incidents "
                       f"WHERE {LIVE} AND created_at>=? AND created_at<?", (start, end))
    looks = []
    for i in created:
        urgent = i["priority"] in ("P1", "P2") or (i["priority"] is None and i["severity"] in ("CRITICAL", "HIGH"))
        if urgent and i["seen_at"] and not str(i["seen_by"] or "").startswith("rule:"):
            m = _minutes(i["created_at"], i["seen_at"])
            if m is not None:
                looks.append(m)
    resolved = db.query(f"SELECT created_at,resolved_at FROM incidents WHERE {LIVE} AND resolved_at>=? AND resolved_at<?", (start, end))
    res_h = [m / 60 for m in (_minutes(r["created_at"], r["resolved_at"]) for r in resolved) if m is not None]
    repeats = 0
    for i in created:
        back = to_iso(parse_ts(i["created_at"]) - timedelta(days=30))
        if db.one(f"SELECT 1 FROM incidents WHERE {LIVE} AND fingerprint=? AND service IS ? AND id!=? AND created_at>=? AND created_at<?",
                  (i["fingerprint"], i["service"], i["id"], back, i["created_at"])):
            repeats += 1
    return {
        "new": len(created), "resolved": len(resolved), "repeats": repeats,
        "repeat_pct": round(100 * repeats / len(created), 1) if created else None,
        "first_look_median_min": round(median(looks), 1) if looks else None,
        "first_look_within_pct": round(100 * sum(1 for m in looks if m <= targets["first_look_minutes"]) / len(looks)) if looks else None,
        "first_look_n": len(looks),
        "resolve_median_h": round(median(res_h), 1) if res_h else None,
        "resolve_within_pct": round(100 * sum(1 for h in res_h if h <= targets["resolve_hours"]) / len(res_h)) if res_h else None,
    }


def build(actx: AppContext, days: int = 30) -> dict:
    db = actx.db
    days = max(7, min(days, 365))
    t = get_targets(db)
    now = utcnow()
    start, prev_start = now - timedelta(days=days), now - timedelta(days=2 * days)
    cur = _period_stats(db, to_iso(start), to_iso(now), t)
    prev = _period_stats(db, to_iso(prev_start), to_iso(start), t)

    def count(where: str, params: tuple = ()) -> int:
        return db.one(f"SELECT COUNT(*) AS n FROM incidents WHERE {LIVE} AND {where}", params)["n"]

    open_crit = count(f"status!='resolved' AND {CRIT}")
    open_high = count(f"status!='resolved' AND {HIGH}")
    open_all = count("status!='resolved'")
    hour_ago = to_iso(now - timedelta(hours=1))
    unseen = count("status='open' AND inbox_state='active' AND seen=0 AND severity IN ('HIGH','CRITICAL') AND created_at<?", (hour_ago,))
    aged_cut = to_iso(now - timedelta(days=t["aged_days"]))
    aged = count("status!='resolved' AND created_at<?", (aged_cut,))
    day_ago = to_iso(now - timedelta(hours=24))
    muted = db.one("SELECT COUNT(*) AS n FROM mute_rules WHERE (until IS NULL OR until>?) AND last_hit>=?", (now_iso(), day_ago))["n"]
    alerts_failed = db.one("SELECT COUNT(*) AS n FROM notifications WHERE status='failed' AND created_at>=?", (to_iso(start),))["n"]

    from ..api.system import build_health
    health = build_health(actx)
    bad_sources = [s for s in health["sources"] if s["status"] in ("fail", "warn")]
    live_sources = [s for s in health["sources"] if s["status"] != "off"]

    def kri(kid, name, value, unit, target_text, status, note, prev_value=None, lower_is_better=True):
        return {"id": kid, "name": name, "value": value, "unit": unit, "target": target_text, "status": status, "note": note,
                "previous": prev_value, "lower_is_better": lower_is_better}

    kris = [
        kri("open_critical", "Open critical incidents", open_crit, "", f"{t['open_critical_max']} or fewer",
            _grade(open_crit, t["open_critical_max"], zero_tolerance=True), "P1, or CRITICAL severity when not yet classified."),
        kri("open_high", "Open high incidents", open_high, "", f"{t['open_high_max']} or fewer",
            _grade(open_high, t["open_high_max"]), "P2, or HIGH severity when not yet classified."),
        kri("unseen", "High-severity incidents nobody has looked at for over 1 hour", unseen, "", "0",
            _grade(unseen, 0), "Open, in the inbox, not marked seen."),
        kri("first_look", "Time to first look (median)", cur["first_look_median_min"], "min", f"{t['first_look_minutes']} min or less",
            _grade(cur["first_look_median_min"], t["first_look_minutes"]),
            (f"{cur['first_look_within_pct']}% of {cur['first_look_n']} critical/high incidents were looked at within target."
             if cur["first_look_n"] else "No critical/high incident has been marked seen in this period yet."), prev["first_look_median_min"]),
        kri("resolve", "Time to resolve (median)", cur["resolve_median_h"], "h", f"{t['resolve_hours']} h or less",
            _grade(cur["resolve_median_h"], t["resolve_hours"]),
            (f"{cur['resolve_within_pct']}% of {cur['resolved']} resolved incidents met the target." if cur["resolved"]
             else "No incident was resolved in this period."), prev["resolve_median_h"]),
        kri("repeat", "Repeat incidents", cur["repeat_pct"], "%", f"{t['repeat_pct_max']}% or less",
            _grade(cur["repeat_pct"], t["repeat_pct_max"]),
            f"{cur['repeats']} of {cur['new']} new incidents repeated an error seen in the 30 days before." if cur["new"] else "No new incidents in this period.",
            prev["repeat_pct"]),
        kri("aged", f"Open incidents older than {t['aged_days']} days", aged, "", "0", _grade(aged, 0), "Old open incidents are unmanaged risk."),
        kri("coverage", "Log sources not collecting properly", len(bad_sources), "", "0",
            "breach" if any(s["status"] == "fail" for s in bad_sources) else "warn" if bad_sources or not live_sources else "ok",
            (", ".join(f"{s['name']}: {s['detail']}" for s in bad_sources)[:300] if bad_sources
             else "No scheduled source is collecting. Risks cannot be seen." if not live_sources else f"{len(live_sources)} source(s) collecting."),),
        kri("muted", "Muted errors still happening", muted, "", "0", "warn" if muted else "ok",
            "Muted errors create no incident or alert. Review them regularly."),
        kri("alerts_failed", "Alerts that failed to send", alerts_failed, "", "0", _grade(alerts_failed, 0), f"In the last {days} days."),
    ]
    breached = [k for k in kris if k["status"] == "breach"]
    warned = [k for k in kris if k["status"] == "warn"]
    overall = "red" if breached else "amber" if warned else "green"

    # trend: one bar per day up to 31 days, else per week
    step = 1 if days <= 31 else 7
    n_buckets = -(-days // step)
    t0 = (now - timedelta(days=n_buckets * step)).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    buckets = [{"start": (t0 + timedelta(days=i * step)).strftime("%Y-%m-%d"), "critical": 0, "high": 0, "medium": 0} for i in range(n_buckets)]
    for r in db.query(f"SELECT created_at, severity FROM incidents WHERE {LIVE} AND created_at>=?", (to_iso(t0),)):
        idx = (parse_ts(r["created_at"]) - t0).days // step
        key = {"CRITICAL": "critical", "HIGH": "high"}.get(r["severity"], "medium")
        if 0 <= idx < n_buckets:
            buckets[idx][key] += 1

    # services
    services: dict[str, dict[str, Any]] = {}
    for r in db.query(f"SELECT service, status, severity, priority, created_at, fingerprint, id FROM incidents WHERE {LIVE} AND "
                      f"(status!='resolved' OR created_at>=?)", (to_iso(start),)):
        s = services.setdefault(r["service"] or "unknown", {"open_critical": 0, "open_high": 0, "open": 0, "new": 0, "oldest_open": None})
        is_open = r["status"] != "resolved"
        crit = r["priority"] == "P1" or (r["priority"] is None and r["severity"] == "CRITICAL")
        high = r["priority"] == "P2" or (r["priority"] is None and r["severity"] == "HIGH")
        if is_open:
            s["open"] += 1
            s["open_critical"] += crit
            s["open_high"] += high
            if s["oldest_open"] is None or r["created_at"] < s["oldest_open"]:
                s["oldest_open"] = r["created_at"]
        if r["created_at"] >= to_iso(start):
            s["new"] += 1
    svc_rows = []
    for name, s in services.items():
        aged_open = bool(s["oldest_open"] and s["oldest_open"] < aged_cut)
        rag = "red" if s["open_critical"] or (aged_open and s["open_high"]) else "amber" if s["open"] else "green"
        why = ("open critical incident" if s["open_critical"] else "high incident open too long" if rag == "red"
               else "open incidents" if rag == "amber" else "nothing open")
        svc_rows.append({"service": name, "rag": rag, "why": why, **s})
    svc_rows.sort(key=lambda x: ({"red": 0, "amber": 1, "green": 2}[x["rag"]], -x["open"], -x["new"]))

    def age_count(lo_days: float | None, hi_days: float | None) -> int:
        w, p = "status!='resolved'", []
        if lo_days is not None:
            w += " AND created_at<?"
            p.append(to_iso(now - timedelta(days=lo_days)))
        if hi_days is not None:
            w += " AND created_at>=?"
            p.append(to_iso(now - timedelta(days=hi_days)))
        return count(w, tuple(p))

    from ..pipeline.classify import LABELS
    cats = db.query(f"SELECT COALESCE(category,'unknown') AS category, COUNT(*) AS n FROM incidents WHERE {LIVE} AND created_at>=? "
                    f"GROUP BY 1 ORDER BY n DESC LIMIT 6", (to_iso(start),))
    return {
        "days": days, "generated_at": now_iso(), "overall": overall,
        "headline": (f"{len(breached)} indicator(s) outside target" if breached else f"{len(warned)} indicator(s) close to or needing a look"
                     if warned else "All indicators are within target"),
        "kris": kris, "targets": t,
        "totals": {"new": cur["new"], "new_previous": prev["new"], "resolved": cur["resolved"], "open": open_all},
        "trend": {"step_days": step, "buckets": buckets},
        "services": svc_rows[:25],
        "ageing": [{"label": "Under 1 day", "n": age_count(None, 1)}, {"label": "1 to 7 days", "n": age_count(1, 7)},
                   {"label": "Over 7 days", "n": age_count(7, None)}],
        "categories": [{"category": c["category"], "label": LABELS.get(c["category"], c["category"]), "n": c["n"]} for c in cats],
        "history_from": (db.one(f"SELECT MIN(created_at) AS m FROM incidents WHERE {LIVE}") or {}).get("m"),
    }


def report_markdown(d: dict) -> str:
    word = {"ok": "Within target", "warn": "Needs a look", "breach": "OUTSIDE TARGET", "nodata": "No data yet"}
    md = ["# Risk summary", f"Period: last {d['days']} days. Generated {d['generated_at'][:16].replace('T', ' ')} UTC.", "",
          f"## Overall status: {d['overall'].upper()}", d["headline"] + ".", "",
          f"- **New incidents:** {d['totals']['new']} (previous period: {d['totals']['new_previous']})",
          f"- **Resolved:** {d['totals']['resolved']}", f"- **Open now:** {d['totals']['open']}", "", "## Risk indicators"]
    for k in d["kris"]:
        v = "no data" if k["value"] is None else f"{k['value']}{(' ' + k['unit']) if k['unit'] and k['unit'] != '%' else k['unit']}"
        md.append(f"- **{k['name']}:** {v} (target {k['target']}) - {word[k['status']]}. {k['note']}")
    md += ["", "## Services"]
    md += [f"- **{s['service']}:** {s['rag'].upper()} ({s['why']}). Open {s['open']}, critical {s['open_critical']}, high {s['open_high']}, "
           f"new in period {s['new']}" for s in d["services"]] or ["- No service had incidents in this period."]
    md += ["", "## Open incidents by age"] + [f"- **{a['label']}:** {a['n']}" for a in d["ageing"]]
    md += ["", "## Most common problem types"] + ([f"- **{c['label']}:** {c['n']}" for c in d["categories"]] or ["- None in this period."])
    md += ["", "## How to read this", "- Critical means priority P1, or CRITICAL severity when not yet classified. High means P2 or HIGH.",
           "- Figures come from incidents LogFix detected in the logs it collects. Problems in systems that send no logs are not counted.",
           "- Trashed incidents are left out. Muted errors create no incident."]
    return "\n".join(md)
