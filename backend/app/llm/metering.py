"""Records every model call (tokens, time, success) so the Usage page can show cost and the Health
page can show model failures. The wrapper is transparent: any attribute it does not define is read
from the real provider."""
from __future__ import annotations

import time
from typing import Any

from ..db import Database, now_iso
from .base import LLMError


class Metered:
    def __init__(self, inner: Any, db: Database, tag: str = "other", incident_id: int | None = None):
        self._inner, self._db, self._tag, self._incident_id = inner, db, tag, incident_id

    def __getattr__(self, name: str) -> Any:  # name, model, is_real, describe, list_deployments ...
        return getattr(self._inner, name)

    def tagged(self, tag: str, incident_id: int | None = None) -> "Metered":
        """Same provider, but calls are recorded against this feature (and incident)."""
        return Metered(self._inner, self._db, tag, incident_id)

    def _record(self, t0: float, usage: dict | None, error_kind: str | None) -> None:
        if not getattr(self._inner, "is_real", True):
            return  # the heuristic provider uses no tokens
        try:
            u = usage or {}
            self._db.execute(
                "INSERT INTO llm_usage(ts,provider,model,tag,incident_id,input_tokens,output_tokens,ms,ok,error_kind) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (now_iso(), getattr(self._inner, "name", ""), getattr(self._inner, "model", ""), self._tag, self._incident_id,
                 int(u.get("input", 0) or 0), int(u.get("output", 0) or 0), int((time.monotonic() - t0) * 1000),
                 0 if error_kind else 1, error_kind))
        except Exception:  # noqa: BLE001  metering must never break a model call
            pass

    def _guard(self, a: tuple, kw: dict) -> tuple[tuple, dict]:
        """AI boundary: mask secrets and personal data in everything sent to a real model, whatever path it came
        from (tool output, chat, attachments, knowledge base). Images are dropped if an admin turned them off."""
        if not getattr(self._inner, "is_real", True):
            return a, kw
        from ..redact import ai_images_allowed, redact_for_ai
        a = list(a)
        system = kw["system"] if "system" in kw else (a[0] if a else None)
        messages = kw["messages"] if "messages" in kw else (a[1] if len(a) > 1 else None)
        images_ok = ai_images_allowed()
        clean = []
        for m in messages or []:
            m = dict(m)
            if isinstance(m.get("content"), str):
                m["content"] = redact_for_ai(m["content"])
            if m.get("results"):
                m["results"] = [{**r, "content": redact_for_ai(r.get("content"))} if isinstance(r.get("content"), str) else r for r in m["results"]]
            if m.get("images") and not images_ok:
                m.pop("images")
                m["content"] = (m.get("content") or "") + "\n[An image was attached, but sending images to the AI is switched off by the administrator.]"
            clean.append(m)
        if "system" in kw:
            kw = {**kw, "system": redact_for_ai(system)}
        elif a:
            a[0] = redact_for_ai(system)
        if "messages" in kw:
            kw = {**kw, "messages": clean}
        elif len(a) > 1:
            a[1] = clean
        return tuple(a), kw

    def _run(self, fn, *a, **kw):
        a, kw = self._guard(a, kw)
        t0 = time.monotonic()
        sp = self._trace_start(a, kw)
        try:
            resp = fn(*a, **kw)
        except LLMError as e:
            self._record(t0, None, e.kind)
            sp.end(error=f"{e.kind}: {e.message}")
            raise
        except Exception as e:
            self._record(t0, None, "unknown")
            sp.end(error=f"{type(e).__name__}: {e}")
            raise
        self._record(t0, getattr(resp, "usage", None), None)
        from ..services.tracing import llm_outputs
        sp.end(outputs=llm_outputs(resp))
        return resp

    def _trace_start(self, a: tuple, kw: dict):
        """LangSmith "llm" run for this call (only real models; already masked by _guard)."""
        from ..services import tracing
        if not getattr(self._inner, "is_real", True):
            return tracing.NULL
        system = kw.get("system", a[0] if a else None)
        messages = kw.get("messages", a[1] if len(a) > 1 else None)
        tools = kw.get("tools", a[2] if len(a) > 2 else None)
        name, model = getattr(self._inner, "name", "model"), getattr(self._inner, "model", "")
        return tracing.start(f"{name}:{model}", "llm",
                             {"system": system, "messages": messages, "tools": [getattr(t, "name", str(t)) for t in tools or []]},
                             metadata={"ls_provider": name, "ls_model_name": model, "feature": self._tag,
                                       "incident_id": self._incident_id})

    def complete(self, *a, **kw):
        return self._run(self._inner.complete, *a, **kw)

    def complete_stream(self, *a, **kw):
        return self._run(self._inner.complete_stream, *a, **kw)
