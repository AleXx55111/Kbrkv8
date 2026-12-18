"""Deploy (CD) coverage: GitHub Actions deploy jobs, cancelled and waiting runs, and the Azure DevOps Pipelines source."""
import base64
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.api import ci as ci_api
from app.connectors import azure_devops as ado
from app.connectors import github_actions as ga
from app.connectors.base import ConnectorError
from app.connectors.cicd import detect_cd_category, is_deploy

NOW = datetime.now(timezone.utc)
ISO = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731


# ---------------- rules ----------------
def test_is_deploy_and_cd_categories():
    assert is_deploy("CI/CD", "deploy-prod", [], [])
    assert not is_deploy("CI/CD", "test", [], [])                     # a test job in a CI/CD workflow is a build job
    assert is_deploy("Build", "web", ["Run azure/webapps-deploy@v3"], [])
    assert is_deploy("deploy.yml", "job", [], [])
    assert is_deploy("CI", "build", [], ["ci"]) and not is_deploy("Deploy", "web", [], ["release"])   # the admin list replaces the guess
    assert detect_cd_category("Error: AADSTS700016: Application with identifier was not found") == "cd_cloud_auth"
    assert detect_cd_category("Back-off pulling image: ImagePullBackOff") == "cd_artifact"
    assert detect_cd_category('deployment "web" exceeded its progress deadline') == "cd_health"
    assert detect_cd_category("Error: creating Resource Group: QuotaExceeded") == "cd_infra"
    assert detect_cd_category("Deployment protection rules not satisfied") == "cd_approval"
    assert detect_cd_category("UPDATE_ROLLBACK_FAILED") == "cd_rollback"
    assert detect_cd_category("something odd") == "cd_failure"


# ---------------- GitHub Actions: deploy jobs, cancelled, waiting ----------------
DEPLOY_LOG = "\n".join([
    "2026-01-01T00:00:01.0Z ##[group]Run azure/login@v2",
    "2026-01-01T00:00:02.0Z Error: AADSTS70021: No matching federated identity record found for presented assertion.",
    "2026-01-01T00:00:03.0Z ##[error]Login failed with Error: AADSTS70021. Double check if the 'auth-type' is correct.",
    "2026-01-01T00:00:04.0Z ##[error]Process completed with exit code 1.",
])


class FakeDeployGitHub:
    def __init__(self):
        self.done, self.created = ISO(NOW - timedelta(minutes=5)), ISO(NOW - timedelta(minutes=12))

    def run(self, rid, name, path):
        return {"id": rid, "name": name, "path": path, "workflow_id": rid, "head_branch": "main", "head_sha": f"sha{rid}",
                "event": "push", "created_at": self.created, "updated_at": self.done, "html_url": f"https://github.com/acme/shop/actions/runs/{rid}",
                "actor": {"login": "dev1"}, "head_commit": {"message": "Release"}}

    def handler(self, req: httpx.Request) -> httpx.Response:
        p, q = req.url.path, req.url.params
        b = "/repos/acme/shop"
        if req.url.host == "logs.example.net":
            return httpx.Response(200, text=DEPLOY_LOG)
        if p == f"{b}/actions/runs":
            st = q.get("status")
            if st == "failure":
                return httpx.Response(200, json={"workflow_runs": [self.run(201, "Deploy", ".github/workflows/deploy.yml")]})
            if st == "cancelled":
                return httpx.Response(200, json={"workflow_runs": [self.run(202, "Deploy", ".github/workflows/deploy.yml"),
                                                                   self.run(204, "CI", ".github/workflows/ci.yml")]})
            if st == "waiting":
                w = self.run(203, "Deploy", ".github/workflows/deploy.yml")
                w["created_at"] = ISO(NOW - timedelta(minutes=95))
                return httpx.Response(200, json={"workflow_runs": [w]})
            return httpx.Response(200, json={"workflow_runs": []})
        if p == f"{b}/actions/runs/201/jobs":
            return httpx.Response(200, json={"jobs": [{"id": 9201, "name": "deploy-prod", "conclusion": "failure", "started_at": self.created,
                                                       "completed_at": self.done, "html_url": "https://github.com/acme/shop/actions/runs/201/job/9201",
                                                       "steps": [{"name": "Run azure/login@v2", "conclusion": "failure"}]}]})
        if p == f"{b}/actions/runs/202/jobs":
            return httpx.Response(200, json={"jobs": [{"id": 9202, "name": "deploy-prod", "conclusion": "cancelled", "started_at": self.created,
                                                       "completed_at": self.done, "steps": [{"name": "Deploy", "conclusion": "cancelled"}]}]})
        if p == f"{b}/actions/runs/204/jobs":
            return httpx.Response(200, json={"jobs": [{"id": 9204, "name": "test", "conclusion": "cancelled", "started_at": self.created,
                                                       "completed_at": self.done, "steps": []}]})
        if p == f"{b}/actions/runs/203/pending_deployments":
            return httpx.Response(200, json=[{"environment": {"name": "production"}, "reviewers": [{"type": "User", "reviewer": {"login": "lead1"}}]}])
        if p.endswith("/logs") and "/actions/jobs/" in p:
            return httpx.Response(302, headers={"location": "https://logs.example.net/x.txt"})
        return httpx.Response(404, json={"message": "not mocked"})


