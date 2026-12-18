import base64
import hashlib
import hmac
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.api import ci as ci_api
from app.connectors import github_actions as ga
from app.connectors.github_actions import detect_ci_category, extract_error

PYTEST_LOG = """2026-12-09T10:00:00.0000000Z ##[group]Run actions/checkout@v4
2026-12-09T10:00:01.0000000Z Syncing repository: acme/shop
2026-12-09T10:00:02.0000000Z ##[endgroup]
2026-12-09T10:00:03.0000000Z ##[group]Run pip install -r requirements.txt
2026-12-09T10:00:04.0000000Z Successfully installed fastapi-0.115 (0 errors)
2026-12-09T10:00:05.0000000Z ##[endgroup]
2026-12-09T10:00:06.0000000Z ##[group]Run pytest -q
2026-12-09T10:00:07.0000000Z ..F.
2026-12-09T10:00:08.0000000Z E   AssertionError: assert 200 == 500
2026-12-09T10:00:09.0000000Z FAILED tests/test_pay.py::test_refund - AssertionError: assert 200 == 500
2026-12-09T10:00:10.0000000Z 1 failed, 3 passed in 0.42s
2026-12-09T10:00:11.0000000Z ##[error]Process completed with exit code 1.
2026-12-09T10:00:12.0000000Z Post job cleanup.
"""

NPM_LOG = """##[group]Run npm ci
npm ERR! code ERESOLVE
npm ERR! ERESOLVE unable to resolve dependency tree
npm ERR! Could not resolve dependency: peer react@"^17" from some-lib@2.0.0
##[error]Process completed with exit code 1.
"""


def test_extract_error_prefers_first_specific_line_in_failing_step():
    key, excerpt = extract_error(PYTEST_LOG)
    assert key == "E AssertionError: assert 200 == 500"
    assert "FAILED tests/test_pay.py::test_refund" in excerpt
    assert "Successfully installed" not in excerpt     # earlier step is not part of the failing step
    assert "2026-12-09T" not in excerpt                # timestamps stripped


def test_extract_error_other_formats():
    assert extract_error(NPM_LOG)[0] == "npm ERR! code ERESOLVE"
    assert extract_error("##[group]Run x\n##[error]Resource not accessible by integration\n")[0] == "Resource not accessible by integration"
    assert extract_error("##[group]Run make\nsomething odd happened\n##[error]Process completed with exit code 2.\n")[0].startswith("Process completed")
    assert extract_error("")[0].startswith("job failed")
    assert "::add-mask::" not in extract_error("::add-mask::s3cr3t\n##[group]Run a\nError: boom\n")[1]


@pytest.mark.parametrize("text,cat", [
    ("FAILED tests/test_pay.py::test_refund - AssertionError", "ci_test_failure"),
    ("npm ERR! code ERESOLVE could not resolve dependency", "ci_dependency"),
    ("src/a.ts(3,1): error TS2322: Type 'x' is not assignable", "ci_build_error"),
    ("Error: Resource not accessible by integration", "ci_secret_permission"),
    ("The job running on runner GitHub Actions 2 has exceeded the maximum execution time of 360 minutes.", "ci_timeout_flaky"),
    ("System.IO.IOException: No space left on device", "ci_runner"),
    ("Invalid workflow file: .github/workflows/ci.yml#L12 unexpected value 'step'", "ci_workflow_config"),
    ("something unusual", "ci_failure"),
])
def test_ci_categories(text, cat):
    assert detect_ci_category(text) == cat


