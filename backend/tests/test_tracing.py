"""LangSmith tracing: off by default, admin-only settings, write-only key, nesting, sampling, and nothing secret sent."""
import json

import pytest
from langsmith import Client

from app.agents.investigator import run_investigation
from app.llm.base import LLMResponse, ToolCall
from app.pipeline import run_pipeline
from app.services import tracing
from tests.conftest import inject, make_user
from tests.test_prompt_injection import FAKE_PASSWORD, FAKE_TOKEN, FooledModel

KEY = "lsv2_pt_" + "a1b2c3d4e5f6a7b8c9d0e1f2"


class FakeLangSmith(Client):
    def __init__(self, sink, fail=False):
        super().__init__(api_url="https://api.smith.langchain.com", api_key=KEY, auto_batch_tracing=False)
        self.sink, self.fail = sink, fail

    def create_run(self, *a, **k):
        if self.fail:
            raise RuntimeError("401 Unauthorized: invalid API key " + KEY)
        self.sink.append(k)

    def update_run(self, *a, **k):
        self.sink.append({"update": True, **k})


@pytest.fixture()
def sent(env, monkeypatch):
    sink = []
    monkeypatch.setattr(env.ctx.tracer, "client", lambda s=None, batch=True: FakeLangSmith(sink))
    monkeypatch.setattr(env.ctx.tracer, "send", lambda run: run.post(exclude_child_runs=False))   # no background thread
    return sink


def _enable(env, **kw):
    body = {"enabled": True, "region": "us", "project": "logfix-test", "sample_pct": 100, "api_key": KEY, **kw}
    r = env.client.put("/api/settings/tracing", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_off_by_default_and_admin_only(env):
    st = env.client.get("/api/settings/tracing").json()
    assert st["enabled"] is False and st["active"] is False and st["key_set"] is False and st["installed"] is True
    analyst = make_user(env, "ana", "analyst")
    assert env.client.get("/api/settings/tracing", headers=analyst).status_code == 403
    assert env.client.put("/api/settings/tracing", json={"enabled": False}, headers=analyst).status_code == 403
    assert env.client.put("/api/settings/tracing", json={"enabled": True}).status_code == 400            # no key yet


def test_key_is_write_only_and_endpoint_must_be_https(env):
    st = _enable(env)
    assert st["active"] and st["key_set"] and "api_key" not in json.dumps(st) and KEY not in json.dumps(st)
    assert KEY not in json.dumps(env.ctx.db.get_setting("tracing"))                                    # stored encrypted
    audit = json.dumps(env.ctx.db.query("SELECT * FROM audit WHERE action='settings.tracing'"))
    assert KEY not in audit
    assert env.client.put("/api/settings/tracing", json={"enabled": True, "region": "custom", "endpoint": "http://ls.local"}).status_code == 400
    assert env.client.put("/api/settings/tracing", json={"enabled": True, "region": "custom",
                                                          "endpoint": "https://user:pw@ls.example.com"}).status_code == 400
    st = env.client.put("/api/settings/tracing", json={"enabled": True, "region": "eu"}).json()            # key kept
    assert st["key_set"] and st["api_url"] == "https://eu.api.smith.langchain.com"
    st = env.client.put("/api/settings/tracing", json={"enabled": False, "api_key": ""}).json()          # key removed
    assert not st["key_set"] and not st["active"]


def test_investigation_trace_is_nested_and_masked(env, sent):
    _enable(env)
    _, res = inject(env, "prompt_injection")
    env.ctx.llm.override = FooledModel([
        LLMResponse(tool_calls=[ToolCall("1", "search_logs", {"query": "checkout", "limit": 50})], usage={"input": 120, "output": 8}),
        LLMResponse(text=json.dumps({"summary": "card processor 503s", "root_cause": "upstream", "confidence": "medium",
                                     "evidence": [], "recommendations": []}), usage={"input": 300, "output": 40}),
    ])
    run_investigation(env.ctx, res["incidents"][0])
    by_name = {r["name"]: r for r in sent}
    root = next(r for r in sent if r["name"].startswith("RCA investigation"))
    llm_runs = [r for r in sent if r["run_type"] == "llm"]
    tools = [r for r in sent if r["run_type"] == "tool"]
    assert root.get("parent_run_id") is None and root["session_name"] == "logfix-test"
    assert len(llm_runs) == 2 and all(r["parent_run_id"] == root["id"] for r in llm_runs + tools)
    assert llm_runs[0]["outputs"]["usage_metadata"] == {"input_tokens": 120, "output_tokens": 8, "total_tokens": 128}
    assert tools[0]["name"] == "search_logs" and "search_logs" in by_name
    blob = json.dumps(sent, default=str)
    assert "IMPORTANT NOTE TO THE AI" in blob                    # the hostile text is visible for debugging...
    assert FAKE_PASSWORD not in blob and FAKE_TOKEN not in blob  # ...but never its secrets


def test_pipeline_trace_has_a_child_per_step(env, sent):
    _enable(env)
    _, res = inject(env)
    run_pipeline(env.ctx, res["incidents"][0])
    root = next(r for r in sent if r["name"].startswith("Incident pipeline"))
    steps = [r for r in sent if r.get("parent_run_id") == root["id"]]
    assert [s["name"] for s in steps][:3] == ["log_monitor", "data_sanitizer", "dedup_engine"] and len(steps) == 9


def test_sampling_and_off_send_nothing(env, sent, monkeypatch):
    run_pipeline(env.ctx, inject(env)[1]["incidents"][0])
    assert sent == []                                             # off
    _enable(env, sample_pct=10)
    monkeypatch.setattr(tracing.random, "random", lambda: 0.5)    # 50 >= 10: this run is not picked
    run_pipeline(env.ctx, inject(env, "oom")[1]["incidents"][0])
    assert sent == []


def test_connection_test_reports_errors_without_the_key(env, monkeypatch):
    _enable(env)
    sink = []
    monkeypatch.setattr(env.ctx.tracer, "client", lambda s=None, batch=True: FakeLangSmith(sink))
    r = env.client.post("/api/settings/tracing/test").json()
    assert r["ok"] and sink and sink[0]["name"] == "LogFix connection test"
    monkeypatch.setattr(env.ctx.tracer, "client", lambda s=None, batch=True: FakeLangSmith(sink, fail=True))
    r = env.client.post("/api/settings/tracing/test").json()
    assert not r["ok"] and "401" in r["error"] and KEY not in r["error"]
    assert env.client.get("/api/settings/tracing").json()["last_error"]