@pytest.fixture
def ghfake(monkeypatch):
    f = FakeDeployGitHub()
    monkeypatch.setattr(ga, "_transport", httpx.MockTransport(f.handler))
    ga._blocked.clear()
    return f


def gh(**cfg):
    return ga.GithubActionsConnector({"repo_url": "https://github.com/acme/shop", **cfg}, {"token": "ghp_TESTTOKEN"})


def test_github_deploy_job_gets_cd_category(ghfake):
    recs = gh().fetch(NOW - timedelta(minutes=30), NOW)
    assert len(recs) == 1
    r = recs[0]
    d = r.raw["_ci"]
    assert r.message.startswith("CD failed: Deploy > deploy-prod > Run azure/login@v2: ")
    assert d["stage"] == "deploy" and d["category"] == "cd_cloud_auth" and "AADSTS70021" in d["error"]


def test_github_cancelled_runs_by_option(ghfake):
    deploy_only = gh(cancelled="deploy").fetch(NOW - timedelta(minutes=30), NOW)
    kinds = {r.raw["_ci"]["category"] for r in deploy_only}
    assert kinds == {"cd_cloud_auth", "cd_cancelled"}                 # the cancelled test job is left out
    cancelled = [r for r in deploy_only if r.raw["_ci"]["category"] == "cd_cancelled"][0]
    assert cancelled.level == "WARNING" and cancelled.message.startswith("CD cancelled: Deploy > deploy-prod")
    every = gh(cancelled="all").fetch(NOW - timedelta(minutes=30), NOW)
    assert "ci_cancelled" in {r.raw["_ci"]["category"] for r in every}
    assert len(gh().fetch(NOW - timedelta(minutes=30), NOW)) == 1     # off by default


def test_github_waiting_for_approval(ghfake):
    assert all(r.raw["_ci"]["category"] != "cd_waiting" for r in gh().fetch(NOW - timedelta(minutes=30), NOW))
    assert all(r.raw["_ci"]["category"] != "cd_waiting" for r in gh(approval_wait_minutes=120).fetch(NOW - timedelta(minutes=30), NOW))
    recs = gh(approval_wait_minutes=60).fetch(NOW - timedelta(minutes=30), NOW)
    w = [r for r in recs if r.raw["_ci"]["category"] == "cd_waiting"][0]
    assert w.uid == "wait:203" and "production" in w.message and "lead1" in w.message
    assert w.raw["_ci"]["job_id"] == -203 and w.raw["_ci"]["waiting_minutes"] >= 60
    c = gh(approval_wait_minutes=60)
    c.known_uids = {"wait:203"}
    assert all(r.uid != "wait:203" for r in c.fetch(NOW - timedelta(minutes=30), NOW))   # reported once per run


def test_github_webhook_accepts_cancelled_only_when_enabled(env, monkeypatch, ghfake):
    from app.services import github as ghs
    monkeypatch.setattr(ci_api, "INLINE", True)
    r = env.client.post("/api/sources", json={"name": "deploys", "cloud": "github", "config": {"repo_url": "https://github.com/acme/shop"},
                                              "secrets": {"token": "ghp_TESTTOKEN"}}).json()

    def send(conclusion):
        body = json.dumps({"action": "completed", "workflow_job": {"conclusion": conclusion}}).encode()
        sig = "sha256=" + __import__("hmac").new(r["webhook_secret"].encode(), body, "sha256").hexdigest()
        return env.client.post(f"/api/webhooks/github-actions/{r['id']}", content=body,
                               headers={"x-hub-signature-256": sig, "x-github-event": "workflow_job", "content-type": "application/json"}).json()
    assert send("cancelled")["status"] == "ignored"
    env.client.patch(f"/api/sources/{r['id']}", json={"config": {"repo_url": "https://github.com/acme/shop", "cancelled": "deploy"}})
    assert send("cancelled")["status"].startswith("collect_")
    assert ghs.verify_signature("x", b"", None) is False


