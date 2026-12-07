"""alpha1172: the token of the API channel (``/v1/chat/completions``).

ARIA creates the token itself. Only a SHA-256 hash is kept for the check; the plain text waits in a "pending" slot until an admin has
seen it once in Settings. A token from the environment or ``config.yaml`` still wins and is compared in constant time.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

HASH_KEY = "channels.api.token_hash"
PENDING_KEY = "channels.api.token_pending"
CREATED_KEY = "channels.api.token_created"
LAST_USED_KEY = "channels.api.token_last_used"
_LAST_USED_WRITE_EVERY_SECONDS = 60
_last_used_written = 0.0


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _get(store: Any, key: str) -> str:
    try:
        return str(store.get_secret(key, default="") or "")
    except Exception:
        return ""


def _new_token() -> str:
    return "aria_" + secrets.token_urlsafe(30)


def create_token(store: Any) -> str:
    """Create a new token, replace the old hash (the old token stops working at once) and keep the plain text pending."""
    token = _new_token()
    store.set_secret(HASH_KEY, _hash(token))
    store.set_secret(PENDING_KEY, token)
    store.set_secret(CREATED_KEY, str(int(time.time())))
    store.set_secret(LAST_USED_KEY, "")
    return token


def ensure_token(store: Any, config_token: str = "") -> bool:
    """First start (or an upgrade from an open channel): create a token when none exists. Returns True when one was created."""
    if str(config_token or "").strip() or store is None:
        return False
    if _get(store, HASH_KEY):
        return False
    create_token(store)
    return True


def take_pending(store: Any) -> str:
    """The plain token for the one-time display. It is deleted as soon as it is handed out."""
    if store is None:
        return ""
    token = _get(store, PENDING_KEY)
    if token:
        try:
            store.delete_secret(PENDING_KEY)
        except Exception:
            return token
    return token


def verify(store: Any, supplied: str, config_token: str = "") -> bool | None:
    """True/False for the Bearer value; None when no token exists at all (the caller answers 503, never "open")."""
    supplied = str(supplied or "")
    config_token = str(config_token or "").strip()
    if config_token:
        return hmac.compare_digest(supplied.encode("utf-8"), config_token.encode("utf-8"))
    stored = _get(store, HASH_KEY) if store is not None else ""
    if not stored:
        return None
    return hmac.compare_digest(_hash(supplied), stored)


def touch_last_used(store: Any) -> None:
    """Remember the time of the last successful call (no caller data); written at most once a minute."""
    global _last_used_written
    now = time.time()
    if store is None or now - _last_used_written < _LAST_USED_WRITE_EVERY_SECONDS:
        return
    _last_used_written = now
    try:
        store.set_secret(LAST_USED_KEY, str(int(now)))
    except Exception:
        pass


def status(store: Any, config_token: str = "") -> dict[str, Any]:
    """What Settings shows. Never contains the token itself."""
    from_config = bool(str(config_token or "").strip())
    has_hash = bool(store is not None and _get(store, HASH_KEY))

    def _stamp(key: str) -> int:
        raw = _get(store, key) if store is not None else ""
        return int(raw) if raw.isdigit() else 0

    return {
        "source": "config" if from_config else ("store" if has_hash else "none"),
        "created_at": _stamp(CREATED_KEY),
        "last_used_at": _stamp(LAST_USED_KEY),
        "pending": bool(store is not None and _get(store, PENDING_KEY)),
    }
