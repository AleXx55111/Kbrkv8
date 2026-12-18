import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.services import sso

ISS = "https://login.example.com/tenant-1/v2.0"


class FakeIdP:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
        jwk.update({"kid": "k1", "use": "sig", "alg": "RS256"})
        self.jwks = {"keys": [jwk]}
        self.claims = {}
        self.token_requests = []
        self.nonce = None
        self.token_status = 200
        self.access = None          # claims for a signed access token (Keycloak style); None = opaque "x"
        self.access_key = None

    def id_token(self, **over):
        now = int(time.time())
        c = {"iss": ISS, "aud": "client-123", "sub": "sub-1", "oid": "oid-1", "iat": now, "exp": now + 600,
             "nonce": self.nonce, "preferred_username": "asha@contoso.com", "name": "Asha", **self.claims, **over}
        return jwt.encode(c, self.key, algorithm="RS256", headers={"kid": "k1"})

    def access_token(self):
        if self.access is None:
            return "x"
        now = int(time.time())
        c = {"iss": ISS, "aud": "account", "azp": "client-123", "sub": "sub-1", "iat": now, "exp": now + 600, **self.access}
        return jwt.encode(c, self.access_key or self.key, algorithm="RS256", headers={"kid": "k1"})

    def handler(self, req: httpx.Request):
        p = req.url.path
        if p == "/tenant-1/v2.0/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": ISS, "authorization_endpoint": "https://login.example.com/authorize",
                                             "token_endpoint": "https://login.example.com/token", "jwks_uri": "https://login.example.com/keys"})
        if p == "/keys":
            return httpx.Response(200, json=self.jwks)
        if p == "/token":
            form = parse_qs(req.content.decode())
            self.token_requests.append(form)
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant", "error_description": "AADSTS70008: code expired"})
            return httpx.Response(200, json={"id_token": self.id_token(), "access_token": self.access_token()})
        return httpx.Response(404)


@pytest.fixture
def idp(monkeypatch):
    f = FakeIdP()
    monkeypatch.setattr(sso, "_transport", httpx.MockTransport(f.handler))
    monkeypatch.setattr(sso, "_cache", {})
    monkeypatch.setenv("LOGFIX_OIDC_ISSUER", ISS)
    monkeypatch.setenv("LOGFIX_OIDC_CLIENT_ID", "client-123")
    monkeypatch.setenv("LOGFIX_OIDC_CLIENT_SECRET", "s3cret")
    return f


