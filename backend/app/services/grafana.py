"""Grafana integration.

What it does
- Keeps Grafana in step with LogFix: every AWS / Azure / GCP log source becomes a Grafana data source
  (same credentials), each cloud gets a folder with Grafana's own ready-made dashboards, and a
  "LogFix" contact point so Grafana alerts arrive here as incidents.
- Turns Grafana alert notifications into LogFix incidents (with a log line as evidence).
- Marks LogFix incidents on Grafana graphs (annotations).

Grafana is never exposed directly. Browsers reach it only through LogFix's /grafana proxy, which signs
the user in (auth proxy headers). LogFix itself calls the Grafana API with the bundled admin password
(bundled mode) or a service-account token (external mode).

Nothing here was tested against a live Grafana in development: request shapes follow Grafana's HTTP
API documentation. Every call reports its error back to the admin page so a mismatch is visible.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..db import Database, now_iso, parse_ts, to_iso, utcnow
from ..normalize import SEVERITIES, rank
from ..redact import redact
from ..security import _load_or_create

CLOUD_PLUGIN = {"aws": "cloudwatch", "azure": "grafana-azure-monitor-datasource", "gcp": "stackdriver"}
CLOUD_TITLE = {"aws": "AWS", "azure": "Azure", "gcp": "Google Cloud"}
CONTACT_UID = "logfix-webhook"
CONTACT_NAME = "LogFix"
ANNOTATION_TAG = "logfix"
SEV_MAP = {"critical": "CRITICAL", "page": "CRITICAL", "p1": "CRITICAL", "high": "HIGH", "error": "HIGH", "major": "HIGH",
           "p2": "HIGH", "warning": "MEDIUM", "warn": "MEDIUM", "medium": "MEDIUM", "minor": "MEDIUM", "p3": "MEDIUM",
           "low": "LOW", "info": "LOW", "p4": "LOW", "none": "LOW"}
SERVICE_LABELS = ("service", "app", "application", "job", "resourceName", "resource", "InstanceId", "instance", "host", "pod", "namespace")
MAX_ALERTS = 200
REOPEN_MINUTES = 60


def derived_secret(data_dir, purpose: str) -> str:
    """Stable secret for one purpose (Grafana admin password, alert secret), from a key stored in the data folder."""
    base = _load_or_create(data_dir / "grafana.key", lambda: __import__("secrets").token_urlsafe(48))
    return hmac.new(base.encode(), purpose.encode(), hashlib.sha256).hexdigest()[:40]


def safe_path(url: str | None) -> str | None:
    """Turn any Grafana link into a relative /grafana/... path. Anything else (other hosts, javascript:, etc.) is dropped."""
    if not url or not isinstance(url, str):
        return None
    parts = urlsplit(url.strip())
    if parts.scheme and parts.scheme not in ("http", "https"):
        return None
    path = parts.path or ""
    if not path.startswith("/grafana/") or ".." in path or "//" in path:
        return None
    return path + (f"?{parts.query}" if parts.query else "")


class GrafanaError(Exception):
    pass


class Grafana:
    """API client plus sync state. One instance per app, stored on AppContext.grafana."""

    def __init__(self, actx, transport: httpx.BaseTransport | None = None, async_transport: httpx.AsyncBaseTransport | None = None):
        s = actx.settings
        self.actx = actx
        self.mode = s.grafana_mode
        self.base = s.grafana_url.rstrip("/")
        if self.mode == "bundled":
            self.auth = httpx.BasicAuth("admin", derived_secret(s.data_dir, "grafana-admin"))
            self.hook_secret = derived_secret(s.data_dir, "grafana-hook")
            port = __import__("os").getenv("PORT", "8000")
            self.hook_url = s.grafana_hook_url or f"http://127.0.0.1:{port}/api/hooks/grafana"
        else:
            self.auth = None
            self.hook_secret = s.grafana_hook_secret
            self.hook_url = s.grafana_hook_url or (f"{s.public_url}/api/hooks/grafana" if s.public_url else "")
        self.token = s.grafana_token
        self._http = httpx.Client(transport=transport, timeout=20)
        self._async_transport = async_transport
        self._async: httpx.AsyncClient | None = None
        self.sync_inline = False          # tests: run syncs in the calling thread
        self._lock = threading.Lock()
        self._search_cache: dict[str, tuple[float, list]] = {}

    # ---------- plumbing ----------
    def headers(self) -> dict:
        h = {"Accept": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def call(self, method: str, path: str, body: Any = None, params: dict | None = None, extra: dict | None = None,
             ok: tuple = (200,), timeout: float | None = None) -> Any:
        try:
            r = self._http.request(method, self.base + path, json=body, params=params, auth=self.auth,
                                   headers={**self.headers(), **(extra or {})}, timeout=timeout or 20)
        except httpx.HTTPError as e:
            raise GrafanaError(f"Cannot reach Grafana at {self.base}: {type(e).__name__}") from e
        if r.status_code not in ok:
            try:
                msg = r.json().get("message") or r.text
            except ValueError:
                msg = r.text
            raise GrafanaError(f"{method} {path} -> HTTP {r.status_code}: {str(msg)[:200]}")
        try:
            return r.json() if r.content else {}
        except ValueError:
            return {}

    def proxy_client(self) -> httpx.AsyncClient:
        if self._async is None:
            self._async = httpx.AsyncClient(transport=self._async_transport, timeout=httpx.Timeout(60, connect=5))
        return self._async

    def health(self) -> dict:
        try:
            r = self._http.get(self.base + "/api/health", timeout=4)
            data = r.json() if r.status_code == 200 else {}
            return {"ok": r.status_code == 200 and data.get("database") == "ok", "version": data.get("version"),
                    "error": None if r.status_code == 200 else f"HTTP {r.status_code}"}
        except (httpx.HTTPError, ValueError) as e:
            return {"ok": False, "version": None, "error": f"Grafana is not reachable ({type(e).__name__}). It may still be starting."}

    # ---------- state kept in LogFix settings ----------
    def state(self) -> dict:
        return self.actx.db.get_setting("grafana", {}) or {}

    def save_state(self, **kv) -> None:
        with self._lock:
            st = self.state()
            st.update(kv)
            self.actx.db.set_setting("grafana", st)

    # ---------- data sources ----------
    @staticmethod
    def datasource_spec(src: dict, cfg: dict, sec: dict) -> tuple[dict | None, str | None]:
        """Grafana data source for one LogFix source, or (None, reason) when it cannot be mapped."""
        cloud, sid = src["cloud"], src["id"]
        base = {"uid": f"logfix-{cloud}-{sid}", "name": f"{src['name']} (LogFix)", "access": "proxy", "isDefault": False}
        if cloud == "aws":
            if not (sec.get("access_key_id") and sec.get("secret_access_key")):
                return None, "Needs an access key and secret key on the source (Render has no AWS role)."
            note = "Temporary session-token keys are not passed to Grafana; use long-lived read-only keys." if sec.get("session_token") else None
            return {**base, "type": "cloudwatch", "jsonData": {"authType": "keys", "defaultRegion": cfg.get("region") or "us-east-1"},
                    "secureJsonData": {"accessKey": sec["access_key_id"], "secretKey": sec["secret_access_key"]}}, note
        if cloud == "azure":
            if not (cfg.get("tenant_id") and cfg.get("client_id") and sec.get("client_secret")):
                return None, "Needs tenant ID, client ID and client secret on the source."
            jd = {"cloudName": "azuremonitor", "azureAuthType": "clientsecret", "tenantId": cfg["tenant_id"], "clientId": cfg["client_id"]}
            if cfg.get("subscription_id"):
                jd["subscriptionId"] = cfg["subscription_id"]
            return {**base, "type": "grafana-azure-monitor-datasource", "jsonData": jd,
                    "secureJsonData": {"clientSecret": sec["client_secret"]}}, None
        if cloud == "gcp":
            raw = sec.get("service_account_json")
            try:
                sa = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except ValueError:
                sa = {}
            if not (sa.get("client_email") and sa.get("private_key")):
                return None, "Needs a service account JSON key on the source."
            return {**base, "type": "stackdriver",
                    "jsonData": {"authenticationType": "jwt", "defaultProject": cfg.get("project_id") or sa.get("project_id", ""),
                                 "clientEmail": sa["client_email"], "tokenUri": sa.get("token_uri") or "https://oauth2.googleapis.com/token"},
                    "secureJsonData": {"privateKey": sa["private_key"]}}, None
        return None, None

    def upsert_datasource(self, spec: dict) -> None:
        try:
            self.call("GET", f"/api/datasources/uid/{spec['uid']}")
            exists = True
        except GrafanaError as e:
            if "HTTP 404" not in str(e):
                raise
            exists = False
        if exists:
            self.call("PUT", f"/api/datasources/uid/{spec['uid']}", spec)
        else:
            self.call("POST", "/api/datasources", spec)

    def datasource_health(self, uid: str) -> dict:
        try:
            r = self.call("GET", f"/api/datasources/uid/{uid}/health", ok=(200, 400, 500), timeout=25)
            good = str(r.get("status", "")).upper() == "OK"
            return {"ok": good, "message": str(r.get("message") or ("Connected" if good else "Check failed"))[:300]}
        except GrafanaError as e:
            return {"ok": False, "message": str(e)[:300]}

    def ensure_folder(self, cloud: str) -> str:
        uid = f"logfix-{cloud}"
        try:
            self.call("GET", f"/api/folders/{uid}")
        except GrafanaError as e:
            if "HTTP 404" not in str(e):
                raise
            self.call("POST", "/api/folders", {"uid": uid, "title": CLOUD_TITLE[cloud]})
        return uid

    def import_cloud_dashboards(self, cloud: str, ds_name: str, folder_uid: str) -> list[str]:
        """Import Grafana's ready-made dashboards for this cloud (shipped with the data source plugin)."""
        plugin = CLOUD_PLUGIN[cloud]
        listed = self.call("GET", f"/api/plugins/{plugin}/dashboards") or []
        done = []
        for d in listed[:30]:
            if not d.get("path"):
                continue
            body = {"pluginId": plugin, "path": d["path"], "overwrite": True, "folderUid": folder_uid,
                    "inputs": [{"name": "*", "type": "datasource", "pluginId": plugin, "value": ds_name}]}
            r = self.call("POST", "/api/dashboards/import", body)
            uid = r.get("uid") or (r.get("dashboard") or {}).get("uid")
            if uid:
                try:
                    self.add_incident_markers(uid)
                except GrafanaError:
                    pass  # the dashboard still works without incident markers
                done.append(uid)
        return done

    def add_incident_markers(self, dash_uid: str) -> bool:
        """Make a dashboard show LogFix incidents as markers on its graphs (annotation query by tag)."""
        d = self.call("GET", f"/api/dashboards/uid/{dash_uid}")
        dash, meta = d.get("dashboard") or {}, d.get("meta") or {}
        lst = dash.setdefault("annotations", {}).setdefault("list", [])
        if any(a.get("name") == "LogFix incidents" for a in lst):
            return False
        lst.append({"name": "LogFix incidents", "enable": True, "hide": False, "iconColor": "red",
                    "datasource": {"type": "grafana", "uid": "-- Grafana --"},
                    "target": {"type": "tags", "tags": [ANNOTATION_TAG], "matchAny": True, "limit": 100}})
        self.call("POST", "/api/dashboards/db", {"dashboard": dash, "folderUid": meta.get("folderUid"), "overwrite": True,
                                                "message": "LogFix: show incident markers"})
        return True

    def search(self, folder_uid: str | None = None) -> list[dict]:
        key = folder_uid or "*"
        hit = self._search_cache.get(key)
        if hit and time.monotonic() - hit[0] < 30:
            return hit[1]
        params = {"type": "dash-db", "limit": 300}
        if folder_uid:
            params["folderUIDs"] = folder_uid
        rows = self.call("GET", "/api/search", params=params) or []
        out = [{"uid": r.get("uid"), "title": r.get("title"), "folder": r.get("folderTitle"), "folder_uid": r.get("folderUid"),
                "path": safe_path(r.get("url") if str(r.get("url", "")).startswith("/grafana/") else f"/grafana{r.get('url', '')}")}
               for r in rows if r.get("uid")]
        self._search_cache[key] = (time.monotonic(), out)
        return out

    # ---------- alerting link ----------
    def ensure_alert_link(self) -> dict:
        if not (self.hook_url and self.hook_secret):
            return {"ok": False, "message": "Set LOGFIX_GRAFANA_HOOK_SECRET and LOGFIX_PUBLIC_URL (or LOGFIX_GRAFANA_HOOK_URL)."}
        nop = {"X-Disable-Provenance": "true"}   # keep the contact point editable in Grafana's UI
        cp = {"uid": CONTACT_UID, "name": CONTACT_NAME, "type": "webhook", "disableResolveMessage": False,
              "settings": {"url": self.hook_url, "httpMethod": "POST", "maxAlerts": "100",
                           "authorization_scheme": "Bearer", "authorization_credentials": self.hook_secret}}
        existing = self.call("GET", "/api/v1/provisioning/contact-points", params={"name": CONTACT_NAME}) or []
        if any(c.get("uid") == CONTACT_UID for c in existing):
            self.call("PUT", f"/api/v1/provisioning/contact-points/{CONTACT_UID}", cp, extra=nop, ok=(200, 202))
        else:
            self.call("POST", "/api/v1/provisioning/contact-points", cp, extra=nop, ok=(200, 201, 202))
        tree = self.call("GET", "/api/v1/provisioning/policies") or {}
        if tree.get("receiver") == CONTACT_NAME:
            return {"ok": True, "message": "Grafana sends every alert to LogFix."}
        if tree.get("receiver") in (None, "", "grafana-default-email") and not tree.get("routes"):
            tree["receiver"] = CONTACT_NAME
            self.call("PUT", "/api/v1/provisioning/policies", tree, extra=nop, ok=(200, 202))
            return {"ok": True, "message": "Grafana sends every alert to LogFix."}
        return {"ok": False, "message": ("Your Grafana notification policy already sends alerts elsewhere, so LogFix did not change it. "
                                         "In Grafana > Alerting > Notification policies, add the 'LogFix' contact point.")}

    # ---------- full sync ----------
    def sync(self, only_source: int | None = None) -> dict:
        db = self.actx.db
        report: dict[str, Any] = {"at": now_iso(), "sources": {}, "clouds": {}, "alerts": None, "error": None}
        h = self.health()
        if not h["ok"]:
            report["error"] = h["error"]
            self.save_state(last_sync=report)
            return report
        st = self.state()
        imported: dict = st.get("imported", {})
        want_import = st.get("import_dashboards", True)
        for s in db.query("SELECT * FROM sources WHERE cloud IN ('aws','azure','gcp') ORDER BY id"):
            if only_source and s["id"] != only_source:
                continue
            cfg = json.loads(s["config"] or "{}")
            sec = self.actx.secrets.decrypt(s["secrets_enc"])
            spec, note = self.datasource_spec(s, cfg, sec)
            row = {"name": s["name"], "cloud": s["cloud"], "uid": f"logfix-{s['cloud']}-{s['id']}", "ok": False, "message": note}
            if not s["enabled"]:
                row["message"] = "Source is disabled."
            elif spec is None:
                row["message"] = note or "Cannot be mapped."
            else:
                try:
                    self.upsert_datasource(spec)
                    folder = self.ensure_folder(s["cloud"])
                    hc = self.datasource_health(spec["uid"])
                    row.update(ok=hc["ok"], message=hc["message"] if not note else f"{hc['message']} {note}")
                    if want_import and s["cloud"] not in imported:
                        uids = self.import_cloud_dashboards(s["cloud"], spec["name"], folder)
                        imported[s["cloud"]] = uids
                        report["clouds"][s["cloud"]] = f"Imported {len(uids)} ready-made dashboard(s)."
                except GrafanaError as e:
                    row["message"] = str(e)
            report["sources"][str(s["id"])] = row
        if not only_source:
            try:
                report["alerts"] = self.ensure_alert_link()
            except GrafanaError as e:
                report["alerts"] = {"ok": False, "message": str(e)}
        prev = st.get("last_sync") or {}
        if only_source and prev.get("sources"):
            merged = {**prev.get("sources", {}), **report["sources"]}
            report = {**prev, "sources": merged, "at": report["at"], "error": None}
        self._search_cache.clear()
        self.save_state(last_sync=report, imported=imported)
        return report

    def remove_source(self, src: dict) -> None:
        if src.get("cloud") not in CLOUD_PLUGIN:
            return
        try:
            self.call("DELETE", f"/api/datasources/uid/logfix-{src['cloud']}-{src['id']}", ok=(200, 404))
        except GrafanaError:
            pass
        st = self.state()
        ls = st.get("last_sync") or {}
        ls.get("sources", {}).pop(str(src["id"]), None)
        self.save_state(last_sync=ls)

    def schedule_sync(self, only_source: int | None = None) -> None:
        if self.sync_inline:
            self.sync(only_source)
            return
        threading.Thread(target=lambda: _safe(self.sync, only_source), daemon=True, name="grafana-sync").start()

    def startup_sync(self) -> None:
        """Bundled Grafana starts alongside LogFix and needs a few seconds; keep trying for ~5 minutes."""
        def run():
            for _ in range(30):
                if self.health()["ok"]:
                    _safe(self.sync)
                    return
                time.sleep(10)
        threading.Thread(target=run, daemon=True, name="grafana-startup").start()

    # ---------- incident markers ----------
    def annotate(self, incident_id: int) -> None:
        db = self.actx.db
        inc = db.one("SELECT * FROM incidents WHERE id=?", (incident_id,))
        if not inc or inc["grafana_annotation_id"] or str(inc["fingerprint"]).startswith("grafana:"):
            return
        t = parse_ts(inc["first_seen"]) or utcnow()
        body = {"time": int(t.timestamp() * 1000), "tags": [ANNOTATION_TAG, f"incident-{inc['id']}", inc["severity"].lower()]
                + ([str(inc["service"])[:50]] if inc["service"] else []),
                "text": f"LogFix incident #{inc['id']} ({inc['severity']}): {inc['title'][:200]}"}
        r = self.call("POST", "/api/annotations", body)
        if r.get("id"):
            db.execute("UPDATE incidents SET grafana_annotation_id=? WHERE id=?", (int(r["id"]), incident_id))

    def close_annotation(self, incident_id: int) -> None:
        inc = self.actx.db.one("SELECT grafana_annotation_id, first_seen, resolved_at FROM incidents WHERE id=?", (incident_id,))
        if not inc or not inc["grafana_annotation_id"]:
            return
        end = parse_ts(inc["resolved_at"]) or utcnow()
        start = parse_ts(inc["first_seen"]) or end
        self.call("PATCH", f"/api/annotations/{inc['grafana_annotation_id']}",
                  {"time": int(start.timestamp() * 1000), "timeEnd": int(end.timestamp() * 1000)})

    def in_background(self, fn, *args) -> None:
        if self.sync_inline:
            _safe(fn, *args)
        else:
            threading.Thread(target=lambda: _safe(fn, *args), daemon=True).start()

    # ---------- links ----------
    def link_for_incident(self, inc: dict) -> dict:
        db = self.actx.db
        first = parse_ts(inc["first_seen"]) or utcnow()
        last = parse_ts(inc["last_seen"]) or first
        frm = int((first - timedelta(minutes=30)).timestamp() * 1000)
        to = int(min(utcnow(), last + timedelta(minutes=30)).timestamp() * 1000)
        src = db.one("SELECT cloud FROM sources WHERE id=?", (inc["source_id"],)) if inc["source_id"] else None
        cloud = src["cloud"] if src and src["cloud"] in CLOUD_PLUGIN else None
        if inc.get("grafana_path"):
            return {"path": inc["grafana_path"], "from": frm, "to": to, "cloud": cloud, "how": "The Grafana alert's own panel"}
        for m in self.state().get("mappings", []):
            if inc["service"] and m.get("service", "").lower() == str(inc["service"]).lower() and m.get("dashboard_uid"):
                return {"path": f"/grafana/d/{m['dashboard_uid']}", "from": frm, "to": to, "cloud": cloud,
                        "how": f"Dashboard mapped to service '{inc['service']}'"}
        return {"path": None, "from": frm, "to": to, "cloud": cloud,
                "how": "No dashboard is mapped to this service yet: pick one. The time range is set to the incident."}


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001  background work must never crash the app
        print(f"grafana: {fn.__name__} failed: {type(e).__name__}: {e}", flush=True)
        return None


