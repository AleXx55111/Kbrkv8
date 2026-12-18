import json

import httpx
import pytest

from app.llm.azure_openai import AzureOpenAIProvider, explain, normalize_endpoint
from app.llm.base import LLMError

OK = {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 1}}


@pytest.mark.parametrize("raw,base,mode,dep,ver", [
    ("https://res.openai.azure.com/", "https://res.openai.azure.com", None, None, None),
    ("https://res.services.ai.azure.com/api/projects/proj1", "https://res.services.ai.azure.com", None, None, None),
    ("https://res.openai.azure.com/openai/v1/", "https://res.openai.azure.com", "v1", None, None),
    ("https://res.services.ai.azure.com/models", "https://res.services.ai.azure.com", "v1", None, None),
    ("https://res.cognitiveservices.azure.com/openai/deployments/gpt-4o-prod/chat/completions?api-version=2025-01-01-preview",
     "https://res.cognitiveservices.azure.com", "classic", "gpt-4o-prod", "2025-01-01-preview"),
])
def test_normalize_endpoint(raw, base, mode, dep, ver):
    n = normalize_endpoint(raw)
    assert (n["base"], n["mode"], n["deployment"], n["api_version"]) == (base, mode, dep, ver)


def test_normalize_rejects_http():
    with pytest.raises(LLMError):
        normalize_endpoint("http://res.openai.azure.com")


def test_v1_request_shape():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json=OK)
    p = AzureOpenAIProvider("https://res.services.ai.azure.com/api/projects/p", "my-gpt", "v1", "k", transport=httpx.MockTransport(h))
    assert p.complete("s", [{"role": "user", "content": "hi"}]).text == "OK"
    r = seen[0]
    assert str(r.url) == "https://res.services.ai.azure.com/openai/v1/chat/completions"
    assert json.loads(r.content)["model"] == "my-gpt" and r.headers["api-key"] == "k"


def test_full_url_supplies_deployment_and_version():
    seen = []
    p = AzureOpenAIProvider("https://res.openai.azure.com/openai/deployments/dep1/chat/completions?api-version=2024-10-21", "", "v1", "k",
                            transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200, json=OK)))
    p.complete("s", [{"role": "user", "content": "hi"}])
    assert seen[0].url.path == "/openai/deployments/dep1/chat/completions" and seen[0].url.params["api-version"] == "2024-10-21"
    assert "model" not in json.loads(seen[0].content)


def test_falls_back_to_the_other_api_shape_on_plain_404():
    paths = []

    def h(req):
        paths.append(req.url.path)
        if "/openai/v1/" in req.url.path:
            return httpx.Response(404, json={"error": {"code": "404", "message": "Resource not found"}})
        return httpx.Response(200, json=OK)
    p = AzureOpenAIProvider("https://res.openai.azure.com", "dep", "v1", "k", transport=httpx.MockTransport(h))
    assert p.complete("s", [{"role": "user", "content": "x"}]).text == "OK"
    assert paths == ["/openai/v1/chat/completions", "/openai/deployments/dep/chat/completions"]
    p.complete("s", [{"role": "user", "content": "x"}])
    assert paths[-1] == "/openai/deployments/dep/chat/completions"          # remembers what worked


def test_deployment_not_found_explains_and_does_not_flip():
    paths = []

    def h(req):
        paths.append(req.url.path)
        return httpx.Response(404, json={"error": {"code": "DeploymentNotFound", "message": "The API deployment for this resource does not exist."}})
    p = AzureOpenAIProvider("https://res.openai.azure.com", "wrong-name", "v1", "k", transport=httpx.MockTransport(h))
    with pytest.raises(LLMError) as e:
        p.complete("s", [{"role": "user", "content": "x"}])
    assert len(paths) == 1 and "the name you chose, not the model name" in e.value.message


@pytest.mark.parametrize("status,text,needle", [
    (403, "Key based authentication is disabled for this resource.", "API keys are switched off"),
    (403, "Public access is disabled. Please configure private endpoint.", "private network"),
    (401, "Access denied due to invalid subscription key or wrong API endpoint.", "KEY 1"),
    (400, "The chatCompletion operation does not work with the specified model, text-embedding-3-small.", "not a chat model"),
    (404, "Resource not found", "Foundry project URL"),
])
def test_explain(status, text, needle):
    assert needle in explain(status, text)


def test_auth_error_message_includes_hint():
    p = AzureOpenAIProvider("https://res.openai.azure.com", "dep", "v1", "k",
                            transport=httpx.MockTransport(lambda r: httpx.Response(403, text="Key based authentication is disabled for this resource.")))
    with pytest.raises(LLMError) as e:
        p.complete("s", [{"role": "user", "content": "x"}])
    assert e.value.kind == "auth" and "What to do:" in e.value.message and "/openai/v1/chat/completions" in e.value.message
