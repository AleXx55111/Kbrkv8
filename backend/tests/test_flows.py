"""Flows on LangGraph: safety checks, templates, test runs, approval pauses (also across a restart), rejections,
stopping, permissions, token limits, schedules and outgoing events. Runs in rules mode: no AI model, no cost."""
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.services import flows as F
from app.services import integrations as integ
from tests.conftest import inject, make_user
from tests.test_builder import agent_body

LABEL = [{"name": "label", "kind": "choice", "choices": ["database", "deploy", "network", "other"]}]


def wait_run(env_or_ctx, rid, states=("done", "failed", "rejected", "waiting", "stopped"), timeout=20):
    ctx = getattr(env_or_ctx, "ctx", env_or_ctx)
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = ctx.db.one("SELECT * FROM flow_runs WHERE id=?", (rid,))
        if r and r["status"] in states:
            return dict(r)
        time.sleep(0.05)
    raise AssertionError(f"run {rid} stuck: {ctx.db.one('SELECT status,error FROM flow_runs WHERE id=?', (rid,))}")


@pytest.fixture()
def posted(monkeypatch):
    sent = []

    def post(url, json=None, content=None, headers=None, timeout=None):
        sent.append({"url": url, "json": json, "content": content, "headers": headers or {}})
        return httpx.Response(200)
    monkeypatch.setattr(F, "httpx", SimpleNamespace(post=post))
    monkeypatch.setattr(integ, "get_secrets", lambda ctx: {"slack": {"enabled": True, "url": "https://hooks.slack.com/services/T/B/x"}})
    return sent


def agent(env, **kw):
    r = env.client.post("/api/builder/agents", json=agent_body(**kw))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def flow(env, steps, start=None, scope="personal", headers=None, **kw):
    body = {"name": kw.pop("name", "My flow"), "scope": scope, "definition": {"start": start or {"type": "incident"}, "steps": steps, **kw}}
    return env.client.post("/api/flows", json=body, headers=headers)


def test_safety_rules_on_save(env):
    a = agent(env, answer_fields=LABEL)
    ok = [{"id": "s1", "type": "agent", "agent_id": a, "next": "ok"}, {"id": "ok", "type": "approval", "next": "post"},
          {"id": "post", "type": "action", "action": "teams"}]
    assert flow(env, ok).status_code == 201
    cases = {
        "9 steps": [{"id": f"s{i}", "type": "agent", "agent_id": a, "next": f"s{i + 1}" if i < 8 else None} for i in range(9)],
        "loop": [{"id": "a", "type": "agent", "agent_id": a, "next": "b"}, {"id": "b", "type": "agent", "agent_id": a, "next": "a"}],
        "unreachable": [{"id": "a", "type": "agent", "agent_id": a}, {"id": "b", "type": "agent", "agent_id": a}],
        "teams without approval": [{"id": "a", "type": "agent", "agent_id": a, "next": "post"}, {"id": "post", "type": "action", "action": "teams"}],
        "approval on one path only": [
            {"id": "a", "type": "agent", "agent_id": a, "next": "r"},
            {"id": "r", "type": "branch", "on": "a.label", "cases": [{"equals": "database", "next": "ok"}], "else": "post"},
            {"id": "ok", "type": "approval", "next": "post"}, {"id": "post", "type": "action", "action": "teams"}],
        "unknown field": [{"id": "a", "type": "agent", "agent_id": a, "next": "r"},
                          {"id": "r", "type": "branch", "on": "a.colour", "cases": [{"equals": "x", "next": None}]}],
        "value not a choice": [{"id": "a", "type": "agent", "agent_id": a, "next": "r"},
                               {"id": "r", "type": "branch", "on": "a.label", "cases": [{"equals": "weather", "next": None}]}],
        "unknown agent": [{"id": "a", "type": "agent", "agent_id": 999}],
        "unknown hook": [{"id": "ok", "type": "approval", "next": "e"}, {"id": "e", "type": "action", "action": "event", "hook": "nope"}],
    }
    for why, steps in cases.items():
        r = flow(env, steps)
        assert r.status_code == 400, (why, r.text)
    assert flow(env, [{"id": "rca", "type": "investigate"}], start={"type": "schedule", "every": "daily", "at": "09:00"}).status_code == 400
    analyst = make_user(env, "ana", "analyst")
    r = flow(env, [{"id": "a", "type": "agent", "agent_id": a}], scope="team", headers=analyst)
    assert r.status_code == 400                                           # someone else's personal agent / not a team agent
    viewer = make_user(env, "vic", "viewer")
    assert env.client.get("/api/flows", headers=viewer).status_code == 403


