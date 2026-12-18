"""Optional tracing to LangSmith (off by default), without LangChain.

What a trace holds: one root per agent run, pipeline run or flow run, with a child for every AI call (with tokens)
and every tool call. Everything sent is masked again with the AI-boundary rules (secrets always, personal data per
the Privacy settings, the "AI only" extras too) and long text is cut, both here and in the client's own hide hooks.

Traces leave this deployment: LangSmith Cloud keeps them in the US or the EU, or a self-hosted LangSmith at an
https address of your choice. That is why it is off by default and an admin switches it on.

Tracing must never slow down or break the work it describes: sampling is decided once per root, trees are sent in
one batch from a background thread, and every failure is swallowed and shown on the settings screen instead."""
from __future__ import annotations

import contextvars
import random
import threading
import time
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlparse

SETTING = "tracing"
REGIONS = {"us": "https://api.smith.langchain.com", "eu": "https://eu.api.smith.langchain.com"}
WEB = {"us": "https://smith.langchain.com", "eu": "https://eu.smith.langchain.com"}
DEFAULTS = {"enabled": False, "region": "us", "endpoint": "", "project": "logfix-ai", "sample_pct": 100, "workspace_id": ""}
MAX_STR = 8000
MAX_ITEMS = 60

_current: contextvars.ContextVar[Any] = contextvars.ContextVar("logfix_trace", default=None)


def installed() -> bool:
    """Is the library there? Checked without loading it, so a deployment with tracing off never imports it."""
    import importlib.util
    return importlib.util.find_spec("langsmith") is not None


def clean(v: Any, depth: int = 0) -> Any:
    """Masked, size-capped copy of anything we might send."""
    from ..redact import redact_for_ai
    if isinstance(v, str):
        s = redact_for_ai(v)
        return s if len(s) <= MAX_STR else s[:MAX_STR] + " ...[cut]"
    if isinstance(v, (bool, int, float)) or v is None:
        return v
    if depth >= 8:
        return "[nested too deep]"
    if isinstance(v, dict):
        return {str(k)[:100]: clean(x, depth + 1) for k, x in list(v.items())[:MAX_ITEMS]}
    if isinstance(v, (list, tuple, set)):
        items = list(v)
        out = [clean(x, depth + 1) for x in items[:MAX_ITEMS]]
        return out + [f"[{len(items) - MAX_ITEMS} more]"] if len(items) > MAX_ITEMS else out
    if isinstance(v, (bytes, bytearray)):
        return f"[{len(v)} bytes]"
    return clean(str(v), depth + 1)


def endpoint_error(url: str) -> str | None:
    u = urlparse(url or "")
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        return "The LangSmith address must be https:// with no user name or password in it"
    return None


class _Null:
    """Stands for "not traced" (off, or not picked by sampling). Children of it are not traced either."""

    def child(self, *a, **k) -> "_Null":
        return self

    def end(self, *a, **k) -> None:
        return None

    def __bool__(self) -> bool:
        return False


NULL = _Null()


class Span:
    def __init__(self, tracer: "Tracer", run: Any, root: bool):
        self.tracer, self.run, self.root = tracer, run, root

    def child(self, name: str, run_type: str = "chain", inputs: dict | None = None, metadata: dict | None = None) -> "Span":
        try:
            r = self.run.create_child(name[:120], run_type=run_type, inputs=clean(inputs or {}),
                                      extra={"metadata": clean(metadata or {})})
            return Span(self.tracer, r, False)
        except Exception as e:  # noqa: BLE001
            self.tracer.note_error(e)
            return NULL  # type: ignore[return-value]

    def end(self, outputs: dict | None = None, error: str | None = None, metadata: dict | None = None) -> None:
        try:
            self.run.end(outputs=clean(outputs or {}), error=clean(error) if error else None,
                         metadata=clean(metadata) if metadata else None)
        except Exception as e:  # noqa: BLE001
            self.tracer.note_error(e)
        if self.root:
            self.tracer.send(self.run)

    def __bool__(self) -> bool:
        return True