# ---------------- Azure DevOps ----------------
ADO_LOG = "\n".join([
    "2026-01-01T10:00:00.1234567Z ##[section]Starting: AzureWebApp",
    "2026-01-01T10:00:01.1234567Z Got service connection details for Azure App Service:'shop-prod'",
    "2026-01-01T10:00:02.1234567Z ##[error]Error: Failed to get resource ID for resource type 'Microsoft.Web/Sites' and resource name 'shop-prod'. Error: AuthorizationFailed: The client does not have authorization to perform action.",
    "2026-01-01T10:00:03.1234567Z ##[section]Finishing: AzureWebApp",
])
TEST_LOG = "\n".join([
    "2026-01-01T10:00:00.1234567Z ##[section]Starting: Run tests",
    "2026-01-01T10:00:01.1234567Z FAILED tests/test_refund.py::test_partial_refund - AssertionError: assert 5 == 4",
    "2026-01-01T10:00:02.1234567Z ##[error]PowerShell exited with code '1'.",
])


def rec(rid, typ, name, result, parent=None, order=1, log=None, issues=None):
    return {"id": rid, "parentId": parent, "type": typ, "name": name, "result": result, "order": order,
            "startTime": "2026-01-01T10:00:00.1234567Z", "finishTime": ISO(NOW - timedelta(minutes=6)),
            "log": {"id": log} if log else None, "issues": issues or []}


class FakeADO:
    def __init__(self):
        self.pat_ok = True
        self.calls = []

    def build(self, bid, pipeline, result, branch="refs/heads/main"):
        return {"id": bid, "buildNumber": f"2026.{bid}", "result": result, "status": "completed", "reason": "individualCI",
                "finishTime": ISO(NOW - timedelta(minutes=5)), "definition": {"id": 12, "name": pipeline, "path": "\\\\"},
                "sourceBranch": branch, "sourceVersion": f"bbb{bid}", "requestedFor": {"displayName": "Dev One"},
                "repository": {"name": "shop"}, "_links": {"web": {"href": f"https://dev.azure.com/contoso/Shop/_build/results?buildId={bid}"}}}

    def handler(self, req: httpx.Request) -> httpx.Response:
        p, q = req.url.path, req.url.params
        self.calls.append(f"{p}?{q}")
        assert req.url.host == "dev.azure.com" and q.get("api-version") == "7.1"
        if not self.pat_ok:
            return httpx.Response(203, text="<html>Sign in</html>", headers={"content-type": "text/html"})
        assert req.headers["authorization"] == "Basic " + base64.b64encode(b":pat-123").decode()
        if p == "/contoso/_apis/projects/Shop":
            return httpx.Response(200, json={"name": "Shop", "id": "p1"})
        if p == "/contoso/Shop/_apis/build/builds":
            r = q.get("resultFilter")
            if r == "failed":
                return httpx.Response(200, json={"value": [self.build(501, "shop-cicd", "failed"), self.build(503, "shop-cicd", "failed"),
                                                           self.build(504, "shop-cicd", "failed", "refs/heads/feature/x")]})
            if r == "canceled":
                return httpx.Response(200, json={"value": [self.build(502, "shop-cicd", "canceled")]})
            if r == "succeeded":
                return httpx.Response(200, json={"value": [{"sourceVersion": "aaa111"}]})
            if r == "partiallySucceeded":
                return httpx.Response(200, json={"value": []})
            return httpx.Response(200, json={"value": [self.build(501, "shop-cicd", "failed"), self.build(500, "shop-cicd", "succeeded")]})
        if p == "/contoso/Shop/_apis/build/builds/501/timeline":
            return httpx.Response(200, json={"records": [
                rec("s1", "Stage", "Build", "succeeded"), rec("p1", "Phase", "Build", "succeeded", "s1"), rec("j1", "Job", "Build", "succeeded", "p1"),
                rec("s2", "Stage", "Deploy_Prod", "failed", order=2), rec("p2", "Phase", "DeployWeb", "failed", "s2"),
                rec("j2", "Job", "DeployWeb", "failed", "p2"),
                rec("t1", "Task", "Download artifact", "succeeded", "j2", 1),
                rec("t2", "Task", "AzureWebApp", "failed", "j2", 2, log=7, issues=[{"type": "error", "message": "Bash exited with code '1'."}]),
            ]})
        if p == "/contoso/Shop/_apis/build/builds/501/logs/7":
            return httpx.Response(200, text=ADO_LOG, headers={"content-type": "text/plain"})
        if p == "/contoso/Shop/_apis/build/builds/501/changes":
            return httpx.Response(200, json={"value": [{"id": "bbb501cafe", "message": "Point prod at the new plan", "author": {"displayName": "Dev One"}}]})
        if p == "/contoso/Shop/_apis/build/builds/502/timeline":
            return httpx.Response(200, json={"records": [rec("s2", "Stage", "Deploy_Prod", "canceled"), rec("p2", "Phase", "DeployWeb", "canceled", "s2"),
                                                         rec("j9", "Job", "DeployWeb", "canceled", "p2")]})
        if p == "/contoso/Shop/_apis/build/builds/503/timeline":
            return httpx.Response(200, json={"records": [rec("s3", "Stage", "Deploy_Prod", "failed"), rec("c3", "Checkpoint", "Checkpoint", "failed", "s3"),
                                                         rec("a3", "Checkpoint.Approval", "Approval", "failed", "c3")]})
        if p == "/contoso/Shop/_apis/build/builds/504/timeline":
            return httpx.Response(200, json={"records": [rec("s4", "Stage", "Build", "failed"), rec("p4", "Phase", "UnitTests", "failed", "s4"),
                                                         rec("j4", "Job", "UnitTests", "failed", "p4"),
                                                         rec("t4", "Task", "Run tests", "failed", "j4", 1, log=9)]})
        if p == "/contoso/Shop/_apis/build/builds/504/logs/9":
            return httpx.Response(200, text=TEST_LOG, headers={"content-type": "text/plain"})
        if p.endswith("/changes"):
            return httpx.Response(200, json={"value": []})
        return httpx.Response(404, json={"message": f"not mocked {p}"})


