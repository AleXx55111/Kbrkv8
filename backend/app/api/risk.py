"""Risk dashboard API."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from ..context import AppContext
from ..services import guide, risk
from .deps import get_ctx, require

router = APIRouter(prefix="/api/risk")


@router.get("/dashboard")
def dashboard(days: int = 30, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    return risk.build(ctx, days)


@router.get("/report.pdf")
def report(days: int = 30, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    d = risk.build(ctx, days)
    return Response(guide.to_pdf(risk.report_markdown(d), "Risk summary"), media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="risk-summary.pdf"'})


class TargetsIn(BaseModel):
    open_critical_max: float | None = None
    open_high_max: float | None = None
    first_look_minutes: float | None = None
    resolve_hours: float | None = None
    repeat_pct_max: float | None = None
    aged_days: float | None = None
    reset: bool = False


@router.put("/targets")
def put_targets(body: TargetsIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    if body.reset:
        ctx.db.set_setting("risk_targets", {})
    else:
        try:
            new = risk.clean_targets(body.model_dump(exclude={"reset"}))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        ctx.db.set_setting("risk_targets", {**(ctx.db.get_setting("risk_targets", {}) or {}), **new})
    ctx.db.audit(admin["username"], "settings.risk_targets", None, risk.get_targets(ctx.db))
    return risk.get_targets(ctx.db)
