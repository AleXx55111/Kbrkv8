"""Agent builder additions: versions and restore, categories, answer fields, test questions before approval."""
import json

from app.agents import custom
from app.llm.base import LLMProvider, LLMResponse
from tests.conftest import make_user
from tests.test_builder import agent_body

FIELDS = [{"name": "label", "kind": "choice", "choices": ["database", "deploy", "network", "other"]},
          {"name": "confidence", "kind": "confidence"}]


class Says(LLMProvider):
    """A model that always gives the same answer, and records the system prompts it got."""
    name, model, is_real = "says", "says-1", True

    def __init__(self, text):
        self.text, self.systems = text, []

    def complete(self, system, messages, tools=None, max_tokens=0, temperature=0):
        self.systems.append(system)
        return LLMResponse(text=self.text)


def test_personal_versions_and_restore(env):
    a = env.client.post("/api/builder/agents", json=agent_body(name="Helper")).json()
    assert a["in_use_version"] == 1 and a["versions"] == 1
    a = env.client.put(f"/api/builder/agents/{a['id']}", json=agent_body(name="Helper 2", instructions="Be brief.")).json()
    assert a["in_use_version"] == 2 and a["name"] == "Helper 2"
    vs = env.client.get(f"/api/builder/agents/{a['id']}/versions").json()
    assert [v["version"] for v in vs] == [2, 1] and vs[0]["in_use"] and not vs[1]["in_use"]
    r = env.client.post(f"/api/builder/agents/{a['id']}/versions/1/restore").json()
    assert r["name"] == "Helper" and r["in_use_version"] == 3
    assert env.client.get(f"/api/builder/agents/{a['id']}/versions").json()[0]["note"] == "restored version 1"
    assert env.client.post(f"/api/builder/agents/{a['id']}/versions/9/restore").status_code == 404


def test_team_change_waits_while_approved_version_is_used(env):
    analyst, viewer = make_user(env, "ana", "analyst"), make_user(env, "vic", "viewer")
    a = env.client.post("/api/builder/agents", json=agent_body(scope="team", instructions="Version one rules."), headers=analyst).json()
    env.client.post(f"/api/builder/agents/{a['id']}/submit", headers=analyst)
    env.client.post(f"/api/builder/agents/{a['id']}/approve", json={})
    env.client.put(f"/api/builder/agents/{a['id']}", json=agent_body(scope="team", instructions="Version two rules."), headers=analyst)
    model = Says("ok")
    env.ctx.llm.override = model
    sid = env.client.post("/api/chat/sessions", json={"agent_id": a["id"]}, headers=viewer).json()["id"]
    env.client.post(f"/api/chat/sessions/{sid}/messages", json={"text": "hi"}, headers=viewer)
    assert "Version one rules." in model.systems[-1] and "Version two" not in model.systems[-1]     # unapproved change unused
    assert env.client.post(f"/api/builder/agents/{a['id']}/versions/1/restore", headers=analyst).status_code == 403
    env.client.post(f"/api/builder/agents/{a['id']}/approve", json={})
    env.client.post(f"/api/chat/sessions/{sid}/messages", json={"text": "hi again"}, headers=viewer)
    assert "Version two rules." in model.systems[-1]
    assert env.client.post(f"/api/builder/agents/{a['id']}/versions/1/restore").json()["in_use_version"] == 3   # admin may


def test_categories(env):
    opts = env.client.get("/api/builder/options").json()
    assert "Database" in opts["categories"] and "choice" in opts["field_kinds"]
    assert env.client.post("/api/builder/agents", json=agent_body(category="Astrology")).status_code == 400
    db = env.client.post("/api/builder/agents", json=agent_body(name="DB", category="Database")).json()
    env.client.post("/api/builder/agents", json=agent_body(name="Other"))
    assert [a["name"] for a in env.client.get("/api/builder/agents?view=mine&category=Database").json()] == ["DB"]
    assert [a["name"] for a in env.client.get("/api/builder/agents?view=mine&category=none").json()] == ["Other"]
    viewer = make_user(env, "vic", "viewer")
    assert env.client.put("/api/builder/categories", json={"categories": ["X"]}, headers=viewer).status_code == 403
    bad = env.client.put("/api/builder/categories", json={"categories": ["Triage"]})
    assert bad.status_code == 400 and "Database" in bad.json()["detail"]                              # still used
    ok = env.client.put("/api/builder/categories", json={"categories": ["Database", " Payments  team ", "database"]}).json()
    assert ok["categories"] == ["Database", "Payments team"] and db["category"] == "Database"