def test_triage_template_test_run_takes_the_database_branch(env, posted):
    f = env.client.post("/api/flows/templates/triage").json()
    assert f["status"] == "active" and f["has_version_in_use"] and not f["tested"] and len(f["definition"]["steps"]) == 7
    _, res = inject(env)                                                     # connection pool scenario
    by_service = {env.ctx.db.one("SELECT service FROM incidents WHERE id=?", (i,))["service"]: i for i in res["incidents"]}
    iid = by_service["payment-service"]
    assert env.client.post(f"/api/flows/{f['id']}/enable", json={"enabled": True}).status_code == 400      # not tested yet
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"incident_id": iid, "test": True}).json()["run_id"]
    run = wait_run(env, rid, ("done", "failed"))
    assert run["status"] == "done", run["error"]
    detail = env.client.get(f"/api/flow-runs/{rid}").json()
    steps = {s["step_id"]: s for s in detail["steps"]}
    assert set(steps) == {"triage", "route", "db", "ok", "post"}               # deploy and rca were not on this path
    assert steps["route"]["output"]["matched"] == "database"
    assert steps["ok"]["status"] == "skipped" and steps["post"]["status"] == "skipped" and steps["post"]["output"]["dry_run"]
    assert posted == []                                                     # a test run never posts
    assert env.client.get(f"/api/flows/{f['id']}").json()["tested"]
    # the gateway timeout is labelled "network", which goes to the full investigation instead
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"incident_id": by_service["api-gateway"], "test": True}).json()["run_id"]
    assert wait_run(env, rid, ("done", "failed"))["status"] == "done"
    steps = {s["step_id"]: s for s in env.client.get(f"/api/flow-runs/{rid}").json()["steps"]}
    assert "rca" in steps and "db" not in steps and steps["route"]["output"]["matched"] == "else"
    assert env.client.post(f"/api/flows/{f['id']}/enable", json={"enabled": True}).json()["enabled"]
    # changing a personal flow switches it off until it is tested again
    body = {"name": f["name"], "scope": "personal", "category": f["category"], "definition": {**f["definition"], "limits": {"token_cap": 50000}}}
    assert env.client.put(f"/api/flows/{f['id']}", json=body).json()["enabled"] is False


def _live_flow(env):
    a = agent(env, name="Writer")
    f = flow(env, [{"id": "write", "type": "agent", "agent_id": a, "prompt": "{incident}", "next": "ok"},
                   {"id": "ok", "type": "approval", "message": "Post this?\n{write.answer}", "next": "post"},
                   {"id": "post", "type": "action", "action": "teams", "text": "{incident.title}: {write.answer}"}],
             start={"type": "incident", "severities": ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]}).json()
    _, res = inject(env, "oom")
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"incident_id": res["incidents"][0], "test": True}).json()["run_id"]
    assert wait_run(env, rid)["status"] == "done"
    assert env.client.post(f"/api/flows/{f['id']}/enable", json={"enabled": True}).json()["enabled"]
    return f