@pytest.fixture
def adofake(monkeypatch):
    f = FakeADO()
    monkeypatch.setattr(ado, "_transport", httpx.MockTransport(f.handler))
    return f


def adoc(**cfg):
    return ado.AzureDevOpsConnector({"org_url": "https://dev.azure.com/contoso", "project": "Shop", **cfg}, {"pat": "pat-123"})


def test_ado_config_checks():
    assert ado.parse_org("https://contoso.visualstudio.com") == ("https://dev.azure.com/contoso", "contoso")
    for bad in ("http://dev.azure.com/contoso", "https://evil.example.com/contoso", "https://u:p@dev.azure.com/contoso", "https://dev.azure.com/"):
        with pytest.raises(ConnectorError):
            ado.parse_org(bad)
    with pytest.raises(ConnectorError):
        ado.AzureDevOpsConnector({"org_url": "https://dev.azure.com/contoso", "project": "a/b"}, {"pat": "x"})


def test_ado_test_and_refused_token(adofake):
    t = adoc().test()
    assert t["project"] == "Shop" and t["recent_failed"] == 1 and t["pipelines"] == ["shop-cicd"]
    adofake.pat_ok = False
    with pytest.raises(ConnectorError) as e:
        adoc().test()
    assert e.value.kind == "auth" and "Build (Read)" in e.value.message


def test_ado_fetch_deploy_build_and_approval(adofake):
    recs = adoc().fetch(NOW - timedelta(minutes=30), NOW)
    by = {r.raw["_ci"]["category"]: r for r in recs}
    dep = by["cd_cloud_auth"]
    d = dep.raw["_ci"]
    assert dep.message.startswith("CD failed: shop-cicd > Deploy_Prod > DeployWeb > AzureWebApp: ")
    assert "AuthorizationFailed" in d["error"] and "exited with code" not in d["error"]
    assert d["stage"] == "deploy" and d["provider"] == "azure_devops" and d["last_success_sha"] == "aaa111"
    assert d["commits"][0]["message"] == "Point prod at the new plan" and "j=j2" in d["html_url"]
    assert isinstance(d["job_id"], int) and d["job_id"] == ado.stable_id("ado:501:j2")
    appr = by["cd_approval"]
    assert appr.message.startswith("CD blocked: shop-cicd > Deploy_Prod > Approval")
    test = by["ci_test_failure"]
    assert test.message.startswith("CI failed: shop-cicd > Build > UnitTests > Run tests") and "AssertionError" in test.raw["_ci"]["error"]
    assert "cd_cancelled" not in by                                   # cancelled is off by default
    assert dep.service == "contoso/Shop"


