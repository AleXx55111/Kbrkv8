"""Backups, data retention and the security checklist."""
from __future__ import annotations

import gzip
import os
import re
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from ..context import AppContext
from ..db import Database, now_iso, to_iso, utcnow

_transport: httpx.BaseTransport | None = None   # tests
_backup_lock = threading.Lock()
NAME_RX = re.compile(r"^logfix-\d{8}-\d{6}\.db\.gz$")

# ---------------- backups ----------------


def backup_dir(actx: AppContext) -> Path:
    d = actx.settings.data_dir / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _keep() -> int:
    try:
        return max(1, int(os.getenv("LOGFIX_BACKUP_KEEP", "7")))
    except ValueError:
        return 7


def backup_every_hours() -> int:
    try:
        return max(0, int(os.getenv("LOGFIX_BACKUP_HOURS", "24")))
    except ValueError:
        return 24


def offsite_url() -> str:
    return os.getenv("LOGFIX_BACKUP_AZURE_SAS_URL", "").strip()


def list_backups(actx: AppContext) -> list[dict]:
    out = []
    for p in sorted(backup_dir(actx).glob("logfix-*.db.gz"), reverse=True):
        if NAME_RX.match(p.name):
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size, "created_at": to_iso(datetime.fromtimestamp(st.st_mtime, timezone.utc))})
    return out


def upload_offsite(path: Path) -> str:
    """Copy a backup to Azure Blob Storage with a container SAS URL (write + create only is enough)."""
    url = offsite_url()
    if not url:
        return "not configured"
    if not url.startswith("https://") or "?" not in url:
        raise ValueError("LOGFIX_BACKUP_AZURE_SAS_URL must be an https container URL with a SAS token")
    base, sas = url.split("?", 1)
    target = f"{base.rstrip('/')}/{path.name}?{sas}"
    with httpx.Client(timeout=300, transport=_transport) as c:
        with path.open("rb") as fh:
            r = c.put(target, content=fh.read(), headers={"x-ms-blob-type": "BlockBlob", "Content-Type": "application/gzip"})
    if r.status_code not in (200, 201):
        raise ValueError(f"Azure Blob upload failed: HTTP {r.status_code} {r.text[:200]}")
    return "uploaded"


def make_backup(actx: AppContext, actor: str = "scheduler") -> dict:
    """Consistent copy of the live SQLite database (online backup API), gzip-compressed, old copies pruned."""
    with _backup_lock:
        d = backup_dir(actx)
        stamp = utcnow().strftime("%Y%m%d-%H%M%S")
        tmp = d / f".tmp-{stamp}.db"
        final = d / f"logfix-{stamp}.db.gz"
        src = sqlite3.connect(actx.db.path, timeout=30)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        with tmp.open("rb") as fi, gzip.open(final, "wb", compresslevel=6) as fo:
            shutil.copyfileobj(fi, fo)
        tmp.unlink(missing_ok=True)
        for old in [p for p in sorted(d.glob("logfix-*.db.gz"), reverse=True) if NAME_RX.match(p.name)][_keep():]:
            old.unlink(missing_ok=True)
        try:
            offsite = upload_offsite(final)
        except (ValueError, httpx.HTTPError) as e:
            offsite = f"failed: {e}"[:300]
        info = {"name": final.name, "size": final.stat().st_size, "offsite": offsite, "at": now_iso()}
        actx.db.set_setting("last_backup", info)
        actx.db.audit(actor, "backup.create", final.name, {"offsite": offsite})
        return info


def maybe_backup(actx: AppContext) -> dict | None:
    hours = backup_every_hours()
    if not hours:
        return None
    last = actx.db.get_setting("last_backup") or {}
    if last.get("at") and last["at"] > to_iso(utcnow() - timedelta(hours=hours)):
        return None
    try:
        return make_backup(actx)
    except Exception as e:  # noqa: BLE001  a failed backup must not stop the scheduler
        actx.db.set_setting("last_backup", {**last, "error": str(e)[:300], "error_at": now_iso()})
        return None


def backup_path(actx: AppContext, name: str) -> Path | None:
    if not NAME_RX.match(name or ""):
        return None
    p = backup_dir(actx) / name
    return p if p.is_file() else None


# ---------------- retention ----------------
RETENTION_DEFAULTS = {"chats_days": 180, "ci_failures_days": 90, "audit_days": 365, "closed_incidents_days": 0, "llm_usage_days": 400}


def get_retention(db: Database) -> dict:
    return {**RETENTION_DEFAULTS, **(db.get_setting("retention") or {})}


