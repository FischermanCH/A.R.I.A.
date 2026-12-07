"""Cached GitHub release discovery with a process-wide single-flight boundary."""

from __future__ import annotations

import fcntl
import json
import os
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.request import Request as URLRequest
from urllib.request import urlopen

GITHUB_REPO = "FischermanCH/A.R.I.A."
GITHUB_TAGS_API = f"https://api.github.com/repos/{GITHUB_REPO}/tags?per_page=20"
GITHUB_CHANGELOG_RAW = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/CHANGELOG.md"
GITHUB_RELEASES_ATOM = f"https://github.com/{GITHUB_REPO}/releases.atom"  # legacy compatibility
UPDATE_CHECK_CACHE = Path("data/runtime/update_status.json")
MIN_CHECK_INTERVAL_SECONDS = 3600
DEFAULT_CHECK_INTERVAL_SECONDS = 6 * 3600
MANUAL_CHECK_INTERVAL_SECONDS = 5 * 60
GITHUB_TOKEN_SECRET = "release_update.github_token"

_RELEASE_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([a-z]+)\.?(\d+)?)?$", re.IGNORECASE)
_CHANGELOG_HEADING_RE = re.compile(
    r"^##\s+(?:\[([^\]]+)\]|(v?\d+\.\d+\.\d+(?:-[a-z]+\.?\d+)?))", re.IGNORECASE,
)


class RateLimitError(RuntimeError):
    def __init__(self, message: str, *, next_allowed_at: float) -> None:
        super().__init__(message)
        self.next_allowed_at = float(next_allowed_at)


def normalize_release_label(value: str) -> str:
    text = str(value or "").strip()
    match = _RELEASE_RE.match(text)
    if not match:
        return text
    major, minor, patch, prerelease, prerelease_num = match.groups()
    result = f"{int(major)}.{int(minor)}.{int(patch)}"
    if prerelease:
        result += f"-{prerelease.lower()}"
        if prerelease_num:
            result += str(int(prerelease_num))
    return result


def release_sort_key(value: str) -> tuple[int, int, int, int, int]:
    match = _RELEASE_RE.match(normalize_release_label(value))
    if not match:
        return (0, 0, 0, -1, -1)
    major, minor, patch, prerelease, prerelease_num = match.groups()
    rank, index = 99, 0
    if prerelease:
        rank = 0 if prerelease.lower() == "alpha" else 1
        index = int(prerelease_num or 0)
    return (int(major), int(minor), int(patch), rank, index)


def is_newer_release(candidate: str, current: str) -> bool:
    return release_sort_key(candidate) > release_sort_key(current)


def _heading_label(match: re.Match[str]) -> str:
    return str(match.group(1) or match.group(2) or "").strip()


def extract_changelog_section(changelog_text: str, release_label: str) -> str:
    target = normalize_release_label(release_label)
    result: list[str] = []
    collecting = False
    for line in str(changelog_text or "").splitlines():
        match = _CHANGELOG_HEADING_RE.match(line.strip())
        if match:
            if collecting:
                break
            collecting = normalize_release_label(_heading_label(match)) == target
        if collecting:
            result.append(line.rstrip())
    return "\n".join(result).strip()


def _extract_release_labels_from_changelog(changelog_text: str) -> list[str]:
    labels: list[str] = []
    for line in str(changelog_text or "").splitlines():
        match = _CHANGELOG_HEADING_RE.match(line.strip())
        if match:
            label = normalize_release_label(_heading_label(match))
            if label.lower() != "unreleased" and release_sort_key(label) != (0, 0, 0, -1, -1):
                labels.append(label)
    return labels


def _extract_release_labels_from_atom(feed_text: str) -> list[str]:
    labels: list[str] = []
    for match in re.finditer(r"v?\d+\.\d+\.\d+(?:-[a-z]+\.?\d+)?", str(feed_text or ""), re.IGNORECASE):
        label = normalize_release_label(match.group(0))
        if label not in labels:
            labels.append(label)
    return labels


def _tag(label: str) -> str:
    normalized = normalize_release_label(label)
    return f"v{normalized.replace('-alpha', '-alpha.')}" if normalized else ""


_tag_from_release_label = _tag