def test_new_incident_starts_it_pauses_for_approval_then_posts(env, posted):
    f = _live_flow(env)
    _, res = inject(env)                                                     # new incidents -> the flow starts by itself
    runs = env.client.get(f"/api/flows/{f['id']}/runs").json()
    auto = [r for r in runs if not r["test"]]
    assert auto and all(r["trigger"] == "incident" for r in auto)
    run = wait_run(env, auto[-1]["id"], ("waiting", "failed"))
    assert run["status"] == "waiting", run["error"] and posted == []
    waiting = env.client.get("/api/flow-approvals").json()
    ap = next(a for a in waiting if a["run_id"] == run["id"])
    assert ap["can_decide"] and "Post this?" in ap["message"]
    assert env.client.post(f"/api/flow-approvals/{ap['id']}/decide", json={"approve": False}).status_code == 400   # needs a reason
    assert env.client.post(f"/api/flow-approvals/{ap['id']}/decide", json={"approve": True}).json()["ok"]
    assert env.client.post(f"/api/flow-approvals/{ap['id']}/decide", json={"approve": True}).status_code == 409    # only once
    done = wait_run(env, run["id"], ("done", "failed"))
    assert done["status"] == "done", done["error"]
    msg = posted[-1]["json"]["text"]
    assert msg.startswith("[LogFix flow: My flow]") and "<!" not in msg
    # the same incident never starts the same flow twice
    from app.services.collector import start_flows
    before = len(env.client.get(f"/api/flows/{f['id']}/runs").json())
    start_flows(env.ctx, run["incident_id"])
    assert len(env.client.get(f"/api/flows/{f['id']}/runs").json()) == before


def test_rejection_and_stop_post_nothing(env, posted):
    f = _live_flow(env)
    iid = inject(env)[1]["incidents"][0]
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"incident_id": iid}).json()["run_id"]
    assert wait_run(env, rid)["status"] == "waiting"
    ap = next(a for a in env.client.get("/api/flow-approvals").json() if a["run_id"] == rid)
    env.client.post(f"/api/flow-approvals/{ap['id']}/decide", json={"approve": False, "note": "wrong team"})
    r = wait_run(env, rid, ("rejected", "failed", "done"))
    assert r["status"] == "rejected" and "wrong team" in r["error"]
    rid2 = env.client.post(f"/api/flows/{f['id']}/run", json={"incident_id": iid}).json()["run_id"]
    assert wait_run(env, rid2)["status"] == "waiting"
    assert env.client.post(f"/api/flow-runs/{rid2}/stop").json()["ok"]
    ap2 = env.ctx.db.one("SELECT * FROM flow_approvals WHERE run_id=?", (rid2,))
    assert ap2["status"] == "cancelled"
    assert env.client.post(f"/api/flow-approvals/{ap2['id']}/decide", json={"approve": True}).status_code == 409
    assert [p for p in posted if "My flow" in (p["json"] or {}).get("text", "")] == []


def test_waiting_run_survives_a_restart(env, posted):
    f = _live_flow(env)
    iid = inject(env)[1]["incidents"][0]
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"incident_id": iid}).json()["run_id"]
    assert wait_run(env, rid)["status"] == "waiting"
    app2 = create_app(Settings(data_dir=env.settings.data_dir, disable_scheduler=True, admin_password="AdminPass123"))   # "restart"
    ctx2 = app2.state.ctx
    ap = ctx2.db.one("SELECT * FROM flow_approvals WHERE run_id=?", (rid,))
    admin = ctx2.db.one("SELECT id,username,role FROM users WHERE username='admin'")
    ctx2.flows.decide(ap["id"], dict(admin), True)
    assert wait_run(ctx2, rid, ("done", "failed"))["status"] == "done"
    assert any("My flow" in (p["json"] or {}).get("text", "") for p in posted)


