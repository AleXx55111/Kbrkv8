import gzip
import sqlite3

import httpx
import pytest

from app import redact
from app.services import governance as gov
from conftest import make_user


@pytest.mark.parametrize("text,expect", [
    ("call me on +91 98765 43210 today", "[REDACTED_PHONE]"),
    ("mobile 9876543210", "[REDACTED_PHONE]"),
    ("aadhaar 2341 2341 2346", "[REDACTED_AADHAAR]"),
    ("pan ABCPE1234F", "[REDACTED_PAN]"),
    ("iban GB82 WEST 1234 5698 7654 32", "[REDACTED_IBAN]"),
    ("pay to asha.k@okhdfcbank", "[REDACTED_UPI]"),
    ("token ghp_" + "a" * 36, "[REDACTED_GITHUB_TOKEN]"),
    ("DefaultEndpointsProtocol=https;AccountName=x;AccountKey=" + "A" * 40 + "==", "AccountKey=[REDACTED_SECRET]"),
    ("postgres://app:S3cretPass@db.internal:5432/x", "postgres://app:[REDACTED_SECRET]@db.internal"),
    ("card 4111 1111 1111 1111", "[REDACTED_CARD]"),
    ("paid 4111 1111 1111 1111 from x", "paid [REDACTED_CARD] from x"),
    ("headers: Authorization: Basic YWRtaW46cGFzc3dvcmQ= Accept: */*", "Authorization: Basic [REDACTED_SECRET] Accept"),
    ('{"Authorization": "Token 9f8e7d6c5b4a3f2e1d0c"}', '"Authorization": "[REDACTED_SECRET]"'),
    ("Cookie: sessionid=9f8e7d6c5b4a; csrftoken=abcDEF123456 User-Agent: curl/8.0", "Cookie: [REDACTED_SECRET] User-Agent: curl/8.0"),
    ("Set-Cookie: session=Zx81kLmn02Qp; Path=/; HttpOnly", "Set-Cookie: [REDACTED_SECRET]"),
    ("Cookie: sessionid=9f8e7d6c5b4a; theme=dark status=500 path=/api/x card 4111 1111 1111 1111",
     "Cookie: [REDACTED_SECRET] status=500 path=/api/x card [REDACTED_CARD]"),
    ('{"cookie": "a=1; myapp_auth=zz99yy88xx77", "x": 1}', '"cookie": "[REDACTED_SECRET]", "x": 1'),
    ("GET /cb?access_token=abc123def456ghi&refresh_token=zzz999yyy888&state=xyz", "access_token=[REDACTED_SECRET]&refresh_token=[REDACTED_SECRET]&state=xyz"),
    ('{"session_id": "a8f7e6d5c4b3"}', '"session_id": "[REDACTED_SECRET]"'),
    ("laravel_session=eyJpdiI6IkF8aGh2 JSESSIONID=1A2B3C4D5E6F7A8B", "laravel_session=[REDACTED_SECRET] JSESSIONID=[REDACTED_SECRET]"),
])
def test_new_pii_rules(text, expect):
    assert expect in redact.redact(text)


@pytest.mark.parametrize("text", [
    "aadhaar-like 2341 2341 2345",          # fails Verhoeff
    "took 30000ms after 3 retries",
    "npm install react@latest and actions/checkout@v4",
    "request id 1234567890123",            # not Luhn
    "user root@localhost logged in",
    "connect to 10.0.3.7 port 5432",       # IPs are kept by default
    "Basic settings saved; basic auth failed for user bob",
    "authorization failed: user=bob",
    "Authorization: insufficient_scope for /x",
    "session: 42 users online, sid=ORCL",
    "Cookie consent banner shown; cookie: invalid",
    "user_session_count=12345678",
])


def test_no_false_alarms(text):
    assert redact.redact(text) == text


