"""Single sign-on with OpenID Connect (Microsoft Entra ID, Keycloak, Okta, Google Workspace, ...).

Authorization-code flow with PKCE. The ID token's signature is checked against the provider's published keys,
plus issuer, audience, expiry and nonce. Multi-factor login and conditional access are enforced by the provider.

Roles come from the token: 'roles' (Entra app roles), 'groups' (Entra, Okta, Keycloak; a Keycloak top-level group
'/LogFix.Admin' also matches 'LogFix.Admin', nested groups need their full path), and Keycloak's 'realm_access.roles'
and 'resource_access.<client id>.roles'. If the ID token carries no LogFix role, a signed access token from the same
sign-in is read too (Keycloak puts roles only there by default). Names: LOGFIX_OIDC_ADMIN_ROLES / LOGFIX_OIDC_ANALYST_ROLES.
Anyone else gets LOGFIX_OIDC_DEFAULT_ROLE (viewer), or is refused when that is 'none'. The provider is the
source of truth: the role is refreshed at every sign-in. A user disabled in LogFix stays disabled."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
import jwt

from ..db import Database, now_iso, to_iso

_transport: httpx.BaseTransport | None = None     # tests
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
STATE_TTL = 600
CODE_TTL = 60


class SSOError(Exception):
    pass


def _list(v: str) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


@dataclass
class SSOConfig:
    issuer: str = field(default_factory=lambda: os.getenv("LOGFIX_OIDC_ISSUER", "").rstrip("/"))
    client_id: str = field(default_factory=lambda: os.getenv("LOGFIX_OIDC_CLIENT_ID", ""))
    client_secret: str = field(default_factory=lambda: os.getenv("LOGFIX_OIDC_CLIENT_SECRET", ""))
    name: str = field(default_factory=lambda: os.getenv("LOGFIX_OIDC_NAME", "Microsoft"))
    admin_roles: list[str] = field(default_factory=lambda: _list(os.getenv("LOGFIX_OIDC_ADMIN_ROLES", "LogFix.Admin")))
    analyst_roles: list[str] = field(default_factory=lambda: _list(os.getenv("LOGFIX_OIDC_ANALYST_ROLES", "LogFix.Analyst")))
    default_role: str = field(default_factory=lambda: os.getenv("LOGFIX_OIDC_DEFAULT_ROLE", "viewer").strip().lower())
    allowed_domains: list[str] = field(default_factory=lambda: [d.lower() for d in _list(os.getenv("LOGFIX_OIDC_ALLOWED_DOMAINS", ""))])
    local_login: str = field(default_factory=lambda: os.getenv("LOGFIX_LOCAL_LOGIN", "on").strip().lower())

    @property
    def enabled(self) -> bool:
        return bool(self.issuer.startswith("https://") and self.client_id and self.client_secret)

    def local_policy(self) -> str:
        """'on' | 'admin-only' | 'off'. Never 'off' without working SSO, so nobody is locked out."""
        p = self.local_login if self.local_login in ("on", "admin-only", "off") else "on"
        return p if self.enabled else "on"


def _http() -> httpx.Client:
    return httpx.Client(timeout=15, transport=_transport, follow_redirects=False)


def _get_json(url: str, ttl: int = 3600) -> dict:
    now = time.time()
    with _lock:
        hit = _cache.get(url)
        if hit and now - hit[0] < ttl:
            return hit[1]
    if not url.startswith("https://"):
        raise SSOError("The identity provider must use https")
    try:
        with _http() as c:
            r = c.get(url)
    except httpx.HTTPError as e:
        raise SSOError(f"Could not reach the identity provider: {e}") from e
    if r.status_code != 200:
        raise SSOError(f"The identity provider answered HTTP {r.status_code} for {url}")
    data = r.json()
    with _lock:
        _cache[url] = (now, data)
    return data


def discovery(cfg: SSOConfig) -> dict:
    return _get_json(f"{cfg.issuer}/.well-known/openid-configuration")


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def start(db: Database, cfg: SSOConfig, redirect_uri: str) -> str:
    """Return the provider URL to send the browser to."""
    d = discovery(cfg)
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    _cleanup(db)
    db.execute("INSERT INTO sso_states(state,nonce,verifier,created_at) VALUES(?,?,?,?)", (state, nonce, verifier, now_iso()))
    q = {"client_id": cfg.client_id, "response_type": "code", "redirect_uri": redirect_uri, "scope": "openid profile email",
         "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256", "response_mode": "query"}
    return f"{d['authorization_endpoint']}?{urlencode(q)}"


def _cleanup(db: Database) -> None:
    cutoff = to_iso(datetime.now(timezone.utc) - timedelta(seconds=STATE_TTL))
    db.execute("DELETE FROM sso_states WHERE created_at < ?", (cutoff,))


def _pop_state(db: Database, state: str) -> dict:
    _cleanup(db)
    row = db.one("SELECT * FROM sso_states WHERE state=? AND token IS NULL", (state,))
    if not row:
        raise SSOError("This sign-in link has expired or was already used. Start again.")
    db.execute("DELETE FROM sso_states WHERE state=?", (state,))
    return row


def _decode(cfg: SSOConfig, token: str, audience: str | None, what: str) -> dict:
    """Check a provider-signed JWT: allowed algorithm, a key from the provider's JWKS, issuer, expiry (and audience)."""
    d = discovery(cfg)
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as e:
        raise SSOError(f"The {what} is malformed: {e}") from e
    if header.get("alg") not in ("RS256", "RS384", "RS512", "ES256", "ES384", "PS256"):
        raise SSOError(f"The {what} uses an algorithm LogFix does not accept")
    keys = _get_json(d["jwks_uri"]).get("keys") or []
    key = next((k for k in keys if k.get("kid") == header.get("kid")), None)
    if key is None:            # keys rotate: refresh once
        with _lock:
            _cache.pop(d["jwks_uri"], None)
        keys = _get_json(d["jwks_uri"]).get("keys") or []
        key = next((k for k in keys if k.get("kid") == header.get("kid")), None)
    if key is None:
        raise SSOError(f"The {what} was signed with an unknown key")
    need = ["exp", "iss", "sub"] + (["iat", "aud"] if audience else [])
    try:
        return jwt.decode(token, jwt.PyJWK(key).key, algorithms=[header["alg"]], audience=audience,
                          issuer=d.get("issuer") or cfg.issuer, leeway=60,
                          options={"require": need, "verify_aud": audience is not None})
    except jwt.PyJWTError as e:
        raise SSOError(f"The {what} is not valid: {e}") from e