# ---------- alerts -> incidents ----------
def _str_map(d: Any, limit: int = 40) -> dict[str, str]:
    if not isinstance(d, dict):
        return {}
    return {str(k)[:80]: str(v)[:500] for k, v in list(d.items())[:limit]}


def _service_of(labels: dict) -> str:
    for k in SERVICE_LABELS:
        if labels.get(k):
            v = labels[k].rsplit("/", 1)[-1]   # Azure resource ids: keep the resource name
            return re.sub(r"[^A-Za-z0-9._:\-]", "-", v)[:120] or "grafana"
    return "grafana"


def _severity_of(labels: dict) -> str:
    for k in ("severity", "priority", "level"):
        v = labels.get(k, "").strip().lower()
        if v in SEV_MAP:
            return SEV_MAP[v]
        if v.upper() in SEVERITIES:
            return v.upper()
    return "HIGH"


def parse_alert(a: dict, received: str) -> dict | None:
    if not isinstance(a, dict):
        return None
    labels, ann = _str_map(a.get("labels")), _str_map(a.get("annotations"))
    status = "resolved" if str(a.get("status", "")).lower() == "resolved" else "firing"
    name = labels.get("alertname") or "Grafana alert"
    summary = ann.get("summary") or ann.get("description") or ""
    key = str(a.get("fingerprint") or hashlib.sha1(json.dumps(sorted(labels.items())).encode(), usedforsecurity=False).hexdigest())[:64]
    start = parse_ts(str(a.get("startsAt") or "")) or parse_ts(received)
    end = parse_ts(str(a.get("endsAt") or ""))
    when = end if status == "resolved" and end and end.year > 2000 else start
    values = a.get("values") if isinstance(a.get("values"), dict) else {}
    vtext = ", ".join(f"{k}={v}" for k, v in list(values.items())[:6])
    service = _service_of(labels)
    sev = _severity_of(labels)
    msg = f"[{service}] Grafana alert {status.upper()}: {name}" + (f" - {summary}" if summary else "") + (f" (values: {vtext})" if vtext else "")
    return {
        "status": status, "name": name[:150], "summary": summary[:300], "service": service, "severity": sev,
        "fingerprint": f"grafana:{key}", "ts": to_iso(when), "message": redact(msg)[:4000],
        "path": safe_path(a.get("panelURL")) or safe_path(a.get("dashboardURL")) or safe_path(a.get("generatorURL")),
        "uid": f"{key}:{status}:{a.get('startsAt', '')}:{received[:16]}",
        "raw": redact(json.dumps({"labels": labels, "annotations": ann, "values": values}, default=str))[:2000],
    }


