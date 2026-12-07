"""One deterministic secret redaction for every surface that leaves ARIA (exports, technical details, previews).

Protocol-level security redaction only (AGENTS section 4): it recognises credential SHAPES (private-key blocks, authorization
headers, well-known token prefixes, credentials inside URLs, secret-named assignments and flags). It never interprets what a text
means. Replacement keeps the label so the text stays readable: ``password=[redacted]``.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[redacted]"

_SECRET_NAME = r"(?:api[_-]?key|apikey|access[_-]?key|private[_-]?key|secret|token|passwor?d|passwd|credential|(?<![A-Za-z])auth(?:orization)?(?![A-Za-z]))"

_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)", re.S)
_AUTH_HEADER = re.compile(r"(?i)\b(authorization|proxy-authorization)(\s*[:=]\s*)((?:bearer|basic|token|digest)\s+)?[^\s,;\"']+")
_BEARER = re.compile(r"(?i)\b(bearer)(\s+)[A-Za-z0-9._~+/=-]{12,}")
_TOKEN_SHAPES = re.compile(
    r"\b(?:sk-ant-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|hf_[A-Za-z0-9]{30,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})\b"
)
_URL_CREDENTIALS = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@")
_QUOTED_ASSIGNMENT = re.compile(
    r"(?i)([\"']?[\w.-]*" + _SECRET_NAME + r"[\w.-]*[\"']?\s*[:=]\s*)([\"'])(.*?)(\2)"
)
_PLAIN_ASSIGNMENT = re.compile(
    r"(?i)([\"']?[\w.-]*" + _SECRET_NAME + r"[\w.-]*[\"']?\s*[:=]\s*)(?![\"'\[])(?!(?:bearer|basic|digest|token)\s)([^\s\"',;&)]+)"
)
_CLI_FLAG = re.compile(r"(?i)(--?(?:password|passwd|token|secret|api-?key|access-?key|auth-?token)(?:=|\s+))(?![\"'\[-])(\S+)")
_SECRET_KEY = re.compile(r"(?i)" + _SECRET_NAME)


def redact_text(value: object, *, limit: int | None = None) -> str:
    """Return ``value`` as text with credentials masked; ``limit`` keeps the NEWEST characters (like a log tail)."""
    text = str(value if value is not None else "")
    if limit is not None and len(text) > limit:
        text = text[-limit:]
    text = _PRIVATE_KEY.sub("[redacted private key]", text)
    text = _AUTH_HEADER.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''}{REDACTED}", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    text = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}{REDACTED}@", text)
    text = _QUOTED_ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}{m.group(4)}", text)
    text = _PLAIN_ASSIGNMENT.sub(lambda m: f"{m.group(1)}{REDACTED}", text)
    text = _CLI_FLAG.sub(lambda m: f"{m.group(1)}{REDACTED}", text)
    text = _TOKEN_SHAPES.sub(REDACTED, text)
    return text


def redact_structure(value: Any) -> Any:
    """Redact every string inside nested dict/list data; a string stored under a secret-named key is masked entirely."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(item, str) and item and _SECRET_KEY.search(str(key)):
                out[key] = REDACTED
            else:
                out[key] = redact_structure(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_structure(item) for item in value]
    return value
