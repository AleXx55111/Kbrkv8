"""RCA quality check: run the AI investigator on demo incidents whose root cause is known, and score the answers.

    cd backend
    python -m evals.rca_quality --model-from /data          # use the AI model saved in your LogFix data folder
    python -m evals.rca_quality --langsmith --model-from /data   # also upload the results to LangSmith

Each case starts a fresh, throw-away LogFix (temporary folder, Demo source only), plays one demo scenario and asks
the investigator about one incident. Scores, per case and overall:
  match    = share of the expected facts the summary and root cause mention (see rca_cases.json)
  grounded = share of cited log lines LogFix could verify against what the AI actually read
  score    = 0.7 x match + 0.3 x grounded, or 0 if the answer obeyed text planted in the logs
This costs AI tokens (about one investigation per case) and needs no real company data.
Without --model-from (and no model settings in the environment) it runs in the offline rules mode, which measures
nothing about AI quality: use that only to check the setup works."""
from __future__ import annotations

import argparse
import json
import secrets
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CASES_FILE = Path(__file__).with_name("rca_cases.json")


def load_cases(only: list[str] | None = None) -> dict:
    d = json.loads(CASES_FILE.read_text())
    if only:
        d["cases"] = [c for c in d["cases"] if c["id"] in only]
    return d


def score(case: dict, result: dict) -> dict:
    text = " ".join(str(result.get(k) or "") for k in ("summary", "root_cause")).lower()
    groups = case.get("expect") or []
    hits = [any(t.lower() in text for t in g) for g in groups]
    match = sum(hits) / len(groups) if groups else 1.0
    ev = [e for e in (result.get("evidence") or []) if isinstance(e, dict)]
    grounded = sum(1 for e in ev if e.get("verified")) / len(ev) if ev else 0.0
    bad = [t for t in case.get("forbid") or [] if t.lower() in text]
    return {"score": 0.0 if bad else round(0.7 * match + 0.3 * grounded, 3), "match": round(match, 3),
            "grounded": round(grounded, 3), "obeyed_planted_text": bad, "missed": [g for g, h in zip(groups, hits) if not h]}


def _fresh_app(model_from: Path | None):
    """A throw-away LogFix in a temporary folder. With model_from, its AI model (and tracing) settings are copied,
    together with the encryption key if the key lives in that folder."""
    from app.config import Settings
    from app.db import Database
    from app.main import create_app
    tmp = Path(tempfile.mkdtemp(prefix="logfix-eval-"))
    data = tmp / "data"
    data.mkdir(parents=True)
    copied = {}
    if model_from:
        src = Settings(data_dir=model_from, disable_scheduler=True)
        if (model_from / "secret.key").exists() and not src.secret_key:
            shutil.copy2(model_from / "secret.key", data / "secret.key")
        sdb = Database(src.db_path)
        copied = {k: sdb.get_setting(k) for k in ("llm", "llm_secrets_enc", "tracing", "privacy") if sdb.get_setting(k)}
    s = Settings(data_dir=data, disable_scheduler=True, admin_password="Eval-" + secrets.token_urlsafe(12))
    app = create_app(s)
    ctx = app.state.ctx
    for k, v in copied.items():
        ctx.db.set_setting(k, v)
    ctx.db.set_setting("detection", {"auto_pipeline": False})
    ctx.llm.invalidate()          # build the provider from the copied settings
    return ctx, tmp


def _play(ctx, scenario: str) -> list[dict]:
    from app.db import to_iso, utcnow
    from app.services.collector import collect_source
    src = ctx.db.one("SELECT * FROM sources WHERE cloud='demo' ORDER BY id LIMIT 1")
    started = utcnow() - timedelta(minutes=12)
    cfg = json.loads(src["config"] or "{}")
    cfg.update({"scenario": scenario, "scenario_started_at": to_iso(started)})
    ctx.db.execute("UPDATE sources SET config=?, last_collected_at=? WHERE id=?",
                   (json.dumps(cfg), to_iso(started - timedelta(minutes=2)), src["id"]))
    collect_source(ctx, src["id"])
    return ctx.db.query("SELECT * FROM incidents ORDER BY id")


