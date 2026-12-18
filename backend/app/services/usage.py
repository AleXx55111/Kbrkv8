"""Token usage and estimated cost of model calls.

Cost is an ESTIMATE: tokens recorded per call x a price table the admin can edit. Cloud invoices are
the source of truth (they include discounts, caching and taxes this tool cannot see)."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..db import Database, to_iso, utcnow

# USD per 1 million tokens (input, output). Starting values only: providers change prices, so check
# them against your AWS / Azure price page and edit them in Usage & cost > Prices.
DEFAULT_PRICES: list[dict[str, Any]] = [
    {"match": "nova-pro", "input": 0.80, "output": 3.20},
    {"match": "nova-lite", "input": 0.06, "output": 0.24},
    {"match": "nova-micro", "input": 0.035, "output": 0.14},
    {"match": "claude-3-haiku", "input": 0.25, "output": 1.25},
    {"match": "claude-3-5-haiku", "input": 0.80, "output": 4.00},
    {"match": "claude-haiku-4-5", "input": 1.00, "output": 5.00},
    {"match": "claude-3-5-sonnet", "input": 3.00, "output": 15.00},
    {"match": "claude-3-7-sonnet", "input": 3.00, "output": 15.00},
    {"match": "claude-sonnet-4", "input": 3.00, "output": 15.00},
    {"match": "llama3-3-70b", "input": 0.72, "output": 0.72},
    {"match": "gpt-4o-mini", "input": 0.15, "output": 0.60},
    {"match": "gpt-4o", "input": 2.50, "output": 10.00},
    {"match": "gpt-4.1-mini", "input": 0.40, "output": 1.60},
    {"match": "gpt-4.1", "input": 2.00, "output": 8.00},
    {"match": "o4-mini", "input": 1.10, "output": 4.40},
]
TAG_NAMES = {
    "log_monitor": "Log Monitor", "rca_correlator": "RCA Correlator", "recommender": "Recommender",
    "documenter": "Documenter", "investigation": "Manual investigation", "chat_agent": "Chat assistant",
    "code_assistant": "Code assistant", "agent_preview": "Agent builder previews", "pr_reviewer": "PR reviewer", "connection_test": "Connection test", "other": "Other",
}


def _agent_name(db: Database, tag: str) -> str | None:
    """'agent:7' -> 'Agent: Payments on-call' for agents made in the Agent builder."""
    if tag == "agent_preview":
        return "Agent builder previews"
    if not tag.startswith("agent:"):
        return None
    try:
        row = db.one("SELECT name FROM custom_agents WHERE id=?", (int(tag[6:]),))
    except ValueError:
        return None
    return f"Agent: {row['name']}" if row else f"Agent #{tag[6:]} (deleted)"


def get_settings(db: Database) -> dict:
    s = db.get_setting("usage", {}) or {}
    prices = s.get("prices") if isinstance(s.get("prices"), list) else DEFAULT_PRICES
    return {"prices": prices, "daily_budget_usd": float(s.get("daily_budget_usd") or 0), "custom_prices": isinstance(s.get("prices"), list)}


def clean_prices(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows[:100]:
        m = str(r.get("match") or "").strip().lower()
        try:
            i, o = float(r.get("input")), float(r.get("output"))
        except (TypeError, ValueError):
            raise ValueError(f"Price for '{m or '?'}' must be a number") from None
        if not m:
            raise ValueError("Each price row needs the model text to match")
        if i < 0 or o < 0 or i > 10000 or o > 10000:
            raise ValueError(f"Price for '{m}' is out of range")
        out.append({"match": m[:80], "input": i, "output": o})
    return out


def price_for(model: str | None, prices: list[dict]) -> dict | None:
    """Longest matching text wins, so 'gpt-4o-mini' beats 'gpt-4o'."""
    m = (model or "").lower()
    best = None
    for p in prices:
        if p["match"] and p["match"] in m and (best is None or len(p["match"]) > len(best["match"])):
            best = p
    return best


def cost(model: str | None, tin: int, tout: int, prices: list[dict]) -> float | None:
    p = price_for(model, prices)
    return None if p is None else (tin * p["input"] + tout * p["output"]) / 1_000_000


def _blank() -> dict:
    return {"calls": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0, "cost": 0.0, "unpriced_calls": 0}


def _add(acc: dict, r: dict, c: float | None) -> None:
    acc["calls"] += r["calls"]
    acc["failed"] += r["failed"]
    acc["input_tokens"] += r["tin"]
    acc["output_tokens"] += r["tout"]
    if c is None:
        acc["unpriced_calls"] += r["calls"] - r["failed"]
    else:
        acc["cost"] += c


def cost_since(db: Database, since_iso: str, prices: list[dict]) -> dict:
    acc = _blank()
    for r in db.query("SELECT model, COUNT(*) AS calls, SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) AS failed, "
                      "SUM(input_tokens) AS tin, SUM(output_tokens) AS tout FROM llm_usage WHERE ts>=? GROUP BY model", (since_iso,)):
        _add(acc, r, cost(r["model"], r["tin"], r["tout"], prices))
    return acc


def summary(db: Database, days: int = 30) -> dict:
    days = max(1, min(days, 365))
    cfg = get_settings(db)
    prices = cfg["prices"]
    now = utcnow()
    today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = today0 - timedelta(days=days - 1)
    rows = db.query(
        "SELECT substr(ts,1,10) AS day, model, provider, tag, COUNT(*) AS calls, SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) AS failed, "
        "SUM(input_tokens) AS tin, SUM(output_tokens) AS tout, AVG(ms) AS avg_ms FROM llm_usage WHERE ts>=? "
        "GROUP BY day, model, provider, tag", (to_iso(start),))
    by_day = {(start + timedelta(days=i)).strftime("%Y-%m-%d"): _blank() for i in range(days)}
    by_tag: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    total = _blank()
    for r in rows:
        c = cost(r["model"], r["tin"], r["tout"], prices)
        _add(total, r, c)
        if r["day"] in by_day:
            _add(by_day[r["day"]], r, c)
        _add(by_tag.setdefault(r["tag"] or "other", _blank()), r, c)
        m = by_model.setdefault(r["model"] or "?", {**_blank(), "provider": r["provider"]})
        _add(m, r, c)
    for name, m in by_model.items():
        p = price_for(name, prices)
        m["price"] = {"input": p["input"], "output": p["output"]} if p else None
    inc_rows = db.query(
        "SELECT u.incident_id, u.model, COUNT(*) AS calls, SUM(CASE WHEN u.ok=0 THEN 1 ELSE 0 END) AS failed, SUM(u.input_tokens) AS tin, "
        "SUM(u.output_tokens) AS tout FROM llm_usage u WHERE u.ts>=? AND u.incident_id IS NOT NULL GROUP BY u.incident_id, u.model",
        (to_iso(start),))
    by_inc: dict[int, dict] = {}
    for r in inc_rows:
        _add(by_inc.setdefault(r["incident_id"], _blank()), r, cost(r["model"], r["tin"], r["tout"], prices))
    top = sorted(by_inc.items(), key=lambda kv: (kv[1]["cost"], kv[1]["input_tokens"] + kv[1]["output_tokens"]), reverse=True)[:10]
    titles = {r["id"]: r["title"] for r in db.query(
        f"SELECT id,title FROM incidents WHERE id IN ({','.join('?' * len(top))})", [k for k, _ in top])} if top else {}
    today = cost_since(db, to_iso(today0), prices)
    budget = cfg["daily_budget_usd"]
    return {
        "days": days, "total": total, "today": today,
        "last7": cost_since(db, to_iso(today0 - timedelta(days=6)), prices),
        "budget": {"daily_usd": budget, "used_pct": round(100 * today["cost"] / budget, 1) if budget else None},
        "by_day": [{"day": d, **v} for d, v in by_day.items()],
        "by_feature": sorted(({"tag": t, "name": TAG_NAMES.get(t) or _agent_name(db, t) or t, **v} for t, v in by_tag.items()),
                             key=lambda x: (x["cost"], x["input_tokens"] + x["output_tokens"]), reverse=True),
        "by_model": sorted(({"model": m, **v} for m, v in by_model.items()),
                           key=lambda x: (x["cost"], x["input_tokens"] + x["output_tokens"]), reverse=True),
        "top_incidents": [{"incident_id": k, "title": titles.get(k, "(deleted incident)"), **v} for k, v in top],
        "avg_cost_per_incident": round(sum(v["cost"] for v in by_inc.values()) / len(by_inc), 4) if by_inc else None,
        "recent": db.query("SELECT id,ts,provider,model,tag,incident_id,input_tokens,output_tokens,ms,ok,error_kind FROM llm_usage "
                           "ORDER BY ts DESC, id DESC LIMIT 40"),
        "prices": prices, "custom_prices": cfg["custom_prices"],
    }
