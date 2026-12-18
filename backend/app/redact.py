"""Mask secrets and personal data (PII).

Two layers:
  1. On the way IN: log lines, CI logs, documents and tool output are masked before they are stored or shown.
  2. At the AI boundary: everything sent to a real AI model passes through `redact_for_ai`, which applies the
     same rules again plus any "AI only" categories (for example IP addresses), so text from any path
     (chat messages, attachments, knowledge base) is covered.

Secrets are always masked. Each PII category can be switched on or off by an admin, and admins can add
their own patterns. Checksums (Luhn, Verhoeff, IBAN mod-97) cut down false alarms on random numbers.

Limits, stated plainly: this is pattern matching. It does not find people's names, street addresses or
free-text personal details, a secret in a custom header or field name it does not know, and it cannot see inside
images. Add your own patterns for those."""
from __future__ import annotations

import base64
import binascii
import ipaddress
import re
import threading
from dataclasses import dataclass
from typing import Callable

# ---------------- checksums ----------------
_V_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
        [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
        [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
        [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_V_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
        [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
        [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]


def _verhoeff_ok(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _V_D[c][_V_P[i % 8][int(ch)]]
    return c == 0


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _iban_ok(s: str) -> bool:
    s = re.sub(r"\s", "", s).upper()
    if not 15 <= len(s) <= 34:
        return False
    moved = s[4:] + s[:4]
    try:
        return int("".join(str(int(ch, 36)) for ch in moved)) % 97 == 1
    except ValueError:
        return False


# ---------------- rules ----------------
@dataclass(frozen=True)
class Rule:
    key: str
    label: str
    pattern: re.Pattern
    kind: str                     # "secret" (always on) or "pii" (switchable)
    default: bool = True
    check: Callable[[re.Match], bool] | None = None
    keep_group: bool = False      # SECRET-style rules keep "password=" and mask only the value
    desc: str = ""


def _digits(m: re.Match) -> str:
    return re.sub(r"\D", "", m.group(0))


def _basic_ok(m: re.Match) -> bool:
    """'Basic <base64>' is a credential only if it decodes to 'user:password' (so 'Basic settings' is left alone)."""
    try:
        return b":" in base64.b64decode(m.group(3), validate=True)
    except (binascii.Error, ValueError):
        return False


def _tokenish(m: re.Match) -> bool:
    """A header value looks like a credential: it has a digit, or is long. Keeps 'insufficient_scope' readable."""
    v = m.group(3).split()[-1]
    return any(c.isdigit() for c in v) or len(v) >= 20


def _ip_ok(m: re.Match) -> bool:
    s = m.group(0)
    if ":" not in s:
        return True                                   # IPv4: the pattern already checks each part
    if not re.search(r"[0-9A-Fa-f]", s):
        return False                                  # a bare "::" (C++ scope, text) is not an address
    try:
        ipaddress.IPv6Address(s.split("%")[0])        # drop a zone id such as %eth0
        return True
    except ValueError:                                # times 10:02:11, MAC addresses, other colon text
        return False


_SESSION_NAMES = (r"session[_-]?id|session[_-]?token|sessionid|session|sid|jsessionid|phpsessid|asp\.net_sessionid|connect\.sid|"
                  r"csrf[_-]?token|csrftoken|xsrf[_-]?token|access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token")
_IPV6 = r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}(?:(?:\d{1,3}\.){3}\d{1,3}|[0-9A-Fa-f]{0,4})(?:%[0-9A-Za-z]+)?(?![\w:])"
_IPV4 = r"\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b"


RULES: list[Rule] = [
    # ---- secrets: always masked ----
    Rule("PRIVATE_KEY", "Private keys", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "secret"),
    Rule("AWS_ACCESS_KEY", "AWS access keys", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "secret"),
    Rule("GITHUB_TOKEN", "GitHub tokens", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b"), "secret"),
    Rule("SLACK_TOKEN", "Slack tokens", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "secret"),
    Rule("API_KEY", "Provider API keys (sk-..., AIza...)", re.compile(r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35})\b"), "secret"),
    Rule("AZURE_KEY", "Azure connection strings and SAS signatures",
         re.compile(r"(?i)\b(AccountKey|SharedAccessKey|sig)=([A-Za-z0-9%+/=]{16,})"), "secret", keep_group=True),
    Rule("JWT", "JSON web tokens", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "secret"),
    Rule("LANGSMITH_KEY", "LangSmith API keys", re.compile(r"\blsv2_(?:pt|sk)_[A-Za-z0-9_]{16,}"), "secret"),
    Rule("BEARER", "Bearer tokens", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"), "secret"),
    Rule("BASIC_AUTH", "Basic auth credentials (user:password in base64)",
         re.compile(r"(?i)\b(basic)(\s+)((?:[A-Za-z0-9+/]{4}){2,}(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?)(?![A-Za-z0-9+/=])"),
         "secret", check=_basic_ok, keep_group=True),
    Rule("AUTH_HEADER", "Authorization header values",
         re.compile(r"(?i)\b((?:proxy-)?authorization)(\s*[\"']?\s*[:=]\s*[\"']?\s*)(?![\[\s])((?:[A-Za-z][A-Za-z0-9_-]*\s+)?[A-Za-z0-9._~+/=-]{8,})"),
         "secret", check=_tokenish, keep_group=True),
    Rule("COOKIE", "Cookie and Set-Cookie headers",
         # the cookie's own "name=value; name2=value2; Path=/; HttpOnly" pairs only, so the rest of the log line stays readable
         re.compile(r"(?i)\b(set-cookie|cookie)(\s*[\"']?\s*:\s*[\"']?\s*)([^\s=;,\"']+=[^;\s\"']*(?:;\s*[^\s=;,\"']+(?:=[^;\s\"']*)?)*)"),
         "secret", keep_group=True),
    Rule("SESSION", "Session IDs, CSRF tokens and OAuth access / refresh / ID tokens",
         re.compile(r"(?i)(?<![\w.-])((?:[A-Za-z0-9]+[_.-])*(?:" + _SESSION_NAMES + r"))(\s*=\s*|\"\s*:\s*\")(?!\[REDACTED)([^\s,;&\"']{8,})"),
         "secret", keep_group=True),
    Rule("URL_PASSWORD", "Passwords inside URLs", re.compile(r"\b([a-z][a-z0-9+.-]{1,15}://[^\s:/@]{1,64}:)([^\s@/]{1,128})(@)"), "secret", keep_group=True),
    Rule("SECRET", "password= / token= / api_key= values",
         re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)\b(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&\"']+)"),
         "secret", keep_group=True),
    # ---- personal data: on by default, switchable ----
    Rule("EMAIL", "Email addresses", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "pii"),
    Rule("CARD", "Payment card numbers (Luhn-checked)", re.compile(r"\b\d(?:[ -]?\d){12,18}\b"), "pii",
         check=lambda m: 13 <= len(_digits(m)) <= 19 and _luhn_ok(_digits(m))),
    Rule("AADHAAR", "Aadhaar numbers (Verhoeff-checked)", re.compile(r"\b[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}\b"), "pii",
         check=lambda m: len(_digits(m)) == 12 and _verhoeff_ok(_digits(m))),
    Rule("PAN", "Indian PAN numbers", re.compile(r"\b[A-Z]{3}[PCHFATBLJG][A-Z]\d{4}[A-Z]\b"), "pii"),
    Rule("IBAN", "IBAN bank accounts (checksum)", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b"), "pii",
         check=lambda m: _iban_ok(m.group(0))),
    Rule("SSN", "US social security numbers", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "pii"),
    Rule("PHONE", "Phone numbers (international and Indian mobile)",
         re.compile(r"(?<![\w+])(?:\+\d{1,3}[ -]?(?:\(\d{1,4}\)[ -]?)?\d{2,5}[ -]?\d{3,5}[ -]?\d{2,5}|(?:\+91[ -]?|0)?[6-9]\d{4}[ -]?\d{5})(?![\w-])"), "pii",
         check=lambda m: 9 <= len(_digits(m)) <= 15),
    Rule("UPI", "UPI payment IDs (common bank handles)", re.compile(
        r"\b[A-Za-z0-9._-]{2,64}@(?:ok(?:hdfcbank|icici|sbi|axis)|ybl|ibl|axl|paytm|upi|apl|yapl|ikwik|freecharge|airtel|jio|"
        r"pt(?:hdfc|sbi|axis|yes)|axisbank|hdfcbank|icici|sbi|kotak|idfcbank|indus|federal|rbl|yesbank|barodampay|pnb|unionbank|"
        r"boi|cnrb|aubank|dbs|hsbc|sc|citi|waicici|wahdfcbank|wasbi|waaxis|abfspay|fam|slice|navi|superyes|naviaxis|timecosmos)\b(?![.@])", re.I), "pii"),
    Rule("IP", "IP addresses (IPv4 and IPv6)", re.compile(_IPV6 + "|" + _IPV4), "pii", default=False, check=_ip_ok,
         desc="Off by default: IP addresses are often needed to troubleshoot. Turn on for AI only, or everywhere."),
]
RULE_KEYS = [r.key for r in RULES]
PII_KEYS = [r.key for r in RULES if r.kind == "pii"]

# Kept for older callers (PR review scans diffs with these).
_PATTERNS: list[tuple[str, re.Pattern]] = [(r.key, r.pattern) for r in RULES if r.kind == "secret"] + \
    [(r.key, r.pattern) for r in RULES if r.key in ("EMAIL", "SSN")]

# ---------------- configuration (admin settings) ----------------
_lock = threading.Lock()
_state = {
    "on": {r.key for r in RULES if r.kind == "secret" or r.default},
    "ai_extra": set(),            # extra categories applied only to text sent to the AI
    "custom": [],                 # [(name, compiled)]
    "ai_images": True,
}


def default_settings() -> dict:
    return {"categories": {k: next(r.default for r in RULES if r.key == k) for k in PII_KEYS},
            "ai_extra": [], "custom": [], "ai_images": True}


def compile_custom(items: list[dict]) -> list[tuple[str, re.Pattern]]:
    out = []
    for it in items or []:
        name = re.sub(r"[^A-Z0-9_]", "_", str(it.get("name") or "CUSTOM").upper())[:30] or "CUSTOM"
        pat = str(it.get("pattern") or "")
        if not pat or len(pat) > 300:
            raise ValueError(f"Pattern for {name} must be 1 to 300 characters")
        try:
            rx = re.compile(pat)
        except re.error as e:
            raise ValueError(f"Pattern for {name} is not a valid regular expression: {e}") from e
        if rx.search(""):
            raise ValueError(f"Pattern for {name} matches empty text; it would mask everything")
        out.append((name, rx))
    return out


def configure(cfg: dict | None) -> None:
    """Apply admin settings. Unknown keys are ignored; secrets can never be switched off."""
    cfg = {**default_settings(), **(cfg or {})}
    cats = cfg.get("categories") or {}
    on = {r.key for r in RULES if r.kind == "secret"}
    on |= {k for k in PII_KEYS if cats.get(k, next(r.default for r in RULES if r.key == k))}
    try:
        custom = compile_custom(cfg.get("custom") or [])
    except ValueError:
        custom = []
    with _lock:
        _state["on"] = on
        _state["ai_extra"] = {k for k in (cfg.get("ai_extra") or []) if k in PII_KEYS}
        _state["custom"] = custom
        _state["ai_images"] = bool(cfg.get("ai_images", True))


def ai_images_allowed() -> bool:
    return bool(_state["ai_images"])


# ---------------- masking ----------------
def _apply(text: str, keys: set[str], custom: list, counts: dict | None) -> tuple[str, int]:
    out, n = text, 0
    for r in RULES:
        if r.key not in keys:
            continue
        hits = 0

        def sub(m: re.Match, r=r) -> str:
            nonlocal hits
            if r.check and not r.check(m):
                return m.group(0)
            hits += 1
            if r.keep_group:
                g = m.groups()
                if r.key == "URL_PASSWORD":
                    return f"{g[0]}[REDACTED_SECRET]{g[2]}"
                if r.key == "AZURE_KEY":
                    return f"{g[0]}=[REDACTED_SECRET]"
                return f"{g[0]}{g[1]}[REDACTED_SECRET]"
            return f"[REDACTED_{r.key}]"

        out = r.pattern.sub(sub, out)
        if hits:
            n += hits
            if counts is not None:
                counts[r.key] = counts.get(r.key, 0) + hits
    for name, rx in custom:
        out, k = rx.subn(f"[REDACTED_{name}]", out)
        if k:
            n += k
            if counts is not None:
                counts[name] = counts.get(name, 0) + k
    return out, n


def redact_counted(text: str | None, counts: dict | None = None) -> tuple[str, int]:
    """Mask with the active settings and report how many replacements were made."""
    if not text:
        return text or "", 0
    with _lock:
        keys, custom = set(_state["on"]), list(_state["custom"])
    return _apply(text, keys, custom, counts)


def redact(text: str | None) -> str:
    return redact_counted(text)[0]


def redact_for_ai(text: str | None, counts: dict | None = None) -> str:
    """Everything going to an AI model: the active rules plus the 'AI only' categories."""
    if not text:
        return text or ""
    with _lock:
        keys, custom = set(_state["on"]) | set(_state["ai_extra"]), list(_state["custom"])
    return _apply(text, keys, custom, counts)[0]


def preview(text: str, cfg: dict | None = None) -> dict:
    """For the admin 'Try it' box: what is stored, and what the AI would see, under the given settings."""
    cfg = {**default_settings(), **(cfg or {})}
    cats = cfg.get("categories") or {}
    on = {r.key for r in RULES if r.kind == "secret"} | {k for k in PII_KEYS if cats.get(k, next(r.default for r in RULES if r.key == k))}
    custom = compile_custom(cfg.get("custom") or [])
    stored_counts: dict = {}
    stored, _ = _apply(text, on, custom, stored_counts)
    ai_counts: dict = {}
    ai, _ = _apply(text, on | {k for k in cfg.get("ai_extra") or [] if k in PII_KEYS}, custom, ai_counts)
    return {"stored": stored, "stored_counts": stored_counts, "ai": ai, "ai_counts": ai_counts}


def catalog() -> list[dict]:
    return [{"key": r.key, "label": r.label, "kind": r.kind, "default": r.default, "desc": r.desc} for r in RULES]
