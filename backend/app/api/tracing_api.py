"""Settings for LangSmith tracing (admins only). The API key is write-only: it is stored encrypted and never returned."""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..context import AppContext
from ..services import tracing
from .deps import get_ctx, require

router = APIRouter(prefix="/api")


class TracingIn(BaseModel):
    enabled: bool = False
    region: str = Field("us", pattern="^(us|eu|custom)$")
    endpoint: str = Field("", max_length=300)
    project: str = Field("logfix-ai", min_length=1, max_length=100)
    sample_pct: int = Field(100, ge=1, le=100)
    workspace_id: str = Field("", max_length=80)
    api_key: str | None = Field(None, max_length=300)     # None = keep the saved key; "" = remove it


@router.get("/settings/tracing")
def get_tracing(user: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    return ctx.tracer.status()


@router.put("/settings/tracing")
def put_tracing(body: TracingIn, user: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    if body.region == "custom":
        err = tracing.endpoint_error(body.endpoint)
        if err:
            raise HTTPException(400, err)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}", body.project):
        raise HTTPException(400, "Project name: letters, numbers, spaces, dots, dashes and underscores")
    if body.workspace_id and not re.fullmatch(r"[A-Za-z0-9-]{8,80}", body.workspace_id):
        raise HTTPException(400, "Workspace ID looks wrong (letters, numbers and dashes)")
    cur = ctx.db.get_setting(tracing.SETTING, {}) or {}
    new = {"enabled": body.enabled, "region": body.region, "endpoint": body.endpoint.strip() if body.region == "custom" else "",
           "project": body.project.strip(), "sample_pct": body.sample_pct, "workspace_id": body.workspace_id.strip(),
           "api_key_enc": cur.get("api_key_enc")}
    if body.api_key is not None:
        key = body.api_key.strip()
        if key and not re.fullmatch(r"[A-Za-z0-9_\-]{20,300}", key):
            raise HTTPException(400, "That doesn't look like a LangSmith API key")
        new["api_key_enc"] = ctx.secrets.encrypt({"api_key": key}) if key else None
    if body.enabled and not new["api_key_enc"]:
        raise HTTPException(400, "Add an API key before switching tracing on")
    if body.enabled and not tracing.installed():
        raise HTTPException(400, "The LangSmith library is not installed in this deployment")
    ctx.db.set_setting(tracing.SETTING, new)
    ctx.db.audit(user["username"], "settings.tracing", "langsmith",
                 {k: v for k, v in new.items() if k != "api_key_enc"} | {"key_changed": body.api_key is not None})
    return ctx.tracer.status()


@router.post("/settings/tracing/test")
def test_tracing(user: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    r = ctx.tracer.test()
    ctx.db.audit(user["username"], "settings.tracing.test", "langsmith", {"ok": r.get("ok")})
    return r
