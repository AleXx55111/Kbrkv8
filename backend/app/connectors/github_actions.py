"""GitHub Actions: failed workflow jobs become log records (read-only).

One record per failed job: "CI failed: <workflow> > <job> > <step>: <key error line>". The full context
(log excerpt, files changed since the last passing run, the workflow file) travels in record.raw["_ci"]
and the collector stores it in the ci_failures table for the agents and the incident page.

Needs a token with the "Actions: read" repository permission (fine-grained) or the "repo" scope
(classic, private repos). "Contents: read" is optional: without it the changed files and the workflow
file are skipped. Nothing is ever written to GitHub from here.
"""
from __future__ import annotations

import base64
import hashlib
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

from .base import Connector, ConnectorError, LogRecord, http_error, with_retries
from .cicd import detect_cd_category, is_deploy, names_list

_transport: httpx.BaseTransport | None = None      # tests inject an httpx.MockTransport here
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
LOOKBACK = timedelta(hours=6)                       # long runs finish well after they were created
MAX_LOG_BYTES = 12 * 1024 * 1024
FAILED = {"failure", "timed_out", "startup_failure"}

# After GitHub says "rate limit", stop calling it until the reset time. Every extra call while blocked
# would fail too, and without a token it also uses up the quota of other apps on the same IP address.
_blocked: dict[str, datetime] = {}
_blocked_lock = threading.Lock()

# ---------------- log parsing ----------------
_TS = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?")
_GENERIC = re.compile(r"process completed with exit code \d+|the operation was canceled|^error: process completed|"
                      r"^\s*error\s*$|^##\[error\]\s*$|"
                      r"exited with code '?-?\d+'?\.?\s*$|failed with exit code:? \d+|script failed with exit code", re.I)   # Azure DevOps task wrappers
_STRONG = re.compile(
    r"(^E\s{2,}\S|^FAILED\s|^\s*--- FAIL:|^\s*Error:|^\s*error(\[\w+\])?:|error TS\d+|npm ERR!|^\s*fatal:|^Traceback|"
    r"^\s*[\w.]*(Error|Exception):|\[ERROR\]|BUILD FAILURE|AssertionError|assert(ion)? failed|No matching distribution|"
    r"Cannot find module|ModuleNotFoundError|ERESOLVE|undefined reference|cannot find symbol|SyntaxError|"
    r"Resource not accessible by integration|Bad credentials|No space left on device|exceeded the maximum execution time)", re.I)
_WEAK = re.compile(r"\b(error|failed|failure|exception|fatal|denied|not found|timed out|could not|cannot)\b", re.I)


def clean_lines(text: str) -> list[str]:
    out = []
    for line in (text or "").splitlines():
        line = _TS.sub("", line).rstrip()
        if line.startswith("::add-mask::") or line.startswith("##[debug]"):
            continue
        out.append(line)
    return out


def extract_error(text: str) -> tuple[str, str]:
    """(key error line, excerpt). Looks inside the failing step: from the last step header before the
    first ##[error] marker. The first specific error wins (compilers and test runners print the cause
    first); generic 'exit code 1' lines are used only when nothing better exists."""
    lines = clean_lines(text)
    if not lines:
        return "job failed (the log is empty or was not available)", ""
    errs = [i for i, ln in enumerate(lines) if ln.startswith("##[error]")]
    stop = errs[0] if errs else len(lines)
    start = 0
    for i in range(stop - 1, -1, -1):
        if lines[i].startswith("##[group]Run ") or lines[i].startswith("##[group]"):
            start = i
            break
    key, anchor = None, None
    for i in errs:
        t = lines[i][len("##[error]"):].strip()
        if t and not _GENERIC.search(t):
            key, anchor = t, i
            break
    if key is None:
        for i in range(start, stop):
            ln = lines[i].strip()
            if ln and not ln.startswith("##[") and _STRONG.search(ln) and not _GENERIC.search(ln):
                key, anchor = ln, i
                break
    if key is None:
        for i in range(stop - 1, max(start, stop - 400) - 1, -1):
            ln = lines[i].strip()
            if ln and not ln.startswith("##[") and _WEAK.search(ln) and not _GENERIC.search(ln):
                key, anchor = ln, i
                break
    if key is None and errs:
        key, anchor = lines[errs[0]][len("##[error]"):].strip() or "job failed", errs[0]
    if key is None:
        key, anchor = "job failed (no error line found in the log)", len(lines) - 1
    lo, hi = max(start, anchor - 40), min(len(lines), max(anchor, stop) + 8)
    excerpt = "\n".join(lines[lo:hi])
    return re.sub(r"\s+", " ", key)[:300], excerpt[-8000:]