def purge_retention(actx: AppContext) -> dict:
    """Delete data older than the admin's limits. 0 = keep forever. Logs use LOGFIX_RETENTION_DAYS."""
    r = get_retention(actx.db)
    out = {}
    db = actx.db

    def cut(days):
        return to_iso(utcnow() - timedelta(days=int(days)))
    with db.connect() as c:
        if r["chats_days"]:
            old = [x[0] for x in c.execute("SELECT id FROM chat_sessions WHERE COALESCE(updated_at, created_at) < ?", (cut(r["chats_days"]),))]
            for sid in old:
                c.execute("DELETE FROM chat_attachments WHERE message_id IN (SELECT id FROM chat_messages WHERE session_id=?)", (sid,))
                c.execute("DELETE FROM chat_messages WHERE session_id=?", (sid,))
                c.execute("DELETE FROM chat_sessions WHERE id=?", (sid,))
            out["chats"] = len(old)
        if r["ci_failures_days"]:
            out["ci_failures"] = c.execute("DELETE FROM ci_failures WHERE created_at < ?", (cut(r["ci_failures_days"]),)).rowcount
        if r["audit_days"]:
            out["audit"] = c.execute("DELETE FROM audit WHERE ts < ?", (cut(r["audit_days"]),)).rowcount
        if r["llm_usage_days"]:
            out["llm_usage"] = c.execute("DELETE FROM llm_usage WHERE ts < ?", (cut(r["llm_usage_days"]),)).rowcount
    if r["closed_incidents_days"]:
        from .inbox import set_cutoff
        old = db.query("SELECT id, fingerprint, service FROM incidents WHERE status IN ('resolved','closed') AND updated_at < ?",
                       (cut(r["closed_incidents_days"]),))
        for inc in old:
            set_cutoff(db, inc["fingerprint"], inc["service"], now_iso())   # old logs must not bring it back
            db.execute("DELETE FROM incidents WHERE id=?", (inc["id"],))
        out["incidents"] = len(old)
    return out


# ---------------- security checklist ----------------
def security_checklist(actx: AppContext) -> list[dict]:
    from ..redact import PII_KEYS, _state
    from .sso import SSOConfig
    s = actx.settings
    sso = SSOConfig()
    items = []

    def add(key, ok, title, fix, level="warn"):
        items.append({"key": key, "status": "ok" if ok else level, "title": title, "fix": None if ok else fix})

    add("prod", s.env in ("prod", "production"), "Production mode is on (LOGFIX_ENV=production)",
        "Set LOGFIX_ENV=production. LogFix then refuses to start without its own encryption key and signing secret.")
    add("secret_key", bool(s.secret_key), "Encryption key comes from the environment, not the data disk",
        "Set LOGFIX_SECRET_KEY (48+ random characters). Today the key sits next to the database, so a copy of the disk is enough to read saved tokens.", "bad")
    add("jwt", bool(s.jwt_secret), "Sign-in tokens are signed with a secret from the environment", "Set LOGFIX_JWT_SECRET (48+ random characters).")
    add("https", (s.public_url or "").startswith("https://"), "LogFix is served over HTTPS", "Serve LogFix behind HTTPS and set LOGFIX_PUBLIC_URL.", "bad")
    add("sso", sso.enabled, "Single sign-on is set up (multi-factor login comes from the identity provider)",
        "Set LOGFIX_OIDC_ISSUER, LOGFIX_OIDC_CLIENT_ID and LOGFIX_OIDC_CLIENT_SECRET (Entra ID app registration).")
    add("local_login", sso.local_policy() != "on", "Password sign-in is limited to an emergency admin account",
        "After SSO works, set LOGFIX_LOCAL_LOGIN=admin-only.")
    add("initial_pw", not (s.data_dir / "initial_admin_password.txt").exists(), "No generated admin password file is left on disk",
        "Sign in, change the admin password, then delete data/initial_admin_password.txt.")
    disk = os.path.ismount(s.data_dir) or os.path.ismount(s.data_dir.parent)
    add("disk", disk, "Data is on a separate, persistent disk",
        "Mount a persistent disk at the data folder (Render: Disks > mount path /data). Without it every redeploy deletes all data.", "bad")
    last = actx.db.get_setting("last_backup") or {}
    recent = bool(last.get("at")) and last["at"] > to_iso(utcnow() - timedelta(hours=max(backup_every_hours(), 24) + 2))
    add("backup", recent and backup_every_hours() > 0, "A backup was taken in the last day",
        "Backups run daily by default (LOGFIX_BACKUP_HOURS). Click 'Back up now' or check the error under Backups.")
    add("offsite", bool(offsite_url()) and str(last.get("offsite", "")).startswith("uploaded"), "Backups are copied off the server (Azure Blob Storage)",
        "Set LOGFIX_BACKUP_AZURE_SAS_URL to a container SAS URL, so a lost disk does not lose the backups too.")
    pii_on = len([k for k in PII_KEYS if k in _state["on"]])
    add("pii", pii_on >= len(PII_KEYS) - 1, f"Personal-data masking: {pii_on} of {len(PII_KEYS)} categories on",
        "Administration > Privacy: switch on the categories that apply to your logs.")
    prov = actx.llm.config().get("provider")
    add("ai", prov in ("bedrock", "azure_openai"), "The AI model runs in your own cloud account (Bedrock or Azure OpenAI)",
        "Configure Bedrock or Azure OpenAI in Administration > AI model.", "info")
    admins = actx.db.one("SELECT COUNT(*) AS n FROM users WHERE role='admin' AND disabled=0")["n"]
    add("admins", 1 <= admins <= 3, f"{admins} active admin account(s)", "Keep between 1 and 3 admins; give everyone else analyst or viewer.")
    return items