def extract_release_history(changelog_text: str, *, max_items: int = 6) -> list[dict[str, str]]:
    history: list[dict[str, str]] = []
    label = ""
    lines: list[str] = []

    def flush() -> None:
        nonlocal label, lines
        if label:
            history.append({"label": label, "tag": _tag(label), "notes": "\n".join(lines).strip()})
        label, lines = "", []

    for line in str(changelog_text or "").splitlines():
        match = _CHANGELOG_HEADING_RE.match(line.strip())
        if match:
            flush()
            candidate = normalize_release_label(_heading_label(match))
            if candidate.lower() != "unreleased" and release_sort_key(candidate) != (0, 0, 0, -1, -1):
                label, lines = candidate, [line.rstrip()]
        elif label:
            lines.append(line.rstrip())
    flush()
    return history[: max(0, int(max_items or 0))]


def _cache_path(base_dir: Path) -> Path:
    path = (base_dir / UPDATE_CHECK_CACHE).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _default_status(current_label: str) -> dict[str, Any]:
    current = normalize_release_label(current_label)
    return {
        "current_label": current, "latest_label": current, "latest_tag": "", "update_available": False,
        "checked_at": "", "next_check_at": "", "last_manual_check_at": "", "failure_count": 0,
        "source": "github-tags", "release_notes": "", "release_notes_source": GITHUB_CHANGELOG_RAW,
        "recent_releases": [], "etags": {}, "error": "", "manual_notice": "",
    }


def _load_cache(base_dir: Path) -> dict[str, Any] | None:
    path = _cache_path(base_dir)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _normalise_cache(payload: dict[str, Any] | None, current_label: str) -> dict[str, Any]:
    status = _default_status(current_label)
    status.update(payload or {})
    status["current_label"] = normalize_release_label(current_label)
    status["latest_label"] = normalize_release_label(str(status.get("latest_label") or current_label))
    status["update_available"] = is_newer_release(status["latest_label"], status["current_label"])
    status["etags"] = dict(status.get("etags") or {})
    return status