class Tracer:
    def __init__(self, db: Any, secrets: Any):
        self.db, self.secrets = db, secrets
        self._client, self._sig = None, None
        self._lock = threading.Lock()
        self.last_error: str | None = None
        self.last_error_at: str | None = None
        self.sent = 0

    # ---------- settings ----------
    def settings(self) -> dict:
        s = {**DEFAULTS, **(self.db.get_setting(SETTING, {}) or {})}
        s["sample_pct"] = max(1, min(100, int(s.get("sample_pct") or 100)))
        return s

    def api_key(self, s: dict | None = None) -> str:
        s = s or self.settings()
        try:
            return (self.secrets.decrypt(s.get("api_key_enc")) or {}).get("api_key", "") if s.get("api_key_enc") else ""
        except Exception:  # noqa: BLE001  a key saved under another LOGFIX_SECRET_KEY can't be read
            return ""

    def endpoint(self, s: dict | None = None) -> str:
        s = s or self.settings()
        return (s.get("endpoint") or "").rstrip("/") if s.get("region") == "custom" else REGIONS.get(s.get("region"), REGIONS["us"])

    def web_url(self, s: dict | None = None) -> str | None:
        s = s or self.settings()
        return WEB.get(s.get("region"))

    def active(self) -> bool:
        s = self.settings()
        return bool(s["enabled"] and installed() and self.api_key(s))

    def status(self) -> dict:
        s = self.settings()
        public = {k: v for k, v in s.items() if k != "api_key_enc"}
        return {**public, "key_set": bool(self.api_key(s)), "installed": installed(), "active": self.active(),
                "api_url": self.endpoint(s), "web_url": self.web_url(s), "sent": self.sent,
                "last_error": self.last_error, "last_error_at": self.last_error_at}

    def note_error(self, e: Exception | str) -> None:
        from ..db import now_iso
        from ..redact import redact
        text, key = str(e), self.api_key()
        if key:
            text = text.replace(key, "[REDACTED_SECRET]")
        self.last_error = redact(text)[:300]
        self.last_error_at = now_iso()

    # ---------- client ----------
    def client(self, s: dict | None = None, batch: bool = True) -> Any:
        from langsmith import Client
        s = s or self.settings()
        key, url = self.api_key(s), self.endpoint(s)
        sig = (url, key, s.get("workspace_id") or "", batch)
        with self._lock:
            if self._client is not None and self._sig == sig:
                return self._client
            kw: dict[str, Any] = {"api_url": url, "api_key": key, "auto_batch_tracing": batch,
                                  "hide_inputs": clean, "hide_outputs": clean, "timeout_ms": 10_000,
                                  "tracing_error_callback": self.note_error}
            if s.get("workspace_id"):
                kw["workspace_id"] = s["workspace_id"]
            c = Client(**kw)
            if batch:
                self._client, self._sig = c, sig
            return c

    # ---------- spans ----------
    def start(self, name: str, run_type: str = "chain", inputs: dict | None = None, tags: list[str] | None = None,
              metadata: dict | None = None) -> Span | _Null:
        parent = _current.get()
        if parent is not None:          # inside a trace (or an unsampled one): nest under it
            return parent.child(name, run_type, inputs, metadata)
        try:
            if not self.active():
                return NULL
            s = self.settings()
            if random.random() * 100 >= s["sample_pct"]:  # nosec B311: sampling, not security
                return NULL
            from langsmith.run_trees import RunTree
            run = RunTree(name=name[:120], run_type=run_type, inputs=clean(inputs or {}), ls_client=self.client(s),
                          project_name=s["project"], tags=["logfix", *(tags or [])],
                          extra={"metadata": clean(metadata or {})})
            return Span(self, run, True)
        except Exception as e:  # noqa: BLE001
            self.note_error(e)
            return NULL

    @contextmanager
    def span(self, name: str, run_type: str = "chain", inputs: dict | None = None, tags: list[str] | None = None,
             metadata: dict | None = None):
        """A span that is the current parent while the block runs. The block may call .end() itself; otherwise
        it ends with no outputs (or with the error, if the block raised)."""
        sp = self.start(name, run_type, inputs, tags, metadata)
        token = _current.set(sp)
        done = {"v": False}
        orig_end = sp.end

        def end(*a, **k):
            if not done["v"]:
                done["v"] = True
                orig_end(*a, **k)
        sp.end = end  # type: ignore[method-assign]
        try:
            yield sp
        except BaseException as e:
            end(error=f"{type(e).__name__}: {e}")
            raise
        finally:
            _current.reset(token)
            end()

    def send(self, run: Any) -> None:
        def work():
            try:
                run.post(exclude_child_runs=False)
                self.sent += 1
            except Exception as e:  # noqa: BLE001
                self.note_error(e)
        threading.Thread(target=work, daemon=True, name="langsmith-send").start()

    def test(self) -> dict:
        """Send one small trace right away (no batching) so an admin sees at once whether the key and address work."""
        if not installed():
            return {"ok": False, "error": "The LangSmith library is not installed in this deployment"}
        s = self.settings()
        if not self.api_key(s):
            return {"ok": False, "error": "No API key saved"}
        try:
            from langsmith.run_trees import RunTree
            t0 = time.monotonic()
            c = self.client(s, batch=False)
            run = RunTree(name="LogFix connection test", run_type="chain", inputs={"note": "test from LogFix AI"},
                          ls_client=c, project_name=s["project"], tags=["logfix", "test"])
            run.end(outputs={"ok": True})
            run.post()
            return {"ok": True, "ms": int((time.monotonic() - t0) * 1000), "project": s["project"], "web_url": self.web_url(s)}
        except Exception as e:  # noqa: BLE001
            self.note_error(e)
            return {"ok": False, "error": self.last_error}


_TRACER: Tracer | None = None


def register(t: Tracer | None) -> None:
    global _TRACER
    _TRACER = t


def get() -> Tracer | None:
    return _TRACER


def start(name: str, run_type: str = "chain", inputs: dict | None = None, tags: list[str] | None = None,
          metadata: dict | None = None) -> Span | _Null:
    t = _TRACER
    return t.start(name, run_type, inputs, tags, metadata) if t else NULL


@contextmanager
def span(name: str, run_type: str = "chain", inputs: dict | None = None, tags: list[str] | None = None,
         metadata: dict | None = None):
    t = _TRACER
    if t is None:
        yield NULL
        return
    with t.span(name, run_type, inputs, tags, metadata) as sp:
        yield sp


def llm_outputs(resp: Any) -> dict:
    u = getattr(resp, "usage", None) or {}
    return {"text": getattr(resp, "text", ""), "tool_calls": [{"name": c.name, "args": c.args} for c in getattr(resp, "tool_calls", []) or []],
            "usage_metadata": {"input_tokens": int(u.get("input", 0) or 0), "output_tokens": int(u.get("output", 0) or 0),
                               "total_tokens": int(u.get("input", 0) or 0) + int(u.get("output", 0) or 0)}}