def test_answer_fields_are_checked_and_returned(env):
    for bad in ([{"name": "Label!", "kind": "choice", "choices": ["a", "b"]}], [{"name": "label", "kind": "choice", "choices": ["a"]}],
                [{"name": "x", "kind": "colour"}], [{"name": f"f{i}", "kind": "text"} for i in range(6)]):
        assert env.client.post("/api/builder/agents", json=agent_body(answer_fields=bad)).status_code in (400, 422)
    a = env.client.post("/api/builder/agents", json=agent_body(answer_fields=FIELDS)).json()
    assert "ANSWER FIELDS" in custom.build_system(custom.runtime(custom.get_agent(env.ctx, a["id"])))
    env.ctx.llm.override = Says('Pool exhausted after the deploy.\n```fields\n{"label": "Database", "confidence": "HIGH"}\n```')
    sid = env.client.post("/api/chat/sessions", json={"agent_id": a["id"]}).json()["id"]
    r = env.client.post(f"/api/chat/sessions/{sid}/messages", json={"text": "why?"}).json()
    assert r["answer"] == "Pool exhausted after the deploy." and r["fields"] == {"label": "database", "confidence": "high"}
    env.ctx.llm.override = Says('Hmm.\n```fields\n{"label": "magic", "confidence": "sure"}\n```')
    pv = env.client.post("/api/builder/preview", json={"agent": agent_body(answer_fields=FIELDS),
                                                       "messages": [{"role": "user", "content": "x"}]}).json()
    assert pv["fields"] == {"label": None, "confidence": None} and len(pv["field_problems"]) == 2


def test_test_questions_gate_approval(env):
    analyst = make_user(env, "ana", "analyst")
    tests = [{"question": "Why are payments failing?", "must_mention": ["pool"], "must_not_mention": ["no problem"], "expect_label": "database"},
             {"question": "Anything else?", "must_mention": ["deploy"]}]
    a = env.client.post("/api/builder/agents", json=agent_body(scope="team", answer_fields=FIELDS, tests=tests), headers=analyst).json()
    env.client.post(f"/api/builder/agents/{a['id']}/submit", headers=analyst)
    r = env.client.post(f"/api/builder/agents/{a['id']}/approve", json={})
    assert r.status_code == 400 and "test questions" in r.json()["detail"]
    env.ctx.llm.override = Says('The pool ran out.\n```fields\n{"label": "database", "confidence": "high"}\n```')
    res = env.client.post(f"/api/builder/agents/{a['id']}/run-tests", headers=analyst).json()
    assert res["passed"] == 1 and res["total"] == 2 and res["results"][1]["missing"] == ["deploy"]
    assert env.client.get(f"/api/builder/agents/{a['id']}").json()["tests_stale"] is False
    assert env.client.post(f"/api/builder/agents/{a['id']}/approve", json={}).json()["status"] == "approved"
    env.client.put(f"/api/builder/agents/{a['id']}", json=agent_body(scope="team", answer_fields=FIELDS, tests=tests, name="v2"), headers=analyst)
    assert env.client.get(f"/api/builder/agents/{a['id']}").json()["tests_stale"] is True
    assert env.client.post(f"/api/builder/agents/{a['id']}/approve", json={}).status_code == 400       # changed: test again


def test_agents_from_before_versions_get_version_one(env):
    db = env.ctx.db
    for scope, status in (("personal", "active"), ("team", "approved"), ("team", "draft")):
        db.execute("INSERT INTO custom_agents(name,scope,status,tools,owner_id,owner_name,created_at,updated_at) "
                   "VALUES(?,?,?,?,1,'admin','2026-01-01','2026-01-01')", (f"old {scope} {status}", scope, status, json.dumps(["search_logs"])))
    assert custom.ensure_versions(db) == 2
    rows = {r["name"]: r for r in db.query("SELECT name,in_use_version FROM custom_agents")}
    assert rows["old personal active"]["in_use_version"] == 1 and rows["old team approved"]["in_use_version"] == 1
    assert rows["old team draft"]["in_use_version"] is None and custom.ensure_versions(db) == 0