# ---------------- categories ----------------
CI_LABELS = {
    "ci_test_failure": "CI: Test failure", "ci_build_error": "CI: Build / compile error",
    "ci_dependency": "CI: Dependency install", "ci_secret_permission": "CI: Secret / permission",
    "ci_timeout_flaky": "CI: Timeout or flaky", "ci_runner": "CI: Runner / infrastructure",
    "ci_workflow_config": "CI: Workflow file error", "ci_failure": "CI: Other failure",
}
CI_RULES: list[tuple[str, re.Pattern]] = [
    ("ci_workflow_config", re.compile(r"invalid workflow file|the workflow is not valid|unexpected value|unrecognized named-value|"
                                      r"required property is missing|yaml syntax|unable to resolve action|can't find 'action\.ya?ml'", re.I)),
    ("ci_secret_permission", re.compile(r"resource not accessible by integration|bad credentials|permission denied|\b40[13]\b|"
                                        r"requires authentication|access denied|unauthori[sz]ed|secret .{0,30}(not set|empty|missing)|"
                                        r"credentials? (could not|were not) (be )?(found|loaded)|token .{0,20}(expired|invalid)", re.I)),
    ("ci_runner", re.compile(r"lost communication with the server|runner .{0,40}(shutdown|offline)|received a shutdown signal|"
                             r"no space left on device|the hosted runner|out of memory|exit code 137|killed", re.I)),
    ("ci_timeout_flaky", re.compile(r"timed out|timeout|exceeded the maximum execution time|econnreset|connection reset|"
                                    r"rate limit|503 service unavailable|temporarily unavailable|flaky", re.I)),
    ("ci_dependency", re.compile(r"npm err!|eresolve|could not resolve dependenc|no matching distribution|modulenotfounderror|"
                                 r"cannot find module|failed to download|unable to resolve|could not find a version|"
                                 r"pip.{0,20}error|lockfile|dependency|package .{0,40} not found", re.I)),
    ("ci_build_error", re.compile(r"error ts\d+|compilation failed|build failed|build failure|syntaxerror|cannot find symbol|"
                                  r"undefined reference|error\[e\d+\]|make: \*\*\*|failed to compile|type error", re.I)),
    ("ci_test_failure", re.compile(r"^FAILED\s|assertionerror|assert(ion)? failed|--- fail:|tests? failed|\d+ failed|"
                                   r"expected .{0,60} (to|but)|failing tests?|test suite failed", re.I | re.M)),
]


def detect_ci_category(text: str) -> str:
    best, best_n = "ci_failure", 0
    for cat, rx in CI_RULES:
        n = len(rx.findall(text or ""))
        if n > best_n:        # strict >: earlier (more specific) rules win ties
            best, best_n = cat, n
    return best


# ---------------- connector ----------------
def parse_repo(url: str, allowed_hosts: set[str]) -> tuple[str, str, str]:
    u = urlparse((url or "").strip())
    if u.scheme != "https" or not u.hostname:
        raise ConnectorError("config", "Repository URL must look like https://github.com/owner/repo")
    if u.username or u.password:
        raise ConnectorError("config", "Do not put credentials in the URL; use the token field")
    host = u.hostname.lower()
    if host not in allowed_hosts:
        raise ConnectorError("config", f"Host '{host}' is not allowed. Allowed: {', '.join(sorted(allowed_hosts))} (extend with LOGFIX_GIT_HOSTS)")
    parts = [p for p in u.path.split("/") if p]
    if len(parts) != 2:
        raise ConnectorError("config", "Repository URL must look like https://github.com/owner/repo")
    owner, name = parts[0], re.sub(r"\.git$", "", parts[1])
    if not _NAME.match(owner) or not _NAME.match(name) or owner in (".", "..") or name in (".", ".."):
        raise ConnectorError("config", "Invalid owner or repository name")
    return host, owner, name


def _split(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v or "").replace("\n", ",").split(",") if x.strip()]


def _ts(v: str | None) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