# ---------------- a fake GitHub ----------------
class FakeGitHub:
    def __init__(self):
        now = datetime.now(timezone.utc)
        self.done = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.created = (now - timedelta(minutes=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.calls: list[str] = []
        self.log_requests: list[httpx.Request] = []
        self.contents_status = 200

    def handler(self, req: httpx.Request) -> httpx.Response:
        u, p = req.url, req.url.path
        self.calls.append(f"{req.method} {u.host}{p}")
        if u.host == "logs.example.net":
            self.log_requests.append(req)
            return httpx.Response(200, text=PYTEST_LOG)
        assert u.host == "api.github.com"
        assert req.headers.get("authorization") == "Bearer ghp_TESTTOKEN"
        base = "/repos/acme/shop"
        if p == base:
            return httpx.Response(200, json={"full_name": "acme/shop", "private": True, "default_branch": "main"})
        if p == f"{base}/actions/runs":
            if u.params.get("status") == "timed_out":
                return httpx.Response(200, json={"workflow_runs": []})
            if u.params.get("per_page") == "5":
                return httpx.Response(200, json={"workflow_runs": [{"conclusion": "failure"}, {"conclusion": "success"}]})
            return httpx.Response(200, json={"workflow_runs": [{
                "id": 101, "name": "CI", "path": ".github/workflows/ci.yml", "workflow_id": 55, "head_branch": "main",
                "head_sha": "bbb222bbb222", "event": "push", "run_attempt": 1, "run_number": 7, "created_at": self.created,
                "updated_at": self.done, "html_url": "https://github.com/acme/shop/actions/runs/101",
                "actor": {"login": "dev1"}, "head_commit": {"message": "Change refund rules\n\nlonger text"}}]})
        if p == f"{base}/actions/runs/101/jobs":
            return httpx.Response(200, json={"jobs": [
                {"id": 9001, "name": "test (3.11)", "conclusion": "failure", "started_at": self.created, "completed_at": self.done,
                 "html_url": "https://github.com/acme/shop/actions/runs/101/job/9001",
                 "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": "Run tests", "conclusion": "failure"}]},
                {"id": 9002, "name": "lint", "conclusion": "success", "completed_at": self.done, "steps": []}]})
        if p == f"{base}/actions/jobs/9001/logs":
            return httpx.Response(302, headers={"location": "https://logs.example.net/job9001.txt?sig=abc"})
        if p == f"{base}/actions/workflows/55/runs":
            return httpx.Response(200, json={"workflow_runs": [{"head_sha": "aaa111aaa111"}]})
        if p == f"{base}/compare/aaa111aaa111...bbb222bbb222":
            if self.contents_status != 200:
                return httpx.Response(self.contents_status, json={"message": "Resource not accessible"})
            return httpx.Response(200, json={
                "files": [{"filename": "app/refunds.py", "status": "modified", "additions": 4, "deletions": 1}],
                "commits": [{"sha": "bbb222bbb222", "commit": {"message": "Change refund rules", "author": {"name": "Dev One"}}}]})
        if p == f"{base}/contents/.github/workflows/ci.yml":
            if self.contents_status != 200:
                return httpx.Response(self.contents_status, json={"message": "Resource not accessible"})
            return httpx.Response(200, json={"encoding": "base64", "content": base64.b64encode(b"name: CI\non: push\n").decode()})
        return httpx.Response(404, json={"message": f"not mocked: {p}"})


@pytest.fixture
def fake(monkeypatch):
    f = FakeGitHub()
    monkeypatch.setattr(ga, "_transport", httpx.MockTransport(f.handler))
    return f


def add_source(env, **cfg):
    r = env.client.post("/api/sources", json={"name": "shop CI", "cloud": "github",
                                              "config": {"repo_url": "https://github.com/acme/shop", **cfg},
                                              "secrets": {"token": "ghp_TESTTOKEN"}})
    assert r.status_code == 201, r.text
    return r.json()


def test_source_validation_and_secret_handling(env):
    bad = env.client.post("/api/sources", json={"name": "x", "cloud": "github", "config": {"repo_url": "http://github.com/a/b"}})
    assert bad.status_code == 400
    bad = env.client.post("/api/sources", json={"name": "x", "cloud": "github", "config": {"repo_url": "https://evil.example.com/a/b"}})
    assert bad.status_code == 400 and "not allowed" in bad.text
    s = add_source(env)
    assert s["webhook_secret"] and s["webhook_path"] == f"/api/webhooks/github-actions/{s['id']}"
    assert s["secrets_set"] == ["token"]                      # webhook secret is not listed as a user secret
    listed = [x for x in env.client.get("/api/sources").json() if x["id"] == s["id"]][0]
    assert "webhook_secret" not in listed and "ghp_TESTTOKEN" not in json.dumps(listed)
    rot = env.client.post(f"/api/sources/{s['id']}/webhook/rotate").json()
    assert rot["webhook_secret"] != s["webhook_secret"]


def test_test_button(env, fake):
    s = add_source(env)
    r = env.client.post(f"/api/sources/{s['id']}/test").json()
    assert r["ok"] and r["repo"] == "acme/shop" and r["recent_failed"] == 1


