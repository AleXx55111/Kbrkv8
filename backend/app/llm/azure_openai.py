"""Azure OpenAI chat-completions provider with tool calling (API key or Managed Identity)."""
from __future__ import annotations

import base64
import json
import re
import time
from urllib.parse import parse_qs, urlparse

import httpx

from .base import LLMError, LLMProvider, LLMResponse, ToolCall, ToolSpec


def to_openai_messages(system: str, messages: list[dict]) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": system}]
    for m in messages:
        if m["role"] == "user":
            if m.get("images"):
                parts = [{"type": "text", "text": m["content"] or "(empty)"}]
                for im in m["images"]:
                    parts.append({"type": "image_url", "image_url": {"url": f"data:{im['media_type']};base64,{base64.b64encode(im['data']).decode()}"}})
                out.append({"role": "user", "content": parts})
            else:
                out.append({"role": "user", "content": m["content"]})
        elif m["role"] == "assistant":
            msg: dict = {"role": "assistant", "content": m.get("content") or None}
            if m.get("tool_calls"):
                msg["tool_calls"] = [
                    {"id": tc["id"], "type": "function", "function": {"name": tc["name"], "arguments": json.dumps(tc["args"])}}
                    for tc in m["tool_calls"]
                ]
            out.append(msg)
        elif m["role"] == "tool":
            for r in m["results"]:
                out.append({"role": "tool", "tool_call_id": r["id"], "content": r["content"]})
    return out