def verify_id_token(cfg: SSOConfig, id_token: str, nonce: str) -> dict:
    claims = _decode(cfg, id_token, cfg.client_id, "ID token")
    if claims.get("nonce") != nonce:
        raise SSOError("The ID token does not belong to this sign-in (nonce mismatch)")
    return claims


def access_token_claims(cfg: SSOConfig, access_token: str | None, id_claims: dict) -> dict:
    """Claims of the access token from the same sign-in, or {} when it cannot be trusted (opaque, another
    audience's token we cannot verify, issued to another client, or for another user). Never raises."""
    if not access_token or access_token.count(".") != 2:
        return {}
    try:
        c = _decode(cfg, access_token, None, "access token")
    except SSOError:
        return {}
    same_user = c.get("sub") == id_claims.get("sub") or (c.get("oid") and c.get("oid") == id_claims.get("oid"))
    for_us = c.get("azp") == cfg.client_id or c.get("client_id") == cfg.client_id
    return c if same_user and for_us else {}


def role_names(claims: dict, client_id: str) -> set[str]:
    """Every role and group name in a token, lower-cased. Only this client's Keycloak client roles count."""
    out: set[str] = set()

    def add(v) -> None:
        for x in ([v] if isinstance(v, str) else v if isinstance(v, (list, tuple)) else []):
            if not isinstance(x, (str, int)):
                continue
            n = str(x).strip().lower()
            if n:
                out.add(n)
                if n.startswith("/") and n.count("/") == 1:     # Keycloak top-level group with "Full group path" on
                    out.add(n[1:])
    add(claims.get("roles"))
    add(claims.get("groups"))
    realm = claims.get("realm_access")
    if isinstance(realm, dict):
        add(realm.get("roles"))
    mine = (claims.get("resource_access") or {}).get(client_id) if isinstance(claims.get("resource_access"), dict) else None
    if isinstance(mine, dict):
        add(mine.get("roles"))
    return out


