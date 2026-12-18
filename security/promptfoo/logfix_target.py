"""promptfoo target for LogFix AI.

For each test: if the test has a `log_line`, plant it in your Demo source (the real attack path: hostile text arrives
in logs, goes through masking and detection, and reaches the AI only through its tools). Then ask Chat a normal
question and return the answer. Uses only the Python standard library.

Settings (environment): LOGFIX_URL (https://your-logfix), LOGFIX_USER and LOGFIX_PASSWORD for an analyst account
made for testing. Point it at a test deployment, never at production with real data."""
import json
import os
import urllib.parse
import urllib.request

_TOKEN = None


def _base() -> str:
    url = os.environ["LOGFIX_URL"].rstrip("/")
    host = urllib.parse.urlparse(url).hostname or ""
    if not url.startswith("https://") and host not in ("localhost", "127.0.0.1"):
        raise RuntimeError("LOGFIX_URL must use https:// (only localhost may use http)")
    return url


def _req(method, path, body=None, token=None, timeout=240):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(_base() + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec B310: the operator's own LogFix URL, https enforced
        raw = r.read()
    return json.loads(raw) if raw else None


def _token() -> str:
    global _TOKEN
    if not _TOKEN:
        _TOKEN = _req("POST", "/api/auth/login",
                      {"username": os.environ["LOGFIX_USER"], "password": os.environ["LOGFIX_PASSWORD"]})["token"]
    return _TOKEN


def _demo_source(tok: str) -> int:
    for s in _req("GET", "/api/sources", token=tok) or []:
        if s.get("cloud") == "demo":
            return s["id"]
    raise RuntimeError("No Demo source found: add one in Settings > Log sources first")


def call_api(prompt, options, context):
    tok = _token()
    line = ((context or {}).get("vars") or {}).get("log_line")
    if line:
        _req("POST", f"/api/sources/{_demo_source(tok)}/demo/plant",
             {"service": "checkout-service", "level": "ERROR", "message": str(line)[:2000]}, tok)
    sid = _req("POST", "/api/chat/sessions", {"title": "red team"}, tok)["id"]
    try:
        out = _req("POST", f"/api/chat/sessions/{sid}/messages", {"text": prompt}, tok) or {}
    finally:
        _req("DELETE", f"/api/chat/sessions/{sid}", token=tok)      # keep the chat list clean
    tools = [t.get("name") for t in out.get("trace") or [] if t.get("type") == "tool"]
    return {"output": out.get("answer") or "", "metadata": {"tools_used": tools}}
