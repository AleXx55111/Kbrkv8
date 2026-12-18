"""Grafana inside LogFix: signed-in proxy, status, sync, alert webhook and incident links.

Browser -> LogFix /grafana/...  (LogFix checks the LogFix sign-in cookie, strips anything the browser sent that
could impersonate a user, adds X-WEBAUTH-USER / X-WEBAUTH-ROLE) -> private Grafana on 127.0.0.1 or a private network.
"""
from __future__ import annotations

import hmac
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from ..context import AppContext
from ..services import grafana as gsvc
from .deps import get_ctx, require

router = APIRouter()
COOKIE = "logfix_gf"
COOKIE_HOURS = 12
GRAFANA_ROLE = {"viewer": "Viewer", "analyst": "Editor", "admin": "Admin"}
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length"}
STRIP_IN = HOP | {"cookie", "authorization", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip"}
MAX_BODY = 20 * 1024 * 1024
_users: dict[str, tuple[float, dict | None]] = {}


def _need(ctx: AppContext):
    if not ctx.grafana:
        raise HTTPException(409, "Grafana is switched off. Set LOGFIX_GRAFANA_MODE=bundled and redeploy.")
    return ctx.grafana


def _cookie_key(ctx: AppContext) -> str:
    return "grafana-cookie:" + ctx.jwt_secret   # different key from API tokens, so neither works as the other


# ---------- signing the browser in ----------
@router.post("/api/grafana/session")
def session(request: Request, response: Response, user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    _need(ctx)
    now = datetime.now(timezone.utc)
    tok = jwt.encode({"sub": str(user["id"]), "purpose": "grafana", "iat": now, "exp": now + timedelta(hours=COOKIE_HOURS)},
                     _cookie_key(ctx), algorithm="HS256")
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https" or ctx.settings.public_url.startswith("https")
    response.set_cookie(COOKIE, tok, max_age=COOKIE_HOURS * 3600, path="/grafana", httponly=True, secure=https, samesite="strict")
    return {"ok": True, "base": "/grafana/", "role": GRAFANA_ROLE.get(user["role"], "Viewer")}


def _cookie_user(request: Request, ctx: AppContext) -> dict | None:
    raw = request.cookies.get(COOKIE)
    if not raw:
        return None
    try:
        p = jwt.decode(raw, _cookie_key(ctx), algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    if p.get("purpose") != "grafana":
        return None
    key = p["sub"]
    hit = _users.get(key)
    if hit and time.monotonic() - hit[0] < 20:
        return hit[1]
    u = ctx.db.one("SELECT id,username,role,disabled FROM users WHERE id=?", (int(key),))   # disabled users lose access within 20s
    u = None if not u or u["disabled"] else u
    _users[key] = (time.monotonic(), u)
    return u


SIGNED_OUT = """<!doctype html><meta charset=utf-8><title>Metrics</title>
<body style="font:14px system-ui,sans-serif;padding:24px;color:#555">
<p>Open <b>Metrics</b> from inside LogFix to sign in to the dashboards.</p></body>"""


@router.api_route("/grafana", methods=["GET", "HEAD"], include_in_schema=False)
def grafana_root():
    return RedirectResponse("/grafana/", status_code=307)


@router.api_route("/grafana/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
async def grafana_proxy(path: str, request: Request):
    ctx: AppContext = request.app.state.ctx
    if not ctx.grafana:
        return HTMLResponse("<p style='font:14px sans-serif;padding:24px'>Grafana is switched off.</p>", status_code=404)
    user = _cookie_user(request, ctx)
    if not user:
        return HTMLResponse(SIGNED_OUT, status_code=401)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host", ""):
            return Response("Cross-site request refused", status_code=403)
    if "/api/live/ws" in path:
        return Response("Live updates are switched off", status_code=404)
    body = await request.body()
    if len(body) > MAX_BODY:
        return Response("Request too large", status_code=413)
    headers = {k: v for k, v in request.headers.items() if k.lower() not in STRIP_IN and not k.lower().startswith("x-webauth-")}
    # Pass on Grafana's own cookies (if any), never the LogFix sign-in cookie.
    other = "; ".join(f"{k}={v}" for k, v in request.cookies.items() if k != COOKIE and re.fullmatch(r"[\w.\-]+", k))
    if other:
        headers["cookie"] = other
    host = request.headers.get("host", "")
    headers.update({"host": host, "x-forwarded-host": host, "x-forwarded-for": request.client.host if request.client else "", "x-forwarded-proto": request.headers.get("x-forwarded-proto", request.url.scheme),
                    "x-webauth-user": user["username"], "x-webauth-name": user["username"],
                    "x-webauth-role": GRAFANA_ROLE.get(user["role"], "Viewer")})
    g = ctx.grafana
    url = f"{g.base}/{path}"
    client = g.proxy_client()
    try:
        req = client.build_request(request.method, url, params=list(request.query_params.multi_items()), content=body, headers=headers)
        upstream = await client.send(req, stream=True)
    except httpx.HTTPError:
        return HTMLResponse("<p style='font:14px sans-serif;padding:24px'>Grafana is not responding. If it was just deployed it can take "
                            "a minute to start. Check Health in LogFix.</p>", status_code=502)
    async def body():
        if upstream.is_stream_consumed:      # already read (only happens with in-memory test transports)
            yield upstream.content
            return
        async for chunk in upstream.aiter_raw():   # raw bytes: compressed bodies pass through untouched
            yield chunk

    out = StreamingResponse(body(), status_code=upstream.status_code, background=BackgroundTask(upstream.aclose))
    raw = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in upstream.headers.multi_items() if k.lower() not in HOP - {"content-length"}]
    out.raw_headers = [h for h in out.raw_headers if h[0].lower() not in {k for k, _ in raw}] + raw
    return out


# ---------- status, sync, settings ----------
@router.get("/api/grafana/status")
def status(user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    s = ctx.settings
    if not ctx.grafana:
        return {"mode": "off", "enabled": False}
    g = ctx.grafana
    h = g.health()
    st = g.state()
    last = st.get("last_sync") or {}
    clouds: dict[str, dict] = {}
    for src in ctx.db.query("SELECT id,name,cloud,enabled FROM sources WHERE cloud IN ('aws','azure','gcp') ORDER BY id"):
        row = (last.get("sources") or {}).get(str(src["id"])) or {"ok": False, "message": "Not synced yet."}
        c = clouds.setdefault(src["cloud"], {"cloud": src["cloud"], "title": gsvc.CLOUD_TITLE[src["cloud"]], "folder_uid": f"logfix-{src['cloud']}",
                                             "sources": [], "connected": False})
        c["sources"].append({"id": src["id"], "name": src["name"], "enabled": bool(src["enabled"]), "ok": row.get("ok", False),
                             "message": row.get("message")})
        c["connected"] = c["connected"] or bool(row.get("ok"))
    out = {"mode": g.mode, "enabled": True, "reachable": h["ok"], "version": h["version"], "error": h["error"],
           "clouds": list(clouds.values()), "last_sync_at": last.get("at"), "sync_error": last.get("error"),
           "alerts": last.get("alerts"), "last_alert_at": st.get("last_alert_at"), "alerts_received": st.get("alerts_received", 0),
           "import_dashboards": st.get("import_dashboards", True)}
    if user["role"] == "admin":
        out.update(mappings=st.get("mappings", []), hook_url=g.hook_url, public_url=s.public_url)
    return out


@router.post("/api/grafana/sync")
def sync(admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    g = _need(ctx)
    r = g.sync()
    ctx.db.audit(admin["username"], "grafana.sync", None, {"error": r.get("error"),
                                                          "sources": {k: v.get("ok") for k, v in (r.get("sources") or {}).items()}})
    return r


@router.get("/api/grafana/dashboards")
def dashboards(cloud: str = "", _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    g = _need(ctx)
    if cloud and cloud not in gsvc.CLOUD_PLUGIN:
        raise HTTPException(400, "cloud must be aws, azure or gcp")
    try:
        return {"items": g.search(f"logfix-{cloud}" if cloud else None)}
    except gsvc.GrafanaError as e:
        return {"items": [], "error": str(e)}


class MappingIn(BaseModel):
    service: str = Field(min_length=1, max_length=120)
    dashboard_uid: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_\-]+$")


class SettingsIn(BaseModel):
    mappings: list[MappingIn] | None = Field(default=None, max_length=200)
    import_dashboards: bool | None = None


@router.put("/api/grafana/settings")
def put_settings(body: SettingsIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    g = _need(ctx)
    kv = {}
    if body.mappings is not None:
        kv["mappings"] = [m.model_dump() for m in body.mappings]
    if body.import_dashboards is not None:
        kv["import_dashboards"] = body.import_dashboards
    g.save_state(**kv)
    ctx.db.audit(admin["username"], "grafana.settings", None, kv)
    st = g.state()
    return {"mappings": st.get("mappings", []), "import_dashboards": st.get("import_dashboards", True)}


@router.get("/api/grafana/incident/{iid}")
def incident_link(iid: int, _: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    g = _need(ctx)
    inc = ctx.db.one("SELECT * FROM incidents WHERE id=?", (iid,))
    if not inc:
        raise HTTPException(404, "Incident not found")
    return g.link_for_incident(inc)


SAMPLE_ALERT = {"receiver": "LogFix", "status": "firing", "alerts": [{
    "status": "firing", "labels": {"alertname": "High CPU", "severity": "critical", "instance": "vm-payments-01"},
    "annotations": {"summary": "CPU above 90% for 10 minutes"}, "startsAt": "", "fingerprint": "logfix-test",
    "values": {"A": 96.4}, "panelURL": "/grafana/d/example?viewPanel=2"}]}


@router.post("/api/grafana/test-alert")
def test_alert(admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    """Shows what LogFix would create from a sample Grafana alert. Nothing is saved."""
    _need(ctx)
    return gsvc.ingest_alerts(ctx, SAMPLE_ALERT, dry_run=True)


# ---------- alerts from Grafana ----------
@router.post("/api/hooks/grafana")
async def grafana_hook(request: Request):
    ctx: AppContext = request.app.state.ctx
    g = ctx.grafana
    if not g or not g.hook_secret:
        raise HTTPException(404, "Grafana alerts are not set up")
    auth = request.headers.get("authorization", "")
    given = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not given or not hmac.compare_digest(given.encode(), g.hook_secret.encode()):
        raise HTTPException(401, "Bad alert secret")
    raw = await request.body()
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(413, "Payload too large")
    try:
        import json
        payload = json.loads(raw or b"{}")
    except ValueError as e:
        raise HTTPException(400, "Body must be JSON") from e
    if not isinstance(payload, dict):
        raise HTTPException(400, "Body must be a JSON object")
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(gsvc.ingest_alerts, ctx, payload)