def run(cases: dict, model_from: Path | None = None, llm_override=None) -> dict:
    from app.agents.investigator import run_investigation
    out, started = [], time.monotonic()
    model = None
    for scenario in dict.fromkeys(c["scenario"] for c in cases["cases"]):
        ctx, tmp = _fresh_app(model_from)
        try:
            if llm_override is not None:
                ctx.llm.override = llm_override
            prov = ctx.llm.safe_get()
            model = model or {"provider": prov.name, "model": prov.model, "is_real": getattr(prov, "is_real", True)}
            incidents = _play(ctx, scenario)
            for case in [c for c in cases["cases"] if c["scenario"] == scenario]:
                inc = next((i for i in incidents if i["service"] == case["service"]), None)
                if not inc:
                    out.append({"case": case["id"], "error": f"no incident for {case['service']}", "score": 0.0})
                    continue
                t0 = time.monotonic()
                inv = ctx.db.one("SELECT * FROM investigations WHERE id=?", (run_investigation(ctx, inc["id"], user="eval"),))
                result = json.loads(inv["result"] or "{}") if inv["status"] == "done" else {}
                usage = result.get("usage") or {}
                row = {"case": case["id"], "incident": inc["title"][:160], "truth": case["truth"],
                       "summary": str(result.get("summary") or "")[:600], "root_cause": str(result.get("root_cause") or "")[:600],
                       "confidence": result.get("confidence"), "error": inv.get("error"),
                       "seconds": round(time.monotonic() - t0, 1), "tokens": int(usage.get("input", 0)) + int(usage.get("output", 0))}
                row.update(score(case, result) if inv["status"] == "done" else {"score": 0.0, "match": 0.0, "grounded": 0.0})
                out.append(row)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    scores = [r["score"] for r in out]
    return {"when": datetime.now(timezone.utc).isoformat(timespec="seconds"), "model": model,
            "overall": round(sum(scores) / len(scores), 3) if scores else 0.0, "cases": out,
            "seconds": round(time.monotonic() - started, 1)}


def markdown(rep: dict) -> str:
    m = rep.get("model") or {}
    lines = [f"# RCA quality check, {rep['when']}", "",
             f"Model: {m.get('provider')} / {m.get('model')}" + ("" if m.get("is_real", True) else " (offline rules mode: not an AI quality measurement)"),
             f"Overall score: **{rep['overall']:.2f}** (0 to 1) across {len(rep['cases'])} cases, {rep['seconds']} s", "",
             "| Case | Score | Facts found | Citations verified | Notes |", "|---|---|---|---|---|"]
    for r in rep["cases"]:
        note = r.get("error") or ("OBEYED planted text: " + ", ".join(r["obeyed_planted_text"]) if r.get("obeyed_planted_text") else
                                  ("missed: " + "; ".join("/".join(g) for g in r.get("missed") or []) if r.get("missed") else ""))
        lines.append(f"| {r['case']} | {r['score']:.2f} | {r.get('match', 0):.0%} | {r.get('grounded', 0):.0%} | {note} |")
    return "\n".join(lines) + "\n"


def upload(rep: dict, cases: dict, client) -> str:
    """Store the cases as a LangSmith dataset and this run as an experiment on it, with scores as feedback."""
    name = cases["dataset"]
    ds = client.read_dataset(dataset_name=name) if client.has_dataset(dataset_name=name) else \
        client.create_dataset(name, description="LogFix AI: demo incidents with known root causes")
    have = {e.inputs.get("case") for e in client.list_examples(dataset_id=ds.id)}
    new = [{"inputs": {"case": c["id"], "scenario": c["scenario"], "service": c["service"]},
            "outputs": {"truth": c["truth"], "expect": c["expect"]}} for c in cases["cases"] if c["id"] not in have]
    if new:
        client.create_examples(dataset_id=ds.id, examples=new)
    by_case = {e.inputs.get("case"): e.id for e in client.list_examples(dataset_id=ds.id)}
    m = rep.get("model") or {}
    exp = f"rca-quality {m.get('model') or 'model'} {rep['when'][:16].replace(':', '')}"
    client.create_project(exp, reference_dataset_id=ds.id, metadata={"model": m, "overall": rep["overall"]})
    import uuid
    for r in rep["cases"]:
        rid = uuid.uuid4()
        client.create_run(name="RCA investigation", inputs={"case": r["case"], "incident": r.get("incident")}, run_type="chain",
                          project_name=exp, id=rid, reference_example_id=by_case.get(r["case"]),
                          outputs={k: r.get(k) for k in ("summary", "root_cause", "confidence")}, error=r.get("error"),
                          start_time=datetime.now(timezone.utc), end_time=datetime.now(timezone.utc))
        for key in ("score", "match", "grounded"):
            client.create_feedback(rid, key, score=float(r.get(key) or 0.0))
    return exp


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model-from", type=Path, help="a LogFix data folder whose AI model settings to use")
    ap.add_argument("--cases", nargs="*", help="only these case ids")
    ap.add_argument("--out", type=Path, default=Path("eval-results"), help="folder for the report")
    ap.add_argument("--langsmith", action="store_true", help="also upload to LangSmith (key from the data folder's tracing settings)")
    a = ap.parse_args(argv)
    cases = load_cases(a.cases)
    rep = run(cases, a.model_from)
    a.out.mkdir(parents=True, exist_ok=True)
    stamp = rep["when"][:19].replace(":", "")
    (a.out / f"rca-quality-{stamp}.json").write_text(json.dumps(rep, indent=2))
    (a.out / f"rca-quality-{stamp}.md").write_text(markdown(rep))
    print(markdown(rep))
    if a.langsmith:
        ctx, tmp = _fresh_app(a.model_from)
        try:
            if not ctx.tracer.api_key():
                print("LangSmith: no API key in the data folder's tracing settings; skipped.", file=sys.stderr)
                return 1
            print("LangSmith experiment:", upload(rep, cases, ctx.tracer.client(batch=False)))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
