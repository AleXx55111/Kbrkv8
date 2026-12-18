from datetime import timedelta

from app.db import to_iso, utcnow
from app.services import risk
from app.services.detection import detect_incidents
from conftest import make_user
from tests.test_detection import add_logs


def kri(d, kid):
    return next(k for k in d["kris"] if k["id"] == kid)


def make(env, msg, svc="svc", sev="HIGH"):
    add_logs(env, 3, sev=sev, msg=msg, svc=svc)
    return detect_incidents(env.ctx)[0]


def test_empty_system_shows_no_data_instead_of_fake_numbers(env):
    d = env.client.get("/api/risk/dashboard").json()
    assert kri(d, "open_critical")["status"] == "ok" and kri(d, "first_look")["status"] == "nodata"
    assert d["totals"] == {"new": 0, "new_previous": 0, "resolved": 0, "open": 0}
    assert len(d["trend"]["buckets"]) == 30 and len(d["ageing"]) == 3


def test_critical_incident_turns_dashboard_red_and_service_red(env):
    make(env, "[pay] panic {i}", svc="pay", sev="CRITICAL")
    make(env, "[web] slow {i}", svc="web")
    d = env.client.get("/api/risk/dashboard").json()
    assert d["overall"] == "red" and kri(d, "open_critical")["value"] == 1 and kri(d, "open_critical")["status"] == "breach"
    assert kri(d, "open_high")["value"] == 1 and kri(d, "open_high")["status"] == "ok"
    svc = {s["service"]: s for s in d["services"]}
    assert svc["pay"]["rag"] == "red" and svc["web"]["rag"] == "amber" and d["services"][0]["service"] == "pay"
    assert d["trend"]["buckets"][-1]["critical"] == 1 and d["trend"]["buckets"][-1]["high"] == 1


def test_time_to_look_resolve_repeat_and_aged(env):
    a = make(env, "[svc] db timeout {i}")
    db = env.ctx.db
    now = utcnow()
    db.execute("UPDATE incidents SET created_at=?, seen=1, seen_by='admin', seen_at=?, status='resolved', resolved_at=? WHERE id=?",
               (to_iso(now - timedelta(hours=50)), to_iso(now - timedelta(hours=49)), to_iso(now - timedelta(hours=2)), a))
    db.execute("INSERT INTO incidents(title,status,severity,fingerprint,service,first_seen,last_seen,event_count,created_at,updated_at) "
               "SELECT title,'open',severity,fingerprint,service,first_seen,last_seen,3,?,? FROM incidents WHERE id=?",
               (to_iso(now - timedelta(days=9)), to_iso(now), a))
    d = env.client.get("/api/risk/dashboard?days=30").json()
    assert kri(d, "first_look")["value"] == 60.0 and kri(d, "first_look")["status"] == "breach"      # target 30 min
    assert kri(d, "resolve")["value"] == 48.0 and kri(d, "resolve")["status"] == "breach"            # target 24 h
    assert kri(d, "repeat")["value"] == 50.0 and kri(d, "aged")["value"] == 1 and kri(d, "aged")["status"] == "breach"
    assert [x["n"] for x in d["ageing"]] == [0, 0, 1]


def test_trashed_incidents_are_left_out_and_rule_seen_does_not_count(env):
    a = make(env, "[svc] db timeout {i}", sev="CRITICAL")
    env.ctx.db.execute("UPDATE incidents SET seen=1, seen_by='rule:noise', seen_at=created_at WHERE id=?", (a,))
    assert kri(env.client.get("/api/risk/dashboard").json(), "first_look")["status"] == "nodata"
    env.client.post("/api/inbox/actions", json={"ids": [a], "action": "trash"})
    d = env.client.get("/api/risk/dashboard").json()
    assert kri(d, "open_critical")["value"] == 0 and d["totals"]["new"] == 0 and d["services"] == []


def test_targets_admin_only_validated_and_change_the_grade(env):
    make(env, "[pay] panic {i}", svc="pay", sev="CRITICAL")
    viewer = make_user(env, "riskviewer", "viewer")
    assert env.client.get("/api/risk/dashboard", headers=viewer).status_code == 200
    assert env.client.put("/api/risk/targets", json={"open_critical_max": 5}, headers=viewer).status_code == 403
    assert env.client.put("/api/risk/targets", json={"repeat_pct_max": 500}).status_code == 400
    assert env.client.put("/api/risk/targets", json={"open_critical_max": 2}).json()["open_critical_max"] == 2
    assert kri(env.client.get("/api/risk/dashboard").json(), "open_critical")["status"] == "ok"
    assert env.client.put("/api/risk/targets", json={"reset": True}).json() == risk.DEFAULT_TARGETS


def test_weekly_buckets_and_pdf(env):
    make(env, "[pay] panic {i}", svc="pay", sev="CRITICAL")
    d = env.client.get("/api/risk/dashboard?days=90").json()
    assert d["trend"]["step_days"] == 7 and len(d["trend"]["buckets"]) == 13 and sum(b["critical"] for b in d["trend"]["buckets"]) == 1
    pdf = env.client.get("/api/risk/report.pdf?days=30")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert "OUTSIDE TARGET" in risk.report_markdown(d) and env.client.get("/api/risk/dashboard", headers={"Authorization": ""}).status_code == 401
