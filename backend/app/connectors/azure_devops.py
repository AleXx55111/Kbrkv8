"""Azure DevOps Pipelines: failed pipeline runs become log records (read-only).

One record per failed job (a timeline record of type Job), with the first failed task, its error and a log excerpt.
Deploy stages are told apart from build stages (cicd.is_deploy), and an approval that was rejected or timed out on
an environment is reported too. The full context travels in record.raw["_ci"], like GitHub Actions, so the incident
page, the agents and the pipeline treat both the same way.

Needs a personal access token with the "Build (Read)" scope. Nothing is ever written to Azure DevOps.
Covers YAML pipelines and classic build pipelines. Classic *Release* pipelines (vsrm.dev.azure.com) are not read.
"""
from __future__ import annotations

import base64
import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from .base import Connector, ConnectorError, LogRecord, http_error, with_retries
from .cicd import detect_cd_category, is_deploy, names_list
from .github_actions import detect_ci_category, extract_error, clean_lines

_transport: httpx.BaseTransport | None = None      # tests inject an httpx.MockTransport here
API = "7.1"
LOOKBACK = timedelta(hours=6)
MAX_LOG_BYTES = 8 * 1024 * 1024
_ORG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_GENERIC = re.compile(r"exited with code|failed with exit code|script failed with exit code|process completed with exit code|"
                      r"^error: the process .{0,80} failed|^\s*error\s*$", re.I)
WANT_FAILED = {"failed"}


def parse_org(url: str) -> tuple[str, str]:
    """https://dev.azure.com/<org> or https://<org>.visualstudio.com -> (API base, org)."""
    u = urlparse((url or "").strip())
    if u.scheme != "https" or not u.hostname:
        raise ConnectorError("config", "Organization URL must look like https://dev.azure.com/your-org")
    if u.username or u.password:
        raise ConnectorError("config", "Do not put credentials in the URL; use the token field")
    host = u.hostname.lower()
    parts = [p for p in u.path.split("/") if p]
    if host == "dev.azure.com" and parts:
        org = parts[0]
    elif host.endswith(".visualstudio.com") and host.count(".") == 2:
        org = host.split(".")[0]
    else:
        raise ConnectorError("config", "Organization URL must look like https://dev.azure.com/your-org")
    if not _ORG.match(org):
        raise ConnectorError("config", "Invalid organization name")
    return f"https://dev.azure.com/{org}", org


def _ts(v: str | None) -> datetime | None:
    if not v:
        return None
    try:
        v = re.sub(r"(\.\d{6})\d+", r"\1", v.replace("Z", "+00:00"))   # Azure sends 7 fractional digits
        return datetime.fromisoformat(v)
    except ValueError:
        return None


def _branch(ref: str | None) -> str:
    return re.sub(r"^refs/heads/", "", ref or "")


def stable_id(uid: str) -> int:
    """ci_failures.job_id is an integer; Azure job ids are GUIDs."""
    return int(hashlib.sha1(uid.encode(), usedforsecurity=False).hexdigest()[:15], 16)


