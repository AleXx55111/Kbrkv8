import json

from app.services.detection import detect_incidents
from conftest import make_user
from tests.test_detection import add_logs


def new_incident(env, msg="[svc] db timeout after {i}ms", svc="svc", n=3):
    add_logs(env, n, msg=msg, svc=svc)
    ids = detect_incidents(env.ctx)
    return ids[0] if ids else None


def act(env, ids, action, **kw):
    return env.client.post("/api/inbox/actions", json={"ids": ids, "action": action, **kw})


def view(env, v="inbox", **params):
    return env.client.get("/api/inbox", params={"view": v, **params}).json()


def test_seen_archive_and_new_events_bring_it_back(env):
    iid = new_incident(env)
    r = view(env)
    assert r["total"] == 1 and r["items"][0]["seen"] == 0 and r["counts"]["inbox_unseen"] == 1
    assert act(env, [iid], "seen").json()["counts"]["unseen"] == 0
    assert view(env)["items"][0]["seen_by"] == "admin"
    act(env, [iid], "archive")
    assert view(env)["total"] == 0 and view(env, "archived")["total"] == 1
    detect_incidents(env.ctx)                                  # same logs again: stays archived
    assert view(env, "archived")["total"] == 1
    add_logs(env, 1)                                           # a NEW event: back to the inbox, unseen
    assert detect_incidents(env.ctx) == []
    r = view(env)
    assert r["total"] == 1 and r["items"][0]["seen"] == 0 and view(env, "archived")["total"] == 0


def test_trash_hides_everywhere_and_old_logs_do_not_recreate(env):
    iid = new_incident(env)
    act(env, [iid], "trash")
    assert view(env)["total"] == 0 and view(env, "trash")["total"] == 1
    assert env.client.get("/api/incidents").json() == []
    assert env.client.get("/api/overview").json()["total_incidents"] == 0
    assert detect_incidents(env.ctx) == []                      # the same old logs must not bring it back
    assert env.ctx.db.one("SELECT COUNT(*) AS n FROM incidents")["n"] == 1
    add_logs(env, 1)
    assert detect_incidents(env.ctx) == []                      # one new event is below the threshold
    add_logs(env, 2)
    new = detect_incidents(env.ctx)                             # enough NEW events: a fresh incident
    assert len(new) == 1 and new[0] != iid
    act(env, [iid], "restore")
    assert view(env, "trash")["total"] == 0


def test_permanent_delete_is_admin_only_and_two_step(env):
    iid = new_incident(env)
    analyst = make_user(env, "ana", "analyst")
    assert act(env, [iid], "delete").json()["changed"] == 0     # not in trash yet: refused
    act(env, [iid], "trash")
    assert env.client.post("/api/inbox/actions", json={"ids": [iid], "action": "delete"}, headers=analyst).status_code == 403
    assert env.client.post("/api/inbox/trash/empty", headers=analyst).status_code == 403
    assert env.client.post("/api/inbox/trash/empty").json()["changed"] == 1
    assert env.ctx.db.one("SELECT COUNT(*) AS n FROM incidents")["n"] == 0
    assert detect_incidents(env.ctx) == []                      # still not recreated from old logs
    assert env.ctx.db.one("SELECT COUNT(*) AS n FROM audit WHERE action='inbox.delete'")["n"] == 1


def test_mute_blocks_new_incidents_and_stays_visible(env):
    iid = new_incident(env)
    r = act(env, [iid], "mute", mute_hours=2, reason="known issue")
    assert r.json()["counts"]["muted"] == 1 and view(env, "archived")["total"] == 1
    act(env, [iid], "trash")
    add_logs(env, 5)
    assert detect_incidents(env.ctx) == []
    m = env.client.get("/api/inbox/mutes").json()[0]
    assert m["active"] and m["last_count"] >= 5 and m["reason"] == "known issue"
    env.client.delete(f"/api/inbox/mutes/{m['id']}")
    add_logs(env, 3)
    assert len(detect_incidents(env.ctx)) == 1                  # unmuted: incidents come back


