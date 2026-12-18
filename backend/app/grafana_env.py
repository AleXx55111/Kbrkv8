"""Prints the environment for the bundled Grafana as shell `export` lines (used by deploy/start.sh).

Grafana listens on 127.0.0.1 only. People reach it through LogFix's /grafana proxy, which signs them in
with auth-proxy headers; Grafana's own login form, sign-up and basic login from outside are switched off.
"""
from __future__ import annotations

import shlex
from urllib.parse import urlsplit

from .config import load_settings
from .services.grafana import derived_secret


def grafana_env() -> dict[str, str]:
    s = load_settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    public = s.public_url or "http://localhost:8000"
    parts = urlsplit(public)
    gdata = s.data_dir / "grafana"
    (gdata / "plugins").mkdir(parents=True, exist_ok=True)
    return {
        "GF_SERVER_HTTP_ADDR": "127.0.0.1",
        "GF_SERVER_HTTP_PORT": "3000",
        "GF_SERVER_DOMAIN": parts.hostname or "localhost",
        "GF_SERVER_ROOT_URL": public.rstrip("/") + "/grafana/",
        "GF_SERVER_SERVE_FROM_SUB_PATH": "true",
        "GF_SERVER_ENFORCE_DOMAIN": "false",
        "GF_PATHS_DATA": str(gdata),
        "GF_PATHS_LOGS": str(gdata / "logs"),
        "GF_PATHS_PLUGINS": str(gdata / "plugins"),
        "GF_SECURITY_ADMIN_USER": "admin",
        "GF_SECURITY_ADMIN_PASSWORD": derived_secret(s.data_dir, "grafana-admin"),
        "GF_SECURITY_ALLOW_EMBEDDING": "true",
        "GF_SECURITY_COOKIE_SECURE": "true" if parts.scheme == "https" else "false",
        "GF_SECURITY_COOKIE_SAMESITE": "lax",
        "GF_SECURITY_DISABLE_GRAVATAR": "true",
        "GF_AUTH_PROXY_ENABLED": "true",
        "GF_AUTH_PROXY_HEADER_NAME": "X-WEBAUTH-USER",
        "GF_AUTH_PROXY_HEADER_PROPERTY": "username",
        "GF_AUTH_PROXY_AUTO_SIGN_UP": "true",
        "GF_AUTH_PROXY_HEADERS": "Name:X-WEBAUTH-NAME Role:X-WEBAUTH-ROLE",
        "GF_AUTH_PROXY_WHITELIST": "127.0.0.1, ::1",
        "GF_AUTH_PROXY_ENABLE_LOGIN_TOKEN": "false",
        "GF_AUTH_DISABLE_LOGIN_FORM": "true",
        "GF_AUTH_DISABLE_SIGNOUT_MENU": "true",
        "GF_USERS_ALLOW_SIGN_UP": "false",
        "GF_USERS_ALLOW_ORG_CREATE": "false",
        "GF_USERS_AUTO_ASSIGN_ORG_ROLE": "Viewer",
        "GF_LIVE_MAX_CONNECTIONS": "0",
        "GF_ANALYTICS_REPORTING_ENABLED": "false",
        "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
        "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES": "false",
        "GF_NEWS_NEWS_FEED_ENABLED": "false",
        "GF_SNAPSHOTS_EXTERNAL_ENABLED": "false",
        "GF_PUBLIC_DASHBOARDS_ENABLED": "false",
        "GF_LOG_LEVEL": "warn",
        "GF_LOG_MODE": "console",
    }


if __name__ == "__main__":
    for k, v in grafana_env().items():
        print(f"export {k}={shlex.quote(v)}")
