"""Owners, resolve targets, the filtered list, saved views, comments, activity, the service map and similar incidents."""
import json

import httpx

from app.db import to_iso, utcnow
from app.services import incident_ops as ops
from app.services.detection import detect_incidents
from conftest import inject, make_user
from tests.test_detection import add_logs
from datetime import timedelta


def new_incident(env, msg="[svc] db timeout after {i}ms", svc="svc", n=3, sev="HIGH"):
    add_logs(env, n, sev=sev, msg=msg, svc=svc)
    ids = detect_incidents(env.ctx)
    return ids[0]


def lst(env, **params):
    r = env.client.get("/api/incident-list", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def set_settings(env, **body):
    r = env.client.put("/api/settings/incidents", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_owner_user_and_team_and_bad_owner(env):
    iid = new_incident(env)
    assert env.client.patch(f"/api/incidents/{iid}", json={"owner": "nobody"}).status_code == 400
    r = env.client.patch(f"/api/incidents/{iid}", json={"owner": "admin", "status": "acknowledged"})
    assert r.status_code == 200 and r.json()["owner"] == "admin" and r.json()["owner_kind"] == "user"
    # a team must exist first
    assert env.client.patch(f"/api/incidents/{iid}", json={"owner": "Payments on-call", "owner_kind": "team"}).status_code == 400
    set_settings(env, teams=["Payments on-call", " ", "Payments on-call"])
    assert env.ctx.db.get_setting("incident_teams") == ["Payments on-call"]
    r = env.client.patch(f"/api/incidents/{iid}", json={"owner": "Payments on-call"})
    assert r.json()["owner_kind"] == "team" and r.json()["assigned_by"] == "admin"
    # a bad owner changes nothing, not even the status sent with it
    assert env.client.patch(f"/api/incidents/{iid}", json={"owner": "ghost", "status": "resolved"}).status_code == 400
    assert env.client.get(f"/api/incidents/{iid}").json()["status"] == "acknowledged"
    r = env.client.patch(f"/api/incidents/{iid}", json={"owner": ""})
    assert r.json()["owner"] is None


def test_bulk_assign_and_status(env):
    a = new_incident(env, msg="[a] boom {i}", svc="a")
    b = new_incident(env, msg="[b] bang {i}", svc="b")
    r = env.client.post("/api/inbox/actions", json={"ids": [a, b], "action": "assign", "owner": "admin"})
    assert r.status_code == 200 and r.json()["changed"] == 2
    r = env.client.post("/api/inbox/actions", json={"ids": [a, b], "action": "assign", "owner": "admin"})
    assert r.json()["changed"] == 0                                         # nothing to change
    assert env.client.post("/api/inbox/actions", json={"ids": [a], "action": "assign", "owner": "ghost"}).status_code == 400
    assert env.client.post("/api/inbox/actions", json={"ids": [a], "action": "status", "status": "nope"}).status_code == 422
    r = env.client.post("/api/inbox/actions", json={"ids": [a], "action": "status", "status": "resolved"})
    assert r.json()["changed"] == 1
    inc = env.client.get(f"/api/incidents/{a}").json()
    assert inc["status"] == "resolved" and inc["resolved_at"] and inc["target_state"] in ("met", "missed")
    texts = [e["text"] for e in env.client.get(f"/api/incidents/{a}/activity").json()]
    assert "made admin the owner" in texts and "changed the status to resolved" in texts


def test_viewer_cannot_assign(env):
    iid = new_incident(env)
    h = make_user(env, "viewer1", "viewer")
    assert env.client.patch(f"/api/incidents/{iid}", json={"owner": "admin"}, headers=h).status_code == 403
    assert env.client.post("/api/inbox/actions", json={"ids": [iid], "action": "assign", "owner": "admin"}, headers=h).status_code == 403


def test_targets_and_list_filters(env):
    crit = new_incident(env, msg="[pay] panic {i}", svc="pay", sev="CRITICAL", n=1)
    high = new_incident(env, msg="[gw] 504 {i}", svc="gw")
    old = to_iso(utcnow() - timedelta(minutes=90))
    env.ctx.db.execute("UPDATE incidents SET created_at=? WHERE id=?", (old, crit))   # 90 min into a 60 min target
    inc = env.client.get(f"/api/incidents/{crit}").json()
    assert inc["target_min"] == 60 and inc["target_state"] == "past" and inc["target_used"] > 1.4
    assert env.client.get(f"/api/incidents/{high}").json()["target_state"] == "ok"

    assert [i["id"] for i in lst(env, status="active", past_target="1")["items"]] == [crit]
    assert lst(env, severity="CRITICAL")["total"] == 1
    assert lst(env, service="gw")["items"][0]["id"] == high
    assert lst(env, owner="none")["total"] == 2
    env.client.patch(f"/api/incidents/{high}", json={"owner": "admin"})
    assert [i["id"] for i in lst(env, owner="me")["items"]] == [high]
    assert lst(env, q=f"#{high}")["items"][0]["id"] == high
    # default sort: critical first
    assert lst(env)["items"][0]["id"] == crit
    # longer target: no longer past
    set_settings(env, targets={"CRITICAL": 120})
    assert lst(env, past_target="1")["total"] == 0
    assert env.client.put("/api/settings/incidents", json={"targets": {"CRITICAL": 0}}).status_code == 400
    assert env.client.put("/api/settings/incidents", json={"targets": {"NOPE": 10}}).status_code == 400
    tabs = env.client.get("/api/incident-list/tabs").json()
    counts = {t["id"]: t["count"] for t in tabs["builtin"]}
    assert counts["open"] == 2 and counts["mine"] == 1 and counts["unassigned"] == 1 and counts["urgent"] == 2


def test_decorate_states():
    t = ops.DEFAULT_TARGETS
    now = utcnow()
    base = {"severity": "HIGH", "status": "open", "created_at": to_iso(now - timedelta(minutes=200))}
    assert ops.decorate(dict(base), t, now)["target_state"] == "soon"          # 200 of 240 min
    assert ops.decorate({**base, "created_at": to_iso(now - timedelta(minutes=10))}, t, now)["target_state"] == "ok"
    done = {**base, "status": "resolved", "resolved_at": to_iso(now - timedelta(minutes=150))}
    assert ops.decorate(done, t, now)["target_state"] == "met"
    assert ops.decorate({**base, "status": "resolved"}, t, now)["target_state"] == "done"


def test_saved_views(env):
    new_incident(env)
    r = env.client.post("/api/views", json={"name": "Payments", "filters": {"service": "svc", "evil": "x", "folder": "../../etc"}})
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["filters"] == {"service": "svc"} and v["mine"]
    tabs = env.client.get("/api/incident-list/tabs").json()
    assert tabs["views"][0]["count"] == 1
    viewer = make_user(env, "viewer2", "viewer")
    assert env.client.post("/api/views", json={"name": "x", "shared": True}, headers=viewer).status_code == 403
    assert env.client.get("/api/views", headers=viewer).json() == []                 # not shared
    env.client.patch(f"/api/views/{v['id']}", json={"shared": True, "name": "Payments team"})
    seen = env.client.get("/api/views", headers=viewer).json()
    assert seen[0]["name"] == "Payments team" and not seen[0]["mine"]
    assert env.client.delete(f"/api/views/{v['id']}", headers=viewer).status_code == 403
    assert env.client.delete(f"/api/views/{v['id']}").status_code == 204
    assert env.client.get("/api/views").json() == []


def test_comments_activity_and_masking(env):
    iid = new_incident(env)
    analyst = make_user(env, "ana1", "analyst")
    r = env.client.post(f"/api/incidents/{iid}/comments", json={"text": "Rolling back. key AKIAABCDEFGHIJKLMNOP"}, headers=analyst)
    assert r.status_code == 201
    c = r.json()
    assert "AKIAABCDEFGHIJKLMNOP" not in c["text"] and c["posted_to"] is None
    acts = env.client.get(f"/api/incidents/{iid}/activity").json()
    assert acts[0]["kind"] == "comment" and acts[0]["actor"] == "ana1"
    assert any(e["text"].startswith("Opened from") for e in acts)
    # Teams not set up: said so, nothing sent
    r = env.client.post(f"/api/incidents/{iid}/comments", json={"text": "hello", "post_to_teams": True})
    assert r.json()["posted_to"] == "not_set_up"
    # only the author or an admin deletes
    other = make_user(env, "ana2", "analyst")
    assert env.client.delete(f"/api/incidents/{iid}/comments/{c['id']}", headers=other).status_code == 403
    assert env.client.delete(f"/api/incidents/{iid}/comments/{c['id']}").status_code == 204
    viewer = make_user(env, "viewer3", "viewer")
    assert env.client.post(f"/api/incidents/{iid}/comments", json={"text": "x"}, headers=viewer).status_code == 403


def test_comment_posts_to_teams(env):
    from app.api import worklist
    from app.services import integrations as integ
    iid = new_incident(env)
    integ.update_integration(env.ctx, "slack", {"enabled": True, "url": "https://example.webhook.office.com/x"})
    cid = ops.add_comment(env.ctx.db, iid, "admin", "Rollback done")
    inc = env.ctx.db.one("SELECT * FROM incidents WHERE id=?", (iid,))
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200)
    worklist._post_comment(env.ctx, cid, inc, "admin", "Rollback done", transport=httpx.MockTransport(handler))
    assert env.ctx.db.one("SELECT posted_to FROM incident_comments WHERE id=?", (cid,))["posted_to"] == "teams"
    assert "Rollback done" in sent[0]["text"] and f"#{iid}" in sent[0]["text"]
    worklist._post_comment(env.ctx, cid, inc, "admin", "x", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert env.ctx.db.one("SELECT posted_to FROM incident_comments WHERE id=?", (cid,))["posted_to"] == "failed"


def test_csv_export_neutralises_formulas(env):
    iid = new_incident(env)
    env.ctx.db.execute("UPDATE incidents SET title='=HYPERLINK(evil)' WHERE id=?", (iid,))
    r = env.client.get("/api/incident-list/export.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    body = r.text
    assert "'=HYPERLINK" in body and f"\n{iid}," in body


def test_service_map_from_demo_logs(env):
    inject(env, "connection_pool")
    detect_incidents(env.ctx)
    pay = env.ctx.db.one("SELECT * FROM incidents WHERE service='payment-service' ORDER BY id LIMIT 1")
    assert pay, "demo scenario should open a payment-service incident"
    m = env.client.get(f"/api/incidents/{pay['id']}/map").json()
    nodes = {n["id"]: n for n in m["nodes"]}
    assert nodes["payment-service"]["status"] == "incident"
    edges = {(e["from"], e["to"]) for e in m["edges"]}
    assert ("api-gateway", "payment-service") in edges
    assert ("order-service", "payment-service") in edges
    assert m["inferred"] and nodes["api-gateway"]["status"] == "failing" and nodes["api-gateway"]["layer"] == -1
    assert nodes["payment-service"]["change"] and nodes["payment-service"]["change"]["version"] in ("v2.14.0", "2.14.0")
    # configured dependencies add healthy services and are kept
    set_settings(env, deps_text="payment-service -> payments-db\n# comment\nweb -> api-gateway")
    m = env.client.get(f"/api/incidents/{pay['id']}/map").json()
    nodes = {n["id"]: n for n in m["nodes"]}
    assert nodes["payments-db"]["status"] == "healthy" and nodes["payments-db"]["layer"] == 1
    assert nodes["web"]["layer"] == -2
    assert env.client.put("/api/settings/incidents", json={"deps_text": "a b c"}).status_code == 400


def test_similar_incidents(env):
    a = new_incident(env, msg="[svc] db timeout {i}", svc="svc")
    env.client.patch(f"/api/incidents/{a}", json={"status": "resolved", "resolution_notes": "Raised the pool size"})
    b = new_incident(env, msg="[svc] disk full {i}", svc="svc")
    sim = env.client.get(f"/api/incidents/{b}/similar").json()
    assert sim and sim[0]["id"] == a and sim[0]["notes"] == "Raised the pool size"


def test_meta(env):
    m = env.client.get("/api/incident-meta").json()
    assert m["owners"]["users"][0]["name"] == "admin" and m["targets"]["CRITICAL"] == 60 and "counts" in m
