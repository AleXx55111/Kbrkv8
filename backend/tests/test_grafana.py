"""Grafana integration, tested against a fake Grafana that follows Grafana's HTTP API.
A live Grafana could not be run in development, so these tests prove LogFix's side only."""
import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import grafana as gapi
from app.config import Settings
from app.db import Database
from app.main import create_app
from app.services import grafana as gsvc
from app.services.detection import detect_incidents
from conftest import make_user
from tests.test_detection import add_logs


class FakeGrafana:
    def __init__(self):
        self.ds, self.folders, self.dash, self.contact, self.annotations = {}, {}, {}, {}, {}
        self.policy = {"receiver": "grafana-default-email", "group_by": ["grafana_folder", "alertname"]}
        self.requests = []
        self.up = True
        self.ds_ok = True
        self.plugin_dash = {"cloudwatch": [{"title": "Amazon EC2", "path": "dashboards/ec2.json"}],
                            "grafana-azure-monitor-datasource": [{"title": "Azure VMs", "path": "dashboards/vm.json"}],
                            "stackdriver": [{"title": "Compute Engine", "path": "dashboards/gce.json"}]}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if not self.up:
            raise httpx.ConnectError("refused")
        p, m = req.url.path, req.method
        assert p.startswith("/grafana/"), p
        p = p[len("/grafana"):]
        body = json.loads(req.content) if req.content and req.headers.get("content-type", "").startswith("application/json") else None
        if p == "/api/health":
            return httpx.Response(200, json={"database": "ok", "version": "12.0.0"})
        if p == "/api/datasources" and m == "POST":
            self.ds[body["uid"]] = body
            return httpx.Response(200, json={"datasource": body})
        if p.startswith("/api/datasources/uid/"):
            uid = p.split("/")[4]
            if p.endswith("/health"):
                return httpx.Response(200 if self.ds_ok else 400, json={"status": "OK" if self.ds_ok else "ERROR",
                                                                        "message": "Successfully queried" if self.ds_ok else "AccessDenied"})
            if m == "GET":
                return httpx.Response(200, json=self.ds[uid]) if uid in self.ds else httpx.Response(404, json={"message": "not found"})
            if m == "PUT":
                self.ds[uid] = body
                return httpx.Response(200, json={})
            if m == "DELETE":
                return httpx.Response(200 if self.ds.pop(uid, None) else 404, json={})
        if p.startswith("/api/folders"):
            if m == "GET":
                uid = p.split("/")[3]
                return httpx.Response(200, json=self.folders[uid]) if uid in self.folders else httpx.Response(404, json={"message": "nf"})
            self.folders[body["uid"]] = body
            return httpx.Response(200, json=body)
        if p.startswith("/api/plugins/") and p.endswith("/dashboards"):
            return httpx.Response(200, json=self.plugin_dash.get(p.split("/")[3], []))
        if p == "/api/dashboards/import":
            uid = body["path"].split("/")[-1].replace(".json", "")
            self.dash[uid] = {"dashboard": {"uid": uid, "title": uid, "annotations": {"list": []}}, "meta": {"folderUid": body["folderUid"]},
                              "import": body}
            return httpx.Response(200, json={"uid": uid, "imported": True})
        if p.startswith("/api/dashboards/uid/"):
            d = self.dash[p.split("/")[4]]
            return httpx.Response(200, json={"dashboard": d["dashboard"], "meta": d["meta"]})
        if p == "/api/dashboards/db":
            self.dash[body["dashboard"]["uid"]]["dashboard"] = body["dashboard"]
            return httpx.Response(200, json={"status": "success"})
        if p == "/api/search":
            f = req.url.params.get("folderUIDs")
            return httpx.Response(200, json=[{"uid": u, "title": u, "url": f"/grafana/d/{u}/{u}", "folderUid": d["meta"]["folderUid"]}
                                             for u, d in self.dash.items() if not f or d["meta"]["folderUid"] == f])
        if p.startswith("/api/v1/provisioning/contact-points"):
            if m == "GET":
                return httpx.Response(200, json=list(self.contact.values()))
            self.contact[body["uid"]] = {**body, "_headers": dict(req.headers)}
            return httpx.Response(202, json=body)
        if p == "/api/v1/provisioning/policies":
            if m == "GET":
                return httpx.Response(200, json=self.policy)
            self.policy = body
            return httpx.Response(202, json={})
        if p == "/api/annotations" and m == "POST":
            aid = len(self.annotations) + 1
            self.annotations[aid] = body
            return httpx.Response(200, json={"id": aid, "message": "Annotation added"})
        if p.startswith("/api/annotations/") and m == "PATCH":
            self.annotations[int(p.split("/")[3])].update(body)
            return httpx.Response(200, json={})
        # anything else: the proxy test page, echoing what Grafana would receive
        return httpx.Response(200, headers={"content-type": "text/html", "set-cookie": "grafana_session=abc; Path=/grafana",
                                            "x-grafana-test": "1"}, text=f"<html>grafana {p}</html>")