def test_collect_creates_ci_incident_with_context(env, fake):
    s = add_source(env)
    out = env.client.post(f"/api/sources/{s['id']}/collect").json()
    assert out["error"] is None and out["inserted"] == 1 and len(out["incidents"]) == 1, out
    # the token never goes to the log storage host
    assert fake.log_requests and "authorization" not in {k.lower() for k in fake.log_requests[0].headers.keys()}
    iid = out["incidents"][0]
    inc = env.client.get(f"/api/incidents/{iid}").json()
    inc = inc.get("incident", inc)
    assert inc["service"] == "acme/shop" and "CI failed: CI > test (3.11) > Run tests" in inc["title"]
    ci = env.client.get(f"/api/ci/incidents/{iid}").json()
    assert ci["ci"] and ci["total"] == 1 and ci["repo_link"] is None
    f = ci["failures"][0]
    assert f["category"] == "ci_test_failure" and f["branch"] == "main" and f["step"] == "Run tests"
    assert f["details"]["changed_files"][0]["file"] == "app/refunds.py"
    assert f["details"]["workflow_file"].startswith("name: CI")
    assert "test_refund" in f["details"]["excerpt"]

    # a second collection does not download the same job again
    before = len(fake.log_requests)
    again = env.client.post(f"/api/sources/{s['id']}/collect").json()
    assert again["inserted"] == 0 and len(fake.log_requests) == before


def test_missing_contents_permission_is_not_fatal(env, fake):
    fake.contents_status = 403
    s = add_source(env)
    out = env.client.post(f"/api/sources/{s['id']}/collect").json()
    assert out["error"] is None and out["inserted"] == 1
    f = env.client.get(f"/api/ci/incidents/{out['incidents'][0]}").json()["failures"][0]
    assert f["details"]["changed_files"] == [] and f["details"]["workflow_file"] is None


def test_branch_and_workflow_filters(env, fake):
    s = add_source(env, branches="develop")
    assert env.client.post(f"/api/sources/{s['id']}/collect").json()["inserted"] == 0
    env.client.patch(f"/api/sources/{s['id']}", json={"config": {"repo_url": "https://github.com/acme/shop", "workflows": "deploy.yml"}})
    assert env.client.post(f"/api/sources/{s['id']}/collect").json()["inserted"] == 0
    env.client.patch(f"/api/sources/{s['id']}", json={"config": {"repo_url": "https://github.com/acme/shop", "workflows": "ci.yml"}})
    assert env.client.post(f"/api/sources/{s['id']}/collect").json()["inserted"] == 1


def test_pipeline_uses_ci_context(env, fake):
    s = add_source(env)
    iid = env.client.post(f"/api/sources/{s['id']}/collect").json()["incidents"][0]
    from app.pipeline import run_pipeline
    run_pipeline(env.ctx, iid, "admin")
    acts = {a["agent"]: a for a in env.ctx.db.query("SELECT agent,status,result FROM agent_activity WHERE incident_id=?", (iid,))}
    cls = json.loads(acts["classifier"]["result"])
    assert cls["category"] == "ci_test_failure"
    assert any(f["name"] == "branch" and f["points"] == 10 for f in cls["factors"])
    rca = json.loads(acts["rca_correlator"]["result"])
    assert "app/refunds.py" in rca["root_cause"] and rca["grounding"]["verified"] == 1
    reco = json.loads(acts["recommender"]["result"])
    assert reco["immediate_actions"] and not reco["executed"]


def test_agent_tool_reads_ci_failure(env, fake):
    s = add_source(env)
    iid = env.client.post(f"/api/sources/{s['id']}/collect").json()["incidents"][0]
    from app.agents.framework import AgentContext
    from app.agents.ops_tools import get_ci_failure
    ax = AgentContext(app=env.ctx)
    r = get_ci_failure({"incident_id": iid}, ax)
    assert r["failed_step"] == "Run tests" and r["files_changed_since_last_pass"][0]["file"] == "app/refunds.py"
    assert r["log_id"] in ax.seen_log_ids
    ax2 = AgentContext(app=env.ctx, extra={"allowed_sources": {999}})
    assert "not allowed" in get_ci_failure({"incident_id": iid}, ax2)["error"]


def sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def hook(env, s, event, payload, delivery="d1", secret=None):
    body = json.dumps(payload).encode()
    return env.client.post(s["webhook_path"], content=body, headers={
        "X-GitHub-Event": event, "X-GitHub-Delivery": delivery, "Content-Type": "application/json",
        "X-Hub-Signature-256": sign(secret or s["webhook_secret"], body), "Authorization": ""})