def grafana_source_id(db: Database) -> int:
    r = db.one("SELECT id FROM sources WHERE cloud='grafana' ORDER BY id LIMIT 1")
    if r:
        return r["id"]
    name = "Grafana alerts"
    if db.one("SELECT 1 FROM sources WHERE name=?", (name,)):
        name = "Grafana alerts (LogFix)"
    return db.execute("INSERT INTO sources(name,cloud,config,secrets_enc,interval_seconds,enabled,created_at) VALUES(?,?,?,?,?,?,?)",
                      (name, "grafana", json.dumps({"note": "Receives Grafana alerts. Nothing to collect."}), None, 0, 1, now_iso()))


def ingest_alerts(actx, payload: dict, dry_run: bool = False) -> dict:
    from . import inbox
    db = actx.db
    received = now_iso()
    alerts = [x for x in (parse_alert(a, received) for a in (payload.get("alerts") or [])[:MAX_ALERTS]) if x]
    out: dict[str, Any] = {"received": len(alerts), "created": [], "updated": [], "reopened": [], "resolved": [], "muted": 0, "ignored": 0}
    if dry_run:
        out["preview"] = [{k: a[k] for k in ("status", "name", "service", "severity", "message", "path")} for a in alerts]
        return out
    sid = grafana_source_id(db)
    prev_minute = to_iso(parse_ts(received) - timedelta(minutes=1))[:16]
    for a in alerts:
        # a retry can arrive just after a minute boundary, so the previous minute's id counts as the same delivery
        if db.one("SELECT 1 FROM logs WHERE source_id=? AND uid IN (?,?)", (sid, a["uid"], a["uid"][:-16] + prev_minute)):
            out["ignored"] += 1       # the same notification delivered twice (Grafana retry)
            continue
        log_id = db.execute(
            "INSERT OR IGNORE INTO logs(source_id,uid,ts,severity,service,host,message,fingerprint,raw) VALUES(?,?,?,?,?,?,?,?,?)",
            (sid, a["uid"], a["ts"], a["severity"] if a["status"] == "firing" else "INFO", a["service"], None, a["message"], a["fingerprint"], a["raw"]))
        open_inc = db.one("SELECT * FROM incidents WHERE fingerprint=? AND service IS ? AND status IN ('open','acknowledged') AND inbox_state!='trash'",
                          (a["fingerprint"], a["service"]))
        now = now_iso()
        if a["status"] == "resolved":
            if open_inc:
                note = f"Grafana reported this alert as resolved at {a['ts'][:16].replace('T', ' ')} UTC."
                notes = ((open_inc["resolution_notes"] or "") + "\n" + note).strip()
                db.execute("UPDATE incidents SET status='resolved', resolved_at=?, resolution_notes=?, updated_at=?, last_seen=? WHERE id=?",
                           (now, notes, now, max(open_inc["last_seen"], a["ts"]), open_inc["id"]))
                inbox.set_cutoff(db, a["fingerprint"], a["service"], now)
                out["resolved"].append(open_inc["id"])
            continue
        mute = inbox.active_mute(db, a["fingerprint"], a["service"])
        if mute:
            inbox.note_mute_hit(db, mute["id"], 1 + (mute["last_count"] or 0), a["ts"])
            out["muted"] += 1
            continue
        if open_inc:
            sev = a["severity"] if rank(a["severity"]) > rank(open_inc["severity"]) else open_inc["severity"]
            db.execute("UPDATE incidents SET last_seen=?, event_count=event_count+1, severity=?, grafana_path=COALESCE(?,grafana_path), "
                       "updated_at=?, seen=0, seen_by=NULL, seen_at=NULL, inbox_state='active' WHERE id=?",
                       (max(open_inc["last_seen"], a["ts"]), sev, a["path"], now, open_inc["id"]))
            out["updated"].append(open_inc["id"])
            continue
        recent = db.one("SELECT * FROM incidents WHERE fingerprint=? AND service IS ? AND status='resolved' AND inbox_state!='trash' "
                        "AND updated_at>=? ORDER BY id DESC LIMIT 1",
                        (a["fingerprint"], a["service"], to_iso(utcnow() - timedelta(minutes=REOPEN_MINUTES))))
        if recent:
            db.execute("UPDATE incidents SET status='open', resolved_at=NULL, inbox_state='active', seen=0, seen_by=NULL, seen_at=NULL, "
                       "last_seen=?, event_count=event_count+1, grafana_path=COALESCE(?,grafana_path), updated_at=? WHERE id=?",
                       (a["ts"], a["path"], now, recent["id"]))
            out["reopened"].append(recent["id"])
            continue
        title = f"[Grafana] {a['name']}" + (f": {a['summary']}" if a["summary"] else "")
        iid = db.execute(
            "INSERT INTO incidents(title,status,severity,fingerprint,service,source_id,first_seen,last_seen,event_count,sample_log_id,"
            "summary,grafana_path,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (title[:200], "open", a["severity"], a["fingerprint"], a["service"], sid, a["ts"], a["ts"], 1, log_id or None,
             a["summary"] or None, a["path"], now, now))
        out["created"].append(iid)
        if not inbox.apply_rules(db, iid).get("archived"):
            out.setdefault("_pipeline", []).append(iid)
    for iid in out.pop("_pipeline", []) + out["reopened"]:
        from .collector import maybe_auto_pipeline, start_flows
        maybe_auto_pipeline(actx, iid)
        start_flows(actx, iid)
    st = db.get_setting("grafana", {}) or {}
    st.update(last_alert_at=received, alerts_received=int(st.get("alerts_received", 0)) + len(alerts))
    db.set_setting("grafana", st)
    db.audit("grafana", "grafana.alerts", None, {k: v for k, v in out.items() if k != "preview"})
    return out