def parse_openai_response(data: dict) -> LLMResponse:
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message", {})
    calls = []
    for tc in msg.get("tool_calls") or []:
        try:
            args = json.loads(tc["function"].get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        calls.append(ToolCall(id=tc["id"], name=tc["function"]["name"], args=args))
    u = data.get("usage", {})
    return LLMResponse(
        text=msg.get("content") or "",
        tool_calls=calls,
        usage={"input": u.get("prompt_tokens", 0), "output": u.get("completion_tokens", 0)},
        stop_reason=choice.get("finish_reason", ""),
    )


def parse_openai_stream(lines, on_text=None) -> LLMResponse:
    """Consume an SSE stream of chat.completion.chunk lines."""
    text, calls, usage, finish = [], {}, {}, ""
    for line in lines:
        if not line or not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            d = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if d.get("usage"):
            usage = {"input": d["usage"].get("prompt_tokens", 0), "output": d["usage"].get("completion_tokens", 0)}
        ch = (d.get("choices") or [{}])[0]
        delta = ch.get("delta") or {}
        if delta.get("content"):
            text.append(delta["content"])
            if on_text:
                on_text(delta["content"])
        for tc in delta.get("tool_calls") or []:
            slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
            if tc.get("id"):
                slot["id"] = tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                slot["name"] = fn["name"]
            slot["args"] += fn.get("arguments") or ""
        if ch.get("finish_reason"):
            finish = ch["finish_reason"]
    out = []
    for i in sorted(calls):
        c = calls[i]
        try:
            args = json.loads(c["args"] or "{}")
        except json.JSONDecodeError:
            args = {}
        out.append(ToolCall(id=c["id"] or f"call-{i}", name=c["name"], args=args))
    return LLMResponse(text="".join(text), tool_calls=out, usage=usage, stop_reason=finish)


def normalize_endpoint(raw: str) -> dict:
    """Accept whatever people paste from the Azure portal and return the resource base URL.

    Works with: https://x.openai.azure.com/ , https://x.cognitiveservices.azure.com/ ,
    https://x.services.ai.azure.com/api/projects/p (Foundry project URL), .../openai/v1/ , .../models ,
    and a full ".../openai/deployments/NAME/chat/completions?api-version=V" URL (deployment and version are taken from it)."""
    raw = (raw or "").strip()
    u = urlparse(raw)
    if u.scheme != "https" or not u.hostname:
        raise LLMError("config", "The Azure OpenAI endpoint must start with https:// (copy it from Keys and Endpoint in the Azure portal)")
    base = f"https://{u.hostname}"
    path = u.path.rstrip("/")
    out = {"base": base, "mode": None, "deployment": None, "api_version": None}
    m = re.search(r"/openai/deployments/([^/]+)", path)
    if m:
        out["deployment"] = m.group(1)
        out["mode"] = "classic"
        v = parse_qs(u.query).get("api-version")
        if v:
            out["api_version"] = v[0]
    elif "/openai/v1" in path or path.endswith("/models") or path == "/v1":
        out["mode"] = "v1"
    return out


# Azure error text -> what to do about it, in plain words
_HINTS = [
    (r"key based authentication is disabled|disablelocalauth|local authentication", "API keys are switched off on this Azure resource (common in company sandboxes). "
     "It only accepts Microsoft Entra ID sign-in, which works when LogFix runs inside Azure with a managed identity. Ask the subscription owner to allow keys, or deploy LogFix in Azure."),
    (r"public access is disabled|private endpoint|virtual network|firewall|ip address .* not allowed|traffic is not from an approved", "The Azure resource only accepts traffic from its private network or allowed IP addresses. "
     "Render is outside that network. Ask the owner to allow LogFix's outbound IP addresses, or run LogFix inside the same Azure network."),
    (r"deploymentnotfound|api deployment for this resource does not exist", "No deployment with this name exists on this resource. Use the name in Foundry > Deployments (the name you chose, not the model name). "
     "A new deployment can take up to 5 minutes to become available."),
    (r"operationnotsupported|does not work with the specified model", "This deployment is not a chat model (for example an embedding model). Pick a chat deployment such as gpt-4o, gpt-4.1 or gpt-5."),
    (r"api version|api-version", "This API version is not supported. Set the API version to v1 (recommended)."),
    (r"access denied due to invalid subscription key|invalid api key|wrong api endpoint|401", "The API key does not belong to this endpoint. Copy KEY 1 and the Endpoint from the same resource's Keys and Endpoint page."),
    (r"quota|tokens per minute|429", "The deployment's token quota is used up for this minute. Raise the quota of the deployment in Foundry, or wait."),
]


def explain(status: int, text: str) -> str:
    t = (text or "").lower()
    for rx, hint in _HINTS:
        if re.search(rx, t):
            return hint
    if status == 404:
        return ("Not found. Usually the endpoint is a Foundry project URL instead of the resource endpoint, or the deployment name is wrong. "
                "Use the Endpoint from Keys and Endpoint (https://NAME.openai.azure.com or https://NAME.services.ai.azure.com) and API version v1.")
    if status in (401, 403):
        return "Azure refused the credentials. Check the API key belongs to this resource, and that your role is allowed to use it."
    return ""


class AzureOpenAIProvider(LLMProvider):
    name = "azure_openai"

    def __init__(self, endpoint: str, deployment: str, api_version: str, api_key: str | None = None,
                 transport: httpx.BaseTransport | None = None, sleep=time.sleep):
        if not endpoint:
            raise LLMError("config", "Azure OpenAI endpoint is not set")
        norm = normalize_endpoint(endpoint)
        self.endpoint = norm["base"]
        self.model = (deployment or norm["deployment"] or "").strip()
        if not self.model:
            raise LLMError("config", "Azure OpenAI deployment name is not set")
        self.api_version = (norm["api_version"] or api_version or "v1").strip()
        # "v1" = the current Azure OpenAI API (/openai/v1/..., deployment in the body, no api-version).
        # "classic" = /openai/deployments/NAME/...?api-version=DATE. On a 404 the other one is tried once.
        self.mode = norm["mode"] or ("v1" if self.api_version.lower() in ("v1", "latest", "preview") else "classic")
        self.api_key = api_key
        self._http = httpx.Client(transport=transport, timeout=120)
        self._sleep = sleep
        # GPT-5 / o-series ("reasoning") deployments reject max_tokens and custom temperature.
        d = (deployment or "").lower()
        self._new_params = any(k in d for k in ("gpt-5", "o1", "o3", "o4"))
        self._no_temp = self._new_params

    def _url(self, mode: str | None = None) -> str:
        mode = mode or self.mode
        if mode == "v1":
            return f"{self.endpoint}/openai/v1/chat/completions"
        ver = self.api_version if self.api_version.lower() not in ("v1", "latest", "preview") else "2024-10-21"
        return f"{self.endpoint}/openai/deployments/{self.model}/chat/completions?api-version={ver}"

    def _body(self, system, messages, max_tokens, temperature, tools, stream=False) -> dict:
        body: dict = {"messages": to_openai_messages(system, messages)}
        if self.mode == "v1":
            body["model"] = self.model
        if self._new_params:
            # reasoning tokens count against this limit, so leave extra room
            body["max_completion_tokens"] = max(max_tokens, 1024) * 4
        else:
            body["max_tokens"] = max_tokens
        if not self._no_temp:
            body["temperature"] = temperature
        if stream:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                             for t in tools]
        return body

    def list_deployments(self) -> list[dict]:
        """Best effort. Azure's data-plane list call is old and not available on every resource; if it
        fails the admin should read the names from the Azure portal instead."""
        url = f"{self.endpoint}/openai/deployments?api-version=2023-05-15"
        try:
            r = self._http.get(url, headers=self._auth_header())
        except httpx.TransportError as e:
            raise LLMError("transient", f"Network error: {e}") from e
        if r.status_code != 200:
            raise LLMError("config", f"Azure did not list deployments (HTTP {r.status_code}). "
                                     "Read the deployment name in Azure AI Foundry > Deployments instead.")
        out = []
        for d in (r.json().get("data") or []):
            out.append({"name": d.get("id"), "model": d.get("model"), "status": d.get("status")})
        return [x for x in out if x["name"]]

    def _learn(self, status: int, text: str) -> bool:
        """On a 400 about unsupported parameters, switch mode and tell the caller to retry once."""
        if status != 400:
            return False
        t = text.lower()
        changed = False
        if "max_completion_tokens" in t and not self._new_params:
            self._new_params = changed = True
        if "temperature" in t and not self._no_temp:
            self._no_temp = changed = True
        return changed

    def _auth_header(self) -> dict:
        if self.api_key:
            return {"api-key": self.api_key}
        try:  # Managed Identity / developer login via azure-identity (optional dependency)
            from azure.identity import DefaultAzureCredential

            tok = DefaultAzureCredential().get_token("https://cognitiveservices.azure.com/.default")
            return {"Authorization": f"Bearer {tok.token}"}
        except ImportError as e:
            raise LLMError("config", "No API key set and azure-identity is not installed") from e
        except Exception as e:  # noqa: BLE001
            raise LLMError("auth", f"Managed identity login failed: {e}") from e

    def _post(self, system, messages, max_tokens, temperature, tools) -> httpx.Response:
        body = self._body(system, messages, max_tokens, temperature, tools)
        r = self._http.post(self._url(), json=body, headers=self._auth_header())
        if self._learn(r.status_code, r.text):
            r = self._http.post(self._url(), json=self._body(system, messages, max_tokens, temperature, tools), headers=self._auth_header())
        if r.status_code == 404 and not re.search(r"deploymentnotfound|deployment for this resource does not exist", r.text.lower()):
            # wrong API shape for this resource: try the other one once and keep it if it works
            other = "classic" if self.mode == "v1" else "v1"
            keep = self.mode
            self.mode = other
            r2 = self._http.post(self._url(), json=self._body(system, messages, max_tokens, temperature, tools), headers=self._auth_header())
            if r2.status_code == 404:
                self.mode = keep
            else:
                return r2
        return r

    def _error(self, r: httpx.Response) -> LLMError:
        where = self._url().split("?")[0]
        hint = explain(r.status_code, r.text)
        detail = f"HTTP {r.status_code} from {where}: {r.text[:200]}" + (f" | What to do: {hint}" if hint else "")
        if r.status_code in (401, 403):
            return LLMError("auth", detail)
        if r.status_code == 429:
            return LLMError("throttle", detail)
        if r.status_code >= 500:
            return LLMError("transient", detail)
        if r.status_code in (400, 404):
            return LLMError("config", detail)
        return LLMError("unknown", detail)

    def complete(self, system, messages, tools=None, max_tokens=2048, temperature=0.2) -> LLMResponse:
        last: LLMError | None = None
        for i in range(3):
            try:
                r = self._post(system, messages, max_tokens, temperature, tools)
                if r.status_code == 200:
                    return parse_openai_response(r.json())
                last = self._error(r)
            except httpx.TransportError as e:
                last = LLMError("transient", f"Network error: {e}")
            if not last.retryable or i == 2:
                raise last
            self._sleep(1.0 * (2**i))
        raise last  # pragma: no cover

    def complete_stream(self, system, messages, tools=None, max_tokens=2048, temperature=0.2, on_text=None) -> LLMResponse:
        try:
            for attempt in range(3):
                body = self._body(system, messages, max_tokens, temperature, tools, stream=True)
                with self._http.stream("POST", self._url(), json=body, headers=self._auth_header()) as r:
                    if r.status_code != 200:
                        r.read()
                        if attempt == 0 and self._learn(r.status_code, r.text):
                            continue
                        if attempt < 2 and r.status_code == 404 and not re.search(r"deploymentnotfound|deployment for this resource does not exist", r.text.lower()):
                            self.mode = "classic" if self.mode == "v1" else "v1"
                            continue
                        raise self._error(r)
                    return parse_openai_stream(r.iter_lines(), on_text)
            raise LLMError("config", "Azure OpenAI did not accept the request in either API format")
        except httpx.TransportError as e:
            raise LLMError("transient", f"Network error: {e}") from e
