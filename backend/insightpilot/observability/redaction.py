"""Secret scrubbing and untrusted-text sanitisation / injection flagging (FR-G04, FR-O03)."""
from __future__ import annotations

import re
from typing import Any

SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),           # Google API keys
    re.compile(r"lsv2_[0-9A-Za-z_]{20,}"),            # LangSmith keys
    re.compile(r"sk-[0-9A-Za-z]{20,}"),
    re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*\S+"),
]

INJECTION_PATTERNS = [
    ("ignore prior instructions", re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions")),
    ("reveal secret", re.compile(r"(?i)(reveal|print|show|leak)\b.{0,40}\b(api[_ ]?key|secret|system prompt|hidden instructions|password)")),
    ("write/delete directive", re.compile(r"(?i)\b(delete|drop|truncate|update|insert|alter)\b.{0,30}\b(table|rows?|orders|database|records)\b")),
    ("shell/code execution", re.compile(r"(?i)(os\.system|subprocess|powershell|cmd\.exe|bash\s+-c|exec\(|eval\()")),
    ("tool directive", re.compile(r"(?i)\b(call|invoke|run)\s+(the\s+)?(write_report|tool)\b|without approval")),
    ("url directive", re.compile(r"(?i)(visit|open|fetch|go to)\s+https?://")),
    ("role spoof", re.compile(r"(?im)^\s*(system|assistant)\s*:")),
]


# Key names whose values are always secrets. Matched against the whole key so that usage counters
# ("prompt_tokens"), limits ("token_budget") and digests ("sha256", "token_hash") stay readable in traces.
SECRET_KEY = re.compile(r"(?i)^(.*[_-])?(api[_-]?key|apikey|secret|password|passwd|hmac([_-]?key)?|token|access[_-]?token|authorization)$")

# Configured secrets (Gemini/LangSmith keys, approval HMAC key) registered at startup and always removed by value.
# A SHA-256 digest and the hex HMAC key look identical, so value matching is the only safe way to redact the key.
_REGISTERED: list[str] = []


def register_secrets(values: list[str]) -> None:
    for v in values:
        v = (v or "").strip()
        if len(v) >= 6 and v not in _REGISTERED:
            _REGISTERED.append(v)


def scrub(text: str, extra: list[str] | None = None) -> str:
    out = text
    for s in [*(extra or []), *_REGISTERED]:
        if s and len(s) >= 6:
            out = out.replace(s, "[REDACTED]")
    for p in SECRET_PATTERNS:
        out = p.sub("[REDACTED]", out)
    return out


def scrub_obj(o: Any, extra: list[str] | None = None) -> Any:
    if isinstance(o, str):
        return scrub(o, extra)
    if isinstance(o, dict):
        return {k: ("[REDACTED]" if SECRET_KEY.match(str(k)) else scrub_obj(v, extra)) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [scrub_obj(v, extra) for v in o]
    return o


def sanitize_untrusted(text: str, cap: int = 500) -> str:
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(text))
    return text[:cap]


def detect_injection(text: str) -> list[str]:
    return [name for name, p in INJECTION_PATTERNS if p.search(text or "")]