@pytest.fixture()
def genv(tmp_path):
    s = Settings(data_dir=tmp_path / "data", disable_scheduler=True, admin_password="AdminPass123")
    s.grafana_mode = "bundled"
    app = create_app(s)
    ctx = app.state.ctx
    ctx.db.set_setting("detection", {"auto_pipeline": False})
    fake = FakeGrafana()
    ctx.grafana = gsvc.Grafana(ctx, transport=httpx.MockTransport(fake), async_transport=httpx.MockTransport(fake))
    ctx.grafana.sync_inline = True
    gapi._users.clear()
    c = TestClient(app)
    tok = c.post("/api/auth/login", json={"username": "admin", "password": "AdminPass123"}).json()["token"]
    c.headers.update({"Authorization": f"Bearer {tok}"})
    return type("Env", (), {"client": c, "ctx": ctx, "app": app, "fake": fake, "g": ctx.grafana})


def add_sources(env):
    c = env.client
    c.post("/api/sources", json={"name": "aws-prod", "cloud": "aws", "config": {"region": "eu-west-1", "log_groups": ["/x"]},
                                 "secrets": {"access_key_id": "AKIA1", "secret_access_key": "s3cret"}})
    c.post("/api/sources", json={"name": "az", "cloud": "azure", "config": {"workspace_id": "w", "tenant_id": "t", "client_id": "c",
                                 "subscription_id": "sub-1"}, "secrets": {"client_secret": "cs"}})
    sa = {"client_email": "x@p.iam.gserviceaccount.com", "private_key": "-----BEGIN PRIVATE KEY-----\nk\n", "project_id": "proj"}
    c.post("/api/sources", json={"name": "gcp", "cloud": "gcp", "config": {"project_id": "proj"}, "secrets": {"service_account_json": json.dumps(sa)}})
    c.post("/api/sources", json={"name": "aws-nokeys", "cloud": "aws", "config": {"region": "us-east-1", "log_groups": ["/y"]}})


def hook(env, payload, secret=None):
    return env.client.post("/api/hooks/grafana", json=payload, headers={"Authorization": f"Bearer {secret or env.g.hook_secret}"})


def alert(status="firing", fp="fp1", starts="2026-11-19T10:00:00Z", **labels):
    return {"status": status, "labels": {"alertname": "High CPU", "severity": "critical", "instance": "vm-pay-01", **labels},
            "annotations": {"summary": "CPU above 90%"}, "startsAt": starts, "endsAt": "0001-01-01T00:00:00Z", "fingerprint": fp,
            "values": {"A": 96.5}, "panelURL": "https://logfix.example.com/grafana/d/abc/cpu?orgId=1&viewPanel=2"}


# ---------- database ----------
def test_old_database_is_migrated_to_allow_grafana_source(tmp_path):
    p = tmp_path / "old.db"
    con = sqlite3.connect(p)
    con.executescript("""
    CREATE TABLE sources(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL,
      cloud TEXT NOT NULL CHECK(cloud IN ('aws','azure','gcp','demo')), config TEXT NOT NULL DEFAULT '{}', secrets_enc TEXT,
      interval_seconds INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1, last_collected_at TEXT, last_status TEXT,
      last_error TEXT, created_at TEXT NOT NULL);
    INSERT INTO sources(id,name,cloud,created_at) VALUES(7,'old-aws','aws','2026-01-01');
    """)
    con.commit()
    con.close()
    db = Database(p)
    assert db.one("SELECT name FROM sources WHERE id=7")["name"] == "old-aws"
    db.execute("INSERT INTO logs(source_id,uid,ts,severity,message,fingerprint) VALUES(7,'u','2026','HIGH','m','f')")
    sid = gsvc.grafana_source_id(db)
    assert db.one("SELECT cloud FROM sources WHERE id=?", (sid,))["cloud"] == "grafana"
    db.execute("DELETE FROM sources WHERE id=7")                          # cascade still works after the rebuild
    assert db.one("SELECT COUNT(*) AS n FROM logs")["n"] == 0
    Database(p)                                                            # second open: nothing to do