def login(env, idp, **claims):
    r = env.client.get("/api/auth/sso/start", follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["client_id"] == ["client-123"]
    idp.nonce = q["nonce"][0]
    idp.claims = claims
    cb = env.client.get(f"/api/auth/sso/callback?code=abc&state={q['state'][0]}", follow_redirects=False)
    loc = cb.headers["location"]
    if "sso_error=" in loc:
        return None, loc
    code = parse_qs(urlparse(loc.replace("/#/", "/")).query)["sso_code"][0]
    return env.client.post("/api/auth/sso/exchange", json={"code": code}).json(), loc


def test_config_off_by_default(env):
    assert env.client.get("/api/auth/sso/config").json() == {"enabled": False, "name": "Microsoft", "local_login": "on"}
    assert env.client.get("/api/auth/sso/start", follow_redirects=False).status_code == 404


def test_sso_login_creates_user_with_role(env, idp):
    out, _ = login(env, idp, roles=["LogFix.Analyst"])
    assert out["user"]["username"] == "asha@contoso.com" and out["user"]["role"] == "analyst" and out["user"]["auth_source"] == "sso"
    assert idp.token_requests[0]["code_verifier"][0] and idp.token_requests[0]["client_secret"] == ["s3cret"]
    me = env.client.get("/api/auth/me", headers={"Authorization": f"Bearer {out['token']}"}).json()
    assert me["username"] == "asha@contoso.com"
    # role follows the identity provider at the next sign-in
    out2, _ = login(env, idp, roles=["LogFix.Admin"])
    assert out2["user"]["role"] == "admin" and out2["user"]["id"] == out["user"]["id"]
    # SSO users cannot use a password
    r = env.client.post("/api/auth/login", json={"username": "asha@contoso.com", "password": "whatever-123"})
    assert r.status_code == 403


def test_bad_tokens_are_rejected(env, idp, monkeypatch):
    _, loc = login(env, idp, aud="someone-else")
    assert "sso_error=" in loc and "not%20valid" in loc
    _, loc = login(env, idp, nonce="replayed")
    assert "nonce" in loc
    _, loc = login(env, idp, exp=int(time.time()) - 3600)
    assert "sso_error=" in loc
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(FakeIdP, "id_token", lambda self, **o: jwt.encode({"iss": ISS, "aud": "client-123", "sub": "x", "iat": int(time.time()),
                                                                         "exp": int(time.time()) + 600, "nonce": self.nonce}, other,
                                                                        algorithm="RS256", headers={"kid": "k1"}))
    _, loc = login(env, idp)
    assert "sso_error=" in loc and "Signature" in loc.replace("%20", " ")


def test_state_is_single_use_and_codes_expire(env, idp):
    r = env.client.get("/api/auth/sso/start", follow_redirects=False)
    q = parse_qs(urlparse(r.headers["location"]).query)
    idp.nonce = q["nonce"][0]
    first = env.client.get(f"/api/auth/sso/callback?code=abc&state={q['state'][0]}", follow_redirects=False).headers["location"]
    second = env.client.get(f"/api/auth/sso/callback?code=abc&state={q['state'][0]}", follow_redirects=False).headers["location"]
    assert "sso_code=" in first and "expired" in second
    code = parse_qs(urlparse(first.replace("/#/", "/")).query)["sso_code"][0]
    assert env.client.post("/api/auth/sso/exchange", json={"code": code}).status_code == 200
    assert env.client.post("/api/auth/sso/exchange", json={"code": code}).status_code == 400


def test_role_policy_domains_and_provider_errors(env, idp, monkeypatch):
    monkeypatch.setenv("LOGFIX_OIDC_DEFAULT_ROLE", "none")
    _, loc = login(env, idp)
    assert "no%20LogFix%20role" in loc
    monkeypatch.setenv("LOGFIX_OIDC_DEFAULT_ROLE", "viewer")
    monkeypatch.setenv("LOGFIX_OIDC_ALLOWED_DOMAINS", "fabrikam.com")
    _, loc = login(env, idp)
    assert "domain" in loc
    monkeypatch.delenv("LOGFIX_OIDC_ALLOWED_DOMAINS")
    idp.token_status = 400
    _, loc = login(env, idp)
    assert "AADSTS70008" in loc.replace("%3A", ":")
    r = env.client.get("/api/auth/sso/callback?error=access_denied&error_description=User%20cancelled", follow_redirects=False)
    assert "User%20cancelled" in r.headers["location"]


def test_local_login_policy(env, idp, monkeypatch):
    from conftest import make_user
    make_user(env, "ana", "analyst")
    monkeypatch.setenv("LOGFIX_LOCAL_LOGIN", "admin-only")
    r = env.client.post("/api/auth/login", json={"username": "ana", "password": "UserPass1234"})
    assert r.status_code == 403
    assert env.client.get("/api/auth/sso/config").json()["local_login"] == "admin-only"
    monkeypatch.setenv("LOGFIX_LOCAL_LOGIN", "off")
    assert env.client.post("/api/auth/login", json={"username": "admin", "password": "x"}).status_code == 403
    # without working SSO, "off" is ignored so nobody is locked out
    monkeypatch.delenv("LOGFIX_OIDC_CLIENT_SECRET")
    assert env.client.get("/api/auth/sso/config").json()["local_login"] == "on"


def test_local_account_name_clash(env, idp):
    from conftest import make_user
    make_user(env, "asha@contoso.com", "viewer")
    _, loc = login(env, idp)
    assert "already%20exists" in loc


def test_keycloak_roles_and_groups(env, idp, monkeypatch):
    out, _ = login(env, idp, realm_access={"roles": ["offline_access", "LogFix.Admin"]})
    assert out["user"]["role"] == "admin"
    out, _ = login(env, idp, resource_access={"client-123": {"roles": ["LogFix.Analyst"]}, "other": {"roles": ["LogFix.Admin"]}})
    assert out["user"]["role"] == "analyst"            # another client's roles never count
    out, _ = login(env, idp, groups=["/LogFix.Admin"])
    assert out["user"]["role"] == "admin"              # top-level group with "Full group path" on
    out, _ = login(env, idp, groups=["/Sales/LogFix.Admin"])
    assert out["user"]["role"] == "viewer"             # a nested group needs its full path in the setting
    monkeypatch.setenv("LOGFIX_OIDC_ADMIN_ROLES", "/Ops/LogFix.Admin")
    out, _ = login(env, idp, groups=["/Ops/LogFix.Admin"])
    assert out["user"]["role"] == "admin"


def test_keycloak_roles_from_the_access_token(env, idp):
    idp.access = {"realm_access": {"roles": ["LogFix.Admin"]}}
    out, _ = login(env, idp)                            # ID token has no roles (Keycloak's default)
    assert out["user"]["role"] == "admin"
    for bad in ({"azp": "someone-else"}, {"sub": "another-user"}, {"iss": "https://evil.example.com"}, {"exp": int(time.time()) - 3600}):
        idp.access = {"realm_access": {"roles": ["LogFix.Admin"]}, **bad}
        out, _ = login(env, idp)
        assert out["user"]["role"] == "viewer", bad
    idp.access, idp.access_key = {"realm_access": {"roles": ["LogFix.Admin"]}}, rsa.generate_private_key(public_exponent=65537, key_size=2048)
    out, _ = login(env, idp)
    assert out["user"]["role"] == "viewer"             # not signed by the provider


def test_role_names_ignore_junk():
    names = sso.role_names({"roles": "LogFix.Admin", "groups": [None, {"x": 1}, 7, " Ops "], "realm_access": ["bad"],
                            "resource_access": {"c": "bad"}}, "c")
    assert names == {"logfix.admin", "7", "ops"}