def test_ipv6_masked_when_ip_is_on():
    redact.configure({"categories": {"IP": True}})
    try:
        out = redact.redact("client=2401:4900:1c2a:8e1::17 via [2001:db8::1]:8080, ::ffff:192.168.1.10, fe80::1%eth0, 10.0.3.12")
        assert out == "client=[REDACTED_IP] via [[REDACTED_IP]]:8080, [REDACTED_IP], [REDACTED_IP], [REDACTED_IP]"
        keep = "at 10:02:11, mac 00:1a:2b:3c:4d:5e, std::vector, Foo :: bar, dead:beef:cafe"
        assert redact.redact(keep) == keep
    finally:
        redact.configure(None)


def test_masking_stays_fast_on_big_lines():
    import time
    line = ("x" * 50 + " Cookie: a=" + "b" * 200 + " session_" * 50 + " 1:2:3:4 ") * 2000
    t = time.perf_counter()
    redact.redact(line)
    assert time.perf_counter() - t < 3


def test_ai_boundary_and_settings(env):
    s = env.client.get("/api/settings/privacy").json()
    assert s["settings"]["categories"]["PHONE"] is True and any(c["key"] == "IP" for c in s["catalog"])
    bad = env.client.put("/api/settings/privacy", json={"custom": [{"name": "emp", "pattern": "(unclosed"}]})
    assert bad.status_code == 400
    assert env.client.put("/api/settings/privacy", json={"custom": [{"name": "x", "pattern": "a*"}]}).status_code == 400
    ok = env.client.put("/api/settings/privacy", json={"categories": {"PHONE": False}, "ai_extra": ["IP"],
                                                       "custom": [{"name": "emp id", "pattern": r"EMP-\d{5}"}], "ai_images": False}).json()
    assert ok["settings"]["ai_extra"] == ["IP"]
    assert redact.redact("EMP-12345 at 10.0.0.1 on 9876543210") == "[REDACTED_EMP_ID] at 10.0.0.1 on 9876543210"
    assert redact.redact_for_ai("EMP-12345 at 10.0.0.1") == "[REDACTED_EMP_ID] at [REDACTED_IP]"
    pv = env.client.post("/api/settings/privacy/preview", json={"text": "mail a@b.com from 10.1.1.1"}).json()
    assert pv["stored"] == "mail [REDACTED_EMAIL] from 10.1.1.1" and pv["ai"].endswith("[REDACTED_IP]")
    # every real model call goes through the AI boundary
    from app.llm.base import LLMResponse
    from app.llm.metering import Metered
    seen = {}

    class Real:
        name, model, is_real = "fake", "m", True

        def complete(self, system, messages, tools=None, max_tokens=10, temperature=0):
            seen["system"], seen["messages"] = system, messages
            return LLMResponse(text="ok")
    Metered(Real(), env.ctx.db, "t").complete("db at 10.2.2.2", [{"role": "user", "content": "EMP-00001 here", "images": [{"data": b"x", "media_type": "image/png"}]},
                                                                {"role": "tool", "results": [{"id": "1", "content": "ip 10.9.9.9"}]}])
    assert seen["system"] == "db at [REDACTED_IP]" and seen["messages"][0]["content"].startswith("[REDACTED_EMP_ID] here")
    assert "images" not in seen["messages"][0] and "switched off" in seen["messages"][0]["content"]
    assert seen["messages"][1]["results"][0]["content"] == "ip [REDACTED_IP]"
    viewer = make_user(env, "privviewer", "viewer")
    assert env.client.get("/api/settings/privacy", headers=viewer).status_code == 403