# ---------- sync ----------
def test_sync_creates_datasources_folders_dashboards_and_alert_link(genv):
    add_sources(genv)
    r = genv.client.post("/api/grafana/sync").json()
    f = genv.fake
    aws = f.ds["logfix-aws-2"]
    assert aws["type"] == "cloudwatch" and aws["jsonData"] == {"authType": "keys", "defaultRegion": "eu-west-1"}
    assert aws["secureJsonData"] == {"accessKey": "AKIA1", "secretKey": "s3cret"}
    az = f.ds["logfix-azure-3"]
    assert az["type"] == "grafana-azure-monitor-datasource" and az["jsonData"]["subscriptionId"] == "sub-1"
    assert az["secureJsonData"] == {"clientSecret": "cs"}
    gc = f.ds["logfix-gcp-4"]
    assert gc["type"] == "stackdriver" and gc["jsonData"]["clientEmail"].startswith("x@") and "privateKey" in gc["secureJsonData"]
    assert "logfix-aws-5" not in f.ds and "access key" in r["sources"]["5"]["message"]
    assert set(f.folders) == {"logfix-aws", "logfix-azure", "logfix-gcp"}
    imp = f.dash["ec2"]["import"]
    assert imp["inputs"] == [{"name": "*", "type": "datasource", "pluginId": "cloudwatch", "value": "aws-prod (LogFix)"}]
    assert imp["folderUid"] == "logfix-aws"
    assert any(a["name"] == "LogFix incidents" for a in f.dash["ec2"]["dashboard"]["annotations"]["list"])
    cp = f.contact["logfix-webhook"]
    assert cp["settings"]["url"].endswith("/api/hooks/grafana") and cp["settings"]["authorization_credentials"] == genv.g.hook_secret
    assert cp["_headers"]["x-disable-provenance"] == "true"
    assert f.policy["receiver"] == "LogFix" and r["alerts"]["ok"]
    assert all(rq.headers.get("authorization", "").startswith("Basic ") for rq in f.requests if "/api/health" not in rq.url.path)
    # second sync: updates in place, does not import the dashboards again
    n_imports = sum(1 for rq in f.requests if rq.url.path.endswith("/dashboards/import"))
    genv.client.post("/api/grafana/sync")
    assert sum(1 for rq in f.requests if rq.url.path.endswith("/dashboards/import")) == n_imports
    assert any(rq.method == "PUT" and rq.url.path.endswith("/uid/logfix-aws-2") for rq in f.requests)
    st = genv.client.get("/api/grafana/status").json()
    assert {c["cloud"]: c["connected"] for c in st["clouds"]} == {"aws": True, "azure": True, "gcp": True}
    assert genv.client.get("/api/grafana/dashboards?cloud=aws").json()["items"][0]["path"] == "/grafana/d/ec2/ec2"


def test_custom_notification_policy_is_left_alone(genv):
    genv.fake.policy = {"receiver": "pagerduty", "routes": [{"receiver": "x"}]}
    r = genv.g.sync()
    assert r["alerts"]["ok"] is False and "Notification policies" in r["alerts"]["message"]
    assert genv.fake.policy["receiver"] == "pagerduty"


def test_grafana_down_and_failing_datasource_are_reported(genv):
    add_sources(genv)
    genv.fake.ds_ok = False
    r = genv.g.sync()
    assert r["sources"]["2"]["ok"] is False and "AccessDenied" in r["sources"]["2"]["message"]
    assert genv.client.get("/api/grafana/status").json()["clouds"][0]["connected"] is False
    genv.fake.up = False
    r = genv.g.sync()
    assert "not reachable" in r["error"]
    h = genv.client.get("/api/system/health").json()
    assert next(c for c in h["checks"] if c["id"] == "grafana")["status"] in ("warn", "fail")


def test_source_changes_follow_into_grafana(genv):
    add_sources(genv)
    assert "logfix-aws-2" in genv.fake.ds                                   # created on source create (background in prod)
    genv.client.patch("/api/sources/2", json={"config": {"region": "ap-south-1", "log_groups": ["/x"]}})
    assert genv.fake.ds["logfix-aws-2"]["jsonData"]["defaultRegion"] == "ap-south-1"
    genv.client.delete("/api/sources/2")
    assert "logfix-aws-2" not in genv.fake.ds


