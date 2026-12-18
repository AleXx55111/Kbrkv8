"""Single sign-on routes. Configure with LOGFIX_OIDC_* environment variables (see README)."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from ..context import AppContext
from ..security import create_token
from ..services import sso
from .auth import public_user
from .deps import get_ctx

router = APIRouter(prefix="/api/auth/sso")


def _cfg() -> sso.SSOConfig:
    return sso.SSOConfig()


def _redirect_uri(ctx: AppContext, request: Request) -> str:
    base = ctx.settings.public_url or str(request.base_url).rstrip("/")
    return f"{base}/api/auth/sso/callback"


@router.get("/config")
def config():
    c = _cfg()
    return {"enabled": c.enabled, "name": c.name, "local_login": c.local_policy()}


@router.get("/start", include_in_schema=False)
def start(request: Request, ctx: AppContext = Depends(get_ctx)):
    c = _cfg()
    if not c.enabled:
        raise HTTPException(404, "Single sign-on is not configured")
    try:
        return RedirectResponse(sso.start(ctx.db, c, _redirect_uri(ctx, request)), status_code=302)
    except sso.SSOError as e:
        return RedirectResponse(f"/#/login?sso_error={quote(str(e))}", status_code=302)


@router.get("/callback", include_in_schema=False)
def callback(request: Request, code: str = "", state: str = "", error: str = "", error_description: str = "",
             ctx: AppContext = Depends(get_ctx)):
    c = _cfg()
    if not c.enabled:
        raise HTTPException(404, "Single sign-on is not configured")
    if error:
        ctx.db.audit("sso", "login.failed", None, f"{error}: {error_description[:200]}")
        return RedirectResponse(f"/#/login?sso_error={quote((error_description or error)[:300])}", status_code=302)
    try:
        u = sso.finish(ctx.db, c, code, state, _redirect_uri(ctx, request))
    except sso.SSOError as e:
        ctx.db.audit("sso", "login.failed", None, str(e)[:300])
        return RedirectResponse(f"/#/login?sso_error={quote(str(e)[:300])}", status_code=302)
    token = create_token(ctx.jwt_secret, u["id"], u["role"], ctx.settings.token_ttl_minutes)
    ctx.db.audit(u["username"], "login.sso", None, {"role": u["role"]})
    return RedirectResponse(f"/#/login?sso_code={sso.stash_token(ctx.db, token)}", status_code=302)


class ExchangeIn(BaseModel):
    code: str


@router.post("/exchange")
def exchange(body: ExchangeIn, ctx: AppContext = Depends(get_ctx)):
    try:
        token = sso.take_token(ctx.db, body.code)
    except sso.SSOError as e:
        raise HTTPException(400, str(e)) from e
    from ..security import decode_token
    claims = decode_token(ctx.jwt_secret, token)
    u = ctx.db.one("SELECT * FROM users WHERE id=?", (int(claims["sub"]),)) if claims else None
    if not u or u["disabled"]:
        raise HTTPException(400, "Sign in again")
    return {"token": token, "user": public_user(u)}