def test_ado_filters_and_options(adofake):
    only_main = adoc(branches="main").fetch(NOW - timedelta(minutes=30), NOW)
    assert all(r.raw["_ci"]["branch"] == "main" for r in only_main) and len(only_main) == 2
    assert adoc(pipelines="other").fetch(NOW - timedelta(minutes=30), NOW) == []
    with_cancel = adoc(cancelled="deploy").fetch(NOW - timedelta(minutes=30), NOW)
    c = [r for r in with_cancel if r.raw["_ci"]["category"] == "cd_cancelled"][0]
    assert c.level == "WARNING" and c.message.startswith("CD cancelled:")
    known = adoc()
    known.known_uids = {"ado:501:j2"}
    assert "ado:501:j2" not in {r.uid for r in known.fetch(NOW - timedelta(minutes=30), NOW)}


def test_ado_source_api_webhook_and_incident(env, adofake, monkeypatch):
    monkeypatch.setattr(ci_api, "INLINE", True)
    base = {"name": "shop pipelines", "cloud": "azure_devops", "config": {"org_url": "https://dev.azure.com/contoso", "project": "Shop"}}
    assert env.client.post("/api/sources", json=base).status_code == 400                  # no token
    assert env.client.post("/api/sources", json={**base, "config": {"org_url": "https://x.example.com/a", "project": "Shop"},
                                                 "secrets": {"pat": "pat-123"}}).status_code == 400
    s = env.client.post("/api/sources", json={**base, "secrets": {"pat": "pat-123"}}).json()
    assert s["webhook_path"] == f"/api/webhooks/azure-devops/{s['id']}" and s["webhook_secret"] and s["secrets_set"] == ["pat"]
    url = s["webhook_path"]
    payload = {"id": "n-1", "eventType": "build.complete", "resource": {"result": "failed"}}
    assert env.client.post(url, json=payload, headers={"x-logfix-secret": "wrong"}).status_code == 401
    assert env.client.post(url, json=payload).status_code == 401
    ok = env.client.post(url, json=payload, headers={"x-logfix-secret": s["webhook_secret"]}).json()
    assert ok["status"].startswith("collect_")
    assert env.client.post(url, json=payload, headers={"x-logfix-secret": s["webhook_secret"]}).json()["status"] == "duplicate"
    basic = "Basic " + base64.b64encode(f"logfix:{s['webhook_secret']}".encode()).decode()
    ign = env.client.post(url, json={"id": "n-2", "eventType": "build.complete", "resource": {"result": "succeeded"}}, headers={"authorization": basic}).json()
    assert ign["status"] == "ignored"
    incs = env.client.get("/api/incident-list", params={"service": "contoso/Shop"}).json()["items"]
    assert len(incs) >= 2
    dep = [i for i in incs if i["title"].startswith("contoso/Shop: CD failed") or "CD failed" in i["title"]][0]
    detail = env.client.get(f"/api/ci/incidents/{dep['id']}").json()
    text = json.dumps(detail)
    assert "AuthorizationFailed" in text and "pat-123" not in text
    rot = env.client.post(f"/api/sources/{s['id']}/webhook/rotate").json()
    assert rot["webhook_path"] == url and rot["webhook_secret"] != s["webhook_secret"]
    t = env.client.post(f"/api/sources/{s['id']}/test").json()
    assert t.get("ok") is not False


def test_ado_incident_classified_as_deploy(env, adofake, monkeypatch):
    from app.pipeline import run_pipeline
    from app.services.collector import collect_source
    s = env.client.post("/api/sources", json={"name": "p", "cloud": "azure_devops", "config": {"org_url": "https://dev.azure.com/contoso", "project": "Shop"},
                                              "secrets": {"pat": "pat-123"}}).json()
    collect_source(env.ctx, s["id"])
    inc = env.ctx.db.one("SELECT * FROM incidents WHERE title LIKE '%CD failed%' LIMIT 1")
    assert inc
    run_pipeline(env.ctx, inc["id"], "admin")
    p = env.client.get(f"/api/incidents/{inc['id']}/pipeline").json()
    cls = [st for st in p["run"]["stages"] if st["agent"] == "classifier"][0]
    blob = json.dumps(cls)
    assert "cd_cloud_auth" in blob or "Cloud sign-in" in blob
