"""Privacy (PII masking), backups, data retention, security checklist and audit export. Admin only."""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import redact
from ..context import AppContext
from ..services import governance as gov
from .deps import get_ctx, require

router = APIRouter(prefix="/api")


# ---------------- privacy ----------------
class CustomPattern(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    pattern: str = Field(min_length=1, max_length=300)


class PrivacyIn(BaseModel):
    categories: dict[str, bool] = Field(default_factory=dict)
    ai_extra: list[str] = Field(default_factory=list, max_length=20)
    custom: list[CustomPattern] = Field(default_factory=list, max_length=30)
    ai_images: bool = True


def _privacy(ctx: AppContext) -> dict:
    return {**redact.default_settings(), **(ctx.db.get_setting("privacy") or {})}


def _clean(body: PrivacyIn) -> dict:
    d = body.model_dump()
    d["categories"] = {k: bool(v) for k, v in d["categories"].items() if k in redact.PII_KEYS}
    d["ai_extra"] = [k for k in dict.fromkeys(d["ai_extra"]) if k in redact.PII_KEYS]
    try:
        redact.compile_custom(d["custom"])
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return d


@router.get("/settings/privacy")
def get_privacy(_: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    return {"settings": _privacy(ctx), "catalog": redact.catalog()}


@router.put("/settings/privacy")
def put_privacy(body: PrivacyIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    d = _clean(body)
    ctx.db.set_setting("privacy", d)
    redact.configure(d)
    ctx.db.audit(admin["username"], "settings.privacy", None,
                 {"off": [k for k, v in d["categories"].items() if not v], "ai_extra": d["ai_extra"],
                  "custom": [c["name"] for c in d["custom"]], "ai_images": d["ai_images"]})
    return {"settings": d, "catalog": redact.catalog()}


class PreviewIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    settings: PrivacyIn | None = None


@router.post("/settings/privacy/preview")
def preview_privacy(body: PreviewIn, _: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    cfg = _clean(body.settings) if body.settings else _privacy(ctx)
    try:
        return redact.preview(body.text, cfg)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


# ---------------- security checklist ----------------
@router.get("/system/security")
def security(_: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    items = gov.security_checklist(ctx)
    return {"items": items, "score": sum(1 for i in items if i["status"] in ("ok", "info")), "total": len(items)}


# ---------------- backups ----------------
@router.get("/system/backups")
def backups(_: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    return {"backups": gov.list_backups(ctx), "last": ctx.db.get_setting("last_backup") or {},
            "every_hours": gov.backup_every_hours(), "offsite": bool(gov.offsite_url()), "keep": gov._keep(),
            "key_in_env": bool(ctx.settings.secret_key)}


@router.post("/system/backups")
def backup_now(admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    try:
        return gov.make_backup(ctx, admin["username"])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Backup failed: {e}") from e


@router.get("/system/backups/{name}")
def download_backup(name: str, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    p = gov.backup_path(ctx, name)
    if not p:
        raise HTTPException(404, "Backup not found")
    ctx.db.audit(admin["username"], "backup.download", name)
    return FileResponse(p, media_type="application/gzip", filename=name)


# ---------------- retention ----------------
class RetentionIn(BaseModel):
    chats_days: int = Field(ge=0, le=3650)
    ci_failures_days: int = Field(ge=0, le=3650)
    audit_days: int = Field(ge=0, le=3650)
    closed_incidents_days: int = Field(ge=0, le=3650)
    llm_usage_days: int = Field(ge=0, le=3650)


@router.get("/settings/retention")
def get_retention(_: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    return {**gov.get_retention(ctx.db), "logs_days": ctx.settings.log_retention_days}


@router.put("/settings/retention")
def put_retention(body: RetentionIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    if 0 < body.audit_days < 90:
        raise HTTPException(400, "Keep the audit log for at least 90 days (or 0 = forever)")
    ctx.db.set_setting("retention", body.model_dump())
    ctx.db.audit(admin["username"], "settings.retention", None, body.model_dump())
    return {**gov.get_retention(ctx.db), "logs_days": ctx.settings.log_retention_days}


@router.post("/settings/retention/run")
def run_retention(admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    out = gov.purge_retention(ctx)
    ctx.db.audit(admin["username"], "retention.run", None, out)
    return out


# ---------------- audit export ----------------
@router.get("/audit/export.csv")
def audit_csv(days: int = 90, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    from datetime import timedelta

    from ..db import to_iso, utcnow
    rows = ctx.db.query("SELECT ts,actor,action,target,detail FROM audit WHERE ts>=? ORDER BY id",
                        (to_iso(utcnow() - timedelta(days=max(1, min(days, 3650)))),))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["time_utc", "who", "action", "target", "detail"])
    for r in rows:
        # neutralise spreadsheet formulas in user-controlled text
        w.writerow([("'" + str(v)) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v for v in
                    (r["ts"], r["actor"], r["action"], r["target"], r["detail"])])
    ctx.db.audit(admin["username"], "audit.export", None, {"days": days, "rows": len(rows)})
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="logfix-audit.csv"'})