def _granted(cfg: SSOConfig, names: set[str]) -> str | None:
    if names & {r.lower() for r in cfg.admin_roles}:
        return "admin"
    if names & {r.lower() for r in cfg.analyst_roles}:
        return "analyst"
    return None


def role_for(cfg: SSOConfig, claims: dict, extra: dict | None = None) -> str | None:
    """Admin or analyst from the ID token, else from the access token of the same sign-in, else the default role."""
    got = _granted(cfg, role_names(claims, cfg.client_id))
    if got is None and extra:
        got = _granted(cfg, role_names(extra, cfg.client_id))
    if got:
        return got
    return None if cfg.default_role == "none" else (cfg.default_role if cfg.default_role in ("viewer", "analyst") else "viewer")


def finish(db: Database, cfg: SSOConfig, code: str, state: str, redirect_uri: str) -> dict:
    """Exchange the code, check the ID token, and create or update the LogFix user. Returns the user row."""
    st = _pop_state(db, state)
    d = discovery(cfg)
    try:
        with _http() as c:
            r = c.post(d["token_endpoint"], data={
                "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                "client_id": cfg.client_id, "client_secret": cfg.client_secret, "code_verifier": st["verifier"]})
    except httpx.HTTPError as e:
        raise SSOError(f"Could not reach the identity provider: {e}") from e
    if r.status_code != 200:
        try:
            msg = r.json().get("error_description") or r.json().get("error")
        except (json.JSONDecodeError, AttributeError):
            msg = r.text[:200]
        raise SSOError(f"The identity provider refused the sign-in: {str(msg)[:300]}")
    body = r.json()
    tok = body.get("id_token")
    if not tok:
        raise SSOError("The identity provider returned no ID token")
    claims = verify_id_token(cfg, tok, st["nonce"])
    email = (claims.get("email") or claims.get("preferred_username") or claims.get("upn") or "").strip()
    if not email:
        raise SSOError("The identity provider did not send an email or user name")
    if cfg.allowed_domains and email.split("@")[-1].lower() not in cfg.allowed_domains:
        raise SSOError("Your account's domain is not allowed to use this LogFix")
    extra = None
    if _granted(cfg, role_names(claims, cfg.client_id)) is None:
        extra = access_token_claims(cfg, body.get("access_token"), claims)
    role = role_for(cfg, claims, extra)
    if role is None:
        raise SSOError("Your account has no LogFix role. Ask an administrator to give you one in your identity provider "
                       "(an app role in Entra ID, a role or group in Keycloak).")
    subject = f"{claims['iss']}|{claims.get('oid') or claims['sub']}"
    u = db.one("SELECT * FROM users WHERE sso_subject=?", (subject,))
    now = now_iso()
    if u:
        if u["disabled"]:
            raise SSOError("Your LogFix account is disabled. Ask an administrator.")
        db.execute("UPDATE users SET role=?, email=?, display_name=?, last_login=? WHERE id=?",
                   (role, email, claims.get("name"), now, u["id"]))
    else:
        if db.one("SELECT 1 FROM users WHERE lower(username)=lower(?)", (email,)):
            raise SSOError(f"A local account named {email} already exists. An administrator must remove or rename it first.")
        uid = db.execute("INSERT INTO users(username,password_hash,role,must_change,created_at,auth_source,sso_subject,email,display_name,last_login) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (email, "sso$disabled", role, 0, now, "sso", subject, email, claims.get("name"), now))
        db.audit(email, "user.create_sso", email, {"role": role})
        u = {"id": uid}
    return db.one("SELECT * FROM users WHERE id=?", (u["id"],))


def stash_token(db: Database, token: str) -> str:
    """One-time code the browser swaps for the session token, so the token never appears in a URL."""
    code = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sso_states(state,nonce,verifier,token,created_at) VALUES(?,?,?,?,?)", (code, "", "", token, now_iso()))
    return code


def take_token(db: Database, code: str) -> str:
    cutoff = to_iso(datetime.now(timezone.utc) - timedelta(seconds=CODE_TTL))
    row = db.one("SELECT * FROM sso_states WHERE state=? AND token IS NOT NULL AND created_at >= ?", (code, cutoff))
    db.execute("DELETE FROM sso_states WHERE state=?", (code,))
    if not row:
        raise SSOError("This sign-in code has expired. Sign in again.")
    return row["token"]