def test_approval_roles_and_team_flow_review(env, posted):
    analyst = make_user(env, "ana", "analyst")
    a = env.client.post("/api/builder/agents", json=agent_body(scope="team"), headers=analyst).json()
    env.client.post(f"/api/builder/agents/{a['id']}/submit", headers=analyst)
    env.client.post(f"/api/builder/agents/{a['id']}/approve", json={})
    steps = [{"id": "w", "type": "agent", "agent_id": a["id"], "next": "ok"},
             {"id": "ok", "type": "approval", "role": "admin", "next": "post"}, {"id": "post", "type": "action", "action": "teams"}]
    f = flow(env, steps, scope="team", headers=analyst, start={"type": "manual"}).json()
    assert f["status"] == "draft" and not f["can_run"]
    assert env.client.post(f"/api/flows/{f['id']}/submit", headers=analyst).status_code == 400          # test first
    iid = inject(env)[1]["incidents"][0]
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"incident_id": iid, "test": True}, headers=analyst).json()["run_id"]
    assert wait_run(env, rid)["status"] == "done"
    assert env.client.post(f"/api/flows/{f['id']}/submit", headers=analyst).json()["status"] == "pending"
    assert env.client.post(f"/api/flows/{f['id']}/approve", json={}, headers=analyst).status_code == 403
    f = env.client.post(f"/api/flows/{f['id']}/approve", json={}).json()
    assert f["status"] == "approved" and f["has_version_in_use"]
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"incident_id": iid}, headers=analyst).json()["run_id"]
    assert wait_run(env, rid)["status"] == "waiting"
    ap = next(x for x in env.client.get("/api/flow-approvals", headers=analyst).json() if x["run_id"] == rid)
    assert not ap["can_decide"]                                                                      # needs an admin
    assert env.client.post(f"/api/flow-approvals/{ap['id']}/decide", json={"approve": True}, headers=analyst).status_code == 403
    assert env.client.post(f"/api/flow-approvals/{ap['id']}/decide", json={"approve": True}).json()["ok"]
    assert wait_run(env, rid, ("done", "failed"))["status"] == "done"


def test_token_limit_and_runtime_approval_guard(env, posted):
    from app.llm.base import LLMProvider, LLMResponse

    class Hungry(LLMProvider):
        name, model, is_real = "hungry", "h", True

        def complete(self, system, messages, tools=None, max_tokens=0, temperature=0):
            return LLMResponse(text="done", usage={"input": 9000, "output": 3000})
    env.ctx.llm.override = Hungry()
    a = agent(env)
    f = flow(env, [{"id": "one", "type": "agent", "agent_id": a, "next": "two"}, {"id": "two", "type": "agent", "agent_id": a}],
             start={"type": "manual"}, limits={"token_cap": 10000}).json()
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"test": True}).json()["run_id"]
    r = wait_run(env, rid, ("done", "failed"))
    assert r["status"] == "failed" and "token limit" in r["error"]
    # even if a definition skipped the save-time check, a post with nothing approved is refused while running
    bad = {"start": {"type": "manual"}, "steps": [{"id": "post", "type": "action", "action": "teams", "name": "post", "text": "x"}],
           "limits": {"token_cap": 10000}}
    env.ctx.db.execute("UPDATE flows SET definition=?, in_use=? WHERE id=?", (json.dumps(bad), json.dumps(bad), f["id"]))
    rid = env.ctx.flows.start(dict(env.ctx.db.one("SELECT * FROM flows WHERE id=?", (f["id"],))), "manual", wait=True)
    r = wait_run(env, rid, ("done", "failed"))
    assert r["status"] == "failed" and "nothing was approved" in r["error"] and posted == []