def test_webhook(env, fake, monkeypatch):
    monkeypatch.setattr(ci_api, "INLINE", True)
    s = add_source(env)
    assert hook(env, s, "ping", {}, "p1").json()["status"] == "pong"
    assert hook(env, s, "workflow_job", {"action": "completed"}, "x1", secret="wrong").status_code == 401
    ok = {"action": "completed", "workflow_job": {"conclusion": "success"}}
    assert hook(env, s, "workflow_job", ok, "j0").json()["status"] == "ignored"
    bad = {"action": "completed", "workflow_job": {"id": 9001, "conclusion": "failure"}}
    assert hook(env, s, "workflow_job", bad, "j1").json()["status"] == "collect_started"
    assert env.ctx.db.one("SELECT COUNT(*) AS n FROM ci_failures")["n"] == 1
    assert hook(env, s, "workflow_job", bad, "j1").json()["status"] == "duplicate"
    assert env.client.post("/api/webhooks/github-actions/9999", content=b"{}", headers={"Authorization": ""}).status_code == 404


def test_draft_fix_needs_linked_repo(env, fake):
    s = add_source(env)
    iid = env.client.post(f"/api/sources/{s['id']}/collect").json()["incidents"][0]
    r = env.client.post(f"/api/ci/incidents/{iid}/fix")
    assert r.status_code == 409 and "Link acme/shop" in r.text
    demo_iid = env.ctx.db.execute("INSERT INTO incidents(title,status,severity,fingerprint,service,first_seen,last_seen,event_count,created_at,updated_at) "
                                  "VALUES('x','open','HIGH','fp','svc','2026-01-01','2026-01-01',1,'2026-01-01','2026-01-01')")
    assert env.client.post(f"/api/ci/incidents/{demo_iid}/fix").status_code == 400
    assert env.client.get(f"/api/ci/incidents/{demo_iid}").json() == {"ci": False, "failures": []}


def test_ci_has_its_own_auto_pipeline_cap(env, fake, monkeypatch):
    from app.services import collector
    started = []
    monkeypatch.setattr("app.pipeline.start_pipeline", lambda actx, iid, user=None, trigger="manual": started.append(iid))
    env.ctx.db.set_setting("detection", {"auto_pipeline": True, "auto_per_hour": 0, "ci_auto_per_hour": 3})
    s = add_source(env)
    out = env.client.post(f"/api/sources/{s['id']}/collect").json()
    assert started == out["incidents"]           # production cap is 0, CI cap is 3: CI still runs
    env.ctx.db.set_setting("detection", {"auto_pipeline": True, "auto_per_hour": 5, "ci_auto_per_hour": 0})
    assert collector.maybe_auto_pipeline(env.ctx, out["incidents"][0]) is False


def test_old_database_gets_github_source_type(tmp_path):
    db_path = tmp_path / "old.db"
    con = sqlite3.connect(db_path)
    con.executescript("""
    CREATE TABLE sources(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL,
      cloud TEXT NOT NULL CHECK(cloud IN ('aws','azure','gcp','demo','grafana')), config TEXT NOT NULL DEFAULT '{}', secrets_enc TEXT,
      interval_seconds INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1, last_collected_at TEXT, last_status TEXT,
      last_error TEXT, created_at TEXT NOT NULL);
    INSERT INTO sources(name,cloud,created_at) VALUES('g','grafana','2026-01-01');
    """)
    con.commit()
    con.close()
    from app.db import Database
    db = Database(db_path)
    db.execute("INSERT INTO sources(name,cloud,created_at) VALUES('ci','github','2026-01-01')")
    assert {r["cloud"] for r in db.query("SELECT cloud FROM sources")} == {"grafana", "github"}


def test_rate_limit_message_and_backoff(env, monkeypatch):
    import time
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 600)},
                              json={"message": "API rate limit exceeded for 1.2.3.4."})
    monkeypatch.setattr(ga, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(ga, "_blocked", {})
    r = env.client.post("/api/sources", json={"name": "public CI", "cloud": "github", "config": {"repo_url": "https://github.com/acme/public"}})
    sid = r.json()["id"]
    out = env.client.post(f"/api/sources/{sid}/collect").json()
    assert "No access token is set" in out["error"] and "tries again after" in out["error"]
    assert len(calls) == 1                           # a rate-limit answer is not retried
    again = env.client.post(f"/api/sources/{sid}/collect").json()
    assert "No access token is set" in again["error"] and len(calls) == 1   # blocked until reset: GitHub is not called
    t = env.client.post(f"/api/sources/{sid}/test").json()
    assert t["ok"] is False and len(calls) == 1
    # adding a token uses a different quota, so it is tried at once
    env.client.patch(f"/api/sources/{sid}", json={"secrets": {"token": "ghp_NEW"}})
    out = env.client.post(f"/api/sources/{sid}/collect").json()
    assert len(calls) == 2 and "for this token" in out["error"]