class GithubActionsConnector(Connector):
    cloud = "github"

    def __init__(self, cfg: dict, secrets: dict):
        from ..services.github import allowed_hosts
        self.host, self.owner, self.repo = parse_repo(cfg.get("repo_url", ""), allowed_hosts())
        self.api = "https://api.github.com" if self.host == "github.com" else f"https://{self.host}/api/v3"
        self.branches = _split(cfg.get("branches"))
        self.workflows = [w.lower() for w in _split(cfg.get("workflows"))]
        self.max_jobs = max(1, min(int(cfg.get("max_jobs", 20) or 20), 50))
        self.deploy_names = names_list(cfg.get("deploy_workflows"))          # empty: LogFix guesses which jobs deploy
        self.cancelled = cfg.get("cancelled") if cfg.get("cancelled") in ("deploy", "all") else "off"
        self.wait_minutes = max(0, min(int(cfg.get("approval_wait_minutes") or 0), 10080))   # 0: off
        self.token = (secrets or {}).get("token") or None
        self.known_uids: set[str] = set()   # the collector fills this so stored jobs are not downloaded again
        self.service = f"{self.owner}/{self.repo}"
        who = hashlib.sha256(self.token.encode()).hexdigest()[:16] if self.token else "anonymous"
        self._quota_key = f"{self.api}|{who}"

    # ---- rate limits ----
    def _limit_message(self, until: datetime | None) -> str:
        when = f" LogFix tries again after {until:%H:%M} UTC." if until else ""
        if not self.token:
            return ("GitHub rate limit reached. No access token is set, so GitHub allows only 60 requests an hour per IP address, "
                    "and on shared hosting such as Render many apps use the same address. Click Edit and add a token "
                    "(fine-grained, Actions: read)." + when)
        return "GitHub rate limit reached for this token (5,000 requests an hour, shared with everything else using the same GitHub account)." + when

    def _check_blocked(self) -> None:
        with _blocked_lock:
            until = _blocked.get(self._quota_key)
        if until and datetime.now(timezone.utc) < until:
            raise ConnectorError("throttle", self._limit_message(until))

    def _rate_limited(self, r: httpx.Response) -> ConnectorError | None:
        if r.status_code not in (403, 429):
            return None
        if r.headers.get("x-ratelimit-remaining") != "0" and "rate limit" not in r.text.lower() and not r.headers.get("retry-after"):
            return None
        now = datetime.now(timezone.utc)
        until = None
        try:
            if r.headers.get("retry-after"):
                until = now + timedelta(seconds=int(r.headers["retry-after"]))
            elif r.headers.get("x-ratelimit-reset"):
                until = datetime.fromtimestamp(int(r.headers["x-ratelimit-reset"]), timezone.utc)
        except ValueError:
            until = None
        until = min(until or now + timedelta(minutes=10), now + timedelta(hours=1))
        with _blocked_lock:
            _blocked[self._quota_key] = until
        return ConnectorError("throttle", self._limit_message(until))

    # ---- http ----
    def _client(self) -> httpx.Client:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "logfix-ai"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return httpx.Client(headers=h, timeout=30, transport=_transport, follow_redirects=False)

    def _get(self, c: httpx.Client, path: str, params: dict | None = None, ok404: bool = False) -> dict | None:
        def once():
            try:
                r = c.get(f"{self.api}/repos/{self.owner}/{self.repo}{path}", params=params)
            except httpx.TimeoutException as e:
                raise ConnectorError("transient", f"GitHub timed out: {e}") from e
            except httpx.HTTPError as e:
                raise ConnectorError("transient", f"GitHub unreachable: {e}") from e
            if r.status_code == 404 and ok404:
                return None
            limited = self._rate_limited(r)
            if limited:
                raise limited
            if r.status_code >= 400:
                raise http_error(r.status_code, r.text)
            return r.json()
        return with_retries(once, attempts=3, retry_kinds=("transient",))

    def _optional(self, c: httpx.Client, path: str, params: dict | None = None) -> dict | None:
        """For extras that need Contents: read. A missing permission must not fail the whole collection."""
        try:
            return self._get(c, path, params, ok404=True)
        except ConnectorError as e:
            if e.kind in ("auth", "notfound"):
                return None
            raise

    def download_log(self, c: httpx.Client, job_id: int) -> str:
        """The API answers with a short-lived redirect to a plain-text file. The token is NOT sent to that host."""
        try:
            r = c.get(f"{self.api}/repos/{self.owner}/{self.repo}/actions/jobs/{job_id}/logs")
            if r.status_code in (301, 302, 303, 307, 308):
                loc = r.headers.get("location", "")
                if not loc.startswith("https://"):
                    return ""
                with httpx.Client(timeout=60, transport=_transport, follow_redirects=True,
                                  headers={"User-Agent": "logfix-ai"}) as plain:
                    with plain.stream("GET", loc) as s:
                        if s.status_code >= 400:
                            return ""
                        buf = bytearray()
                        for chunk in s.iter_bytes():
                            buf.extend(chunk)
                            if len(buf) > MAX_LOG_BYTES:
                                del buf[: len(buf) - MAX_LOG_BYTES]
                        return buf.decode("utf-8", "replace")
            if r.status_code == 200:
                return r.text[-MAX_LOG_BYTES:]
        except httpx.HTTPError:
            return ""
        return ""

    # ---- connector contract ----
    def test(self) -> dict[str, Any]:
        self._check_blocked()
        with self._client() as c:
            repo = self._get(c, "")
            runs = self._get(c, "/actions/runs", {"per_page": 5})
        latest = (runs or {}).get("workflow_runs") or []
        failed = [r for r in latest if r.get("conclusion") in FAILED]
        return {"repo": repo.get("full_name"), "private": repo.get("private"), "default_branch": repo.get("default_branch"),
                "recent_runs": len(latest), "recent_failed": len(failed),
                "note": None if self.token else "No access token is set. That works only for public repositories, and GitHub then allows just 60 requests an hour per IP address (shared with other apps on hosts like Render). Add a token to avoid rate-limit errors."}

    def _wanted(self, run: dict) -> bool:
        if self.branches and run.get("head_branch") not in self.branches:
            return False
        if self.workflows:
            names = {str(run.get("name") or "").lower(), str(run.get("path") or "").lower(),
                     str(run.get("path") or "").lower().rsplit("/", 1)[-1]}
            if not any(w in names for w in self.workflows):
                return False
        return True

    def fetch(self, since: datetime, until: datetime, limit: int = 2000) -> list[LogRecord]:
        self._check_blocked()
        start = since - LOOKBACK
        params = {"status": "failure", "per_page": 50, "created": f">={start.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"}
        if len(self.branches) == 1:
            params["branch"] = self.branches[0]
        records: list[LogRecord] = []
        cache_success: dict[tuple, str | None] = {}
        cache_wf: dict[tuple, str | None] = {}
        with self._client() as c:
            runs = (self._get(c, "/actions/runs", params) or {}).get("workflow_runs") or []
            extra = self._get(c, "/actions/runs", {**params, "status": "timed_out"}) or {}
            runs += extra.get("workflow_runs") or []
            if self.cancelled != "off":
                extra = self._get(c, "/actions/runs", {**params, "status": "cancelled"}) or {}
                runs += extra.get("workflow_runs") or []
            runs.sort(key=lambda r: r.get("created_at") or "")
            seen_runs: set[int] = set()
            for run in runs:
                if run.get("id") in seen_runs or not self._wanted(run):
                    continue
                seen_runs.add(run["id"])
                jobs = (self._get(c, f"/actions/runs/{run['id']}/jobs", {"filter": "latest", "per_page": 100}) or {}).get("jobs") or []
                for job in jobs:
                    concl = job.get("conclusion")
                    if concl not in FAILED and not (concl == "cancelled" and self.cancelled != "off"):
                        continue
                    if concl == "cancelled" and self.cancelled == "deploy" and not self._is_deploy(run, job):
                        continue
                    uid = f"job:{job['id']}"
                    done = _ts(job.get("completed_at")) or _ts(run.get("updated_at")) or until
                    if uid in self.known_uids or done >= until:
                        continue
                    if len(records) >= self.max_jobs:
                        return records
                    records.append(self._record(c, run, job, done, uid, cache_success, cache_wf))
            if self.wait_minutes:
                records += self._waiting(c, until, len(records))
        return records

    def _is_deploy(self, run: dict, job: dict) -> bool:
        steps = [s.get("name") or "" for s in job.get("steps") or []]
        return is_deploy(run.get("name") or run.get("path") or "", job.get("name") or "", steps, self.deploy_names) or (
            bool(self.deploy_names) and str(run.get("path") or "").lower().rsplit("/", 1)[-1] in self.deploy_names)

    def _waiting(self, c: httpx.Client, until: datetime, have: int) -> list[LogRecord]:
        """Runs held at an environment approval for longer than the set number of minutes (one record per run)."""
        now = min(datetime.now(timezone.utc), until - timedelta(seconds=1))
        params = {"status": "waiting", "per_page": 30, "created": f">={(now - timedelta(days=7)):%Y-%m-%dT%H:%M:%SZ}"}
        out: list[LogRecord] = []
        for run in (self._get(c, "/actions/runs", params) or {}).get("workflow_runs") or []:
            uid = f"wait:{run.get('id')}"
            created = _ts(run.get("created_at"))
            if uid in self.known_uids or not created or not self._wanted(run) or have + len(out) >= self.max_jobs:
                continue
            mins = int((now - created).total_seconds() // 60)
            if mins < self.wait_minutes:
                continue
            pend = self._optional(c, f"/actions/runs/{run['id']}/pending_deployments") or []
            pend = pend if isinstance(pend, list) else []
            envs = [((p.get("environment") or {}).get("name")) for p in pend if isinstance(p, dict)]
            envs = [e for e in envs if e]
            reviewers = sorted({(r.get("reviewer") or {}).get("login") or (r.get("reviewer") or {}).get("name") or ""
                                for p in pend if isinstance(p, dict) for r in p.get("reviewers") or []} - {""})
            env = ", ".join(envs) or "a protected environment"
            workflow = run.get("name") or run.get("path") or "workflow"
            branch, sha = run.get("head_branch") or "", run.get("head_sha") or ""
            error = f"waiting {mins} minutes for approval to deploy to {env}" + (f" (reviewers: {', '.join(reviewers[:6])})" if reviewers else "")
            details = {
                "job_id": -int(run["id"]), "run_id": run.get("id"), "run_number": run.get("run_number"), "repo": self.service,
                "workflow": workflow, "workflow_path": run.get("path"), "job_name": f"approval: {env}", "step": None,
                "conclusion": "waiting", "branch": branch, "sha": sha, "event": run.get("event"), "stage": "deploy",
                "actor": (run.get("actor") or {}).get("login"), "html_url": run.get("html_url"), "run_url": run.get("html_url"),
                "error": error, "excerpt": "", "environments": envs, "reviewers": reviewers, "waiting_minutes": mins,
                "category": "cd_waiting", "completed_at": now.isoformat(), "started_at": run.get("created_at"),
                "changed_files": [], "commits": [], "workflow_file": None, "last_success_sha": None,
            }
            out.append(LogRecord(uid=uid, ts=now, message=f"CD waiting for approval: {workflow} > {env}: {error}", level="WARNING",
                                 service=self.service, host=branch or None,
                                 raw={"run_id": run.get("id"), "branch": branch, "sha": sha[:12], "html_url": run.get("html_url"), "_ci": details}))
        return out

    def _record(self, c, run, job, done, uid, cache_success, cache_wf) -> LogRecord:
        cancelled = job.get("conclusion") == "cancelled"
        step = next((s.get("name") for s in job.get("steps") or [] if s.get("conclusion") in FAILED | {"cancelled"}), None)
        deploy = self._is_deploy(run, job)
        if cancelled:   # no log download or comparison: the code did not fail, the run was stopped
            workflow = run.get("name") or run.get("path") or "workflow"
            branch, sha = run.get("head_branch") or "", run.get("head_sha") or ""
            error = "the job was cancelled (by a newer run, a concurrency rule, a timeout on approval, or a person)"
            details = {
                "job_id": job["id"], "run_id": run.get("id"), "run_attempt": run.get("run_attempt"), "run_number": run.get("run_number"),
                "repo": self.service, "workflow": workflow, "workflow_path": run.get("path"), "job_name": job.get("name"),
                "step": step, "conclusion": "cancelled", "branch": branch, "sha": sha, "event": run.get("event"),
                "stage": "deploy" if deploy else "build", "actor": (run.get("actor") or {}).get("login"),
                "html_url": job.get("html_url") or run.get("html_url"), "run_url": run.get("html_url"), "error": error, "excerpt": "",
                "changed_files": [], "commits": [], "workflow_file": None, "last_success_sha": None,
                "category": "cd_cancelled" if deploy else "ci_cancelled", "completed_at": done.isoformat(), "started_at": job.get("started_at"),
            }
            msg = f"{'CD' if deploy else 'CI'} cancelled: {workflow} > {job.get('name')} > {step or 'job'}"
            return LogRecord(uid=uid, ts=done, message=msg, level="WARNING", service=self.service, host=branch or None,
                             raw={"job_id": job["id"], "run_id": run.get("id"), "branch": branch, "sha": sha[:12],
                                  "html_url": details["html_url"], "_ci": details})
        if job.get("conclusion") == "timed_out":
            started = _ts(job.get("started_at"))
            mins = int((done - started).total_seconds() // 60) if started else None
            error, excerpt = f"job timed out{f' after {mins} minutes' if mins is not None else ''}", ""
            log = self.download_log(c, job["id"])
            if log:
                excerpt = "\n".join(clean_lines(log)[-60:])
        else:
            log = self.download_log(c, job["id"])
            error, excerpt = extract_error(log) if log else ("job failed (the log could not be downloaded)", "")
        branch, sha = run.get("head_branch") or "", run.get("head_sha") or ""
        # what changed since the last passing run of this workflow on this branch
        key = (run.get("workflow_id"), branch)
        if key not in cache_success:
            ok = self._optional(c, f"/actions/workflows/{run.get('workflow_id')}/runs",
                                {"branch": branch, "status": "success", "per_page": 1}) if run.get("workflow_id") else None
            prev = ((ok or {}).get("workflow_runs") or [None])[0]
            cache_success[key] = prev.get("head_sha") if prev else None
        last_ok = cache_success[key]
        changed, commits = [], []
        if last_ok and sha and last_ok != sha:
            cmp_ = self._optional(c, f"/compare/{last_ok}...{sha}")
            if cmp_:
                changed = [{"file": f.get("filename"), "status": f.get("status"), "additions": f.get("additions"), "deletions": f.get("deletions")}
                           for f in (cmp_.get("files") or [])[:40]]
                commits = [{"sha": (x.get("sha") or "")[:10], "message": ((x.get("commit") or {}).get("message") or "").split("\n")[0][:140],
                            "author": ((x.get("commit") or {}).get("author") or {}).get("name")} for x in (cmp_.get("commits") or [])[-10:]]
        wkey = (run.get("path"), sha)
        if wkey not in cache_wf:
            wf = self._optional(c, f"/contents/{run.get('path')}", {"ref": sha}) if run.get("path") and sha else None
            text = None
            if wf and wf.get("encoding") == "base64":
                try:
                    text = base64.b64decode(wf.get("content") or "").decode("utf-8", "replace")[:8000]
                except ValueError:
                    text = None
            cache_wf[wkey] = text
        head = run.get("head_commit") or {}
        workflow = run.get("name") or run.get("path") or "workflow"
        msg = f"{'CD' if deploy else 'CI'} failed: {workflow} > {job.get('name')} > {step or 'job'}: {error}"
        text = f"{error}\n{excerpt}"
        details = {
            "job_id": job["id"], "run_id": run.get("id"), "run_attempt": run.get("run_attempt"), "run_number": run.get("run_number"),
            "repo": self.service, "workflow": workflow, "workflow_path": run.get("path"), "job_name": job.get("name"),
            "step": step, "conclusion": job.get("conclusion"), "branch": branch, "sha": sha, "event": run.get("event"),
            "actor": (run.get("actor") or {}).get("login"), "commit_message": (head.get("message") or "").split("\n")[0][:200],
            "html_url": job.get("html_url") or run.get("html_url"), "run_url": run.get("html_url"),
            "error": error, "excerpt": excerpt, "last_success_sha": last_ok, "changed_files": changed, "commits": commits,
            "workflow_file": cache_wf[wkey], "stage": "deploy" if deploy else "build",
            "category": detect_cd_category(text) if deploy else detect_ci_category(text),
            "completed_at": done.isoformat(), "started_at": job.get("started_at"),
        }
        return LogRecord(uid=uid, ts=done, message=msg, level="ERROR", service=self.service, host=branch or None,
                         raw={"job_id": job["id"], "run_id": run.get("id"), "branch": branch, "sha": sha[:12],
                              "html_url": details["html_url"], "_ci": details})