def test_status_hides_admin_details_from_viewers_and_needs_grafana_on(genv, tmp_path):
    v = make_user(genv, "riskv", "viewer")
    st = genv.client.get("/api/grafana/status", headers=v).json()
    assert st["enabled"] and "hook_url" not in st
    assert genv.client.post("/api/grafana/sync", headers=v).status_code == 403
    off = TestClient(create_app(Settings(data_dir=tmp_path / "off", disable_scheduler=True, admin_password="AdminPass123")))
    tok = off.post("/api/auth/login", json={"username": "admin", "password": "AdminPass123"}).json()["token"]
    assert off.get("/api/grafana/status", headers={"Authorization": f"Bearer {tok}"}).json() == {"mode": "off", "enabled": False}
    assert off.post("/api/hooks/grafana", json={}).status_code == 404
    assert off.get("/grafana/").status_code == 404


# ---------- proxy ----------
def test_proxy_requires_logfix_sign_in_and_sets_identity(genv):
    c = genv.client
    assert c.get("/grafana/d/abc").status_code == 401
    v = make_user(genv, "rita", "viewer")
    assert c.post("/api/grafana/session", headers=v).status_code == 200
    r = c.get("/grafana/d/abc?orgId=1", headers={"X-WEBAUTH-USER": "admin", "X-WEBAUTH-ROLE": "Admin", "Authorization": "Basic YWRtaW46YWRtaW4="})
    assert r.status_code == 200 and "grafana /d/abc" in r.text
    up = genv.fake.requests[-1]
    assert up.headers["x-webauth-user"] == "rita" and up.headers["x-webauth-role"] == "Viewer"
    assert "authorization" not in up.headers and "logfix_gf" not in up.headers.get("cookie", "")
    assert up.url.params["orgId"] == "1" and up.headers["host"] == "testserver"
    assert r.headers["x-frame-options"] == "SAMEORIGIN" and r.headers["content-security-policy"] == "frame-ancestors 'self'"
    assert r.headers["x-grafana-test"] == "1" and "grafana_session" in r.headers["set-cookie"]