def test_morning_digest_runs_once_a_day(env, posted):
    f = env.client.post("/api/flows/templates/digest").json()
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"test": True}).json()["run_id"]
    assert wait_run(env, rid)["status"] == "done"
    detail = env.client.get(f"/api/flow-runs/{rid}").json()
    assert "Open incidents" in json.dumps(detail["steps"][0]["output"]) or detail["steps"][0]["status"] == "ok"
    env.client.post(f"/api/flows/{f['id']}/enable", json={"enabled": True})
    env.ctx.db.execute("UPDATE flows SET in_use=? WHERE id=?", (json.dumps({**json.loads(env.ctx.db.one(
        "SELECT in_use FROM flows WHERE id=?", (f["id"],))["in_use"]), "start": {"type": "schedule", "every": "daily", "at": "00:00"}}), f["id"]))
    assert len(env.ctx.flows.due_schedules()) == 1
    assert env.ctx.flows.due_schedules() == []                                                       # not again today


def test_outgoing_event_is_signed_and_hooks_are_admin_only(env, posted):
    analyst = make_user(env, "ana", "analyst")
    assert env.client.put("/api/flow-hooks", json={"hooks": [{"name": "n8n", "url": "https://n8n.example.com/hook"}]}, headers=analyst).status_code == 403
    assert env.client.put("/api/flow-hooks", json={"hooks": [{"name": "bad", "url": "http://10.0.0.5/x"}]}).status_code == 400
    assert env.client.put("/api/flow-hooks", json={"hooks": [{"name": "empty", "url": ""}]}).status_code == 400
    hooks = env.client.put("/api/flow-hooks", json={"hooks": [{"name": "n8n", "url": "https://n8n.example.com/hook", "secret": "s3cret-value"}]}).json()
    assert hooks == [{"name": "n8n", "url": "https://n8n.example.com/hook", "has_secret": True}]
    f = flow(env, [{"id": "ok", "type": "approval", "next": "send"}, {"id": "send", "type": "action", "action": "event", "hook": "n8n",
                                                                     "text": "{incident.title}"}]).json()
    iid = inject(env)[1]["incidents"][0]
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"incident_id": iid}).json()["run_id"]
    assert wait_run(env, rid)["status"] == "waiting"
    ap = env.ctx.db.one("SELECT id FROM flow_approvals WHERE run_id=?", (rid,))
    env.client.post(f"/api/flow-approvals/{ap['id']}/decide", json={"approve": True})
    assert wait_run(env, rid, ("done", "failed"))["status"] == "done"
    ev = posted[-1]
    import hashlib
    import hmac
    assert ev["url"] == "https://n8n.example.com/hook" and json.loads(ev["content"])["incident"]["id"] == iid
    assert ev["headers"]["X-LogFix-Signature"] == "sha256=" + hmac.new(b"s3cret-value", ev["content"].encode(), hashlib.sha256).hexdigest()
    assert env.client.put("/api/flow-hooks", json={"hooks": []}).status_code == 400                     # still used by a flow


def test_test_run_warns_when_teams_is_not_set_up(env):
    a = agent(env)
    f = flow(env, [{"id": "w", "type": "agent", "agent_id": a, "next": "ok"}, {"id": "ok", "type": "approval", "next": "post"},
                   {"id": "post", "type": "action", "action": "teams"}], start={"type": "manual"}).json()
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={"test": True}).json()["run_id"]
    assert wait_run(env, rid)["status"] == "done"
    post = next(s for s in env.client.get(f"/api/flow-runs/{rid}").json()["steps"] if s["step_id"] == "post")
    assert "Teams / Slack is not set up" in post["output"]["warning"] and post["output"]["dry_run"]
    rid = env.client.post(f"/api/flows/{f['id']}/run", json={}).json()["run_id"]          # a real run fails at that step, clearly
    assert wait_run(env, rid)["status"] == "waiting"
    ap = env.ctx.db.one("SELECT id FROM flow_approvals WHERE run_id=?", (rid,))
    env.client.post(f"/api/flow-approvals/{ap['id']}/decide", json={"approve": True})
    r = wait_run(env, rid, ("done", "failed"))
    assert r["status"] == "failed" and r["error"] == "step 'post' failed: Teams / Slack is not set up in Administration > Integrations"