def test_backups(env, monkeypatch):
    env.ctx.db.execute("INSERT INTO audit(ts,actor,action) VALUES('2026-01-01T00:00:00.000000Z','t','x')")
    calls = []
    monkeypatch.setattr(gov, "_transport", httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(201)))
    monkeypatch.setenv("LOGFIX_BACKUP_AZURE_SAS_URL", "https://acct.blob.core.windows.net/backups?sv=2024&sig=abc")
    monkeypatch.setenv("LOGFIX_BACKUP_KEEP", "2")
    info = env.client.post("/api/system/backups").json()
    assert info["offsite"] == "uploaded" and calls[0].url.path == f"/backups/{info['name']}" and calls[0].headers["x-ms-blob-type"] == "BlockBlob"
    data = env.client.get(f"/api/system/backups/{info['name']}").content
    raw = gzip.decompress(data)
    p = env.ctx.settings.data_dir / "restore-test.db"
    p.write_bytes(raw)
    assert sqlite3.connect(p).execute("SELECT COUNT(*) FROM audit WHERE actor='t'").fetchone()[0] == 1
    assert env.client.get("/api/system/backups/..%2Fsecret.key").status_code == 404
    import time
    for _ in range(2):
        time.sleep(1.05)
        env.client.post("/api/system/backups")
    assert len(env.client.get("/api/system/backups").json()["backups"]) == 2      # pruned to LOGFIX_BACKUP_KEEP
    # automatic: not again within the interval
    assert gov.maybe_backup(env.ctx) is None


def test_retention(env):
    from app.db import now_iso
    sid = env.client.post("/api/chat/sessions").json()["id"]
    env.ctx.db.execute("UPDATE chat_sessions SET updated_at='2020-01-01T00:00:00.000000Z', created_at='2020-01-01T00:00:00.000000Z' WHERE id=?", (sid,))
    env.ctx.db.execute("INSERT INTO chat_messages(session_id,role,content,created_at) VALUES(?,?,?,?)", (sid, "user", "old", now_iso()))
    assert env.client.put("/api/settings/retention", json={"chats_days": 30, "ci_failures_days": 30, "audit_days": 10,
                                                            "closed_incidents_days": 0, "llm_usage_days": 0}).status_code == 400
    env.client.put("/api/settings/retention", json={"chats_days": 30, "ci_failures_days": 30, "audit_days": 365,
                                                     "closed_incidents_days": 0, "llm_usage_days": 0})
    out = env.client.post("/api/settings/retention/run").json()
    assert out["chats"] == 1 and env.ctx.db.one("SELECT COUNT(*) AS n FROM chat_messages WHERE session_id=?", (sid,))["n"] == 0


def test_security_checklist_and_audit_export(env):
    r = env.client.get("/api/system/security").json()
    keys = {i["key"]: i for i in r["items"]}
    assert keys["secret_key"]["status"] == "bad" and keys["secret_key"]["fix"]
    assert keys["sso"]["status"] == "warn" and r["total"] == len(r["items"])
    env.ctx.db.audit("=cmd|' /C calc'!A0", "x.test")
    csv_text = env.client.get("/api/audit/export.csv?days=30").text
    assert csv_text.startswith("time_utc,who,action") and "'=cmd" in csv_text


def test_production_mode_requires_secrets(tmp_path):
    from app.config import Settings
    from app.main import create_app
    with pytest.raises(RuntimeError) as e:
        create_app(Settings(data_dir=tmp_path, env="production", disable_scheduler=True, admin_password="AdminPass123"))
    assert "LOGFIX_SECRET_KEY" in str(e.value) and "LOGFIX_JWT_SECRET" in str(e.value)


def test_hsts_header(env):
    r = env.client.get("/api/health", headers={"X-Forwarded-Proto": "https"})
    assert r.headers.get("strict-transport-security", "").startswith("max-age=")


def test_security_headers_for_scanners(env):
    api = env.client.get("/api/health")
    assert api.headers["cache-control"] == "no-store" and api.headers["content-security-policy"].startswith("default-src 'none'")
    assert api.headers["cross-origin-opener-policy"] == "same-origin" and api.headers["x-frame-options"] == "DENY"
    docs = env.client.get("/api/docs")                  # Swagger page keeps working (no JSON policy on HTML)
    assert docs.status_code == 200 and "https://cdn.jsdelivr.net" in docs.headers["content-security-policy"]