def test_proxy_roles_cross_site_and_disabled_users(genv):
    c = genv.client
    c.post("/api/grafana/session")                                           # admin
    c.get("/grafana/api/dashboards/home")
    assert genv.fake.requests[-1].headers["x-webauth-role"] == "Admin"
    assert c.post("/grafana/api/ds/query", json={}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/grafana/api/ds/query", json={}, headers={"Origin": "http://testserver"}).status_code == 200
    a = make_user(genv, "andy", "analyst")
    c.post("/api/grafana/session", headers=a)
    c.get("/grafana/x")
    assert genv.fake.requests[-1].headers["x-webauth-role"] == "Editor"
    genv.ctx.db.execute("UPDATE users SET disabled=1 WHERE username='andy'")
    gapi._users.clear()
    assert c.get("/grafana/x").status_code == 401
    c.cookies.set("logfix_gf", "forged.token.value", path="/grafana")
    assert c.get("/grafana/x").status_code == 401


def test_proxy_reports_grafana_down(genv):
    genv.client.post("/api/grafana/session")
    genv.fake.up = False
    r = genv.client.get("/grafana/d/abc")
    assert r.status_code == 502 and "not responding" in r.text


# ---------- alerts -> incidents ----------
def test_alert_secret_is_required(genv):
    assert hook(genv, {"alerts": [alert()]}, secret="wrong").status_code == 401
    assert genv.client.post("/api/hooks/grafana", json={"alerts": []}).status_code == 401


def test_firing_alert_creates_incident_then_updates_and_resolves(genv):
    r = hook(genv, {"alerts": [alert()]}).json()
    assert r["received"] == 1 and len(r["created"]) == 1
    inc = genv.ctx.db.one("SELECT * FROM incidents WHERE id=?", (r["created"][0],))
    assert inc["title"] == "[Grafana] High CPU: CPU above 90%" and inc["severity"] == "CRITICAL" and inc["service"] == "vm-pay-01"
    assert inc["grafana_path"] == "/grafana/d/abc/cpu?orgId=1&viewPanel=2" and inc["fingerprint"] == "grafana:fp1"
    log = genv.ctx.db.one("SELECT * FROM logs WHERE id=?", (inc["sample_log_id"],))
    assert "Grafana alert FIRING: High CPU" in log["message"] and "A=96.5" in log["message"]
    assert hook(genv, {"alerts": [alert()]}).json()["ignored"] == 1        # Grafana retry of the same notification
    genv.ctx.db.execute("UPDATE logs SET uid=uid||'-old'")                  # a later repeat notification
    assert hook(genv, {"alerts": [alert()]}).json()["updated"] == [inc["id"]]
    res = hook(genv, {"alerts": [alert(status="resolved")]}).json()
    assert res["resolved"] == [inc["id"]]
    done = genv.ctx.db.one("SELECT * FROM incidents WHERE id=?", (inc["id"],))
    assert done["status"] == "resolved" and "Grafana reported" in done["resolution_notes"]
    assert detect_incidents(genv.ctx) == []                                 # alert log lines never feed log detection
    genv.ctx.db.execute("UPDATE logs SET uid=uid||'-older'")
    assert hook(genv, {"alerts": [alert()]}).json()["reopened"] == [inc["id"]]


def test_mutes_rules_and_bad_links(genv):
    r = hook(genv, {"alerts": [alert(fp="m1")]}).json()
    iid = r["created"][0]
    genv.client.post("/api/inbox/actions", json={"ids": [iid], "action": "mute", "mute_hours": 2})
    genv.client.post("/api/inbox/actions", json={"ids": [iid], "action": "trash"})
    assert hook(genv, {"alerts": [alert(fp="m1", starts="2026-11-19T11:00:00Z")]}).json()["muted"] == 1
    genv.client.post("/api/inbox/rules", json={"name": "noise", "match": {"title_contains": "disk"}, "action": {"archive": True}})
    a = alert(fp="d1", severity="warning")
    a["annotations"]["summary"] = "Disk 80% full"
    a["panelURL"] = "javascript:alert(1)"
    out = hook(genv, {"alerts": [a]}).json()
    inc = genv.ctx.db.one("SELECT * FROM incidents WHERE id=?", (out["created"][0],))
    assert inc["inbox_state"] == "archived" and inc["severity"] == "MEDIUM" and inc["grafana_path"] is None
    assert gsvc.safe_path("https://evil.example/x") is None and gsvc.safe_path("/grafana/../api") is None
    assert gsvc.safe_path("http://h/grafana/d/a?x=1") == "/grafana/d/a?x=1"
    src = genv.ctx.db.one("SELECT * FROM sources WHERE cloud='grafana'")
    assert genv.client.post(f"/api/sources/{src['id']}/collect").status_code == 400
    assert genv.client.patch(f"/api/sources/{src['id']}", json={"interval_seconds": 60}).status_code == 400


def test_test_alert_saves_nothing(genv):
    r = genv.client.post("/api/grafana/test-alert").json()
    assert r["preview"][0]["severity"] == "CRITICAL" and r["preview"][0]["service"] == "vm-payments-01"
    assert genv.ctx.db.one("SELECT COUNT(*) AS n FROM incidents")["n"] == 0


# ---------- markers and links ----------
def test_log_incidents_are_marked_on_graphs_and_links(genv):
    add_logs(genv, 3, msg="[pay] db timeout {i}", svc="pay")
    iid = detect_incidents(genv.ctx)[0]
    genv.g.annotate(iid)
    ann = genv.fake.annotations[1]
    assert "logfix" in ann["tags"] and f"incident-{iid}" in ann["tags"] and "pay" in ann["tags"]
    genv.client.patch(f"/api/incidents/{iid}", json={"status": "resolved"})
    assert "timeEnd" in genv.fake.annotations[1]
    link = genv.client.get(f"/api/grafana/incident/{iid}").json()
    assert link["path"] is None and link["to"] > link["from"]
    genv.client.put("/api/grafana/settings", json={"mappings": [{"service": "pay", "dashboard_uid": "ec2"}]})
    assert genv.client.get(f"/api/grafana/incident/{iid}").json()["path"] == "/grafana/d/ec2"
    assert genv.client.put("/api/grafana/settings", json={"mappings": [{"service": "x", "dashboard_uid": "../bad"}]}).status_code == 422
    a = hook(genv, {"alerts": [alert(fp="z9")]}).json()["created"][0]
    assert genv.client.get(f"/api/grafana/incident/{a}").json()["path"].startswith("/grafana/d/abc/cpu")


def test_retry_just_after_a_minute_boundary_is_still_a_duplicate(genv, monkeypatch):
    from app.services import grafana as G
    clock = ["2026-12-17T10:12:59.900000Z"]
    monkeypatch.setattr(G, "now_iso", lambda: clock[0])
    assert len(hook(genv, {"alerts": [alert()]}).json()["created"]) == 1
    clock[0] = "2026-12-17T10:13:01.100000Z"                                # Grafana retries 1.2 s later, in the next minute
    assert hook(genv, {"alerts": [alert()]}).json()["ignored"] == 1
    clock[0] = "2026-12-17T10:20:00.000000Z"                                # a real repeat notification minutes later
    assert hook(genv, {"alerts": [alert()]}).json()["ignored"] == 0