def _save_cache(base_dir: Path, payload: dict[str, Any]) -> None:
    path = _cache_path(base_dir)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _timestamp(value: object) -> float:
    try:
        return datetime.fromisoformat(str(value or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _rate_limit_deadline(exc: HTTPError, now: float, failure_count: int) -> float:
    headers = exc.headers or {}
    try:
        reset = float(str(headers.get("X-RateLimit-Reset", "") or ""))
        return max(now, reset)
    except ValueError:
        pass
    retry_after = str(headers.get("Retry-After", "") or "").strip()
    if retry_after:
        try:
            return max(now, now + float(retry_after))
        except ValueError:
            try:
                return max(now, parsedate_to_datetime(retry_after).timestamp())
            except (TypeError, ValueError):
                pass
    return now + MIN_CHECK_INTERVAL_SECONDS * (2 ** min(max(failure_count, 0), 5))


def _fetch(url: str, *, accept: str, etag: str = "", token: str = "", timeout: float = 3.0,
           now: float, failure_count: int) -> tuple[bool, str, str]:
    headers = {"User-Agent": "ARIA Update Check/1.0", "Accept": accept}
    if etag:
        headers["If-None-Match"] = etag
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = URLRequest(url, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            response_headers = getattr(response, "headers", {}) or {}
            return True, response.read().decode("utf-8"), str(response_headers.get("ETag", "") or etag)
    except HTTPError as exc:
        if exc.code == 304:
            return False, "", str((exc.headers or {}).get("ETag", "") or etag)
        if exc.code in {403, 429}:
            raise RateLimitError(
                f"GitHub rate limit ({exc.code}); next check is deferred.",
                next_allowed_at=_rate_limit_deadline(exc, now, failure_count),
            ) from exc
        raise


def refresh_update_status(base_dir: Path, *, current_label: str, github_token: str = "",
                          now: float | None = None) -> dict[str, Any]:
    current_time = time.time() if now is None else float(now)
    status = _normalise_cache(_load_cache(base_dir), current_label)
    token = str(github_token or "").strip()
    etags = dict(status.get("etags") or {})
    try:
        changed, text, etag = _fetch(
            GITHUB_TAGS_API, accept="application/vnd.github+json, application/json;q=0.9",
            etag=str(etags.get("tags") or ""), token=token, now=current_time,
            failure_count=int(status.get("failure_count") or 0),
        )
        if etag:
            etags["tags"] = etag
        if changed:
            payload = json.loads(text)
            candidates = [
                (release_sort_key(str(row.get("name") or "")), str(row.get("name") or ""), normalize_release_label(str(row.get("name") or "")))
                for row in payload if isinstance(row, dict) and release_sort_key(str(row.get("name") or "")) != (0, 0, 0, -1, -1)
            ] if isinstance(payload, list) else []
            if not candidates:
                raise ValueError("No usable GitHub tags found.")
            _, status["latest_tag"], status["latest_label"] = max(candidates, key=lambda row: row[0])

        changed, text, etag = _fetch(
            GITHUB_CHANGELOG_RAW, accept="text/plain, text/markdown;q=0.9, */*;q=0.5",
            etag=str(etags.get("changelog") or ""), token=token, now=current_time,
            failure_count=int(status.get("failure_count") or 0),
        )
        if etag:
            etags["changelog"] = etag
        if changed:
            latest = str(status.get("latest_label") or "")
            status["release_notes"] = extract_changelog_section(text, latest)
            history = extract_release_history(text, max_items=6)
            status["recent_releases"] = history[1:6] if history and history[0]["label"] == latest else history[:5]
        status.update({
            "current_label": normalize_release_label(current_label), "source": "github-tags", "etags": etags,
            "update_available": is_newer_release(str(status.get("latest_label") or ""), current_label),
            "checked_at": _iso(current_time), "error": "", "failure_count": 0, "manual_notice": "",
        })
        return status
    except Exception as exc:  # the background boundary must persist failures, never leak tokens
        failures = int(status.get("failure_count") or 0) + 1
        deadline = exc.next_allowed_at if isinstance(exc, RateLimitError) else current_time + MIN_CHECK_INTERVAL_SECONDS * (2 ** min(failures - 1, 5))
        error = str(exc).replace(token, "[REDACTED]") if token else str(exc)
        status.update({
            "current_label": normalize_release_label(current_label), "etags": etags,
            "update_available": is_newer_release(str(status.get("latest_label") or ""), current_label),
            "checked_at": _iso(current_time), "next_check_at": _iso(deadline), "failure_count": failures, "error": error,
        })
        return status


def get_update_status(base_dir: Path, *, current_label: str, ttl_seconds: int | None = None) -> dict[str, Any]:
    """Read cache-or-empty only; requests can never cross the network boundary."""
    del ttl_seconds
    return _normalise_cache(_load_cache(base_dir), current_label)


def run_update_check(base_dir: Path, *, current_label: str, interval_seconds: int = DEFAULT_CHECK_INTERVAL_SECONDS,
                     manual: bool = False, token_getter: Callable[[], str] | None = None,
                     now: float | None = None) -> dict[str, Any]:
    current_time = time.time() if now is None else float(now)
    interval = min(
        DEFAULT_CHECK_INTERVAL_SECONDS,
        max(MIN_CHECK_INTERVAL_SECONDS, int(interval_seconds or DEFAULT_CHECK_INTERVAL_SECONDS)),
    )
    lock_path = _cache_path(base_dir).with_suffix(".lock")
    with lock_path.open("a+") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            status = get_update_status(base_dir, current_label=current_label)
            status["manual_notice"] = "check_in_progress" if manual else ""
            return status
        status = get_update_status(base_dir, current_label=current_label)
        last_manual = _timestamp(status.get("last_manual_check_at"))
        if manual and last_manual and last_manual > current_time - MANUAL_CHECK_INTERVAL_SECONDS:
            status["manual_notice"] = "manual_throttled"
            return status
        if int(status.get("failure_count") or 0) > 0 and _timestamp(status.get("next_check_at")) > current_time:
            status["manual_notice"] = "rate_limited" if manual else ""
            return status
        last_checked = _timestamp(status.get("checked_at"))
        if not manual and last_checked and last_checked > current_time - interval:
            return status
        token = ""
        if token_getter:
            try:
                token = str(token_getter() or "").strip()
            except Exception:
                token = ""
        refreshed = refresh_update_status(base_dir, current_label=current_label, github_token=token, now=current_time)
        if manual:
            refreshed["last_manual_check_at"] = _iso(current_time)
        if _timestamp(refreshed.get("next_check_at")) <= current_time:
            refreshed["next_check_at"] = _iso(current_time + interval)
        _save_cache(base_dir, refreshed)
        return refreshed