class AzureDevOpsConnector(Connector):
    cloud = "azure_devops"

    def __init__(self, cfg: dict, secrets: dict):
        self.base, self.org = parse_org(cfg.get("org_url", ""))
        self.project = (cfg.get("project") or "").strip()
        if not self.project or len(self.project) > 64 or re.search(r"[\\/:*?\"<>|#%&{}+]", self.project):
            raise ConnectorError("config", "Enter the project name as it appears in Azure DevOps")
        self.pipelines = names_list(cfg.get("pipelines"))
        self.branches = [_branch(b) for b in names_list(cfg.get("branches"))]
        self.deploy_names = names_list(cfg.get("deploy_pipelines"))
        self.cancelled = cfg.get("cancelled") if cfg.get("cancelled") in ("deploy", "all") else "off"
        self.partial = str(cfg.get("partial") or "").lower() in ("yes", "true", "1")
        self.max_jobs = max(1, min(int(cfg.get("max_jobs", 20) or 20), 50))
        self.pat = (secrets or {}).get("pat") or None
        self.known_uids: set[str] = set()
        self.service = f"{self.org}/{self.project}"
        self._proj = quote(self.project, safe="")

    # ---- http ----
    def _client(self) -> httpx.Client:
        if not self.pat:
            raise ConnectorError("auth", "No personal access token is set. Create one in Azure DevOps with the Build (Read) scope.")
        auth = base64.b64encode(f":{self.pat}".encode()).decode()
        return httpx.Client(headers={"Authorization": f"Basic {auth}", "Accept": "application/json", "User-Agent": "logfix-ai"},
                            timeout=30, transport=_transport, follow_redirects=False)

    def _get(self, c: httpx.Client, path: str, params: dict | None = None, text: bool = False, ok404: bool = False):
        url = f"{self.base}/{path.lstrip('/')}"
        q = {"api-version": API, **(params or {})}

        def once():
            try:
                r = c.get(url, params=q, headers={"Accept": "text/plain"} if text else None)
            except httpx.TimeoutException as e:
                raise ConnectorError("transient", f"Azure DevOps timed out: {e}") from e
            except httpx.HTTPError as e:
                raise ConnectorError("transient", f"Azure DevOps unreachable: {e}") from e
            # A refused token gets a sign-in page (203 or a redirect), not a 401.
            if r.status_code in (203, 301, 302) or (r.status_code == 200 and not text and "text/html" in r.headers.get("content-type", "")):
                raise ConnectorError("auth", "Azure DevOps refused the personal access token. Check that it has not expired and has the Build (Read) scope for this organization.")
            if r.status_code == 404 and ok404:
                return None
            if r.status_code == 429:
                raise ConnectorError("throttle", "Azure DevOps is rate limiting this token. LogFix will try again at the next collection.")
            if r.status_code >= 400:
                raise http_error(r.status_code, r.text)
            if text:
                return r.text[-MAX_LOG_BYTES:]
            return r.json()
        return with_retries(once, attempts=3, retry_kinds=("transient",))

    def _builds(self, c, params: dict) -> list[dict]:
        return (self._get(c, f"{self._proj}/_apis/build/builds", params) or {}).get("value") or []

    # ---- connector contract ----
    def test(self) -> dict[str, Any]:
        with self._client() as c:
            proj = self._get(c, f"_apis/projects/{self._proj}")
            recent = self._builds(c, {"$top": 10, "queryOrder": "finishTimeDescending", "statusFilter": "completed"})
        failed = [b for b in recent if b.get("result") == "failed"]
        return {"organization": self.org, "project": proj.get("name"), "recent_runs": len(recent), "recent_failed": len(failed),
                "pipelines": sorted({(b.get("definition") or {}).get("name") for b in recent if b.get("definition")})[:10]}

    def _wanted(self, b: dict) -> bool:
        name = ((b.get("definition") or {}).get("name") or "").lower()
        if self.pipelines and name not in self.pipelines:
            return False
        if self.branches and _branch(b.get("sourceBranch")).lower() not in self.branches:
            return False
        return True

    def fetch(self, since: datetime, until: datetime, limit: int = 2000) -> list[LogRecord]:
        start = (since - LOOKBACK).astimezone(timezone.utc)
        base = {"minTime": f"{start:%Y-%m-%dT%H:%M:%SZ}", "statusFilter": "completed", "queryOrder": "finishTimeAscending", "$top": 100}
        results = ["failed"] + (["partiallySucceeded"] if self.partial else []) + (["canceled"] if self.cancelled != "off" else [])
        records: list[LogRecord] = []
        last_ok: dict[tuple, str | None] = {}
        with self._client() as c:
            builds: list[dict] = []
            for res in results:
                builds += self._builds(c, {**base, "resultFilter": res})
            builds.sort(key=lambda b: b.get("finishTime") or "")
            seen: set[int] = set()
            for b in builds:
                if b.get("id") in seen or not self._wanted(b):
                    continue
                seen.add(b["id"])
                done = _ts(b.get("finishTime")) or until
                if done >= until:
                    continue
                timeline = (self._get(c, f"{self._proj}/_apis/build/builds/{b['id']}/timeline", ok404=True) or {}).get("records") or []
                for job, stage, kind in self._bad_jobs(b, timeline):
                    uid = f"ado:{b['id']}:{job.get('id')}"
                    if uid in self.known_uids:
                        continue
                    if len(records) >= self.max_jobs:
                        return records
                    rec = self._record(c, b, job, stage, kind, timeline, done, uid, last_ok)
                    if rec:
                        records.append(rec)
        return records

    def _bad_jobs(self, b: dict, timeline: list[dict]):
        """(job record, stage name, kind) for each job that failed, was cancelled, or an approval that blocked a stage."""
        by_id = {r.get("id"): r for r in timeline}

        def stage_of(r):
            seen = 0
            while r and seen < 6:
                if r.get("type") == "Stage":
                    return r.get("name") or r.get("identifier") or ""
                r = by_id.get(r.get("parentId"))
                seen += 1
            return ""
        out = []
        for r in sorted(timeline, key=lambda r: (r.get("startTime") or "", r.get("order") or 0)):
            t, res = r.get("type"), r.get("result")
            if t == "Job" and res == "failed":
                out.append((r, stage_of(r), "failed"))
            elif t == "Job" and res == "succeededWithIssues" and self.partial:
                out.append((r, stage_of(r), "partial"))
            elif t == "Job" and res == "canceled" and self.cancelled != "off":
                out.append((r, stage_of(r), "cancelled"))
            elif t == "Checkpoint.Approval" and res in ("failed", "canceled", "rejected"):
                out.append((r, stage_of(r), "approval"))
        if not out and b.get("result") == "failed":
            # failed before any job ran (bad YAML, missing service connection, queue problem): report the run itself
            out.append(({"id": "run", "name": "pipeline", "type": "Run", "issues": []}, "", "failed"))
        return out

    def _record(self, c, b, job, stage, kind, timeline, done, uid, last_ok) -> LogRecord | None:
        pipeline = (b.get("definition") or {}).get("name") or "pipeline"
        branch, sha = _branch(b.get("sourceBranch")), b.get("sourceVersion") or ""
        tasks = [r for r in timeline if r.get("parentId") == job.get("id") and r.get("type") == "Task"]
        tasks.sort(key=lambda r: r.get("order") or 0)
        bad_task = next((t for t in tasks if t.get("result") in ("failed", "canceled", "succeededWithIssues")), None)
        task_names = [t.get("name") or "" for t in tasks]
        deploy = kind == "approval" or is_deploy(f"{pipeline} {stage}".strip(), job.get("name") or "", task_names, self.deploy_names)
        if self.cancelled == "deploy" and kind == "cancelled" and not deploy:
            return None
        issues = [i.get("message") or "" for r in (bad_task, job) if r for i in (r.get("issues") or []) if i.get("type") == "error"]
        excerpt = ""
        log_id = ((bad_task or job).get("log") or {}).get("id")
        if kind in ("failed", "partial") and log_id:
            log = self._get(c, f"{self._proj}/_apis/build/builds/{b['id']}/logs/{int(log_id)}", text=True, ok404=True) or ""
            key, excerpt = extract_error(log) if log else ("", "")
        else:
            key = ""
        specific = next((m for m in issues if m and not _GENERIC.search(m)), None)
        if kind == "approval":
            error = f"approval for stage '{stage or job.get('name')}' was {'rejected' if job.get('result') == 'rejected' else 'not given in time or was rejected'}"
        elif kind == "cancelled":
            error = "the job was cancelled (by a newer run, a timeout, or a person)"
        else:
            error = specific or (key if key and not key.startswith("job failed") else None) or (issues[0] if issues else None) or key or "job failed"
        error = re.sub(r"\s+", " ", error)[:300]
        if not excerpt and issues:
            excerpt = "\n".join(issues[:10])
        text = f"{error}\n{excerpt}"
        if kind == "approval":
            category = "cd_approval"
        elif kind == "cancelled":
            category = "cd_cancelled" if deploy else "ci_cancelled"
        else:
            category = detect_cd_category(text) if deploy else detect_ci_category(text)
        # the last run of this pipeline on this branch that passed, for "what changed"
        dkey = ((b.get("definition") or {}).get("id"), branch)
        if dkey not in last_ok and dkey[0]:
            ok = self._builds(c, {"definitions": dkey[0], "branchName": b.get("sourceBranch") or "", "resultFilter": "succeeded",
                                  "statusFilter": "completed", "queryOrder": "finishTimeDescending", "$top": 1})
            last_ok[dkey] = ok[0].get("sourceVersion") if ok else None
        changes = (self._get(c, f"{self._proj}/_apis/build/builds/{b['id']}/changes", {"$top": 10}, ok404=True) or {}).get("value") or [] \
            if kind in ("failed", "partial") else []
        commits = [{"sha": (x.get("id") or "")[:10], "message": (x.get("message") or "").split("\n")[0][:140],
                    "author": (x.get("author") or {}).get("displayName")} for x in changes[:10]]
        web = ((b.get("_links") or {}).get("web") or {}).get("href") or f"{self.base}/{self._proj}/_build/results?buildId={b['id']}"
        job_url = web + (f"&view=logs&j={job.get('id')}" if job.get("type") == "Job" else "")
        what = {"failed": "failed", "partial": "had errors", "cancelled": "cancelled", "approval": "blocked"}[kind]
        level = "WARNING" if kind in ("cancelled", "partial") else "ERROR"
        stage_txt = f"{stage} > " if stage else ""
        step = (bad_task or {}).get("name")
        where = f"{job.get('name')}" if kind == "approval" else f"{job.get('name')} > {step or 'job'}"
        msg = f"{'CD' if deploy else 'CI'} {what}: {pipeline} > {stage_txt}{where}: {error}"
        details = {
            "job_id": stable_id(uid), "run_id": b.get("id"), "run_number": b.get("buildNumber"), "repo": self.service,
            "provider": "azure_devops", "workflow": pipeline, "workflow_path": (b.get("definition") or {}).get("path"),
            "stage_name": stage, "job_name": job.get("name"), "step": step, "conclusion": kind, "branch": branch, "sha": sha,
            "event": b.get("reason"), "actor": (b.get("requestedFor") or {}).get("displayName"),
            "repository": (b.get("repository") or {}).get("name"), "html_url": job_url, "run_url": web,
            "error": error, "excerpt": excerpt[-8000:], "last_success_sha": last_ok.get(dkey), "changed_files": [], "commits": commits,
            "workflow_file": None, "stage": "deploy" if deploy else "build", "category": category,
            "completed_at": (_ts(job.get("finishTime")) or done).isoformat(), "started_at": job.get("startTime"),
        }
        ts = min(_ts(job.get("finishTime")) or done, done)
        return LogRecord(uid=uid, ts=ts, message=msg, level=level, service=self.service, host=branch or None,
                         raw={"build_id": b.get("id"), "job": job.get("name"), "branch": branch, "sha": sha[:12],
                              "html_url": job_url, "_ci": details})


__all__ = ["AzureDevOpsConnector", "parse_org", "stable_id", "clean_lines"]
