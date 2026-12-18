from app.llm.base import LLMError, LLMProvider, LLMResponse
from app.services import usage
from conftest import inject, make_user


class Fake(LLMProvider):
    name, model = "bedrock", "us.amazon.nova-pro-v1:0"

    def __init__(self, fail=False):
        self.fail = fail

    def complete(self, system, messages, tools=None, max_tokens=2048, temperature=0.2):
        if self.fail:
            raise LLMError("throttle", "slow down")
        return LLMResponse(text='{"ok": true}', usage={"input": 1_000_000, "output": 500_000})


def test_calls_are_recorded_with_feature_and_cost(env):
    env.ctx.llm.override = Fake()
    env.ctx.llm.for_feature("chat_agent").complete("s", [{"role": "user", "content": "x"}])
    env.ctx.llm.for_feature("recommender", incident_id=7).complete("s", [{"role": "user", "content": "x"}])
    u = env.client.get("/api/system/usage?days=7").json()
    assert u["total"]["calls"] == 2 and u["total"]["input_tokens"] == 2_000_000
    assert abs(u["total"]["cost"] - 2 * (0.80 + 1.60)) < 1e-6            # nova-pro: $0.80 in, $3.20 out per 1M
    assert {f["tag"] for f in u["by_feature"]} == {"chat_agent", "recommender"}
    assert u["by_day"][-1]["calls"] == 2 and len(u["by_day"]) == 7
    assert u["top_incidents"][0]["incident_id"] == 7 and u["by_model"][0]["price"]["input"] == 0.80


def test_failures_recorded_and_mock_is_not(env):
    env.ctx.llm.for_feature("chat_agent").complete("s", [{"role": "user", "content": "hello"}])   # heuristic provider
    assert env.ctx.db.one("SELECT COUNT(*) AS n FROM llm_usage")["n"] == 0
    env.ctx.llm.override = Fake(fail=True)
    for _ in range(3):
        try:
            env.ctx.llm.for_feature("chat_agent").complete("s", [{"role": "user", "content": "x"}])
        except LLMError:
            pass
    row = env.ctx.db.one("SELECT COUNT(*) AS n, SUM(ok) AS ok, MAX(error_kind) AS k FROM llm_usage")
    assert row["n"] == 3 and row["ok"] == 0 and row["k"] == "throttle"
    h = env.client.get("/api/system/health").json()
    model = next(c for c in h["checks"] if c["id"] == "model")
    assert model["status"] == "fail" and h["status"] == "fail"


def test_unpriced_model_and_price_matching():
    prices = usage.DEFAULT_PRICES
    assert usage.price_for("my-gpt-4o-mini-deploy", prices)["match"] == "gpt-4o-mini"   # longest match wins
    assert usage.cost("some-unknown-model", 10, 10, prices) is None


def test_usage_settings_admin_only_and_validated(env):
    viewer = make_user(env, "vee", "viewer")
    assert env.client.put("/api/system/usage/settings", json={"daily_budget_usd": 5}, headers=viewer).status_code == 403
    assert env.client.put("/api/system/usage/settings", json={"prices": [{"match": "x", "input": "abc", "output": 1}]}).status_code == 400
    r = env.client.put("/api/system/usage/settings", json={"daily_budget_usd": 1, "prices": [{"match": "Nova-Pro", "input": 10, "output": 10}]}).json()
    assert r["daily_budget_usd"] == 1 and r["prices"] == [{"match": "nova-pro", "input": 10.0, "output": 10.0}]
    env.ctx.llm.override = Fake()
    env.ctx.llm.for_feature("chat_agent").complete("s", [{"role": "user", "content": "x"}])
    h = env.client.get("/api/system/health").json()
    budget = next(c for c in h["checks"] if c["id"] == "budget")
    assert budget["status"] == "fail" and "$15.00" in budget["detail"]            # 1M*10 + 0.5M*10 = $15 > $1
    assert env.client.put("/api/system/usage/settings", json={"reset_prices": True}).json()["custom_prices"] is False


def test_health_reports_sources_and_storage(env):
    sid, _ = inject(env)
    env.ctx.db.execute("UPDATE sources SET last_status='error', last_error='AccessDenied' WHERE id=?", (sid,))
    h = env.client.get("/api/system/health").json()
    ids = {c["id"] for c in h["checks"]}
    assert {"scheduler", "sources", "model", "agents", "notifications", "inbox", "storage", "budget"} <= ids
    src = next(c for c in h["checks"] if c["id"] == "sources")
    assert src["status"] == "fail" and h["sources"][0]["detail"] == "AccessDenied"
    assert h["app"]["uptime_seconds"] >= 0 and next(c for c in h["checks"] if c["id"] == "storage")["db_mb"] >= 0
    assert env.client.get("/api/system/health", headers={"Authorization": ""}).status_code == 401