def test_expired_mute_is_ignored(env):
    iid = new_incident(env)
    act(env, [iid], "mute", mute_hours=1)
    env.ctx.db.execute("UPDATE mute_rules SET until='2000-01-01T00:00:00.000000Z'")
    assert env.client.get("/api/inbox/mutes").json()[0]["active"] is False
    act(env, [iid], "trash")
    add_logs(env, 3)
    assert len(detect_incidents(env.ctx)) == 1


def test_boxes_move_and_delete_box_returns_incidents_to_inbox(env):
    iid = new_incident(env)
    box = env.client.post("/api/inbox/boxes", json={"name": "Payments", "color": "#0f6cbd"}).json()
    assert env.client.post("/api/inbox/boxes", json={"name": "payments"}).status_code == 400
    assert act(env, [iid], "move", box_id=999).status_code == 400
    act(env, [iid], "move", box_id=box["id"])
    r = view(env, f"box:{box['id']}")
    assert r["total"] == 1 and view(env)["total"] == 0 and r["counts"]["boxes"][str(box["id"])]["total"] == 1
    act(env, [iid], "move", box_id=None)                        # drag back to the inbox
    assert view(env)["total"] == 1
    act(env, [iid], "move", box_id=box["id"])
    assert env.client.delete(f"/api/inbox/boxes/{box['id']}").json()["moved_to_inbox"] == 1
    assert view(env)["total"] == 1


def test_rules_route_new_incidents_and_archive_rule_skips_pipeline(env):
    box = env.client.post("/api/inbox/boxes", json={"name": "Billing"}).json()
    assert env.client.post("/api/inbox/rules", json={"name": "empty", "match": {}, "action": {"box_id": box["id"]}}).status_code == 400
    assert env.client.post("/api/inbox/rules", json={"name": "noact", "match": {"service": "billing"}, "action": {}}).status_code == 400
    env.client.post("/api/inbox/rules", json={"name": "billing box", "match": {"service": "billing"}, "action": {"box_id": box["id"]}})
    env.client.post("/api/inbox/rules", json={"name": "noise", "match": {"title_contains": "cache miss"}, "action": {"archive": True, "mark_seen": True}})
    a = new_incident(env, msg="[billing] invoice failed {i}", svc="billing")
    assert a and env.ctx.db.one("SELECT box_id FROM incidents WHERE id=?", (a,))["box_id"] == box["id"]
    add_logs(env, 3, msg="[svc] cache miss for key {i}")
    assert detect_incidents(env.ctx) == []                      # archived on arrival: not returned for analysis
    row = env.ctx.db.one("SELECT inbox_state, seen FROM incidents WHERE title LIKE '%cache miss%'")
    assert row["inbox_state"] == "archived" and row["seen"] == 1
    rules = env.client.get("/api/inbox/rules").json()
    assert [r["hits"] for r in rules] == [1, 1]


def test_apply_rule_to_existing_and_viewer_is_read_only(env):
    iid = new_incident(env, msg="[billing] invoice failed {i}", svc="billing")
    box = env.client.post("/api/inbox/boxes", json={"name": "Billing"}).json()
    rule = env.client.post("/api/inbox/rules", json={"name": "b", "match": {"service": "billing", "severity_min": "MEDIUM"},
                                                     "action": {"box_id": box["id"]}}).json()
    assert env.client.post(f"/api/inbox/rules/{rule['id']}/apply").json()["matched"] == 1
    assert view(env, f"box:{box['id']}")["total"] == 1
    viewer = make_user(env, "vic", "viewer")
    assert env.client.get("/api/inbox", headers=viewer).status_code == 200
    assert env.client.post("/api/inbox/actions", json={"ids": [iid], "action": "seen"}, headers=viewer).status_code == 403
    assert env.client.post("/api/inbox/boxes", json={"name": "x"}, headers=viewer).status_code == 403
    assert act(env, [iid], "explode").status_code == 400


def test_resolved_incident_is_not_reopened_by_the_same_old_logs(env):
    iid = new_incident(env)
    env.client.patch(f"/api/incidents/{iid}", json={"status": "resolved"})
    assert detect_incidents(env.ctx) == []
    assert env.ctx.db.one("SELECT status FROM incidents WHERE id=?", (iid,))["status"] == "resolved"
