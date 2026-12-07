"""Authenticated VibeLab stage-one web surfaces."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import ast
import base64
import json
import logging
from pathlib import Path, PurePosixPath
import re
import time
from typing import Any, Callable
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from aria.modules import module_template_name
from aria.modules.platform_primitives.display_time import (
    format_display_timestamp,
    request_display_timezone,
)
from aria.modules.platform_primitives.i18n import I18NStore
from aria.modules.platform_primitives.secret_redaction import redact_text

from .service import DEFAULT_PROJECT_QUOTA_BYTES, VibeLabService
from .store import VibeLabStore
from .native_tools import project_read_binding


_AGENT_REASON_CODE = re.compile(r"^[a-z0-9_]{1,60}$")


def _readable_agent_reason(value: Any) -> str:
    """alpha1171: agent errors arrive as codes, sentences or raw Python/JSON dicts (Codex). Return one readable line."""
    text = " ".join(str(value or "").split())
    if text[:1] in "{[":
        parsed: Any = None
        try:
            parsed = json.loads(text)
        except ValueError:
            try:
                parsed = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                parsed = None
        if isinstance(parsed, dict):
            inner = parsed.get("error") if isinstance(parsed.get("error"), dict) else parsed
            message = inner.get("message") or inner.get("detail") or parsed.get("message")
            if message:
                return " ".join(str(message).split())
    return text
from .agent_runtime import AgentSessionService, ProjectStateDirty, SandboxUnavailable
from .terminal_sessions import TerminalSessionRegistry
from aria.modules.discord_alerting.alerts import send_discord_alerts


_I18N = I18NStore(Path(__file__).resolve().parents[2] / "i18n")
_TERMINALS = TerminalSessionRegistry(grace_seconds=10 * 60, max_sessions=12)
_AGENT_STALL_SECONDS = 120  # no agent output for this long: the indicator turns "quiet" (a long command is possible)
_AGENT_LINK_LOST_SECONDS = 20  # ARIA's own 1 s heartbeat is missing for this long: the stream is not attached any more
_FILE_CACHE: dict[str, tuple[float, list[str]]] = {}
logger = logging.getLogger(__name__)
_VIBELAB_ALERT_KEYS: dict[str, float] = {}


def send_vibelab_event_alert(deps: "VibeLabRouteDeps", *, event_key: str, project: str,
                             window: str, status: str, duration: int, cost: float,
                             pane_id: str) -> int:
    """Emit one compact, redacted module event through discord_alerting."""
    now = time.time()
    for key, stamp in list(_VIBELAB_ALERT_KEYS.items()):
        if now - stamp > 60: _VIBELAB_ALERT_KEYS.pop(key, None)
    if event_key in _VIBELAB_ALERT_KEYS or len(_VIBELAB_ALERT_KEYS) >= 10:
        return 0
    _VIBELAB_ALERT_KEYS[event_key] = now
    settings = deps.get_settings()
    public_url = str(getattr(getattr(settings, "aria", None), "public_url", "") or "").rstrip("/")
    link = f"{public_url}/vibelab?pane={quote_plus(pane_id)}" if public_url else f"/vibelab?pane={quote_plus(pane_id)}"
    labels = {"project": "Agent", "window": "Fenster", "status": "Status", "duration": "Dauer", "cost": "Kosten"}
    status_label = _I18N.t("de", f"vibelab.discord_status_{status}", status)
    title = _I18N.t("de", f"vibelab.discord_title_{status}", "Vibe:Lab-Ereignis · {agent}").format(agent=project)
    return send_discord_alerts(settings, category="vibelab_events", title=title, lines=[
        f"{labels.get('project', 'Agent')}: {project}", f"{labels.get('window', 'Window')}: {window}", f"{labels.get('status', 'Status')}: {status_label}",
        f"{labels.get('duration', 'Duration')}: {max(0, int(duration))} s", f"{labels.get('cost', 'Cost')}: {max(0.0, float(cost)):.2f} USD", f"Link: {link}",
    ], level="error" if status == "failed" else "info")


@dataclass(frozen=True)
class VibeLabRouteDeps:
    templates: Jinja2Templates
    store: VibeLabStore
    service: VibeLabService
    get_pipeline: Callable[[], Any]
    get_settings: Callable[[], Any]
    read_raw_config: Callable[[], dict[str, Any]]
    get_username_from_request: Callable[[Request], str]
    load_chat_history: Callable[[str], list[dict[str, Any]]]
    append_chat_history: Callable[..., list[dict[str, Any]]]
    render_assistant_html: Callable[[str], str]
    supports_vision: Callable[[str], bool] | None = None
    agent_sessions: AgentSessionService | None = None
    get_auth_session: Callable[[Any], dict[str, Any] | None] | None = None
    # Neutral port: the CURRENT user record (role, active) from the user store. The signed cookie alone must not keep a
    # demoted or deactivated admin's terminal alive (the HTTP middleware re-reads the store on every request).
    get_user_record: Callable[[str], dict[str, Any] | None] | None = None
    build_chat_quick_actions: Callable[[str], list[dict[str, str]]] | None = None
    # Neutral port to the notes service (wired in main.py): save_note(owner, title=, body=, folder=, tags=) -> {note_id,title,folder,link}.
    save_note: Callable[..., dict[str, Any]] | None = None


def _lang(request: Request) -> str:
    return str(getattr(request.state, "lang", "de") or "de").lower()


def _text(request: Request, key: str, fallback: str, **values: object) -> str:
    template = _I18N.t(_lang(request), f"vibelab.{key}", fallback)
    try:
        return template.format(**values)
    except (KeyError, ValueError):
        return template


def _role(request: Request) -> str:
    return str(getattr(request.state, "auth_role", "") or "").strip().lower()


def _require_admin(request: Request) -> None:
    if _role(request) != "admin":
        raise HTTPException(status_code=403, detail="vibelab_admin_required")


def _redirect(path: str, *, info: str = "", error: str = "") -> RedirectResponse:
    url = urlsplit(path)
    parts = list(parse_qsl(url.query, keep_blank_values=True))
    if info:
        parts.append(("info", info))
    if error:
        parts.append(("error", error))
    target = urlunsplit((url.scheme, url.netloc, url.path, urlencode(parts), url.fragment))
    return RedirectResponse(target, status_code=303)


def _safe_return_to(value: object) -> str:
    clean = str(value or "").strip()
    if not clean.startswith("/vibelab") or clean.startswith("//"):
        return ""
    parts = urlsplit(clean)
    if parts.scheme or parts.netloc:
        return ""
    return urlunsplit(("", "", parts.path, parts.query, ""))[:1800]


def _redact_prompt_preview(value: object) -> str:
    """Keep the user's task recognizable while removing credentials."""
    return redact_text(value)


def _continue_target(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    safe = dict(row)
    safe["prompt"] = _redact_prompt_preview(safe.get("prompt"))
    return safe


def _append_query(path: str, **values: str) -> str:
    parts = urlsplit(path)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({key: value for key, value in values.items() if value})
    return urlunsplit(("", "", parts.path, urlencode(query), parts.fragment))


def _template(module_name: str, fallback: str) -> str:
    return module_template_name("vibelab", module_name) or fallback


def _error_text(
    request: Request, exc: Exception, *, usage_bytes: int = 0, quota_bytes: int = 0,
) -> str:
    raw = str(exc or type(exc).__name__).strip()
    if "vibelab_agent_nothing_to_merge" in raw:
        return _text(request, "agent.error_nothing_to_merge", "Nothing to apply — the changes are already in the project folder or were discarded.")
    key, _separator, detail = raw.partition(":")
    if key == "vibelab_agent_budget_exhausted":
        spent_text, _sep, limit_text = detail.partition(":")
        if spent_text and limit_text:
            return _text(
                request, "agent.error_budget_exhausted",
                "The monthly cost budget of this coding agent is used up: {spent} of {limit} US$ spent this month (all runs of this project). It starts again on the 1st. Raise the budget or set it to 0 under Settings, Connections, Coding agent.",
                spent=spent_text, limit=limit_text,
            )
    if key == "vibelab_agent_merge_untracked":
        return _text(
            request, "agent.error_merge_untracked",
            "Could not apply: the project folder has files that Git does not track yet and that the agent also created: {files}. Move or commit them, then try again. Nothing was changed.",
            files=detail or "?",
        )
    if key == "vibelab_agent_merge_conflict":
        base = _text(request, "agent.error_merge_conflict", "Could not apply: your project folder and the agent changed the same places. Nothing was changed.")
        return f"{base} ({detail})" if detail else base
    agent_messages = {
        "vibelab_agent_project_has_open_changes": _text(request, "agent.error_project_open_changes", "The project folder has uncommitted changes. Save or commit them, then try again."),
        "vibelab_agent_session_not_found": _text(request, "agent.error_session_missing", "The run no longer exists — reload the page."),
        "vibelab_agent_turn_run_active": _text(request, "agent.error_turn_run_active", "The run is still active — stop it first, then remove the step."),
        "vibelab_agent_turn_last_visible": _text(request, "agent.error_turn_last_visible", "This is the only step of the run — archive the whole run instead."),
        "vibelab_agent_turn_not_found": _text(request, "agent.error_turn_missing", "This step no longer exists — reload the page."),
        "vibelab_delete_unmerged_confirmation_required": _text(request, "agent.error_delete_unmerged", "This run has changes that were not applied. Confirm explicitly that they may be lost."),
        "vibelab_agent_reapply_head_moved": _text(request, "agent.error_reapply_head_moved", "The project folder changed after the undo, so the changes cannot be applied again automatically."),
        "vibelab_sandbox_unavailable": _text(request, "agent.error_sandbox_unavailable", "This host cannot run the agent in the sandbox, so autonomy L3 is not started. Install bubblewrap on the host (for example `sudo apt install bubblewrap`) and test the agent again, or switch the protection off for this agent."),
        "vibelab_sandbox_invalid": _text(request, "agent.error_sandbox_invalid", "Unknown protection setting."),
        "vibelab_sandbox_path_invalid": _text(request, "agent.error_sandbox_path", "Additional writable paths must be absolute, without \"..\", and not a top-level directory."),
        "vibelab_sandbox_off_needs_confirmation": _text(request, "agent.error_sandbox_off_confirm", "Switching the protection off for autonomy L3 needs your confirmation."),
        "vibelab_handover_source_invalid": _text(request, "agent.error_handover_source", "The run to continue from was not found or does not belong to this project."),
        "vibelab_handover_uncommitted": _text(request, "agent.error_handover_uncommitted", "The previous run's work could not be saved as a commit, so a new run cannot start from it."),
        "vibelab_handover_run_not_finished": _text(request, "agent.error_handover_not_finished", "A handover can only be requested from a finished run."),
        "vibelab_handover_missing": _text(request, "agent.error_handover_missing", "This run has no handover yet."),
        "vibelab_agent_resume_thread_missing": _text(request, "agent.error_resume_thread_missing", "This run has no saved agent session, so it cannot be continued. Nothing was started. Use \"New run\" if you want a fresh one."),
        "vibelab_agent_run_active": _text(request, "agent.error_run_active", "The run is still working. Wait for it or stop it first."),
        "vibelab_agent_worktree_gone": _text(request, "agent.error_worktree_gone", "The working copy of this run no longer exists (it was cleaned up). Start a new run."),
        "vibelab_agent_snapshot_too_large": _text(request, "agent.error_snapshot_too_large", "Too many or too large new files to save automatically. Commit them or add them to .gitignore, then try again."),
        "vibelab_agent_snapshot_failed": _text(request, "agent.error_snapshot_failed", "The project state could not be saved. Nothing was started."),
        "vibelab_agent_snapshot_missing": _text(request, "agent.error_snapshot_failed", "The project state could not be saved. Nothing was started."),
        "vibelab_agent_discard_failed": _text(request, "agent.error_discard_failed", "Changes could not be discarded. Reload the run and try again."),
        "vibelab_agent_merge_failed": _text(request, "agent.error_merge_failed", "The changes could not be applied to the project folder."),
        "vibelab_agent_merge_preview_failed": _text(request, "agent.error_merge_preview_failed", "The transfer could not be prepared."),
        "vibelab_agent_undo_head_moved": _text(request, "agent.error_undo_head_moved", "The project folder has newer commits than this transfer, so it cannot be undone automatically. Nothing was changed."),
        "vibelab_agent_merge_undo_failed": _text(request, "agent.error_merge_undo_failed", "The transfer could not be undone."),
    }
    if key in agent_messages:
        return agent_messages[key]
    if key == "vibelab_upload_quota_exceeded":
        usage = _mib_label(usage_bytes, _lang(request), decimals=0)
        quota = _mib_label(quota_bytes, _lang(request), decimals=0)
        return _text(
            request, "error.vibelab_upload_quota_exceeded",
            "Agent storage is full ({usage} / {quota}) – delete old exchange files.",
            usage=usage, quota=quota,
        )
    if key == "vibelab_upload_too_large":
        return _text(
            request, "error.vibelab_upload_too_large",
            "File is too large – images must be reduced to no more than 4 MB.",
        )
    if key == "vibelab_upload_permission_denied":
        return _text(
            request, "error.vibelab_upload_permission_denied",
            "Coding host: saving failed (file exists/no permission) – check directory permissions and try again.",
        )
    if key == "vibelab_upload_remote_write_failed":
        return _text(
            request, "error.vibelab_upload_remote_write_failed",
            "Coding host: saving failed (file exists/no permission) – check the target and try again.",
        )
    if any(token in key.lower() for token in ("ssh", "remote", "connection", "timeout")):
        return _text(
            request, "error.vibelab_upload_host_unreachable",
            "Coding host is unavailable – check the connection and try again.",
        )
    message = _text(request, f"error.{key}", key.replace("vibelab_", "").replace("_", " "))
    return f"{message} ({detail[:240]})" if detail else message


def _size_label(value: object, language: str) -> str:
    size = max(0, int(value or 0))
    for unit, divisor in (("GiB", 1024**3), ("MiB", 1024**2), ("KiB", 1024)):
        if size >= divisor:
            number = f"{size / divisor:.1f}"
            if language.startswith("de"):
                number = number.replace(".", ",")
            return f"{number} {unit}"
    return f"{size} B"


def _mib_label(value: object, language: str, *, decimals: int) -> str:
    number = max(0, int(value or 0)) / (1024 * 1024)
    rendered = f"{number:,.{max(0, decimals)}f}"
    if language.startswith("de"):
        rendered = rendered.replace(",", "\u0000").replace(".", ",").replace("\u0000", ".")
    return f"{rendered} MiB"


def _upload_rows(
    request: Request, deps: VibeLabRouteDeps, owner: str, project_id: str,
) -> list[dict[str, Any]]:
    timezone_name = request_display_timezone(request, deps.get_settings())
    language = _lang(request)
    rows: list[dict[str, Any]] = []
    for source in deps.store.list_uploads(owner, project_id):
        row = dict(source)
        row["size_label"] = _size_label(row.get("size_bytes"), language)
        row["uploaded_display"] = format_display_timestamp(
            row.get("created_at"), timezone_name, language=language,
        )
        rows.append(row)
    return rows


def _history_rows(request: Request, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    labels = {
        "turn_summary": _text(request, "history.kind_turn", "Conversation"),
        "upload": _text(request, "history.kind_upload", "Upload"),
        "decision": _text(request, "history.kind_decision", "Decision"),
        "change_set": _text(request, "history.kind_change", "Change"),
    }
    fallback = _text(request, "history.kind_other", "Activity")
    return [
        dict(row, event_label=labels.get(str(row.get("event_type") or ""), fallback))
        for row in rows
    ]


def _agent_status_text(request: Request, status: object) -> str:
    clean = str(status or "")
    return {
        "done": _text(request, "agent.status_done", "Done"),
        "error": _text(request, "agent.status_error", "Error"),
        "cancelled": _text(request, "agent.status_interrupted", "Cancelled"),
        "interrupted": _text(request, "agent.status_interrupted", "Cancelled"),
        "waiting_approval": _text(request, "agent.status_waiting_approval", "Waiting for approval"),
        "running": _text(request, "agent.status_running", "Running"),
    }.get(clean, clean)


def _archived_run_rows(
    request: Request, deps: VibeLabRouteDeps, owner: str, project_id: str,
) -> list[dict[str, Any]]:
    timezone_name = request_display_timezone(request, deps.get_settings())
    return [
        dict(
            row,
            status_label=_agent_status_text(request, row.get("status")),
            updated_display=format_display_timestamp(
                row.get("updated_at"), timezone_name, language=_lang(request),
            ),
        )
        for row in deps.store.list_archived_agent_sessions(owner, project_id)
    ]


def _safe_agent_markdown(text: object, worktree: object) -> str:
    value = str(text or "")
    root = str(worktree or "").rstrip("/")
    roots = [root] if root else []
    roots.extend(match.group(0).rstrip("/") for match in re.finditer(
        r"(?:/[^\s/()]+)+/\.aria-vibelab-worktrees/[^\s/()]+", value,
    ))
    for candidate in dict.fromkeys(roots):
        if not candidate:
            continue
        pattern = re.compile(r"\[([^\]]+)\]\(" + re.escape(candidate) + r"/([^\)]+)\)")
        value = pattern.sub(lambda match: f"`{match.group(2)}`", value)
        value = value.replace(candidate + "/", "")
    return value


def _render_agent_markdown(deps: VibeLabRouteDeps, text: object, worktree: object) -> str:
    """Render Vibe:Lab agent Markdown, including protocol heading lines."""
    rendered = deps.render_assistant_html(_safe_agent_markdown(text, worktree))
    rendered = re.sub(
        r"(^|<br>)(#{1,6})\s+(.+?)(?=<br>|$)",
        lambda match: f"{match.group(1)}<h{len(match.group(2))}>{match.group(3)}</h{len(match.group(2))}>",
        rendered,
    )
    return re.sub(
        r"(<(?:table|pre)\b[^>]*>.*?</(?:table|pre)>)",
        r'<div class="vibelab-overflow">\1</div>', rendered, flags=re.I | re.S,
    )


def _timeline_command(value: object) -> str:
    command = str(value or "").strip()
    match = re.fullmatch(r"/(?:usr/)?bin/(?:ba)?sh\s+-lc\s+(['\"])(.*)\1", command, re.S)
    return match.group(2) if match else command


def _timeline_path(value: object, worktree: object) -> str:
    path, root = str(value or ""), str(worktree or "").rstrip("/")
    if root and path.startswith(root + "/"):
        return path[len(root) + 1:]
    legacy = re.match(r"^(?:/[^/]+)+/\.aria-vibelab-worktrees/[^/]+/(.+)$", path)
    return legacy.group(1) if legacy else PurePosixPath(path).name


_AGENT_WORKTREE_RE = re.compile(r"(?:/[^\s/()'\";&|]+)+/\.aria-vibelab-worktrees/[^\s/()'\";&|]+/?")
_AGENT_CD_LEAD_RE = re.compile(r"^cd\s+(?:--\s+)?(?:/[^\s/()'\";&|]+)+/\.aria-vibelab-worktrees/[^\s/()'\";&|]+/?\s*(?:&&|;)\s*")


def _clean_agent_text(value: object) -> str:
    """Remove the agent's worktree location from a command or path: the owner needs the part that matters."""
    text = _AGENT_CD_LEAD_RE.sub("", str(value or "").strip())
    return _AGENT_WORKTREE_RE.sub("", text)


def _step_label(payload: dict[str, Any]) -> dict[str, str]:
    """What a tool step does, from the structured tool call (never from the text of a prompt)."""
    kind = str(payload.get("kind") or "").lower()
    arguments = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
    command = _clean_agent_text(_timeline_command(payload.get("command")))
    if kind == "read":
        target = _clean_agent_text(arguments.get("file_path") or arguments.get("path") or command)
    elif kind == "search":
        target = str(arguments.get("pattern") or arguments.get("query") or arguments.get("path") or command)
        target = _clean_agent_text(target)
    elif kind == "tool":
        target = str(payload.get("tool") or command)
    else:
        kind, target = "shell", command
    return {"step_kind": kind, "step_target": target[:160], "display_command": command[:400]}


def _approval_display_action(action: dict[str, Any], worktree: object) -> dict[str, Any]:
    row = dict(action)
    command = row.get("command") or row.get("argv") or ""
    if isinstance(command, (list, tuple)):
        command = " ".join(str(value) for value in command)
    row["display_command"] = str(command)[:200]
    row["display_command_full"] = str(command)[:4000]
    row["display_cwd"] = _timeline_path(row.get("cwd"), worktree) if row.get("cwd") else ""
    row["display_reason"] = str(row.get("reason") or "")[:500]
    changes = [dict(value) for value in list(row.get("changes") or ()) if isinstance(value, dict)]
    primary = changes[0] if changes else {}
    path = str(
        row.get("path") or row.get("filePath") or row.get("file_path")
        or row.get("targetPath") or row.get("target_path")
        or primary.get("path") or primary.get("filePath") or ""
    )
    root = str(worktree or "").rstrip("/")
    path = _timeline_path(path, root) if path else ""
    row["display_path"] = path[:500]
    row["change_type"] = str(
        row.get("changeType") or row.get("change_type") or primary.get("kind")
        or primary.get("type") or row.get("type") or "modify"
    )[:80]
    preview = row.get("diff") or row.get("patch") or row.get("content") or primary.get("diff") or row.get("changes") or ""
    if not preview and isinstance(row.get("arguments"), dict):
        # Claude sends the real content of the change with its permission request (old/new text of an
        # edit, the whole text of a new file). The card used to drop it and show only the path.
        preview = _arguments_preview(dict(row["arguments"]), root)
    if isinstance(preview, (dict, list)):
        import json
        preview = json.dumps(preview, ensure_ascii=False, indent=2)
    row["display_preview"] = "\n".join(str(preview).splitlines()[:40])[:4000]
    if command:
        cleaned = _clean_agent_text(command)
        if root:
            cleaned = _strip_worktree_prefix(cleaned, root)
        row["display_command"] = cleaned[:200]
        row["display_command_full"] = cleaned[:4000]
    return row


def _prefixed_lines(prefix: str, text: object, limit: int = 20) -> list[str]:
    lines = str(text or "").splitlines() or [""]
    shown = [f"{prefix} {line}" for line in lines[:limit]]
    if len(lines) > limit:
        shown.append(f"{prefix} … ({len(lines) - limit} more lines)")
    return shown


def _arguments_preview(arguments: dict[str, Any], root: str) -> str:
    """Diff-style preview ('- old' / '+ new') of what a Claude edit/write tool is about to do."""
    edits = arguments.get("edits")
    if isinstance(edits, list) and edits:
        pairs = [(item.get("old_string"), item.get("new_string")) for item in edits if isinstance(item, dict)]
    elif "old_string" in arguments or "new_string" in arguments:
        pairs = [(arguments.get("old_string"), arguments.get("new_string"))]
    else:
        pairs = []
    lines: list[str] = []
    for old, new in pairs[:8]:
        if old:
            lines.extend(_prefixed_lines("-", old, 10))
        lines.extend(_prefixed_lines("+", new, 10))
    if not lines:
        body = arguments.get("content") if "content" in arguments else arguments.get("new_source")
        if body:
            lines = _prefixed_lines("+", body, 40)
    return "\n".join(lines)


def _strip_worktree_prefix(command: str, root: str) -> str:
    """Drop the leading ``cd <worktree> && `` the agent adds; the owner only needs the real command."""
    for separator in (" && ", "; "):
        lead = f"cd {root}{separator}"
        if command.startswith(lead):
            return command[len(lead):].replace(root + "/", "")
    return command.replace(root + "/", "")


def _approval_why(request: Request, action: dict[str, Any], autonomy: object) -> str:
    """Say in words why ARIA asks. Only explains the stored level and the kind of action; the decision stays in HardFloorPolicy."""
    level = str(autonomy or "L0").upper()
    kind = str(action.get("kind") or "").lower()
    if kind in {"write"}:
        key, fallback = "approval.why.write", "File changes need your approval at level {level}."
    elif kind in {"shell"}:
        key, fallback = "approval.why.shell", "Commands need your approval at level {level}."
    elif level == "L0":
        key, fallback = "approval.why.l0", "Level L0 asks before every action."
    else:
        key, fallback = "approval.why.other", "This action needs your approval at level {level}."
    text = _text(request, key, fallback, level=level)
    if level != "L3":
        text += " " + _text(request, "approval.why.hint", "You set the level per agent under Projects.")
    return text


def _agent_event_rows(
    request: Request, rows: list[dict[str, Any]], *, waiting_approval: bool = False,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    stream_rows: dict[str, dict[str, Any]] = {}
    reasoning_rows: dict[str, dict[str, Any]] = {}
    command_rows: dict[str, dict[str, Any]] = {}
    file_rows: dict[str, dict[str, Any]] = {}
    heartbeat_row: dict[str, Any] | None = None
    agent_started_row: dict[str, Any] | None = None
    current_turn = -1
    for source in rows:
        row = dict(source)
        payload = dict(row.get("payload") or {})
        if row.get("event_type") == "user_prompt":
            current_turn += 1
            # Streamed text, commands and file changes are merged by the provider's item id ONLY within one turn:
            # providers restart their counters per turn / per ARIA restart (Claude: ``claude-answer-1``), and a
            # session-wide match glued a later answer onto the first turn's answer (no answer under the new prompt).
            stream_rows.clear()
            command_rows.clear()
            file_rows.clear()
        if row.get("event_type") == "error":
            reason = str(payload.get("reason") or payload.get("error") or "agent_protocol_error")
            if reason == "worker_restart":
                payload["display_message"] = _text(
                    request, "agent.error_worker_restart",
                    "Durch Neustart von A.R.I.A. unterbrochen.",
                )
            elif reason == "app_server_inactivity_timeout":
                payload["display_message"] = _text(
                    request, "agent.error_inactivity_timeout",
                    "Codex hat seit {minutes} Min. nichts gemeldet – Lauf beendet.",
                    minutes=max(1, int(payload.get("seconds") or 0) // 60),
                )
                if payload.get("last_command"):
                    payload["display_message"] += " " + _text(
                        request, "agent.error_last_command", "Letzter Befehl: {command}",
                        command=str(payload["last_command"])[:160],
                    )
            elif reason == "app_server_total_timeout":
                payload["display_message"] = _text(
                    request, "agent.error_total_timeout",
                    "Codex-Lauf hat die maximale Dauer erreicht – Lauf beendet.",
                )
            elif reason == "app_server_timeout":
                payload["display_message"] = _text(
                    request, "agent.error_total_timeout",
                    "Codex-Lauf hat die maximale Dauer erreicht – Lauf beendet.",
                )
            elif reason == "agent_channel_closed":
                payload["display_message"] = _text(
                    request, "agent.error_channel_closed",
                    "The connection to the coding agent ended unexpectedly. Open approval requests were closed; "
                    "start the run again if needed.",
                )
            else:
                reason = _readable_agent_reason(reason)                       # alpha1171: a raw dict / long sentence is text, not a code: show it once, readable
                payload["display_message"] = _text(
                    request, f"agent.error_{reason}" if _AGENT_REASON_CODE.match(reason) else "agent.error_generic",
                    "Der Coding-Agent wurde beendet: {reason}.", reason=reason,
                )
            # The agent's own explanation (for example Claude's `result` text) used to be stored but never shown.
            detail = _readable_agent_reason(payload.get("detail"))[:600]
            shown = " ".join(str(payload["display_message"]).split())
            if detail and detail not in shown and not any(detail in part or part in detail for part in (reason,) if len(part) > 20):
                payload["display_message"] = f"{payload['display_message'].rstrip('.')}. {detail}"
        elif row.get("event_type") == "progress":
            if payload.get("message") == "file_change_details":
                continue
            if payload.get("message") == "agent_started":
                continue
            counts: dict[str, int] = {}
            key = "agent.changes_discarded" if payload.get("code") == "changes_discarded" else "agent.progress_started"
            fallback = "Changes discarded." if payload.get("code") == "changes_discarded" else "Coding agent started."
            if payload.get("message") == "worker_restart":
                key = "agent.progress_worker_restart"
                fallback = "ARIA was restarted while this run was open, so the run was ended. Use Continue to carry on."
            if payload.get("message") == "project_settings_preapprove":
                key = "agent.progress_project_settings"
                fallback = "This project brings Claude settings that pre-approve actions or run hooks ({allow} rules, {hooks} hooks). ARIA may not be asked for those actions."
                counts = {"allow": int(payload.get("allow") or 0), "hooks": int(payload.get("hooks") or 0)}
            if payload.get("message") == "commit_failed":
                key = "agent.progress_commit_failed"
                fallback = "The run finished, but its changes could not be saved as a commit in the working copy. They are still there; Show changes lists them."
            if payload.get("message") == "preflight_unavailable":
                key = "agent.progress_preflight_unavailable"
                fallback = "The project state could not be checked. If the folder has uncommitted changes, the agent will not see them."
            if payload.get("message") == "handover_start":
                key = "agent.progress_handover_start"
                fallback = "This run started from the finished work of the previous run, with a fresh conversation."
            if payload.get("message") == "preflight_snapshot":
                key = "agent.progress_preflight_snapshot"
                fallback = "The agent started from a saved copy of your uncommitted changes ({tracked} changed, {untracked} new files)."
                counts = {"tracked": int(payload.get("tracked") or 0), "untracked": int(payload.get("untracked") or 0)}
            if payload.get("message") == "merge_applied":
                key = "agent.progress_merge_applied"
                fallback = "Applied to the project folder (local merge, not pushed): {hash}. Undo is available on the run."
                counts = {"hash": str(payload.get("hash") or "")[:8]}
            if payload.get("message") == "merge_undone":
                key = "agent.progress_merge_undone"
                fallback = "The application to the project folder was undone (revert commit {hash})."
                counts = {"hash": str(payload.get("hash") or "")[:8]}
            if payload.get("message") == "project_state_saved":
                key = "agent.progress_project_state_saved"
                fallback = "Project folder state saved as a local commit {hash} ({files} files), so the run could be applied. Nothing was pushed."
                counts = {"hash": str(payload.get("hash") or "")[:8], "files": int(payload.get("files") or 0)}
            payload["display_message"] = _text(request, key, fallback, **counts)
            if payload.get("message") == "agent_started" and agent_started_row is not None:
                agent_started_row["event_id"] = row.get("event_id")
                continue
        elif row.get("event_type") == "heartbeat":
            if waiting_approval:
                continue
            silent_seconds = int(payload.get("silent_seconds") or 0)
            if silent_seconds < 30:
                continue
            payload["display_message"] = _text(
                request, "agent.no_response_seconds",
                "No response for {seconds} s.", seconds=silent_seconds,
            )
            if heartbeat_row is not None:
                heartbeat_row["payload"] = payload
                heartbeat_row["event_id"] = row.get("event_id")
                continue
        elif row.get("event_type") == "assistant_delta":
            if heartbeat_row is not None:
                try:
                    result.remove(heartbeat_row)
                except ValueError:
                    pass
                heartbeat_row = None
            stream_id = f"{payload.get('item_id') or 'agent-message'}@{max(0, current_turn)}"
            payload["stream_item_id"] = stream_id
            previous = stream_rows.get(stream_id)
            if previous is not None:
                previous_payload = dict(previous["payload"])
                previous_payload["text"] = str(previous_payload.get("text") or "") + str(payload.get("text") or "")
                previous["payload"] = previous_payload
                # Keep the most recent event id.  The browser uses the stable
                # stream id to update one growing bubble rather than appending
                # a bubble for every protocol delta.
                previous["event_id"] = row.get("event_id")
                continue
        elif row.get("event_type") in {
            "reasoning_summary", "reasoning_summary_delta", "reasoning_summary_part",
        }:
            item_id = f"turn-reasoning-{max(0, current_turn)}"
            if "parts" not in payload:
                payload["parts"] = [str(payload.get("text") or "")]
            previous = reasoning_rows.get(item_id)
            if previous is not None:
                old_payload = dict(previous.get("payload") or {})
                old_parts = list(old_payload.get("parts") or ())
                old_payload["parts"] = old_parts + [part for part in list(payload.get("parts") or ()) if part not in old_parts]
                old_payload["item_id"] = item_id
                old_payload["reasoning_last_at"] = float(row.get("created_at") or 0)
                previous["payload"] = old_payload
                previous["event_id"] = row.get("event_id")
                previous["event_type"] = "reasoning_summary"
                continue
            row["event_type"] = "reasoning_summary"
        elif row.get("event_type") in {"command_execution", "file_change"}:
            item_id = str(payload.get("item_id") or row.get("event_id") or "")
            if row.get("event_type") == "command_execution":
                payload.update(_step_label(payload))
            target = command_rows if row.get("event_type") == "command_execution" else file_rows
            previous = target.get(item_id)
            if previous is not None:
                previous["payload"] = payload
                previous["event_id"] = row.get("event_id")
                continue
            if row.get("event_type") == "command_execution" and not payload.get("duration_ms") and not payload.get("completed"):
                payload["command_running_seconds"] = max(0, int(time.time() - float(row.get("created_at") or time.time())))
        row["payload"] = payload
        result.append(row)
        if row.get("event_type") == "assistant_delta":
            stream_rows[str(payload.get("stream_item_id") or "agent-message")] = row
        elif row.get("event_type") == "reasoning_summary":
            payload["item_id"] = item_id
            reasoning_rows[item_id] = row
        elif row.get("event_type") == "command_execution":
            command_rows[str(payload.get("item_id") or row.get("event_id") or "")] = row
        elif row.get("event_type") == "file_change":
            file_rows[str(payload.get("item_id") or row.get("event_id") or "")] = row
        elif row.get("event_type") == "heartbeat":
            heartbeat_row = row
        elif row.get("event_type") == "progress" and payload.get("message") == "agent_started":
            agent_started_row = row
    # A resumed session contains several turns.  Keep reasoning summaries and
    # durations scoped to the prompt that started their turn instead of using
    # the session wall clock (which includes idle time between resumes).
    turn = -1
    turn_started: dict[int, float] = {}
    turn_finished: dict[int, float] = {}
    reasoning_started: dict[int, float] = {}
    reasoning_finished: dict[int, float] = {}
    for row in result:
        event_type = str(row.get("event_type") or "")
        stamp = float(row.get("created_at") or 0)
        if event_type == "user_prompt":
            turn += 1
            turn_started[turn] = stamp
        row["turn_index"] = max(0, turn)
        if event_type == "reasoning_summary":
            payload = dict(row.get("payload") or {})
            payload["item_id"] = f"turn-reasoning-{max(0, turn)}"
            reasoning_started.setdefault(max(0, turn), stamp)
            reasoning_finished[max(0, turn)] = float(payload.pop("reasoning_last_at", stamp) or stamp)
            row["payload"] = payload
        if event_type in {"completed", "error"} or (
            event_type == "assistant_delta"
            and str((row.get("payload") or {}).get("phase") or "") == "final_answer"
        ):
            turn_finished[max(0, turn)] = stamp
    now = max((float(row.get("created_at") or 0) for row in result), default=0)
    for row in result:
        index = int(row.get("turn_index") or 0)
        if row.get("event_type") == "reasoning_summary":
            row["payload"]["duration_seconds"] = max(
                0, int(round(reasoning_finished.get(index, now) - reasoning_started.get(index, now)))
            )
    for row in result:
        index = int(row.get("turn_index") or 0)
        started = turn_started.get(index, now)
        row["active_seconds"] = int(round(max(0.0, turn_finished.get(index, now) - started)))
    return result


def _agent_active_seconds(events: list[dict[str, Any]]) -> int:
    return max((int(row.get("active_seconds") or 0) for row in events), default=0)


def _agent_transcript(
    request: Request, events: list[dict[str, Any]], approvals: list[dict[str, Any]], *,
    terminal: bool, waiting_approval: bool = False,
) -> list[dict[str, Any]]:
    event_rows = _agent_event_rows(request, events, waiting_approval=waiting_approval)
    if terminal:
        event_rows = [row for row in event_rows if row.get("event_type") != "heartbeat"]
    rows = [dict(kind="event", created_at=float(row.get("created_at") or 0), row=row) for row in event_rows]
    rows.extend(
        dict(kind="approval", created_at=float(row.get("created_at") or 0), row=row)
        for row in approvals
    )
    return sorted(rows, key=lambda item: (item["created_at"], 0 if item["kind"] == "event" else 1))


def _handover_hint_cost(deps_store: Any, session: dict[str, Any]) -> float:
    """Cost of the last turn when it reached the agent's "suggest a fresh run" threshold, else 0 (also 0 when the hint is off)."""
    if str(session.get("status") or "") != "done" or session.get("archived_at") is not None:
        return 0.0
    agent = deps_store.get_coding_agent(str(session.get("agent_ref") or "")) or {}
    threshold = float(agent.get("handover_hint_usd") if agent.get("handover_hint_usd") is not None else 1.0)
    turn_cost = float(dict(session.get("diagnostic") or {}).get("turn_cost_usd") or 0.0)
    return round(turn_cost, 2) if threshold > 0 and turn_cost >= threshold else 0.0


def _running_command(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The command the agent is running RIGHT NOW: the newest meaningful event of the current turn.

    An older command of an earlier turn, or one the agent has moved on from, is never "running" (a continued
    run used to show a command from hours before as still running).
    """
    last_prompt = max((i for i, event in enumerate(events) if event.get("event_type") == "user_prompt"), default=-1)
    meaningful = [event for event in events[last_prompt + 1:] if event.get("event_type") not in {"heartbeat", "progress"}]
    if not meaningful:
        return None
    last = meaningful[-1]
    payload = dict(last.get("payload") or {})
    if last.get("event_type") == "command_execution" and "command_running_seconds" in payload:
        return payload
    return None


def _agent_turns(transcript: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group the authoritative event stream into chronological UI/export turns."""
    turns: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for item in transcript:
        row = item.get("row") or {}
        event_type = str(row.get("event_type") or "") if item.get("kind") == "event" else "approval"
        if event_type == "user_prompt" or current is None:
            current = {"index": len(turns), "prompt": None, "items": [], "timeline_items": [],
                       "commentary": [], "answers": [], "progress": [], "commands": 0,
                       "files": set(), "duration_seconds": 0}
            turns.append(current)
        if event_type == "user_prompt":
            current["prompt"] = row
            current["hidden"] = bool((row.get("payload") or {}).get("hidden"))
        elif event_type in {"reasoning_summary", "command_execution", "file_change"} or item.get("kind") == "approval":
            current["timeline_items"].append(item)
            if event_type == "command_execution":
                current["commands"] += 1
            elif event_type == "file_change":
                current["files"].update(str(change.get("path") or "") for change in list((row.get("payload") or {}).get("changes") or ()))
        elif event_type == "assistant_delta":
            phase = str((row.get("payload") or {}).get("phase") or "")
            (current["answers"] if phase == "final_answer" else current["commentary"]).append(row)
        elif event_type in {"heartbeat", "error", "progress"}:
            current["progress"].append(row)
        current["items"].append(item)
        current["duration_seconds"] = int(row.get("active_seconds") or current["duration_seconds"] or 0)
    for turn in turns:
        turn["files"] = len({path for path in turn["files"] if path})
    # A turn the owner removed from the view stays stored (merge counters, provider thread).
    return [turn for turn in turns if not turn.get("hidden")]


def _ssh_profile_rows(settings: Any) -> list[dict[str, str]]:
    profiles = getattr(getattr(settings, "connections", None), "ssh", {}) or {}
    rows: list[dict[str, str]] = []
    for ref, profile in sorted(profiles.items()):
        title = str(getattr(profile, "title", "") or ref)
        host = str(getattr(profile, "host", "") or "")
        rows.append({
            "ref": str(ref), "title": title, "host": host,
            "display_label": f"{title} · {host}" if host else title,
        })
    return rows


def _resolve_window_project(
    store: VibeLabStore, *, owner_id: str, workspace_id: str, pane_id: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Resolve the pane in its page layout and its bound project separately."""
    workspace = store.get_workspace(owner_id, workspace_id)
    layout = store.get_layout(owner_id, workspace_id) if workspace else None
    pane = next(
        (dict(row) for row in (layout or {}).get("panes", ()) if str(row.get("pane_id")) == pane_id),
        None,
    )
    if workspace is None or pane is None:
        raise ValueError("vibelab_window_not_found")
    bound_id = str(pane.get("bound_project_id") or "")
    bound = store.get_project(owner_id, bound_id)
    if bound is None:
        raise ValueError("vibelab_window_project_not_found")
    return dict(workspace), pane, dict(bound)


def _ssh_host(settings: Any, ref: object) -> str:
    clean_ref = str(ref or "").strip()
    return next(
        (row["host"] for row in _ssh_profile_rows(settings) if row["ref"] == clean_ref and row["host"]),
        clean_ref,
    )


def _coding_agent_rows(store: VibeLabStore, settings: Any) -> list[dict[str, Any]]:
    ssh_by_ref = {row["ref"]: row for row in _ssh_profile_rows(settings)}
    rows: list[dict[str, Any]] = []
    for source in store.list_coding_agents():
        row = dict(source)
        ssh = ssh_by_ref.get(str(row.get("ssh_ref") or ""), {})
        agent_name = "Claude Code" if row.get("agent_type") == "claude" else "Codex"
        target = str(ssh.get("host") or row.get("ssh_ref") or "")
        row["ssh_host"] = target
        row["display_label"] = f"{row['ref']} · {agent_name} · {target}"
        row["short_label"] = str(row["ref"])  # one host per project: the host never disambiguates and was cut off on phones
        primary = dict((row.get("quota_snapshot") or {}).get("primary") or {})
        if row.get("agent_type") == "codex" and primary:
            row["quota_label"] = f"Codex\u00a0{int(round(float(primary.get('usedPercent') or 0)))}\u00a0%\u00a0der\u00a0Woche"
            row["display_label"] += f" · {row['quota_label']}"
        rows.append(row)
    return rows


def _llm_profile_rows(raw: dict[str, Any]) -> list[dict[str, str]]:
    profiles = raw.get("profiles", {}) if isinstance(raw, dict) else {}
    llm = profiles.get("llm", {}) if isinstance(profiles, dict) else {}
    rows: list[dict[str, str]] = []
    if not isinstance(llm, dict):
        return rows
    for ref, payload in sorted(llm.items()):
        model = str(payload.get("model") or "") if isinstance(payload, dict) else ""
        rows.append({"ref": str(ref), "model": model, "display_label": f"{ref} · {model}" if model else str(ref)})
    return rows


def _project_field_error(exc: Exception) -> str:
    reason = str(exc or "")
    if "project_name" in reason:
        return "name"
    if any(value in reason for value in ("workspace", "remote", "ssh_unreachable")):
        return "project_folder"
    if "project_folder" in reason or "repository" in reason:
        return "project_folder"
    if "coding_agent" in reason or "ssh_connection" in reason:
        return "coding_agent_ref"
    if "quota" in reason:
        return "quota_mib"
    return "form"


def _coding_agent_field_error(exc: Exception) -> str:
    reason = str(exc or "")
    if "ssh" in reason or "remote" in reason:
        return "ssh_ref"
    if "folder" in reason or "workspace" in reason:
        return "form"
    if "binary" in reason:
        return "binary_path"
    if "budget" in reason:
        return "budget_usd"
    return "form"


def _agent_quota_rows(store: Any, owner: str) -> list[dict[str, Any]]:
    """Remaining-quota facts for the agents this user works with (newest snapshot per agent type).

    The snapshot is what the agent's own service last reported after a run (Codex: ``account/rateLimits/updated``); nothing is
    estimated here. Agents without a snapshot simply do not appear (Claude fills it from Claude Code's ``rate_limit_event``).
    """
    refs: set[str] = set()
    for project in store.list_projects(owner):
        if project.get("coding_agent_ref"):
            refs.add(str(project["coding_agent_ref"]))
        for attached in store.list_project_agents(str(project.get("project_id") or "")):
            if attached.get("coding_agent_ref"):
                refs.add(str(attached["coding_agent_ref"]))
    newest: dict[str, dict[str, Any]] = {}
    for agent in store.list_coding_agents():
        snapshot = agent.get("quota_snapshot") or {}
        primary = snapshot.get("primary") or {}
        if str(agent.get("ref")) not in refs or not primary or not snapshot.get("capturedAt"):
            continue
        row = {
            "ref": str(agent["ref"]), "agent_type": str(agent.get("agent_type") or ""),
            "used_percent": round(float(primary.get("usedPercent") or 0), 1),
            "window_mins": int(primary.get("windowDurationMins") or 0), "resets_at": int(primary.get("resetsAt") or 0),
            "captured_at": float(snapshot.get("capturedAt") or 0), "plan": str(snapshot.get("planType") or ""),
        }
        secondary = snapshot.get("secondary") or {}
        if secondary:
            row["week_used_percent"] = round(float(secondary.get("usedPercent") or 0), 1)
            row["week_resets_at"] = int(secondary.get("resetsAt") or 0)
        kind = row["agent_type"]
        if kind not in newest or row["captured_at"] > newest[kind]["captured_at"]:
            newest[kind] = row
    return sorted(newest.values(), key=lambda row: row["agent_type"])


def _run_activity(row: dict[str, Any], now: float) -> dict[str, Any]:
    """Describe one live run for the global indicators from stored server state only.

    ``link_age_seconds``: how long ARIA's own once-a-second heartbeat has been missing (the SSH stream is
    not attached any more when it grows). ``silent_seconds``: how long the agent itself produced no output,
    taken from the last heartbeat's protocol silence plus the time since that heartbeat.
    """
    started = float(row.get("turn_started_at") or row.get("created_at") or 0)
    last_event = float(row.get("last_event_at") or 0) or started
    beat_at = float(row.get("heartbeat_at") or 0)
    beat_silent = row.get("heartbeat_silent_seconds")
    if beat_silent is not None and beat_at:
        silent = float(beat_silent) + max(0.0, now - beat_at)
    else:
        silent = max(0.0, now - last_event)
    status = str(row.get("status") or "")
    link_age = max(0.0, now - last_event)
    if status == "waiting_approval":
        state = "waiting"  # waiting for the owner: silence is expected and never an alarm
    elif link_age >= _AGENT_LINK_LOST_SECONDS:
        state = "link_lost"
    elif silent >= _AGENT_STALL_SECONDS:
        state = "quiet"
    else:
        state = "running"
    return {
        "session_id": row["session_id"], "pane_id": row["pane_id"], "project_id": row["project_id"],
        "project_name": row["project_name"], "agent_type": row["agent_type"], "status": status, "state": state,
        "started_at": started, "silent_seconds": int(silent), "link_age_seconds": int(link_age),
        "autonomy": str(row.get("autonomy") or ""),
        "activity": _run_current_step(str(row.get("last_event_type") or ""), dict(row.get("last_event_payload") or {})),
    }


def _run_current_step(event_type: str, payload: dict[str, Any]) -> dict[str, str]:
    """The step the agent is in right now, as structured data (the browser words it in the owner's language)."""
    if event_type == "command_execution":
        label = _step_label(payload)
        return {"kind": label["step_kind"], "target": label["step_target"]}
    if event_type == "file_change":
        changes = [item for item in list(payload.get("changes") or ()) if isinstance(item, dict)]
        path = str((changes[0] if changes else {}).get("path") or "")
        return {"kind": "write", "target": _clean_agent_text(path)[:160]}
    if event_type == "activity" and payload.get("kind") == "thinking":
        return {"kind": "thinking", "target": ""}
    if event_type == "assistant_delta":
        return {"kind": "text", "target": ""}
    if event_type == "approval_response":
        return {"kind": "continue", "target": ""}
    return {"kind": "", "target": ""}


def register_vibelab_routes(app: FastAPI, deps: VibeLabRouteDeps) -> None:
    @app.get("/vibelab/attention")
    async def vibelab_attention(request: Request) -> JSONResponse:
        owner = deps.get_username_from_request(request)
        now = time.time()
        runs = [_run_activity(row, now) for row in deps.store.list_active_runs(owner)]
        # ``items`` stays the approval list the head band already consumes; ``runs`` feeds the activity
        # indicators from the same server truth. ``now`` lets the browser ignore its own clock offset.
        return JSONResponse({
            "items": deps.store.list_waiting_approvals(owner), "runs": runs, "now": now,
            "quotas": _agent_quota_rows(deps.store, owner),
            "stall_after_seconds": _AGENT_STALL_SECONDS, "link_lost_after_seconds": _AGENT_LINK_LOST_SECONDS,
        })

    @app.get("/vibelab/layout/revision")
    async def vibelab_layout_revision(request: Request, workspace: str = "") -> JSONResponse:
        """Light check for open pages: another device may have changed the layout (pane ids change with it)."""
        owner = deps.get_username_from_request(request)
        try:
            layout = deps.store.get_layout(owner, workspace)
        except Exception:
            return JSONResponse({"ok": False}, status_code=404)
        return JSONResponse({
            "ok": True, "revision": int(layout["revision"]),
            "pane_order": [str(row["pane_id"]) for row in layout["panes"]],
        })

    @app.middleware("http")
    async def log_vibelab_render_failures(request: Request, call_next: Callable[..., Any]) -> Response:
        try:
            return await call_next(request)
        except Exception:
            path = request.url.path
            if path == "/vibelab" or (path.startswith("/vibelab/agent/") and path.endswith("/status")):
                session_id = path.split("/")[3] if path.startswith("/vibelab/agent/") else "workspace"
                logger.exception("Unhandled Vibe:Lab render failure session_id=%s", session_id)
            raise

    def project_form_context(
        request: Request, *, project: dict[str, Any] | None,
        form_values: dict[str, Any] | None = None,
        field_errors: dict[str, str] | None = None,
        info: str = "", error: str = "", preselected_agent: str = "",
        folder_preview: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        settings = deps.get_settings()
        cfg = getattr(settings, "vibelab", None)
        owner = deps.get_username_from_request(request)
        if project is not None:
            _agent_labels = {row["ref"]: row for row in _coding_agent_rows(deps.store, settings)}
            project["agents"] = [
                dict(
                    attached,
                    display_label=(
                        (_agent_labels.get(str(attached.get("coding_agent_ref") or "")) or {}).get("display_label")
                        or str(attached.get("coding_agent_ref") or "")
                    ),
                    capability_snapshot=dict(
                        (_agent_labels.get(str(attached.get("coding_agent_ref") or "")) or {}).get("capability_snapshot") or {}
                    ),
                    type_label="Claude Code" if str(attached.get("agent_type") or "") == "claude" else "Codex",
                    ssh_host=str((_agent_labels.get(str(attached.get("coding_agent_ref") or "")) or {}).get("ssh_host") or ""),
                    quota_label=str((_agent_labels.get(str(attached.get("coding_agent_ref") or "")) or {}).get("quota_label") or ""),
                )
                for attached in (project.get("agents") or [])
            ]
        values = dict(project or {})
        values.update(form_values or {})
        if preselected_agent and not values.get("coding_agent_ref"):
            values["coding_agent_ref"] = preselected_agent
        return {
            "title": (
                str(project["name"]) if project
                else _text(request, "project_new.title", "Create Vibe:Lab agent")
            ),
            "project": project,
            "ssh_display": (
                next((r["display_label"] for r in _ssh_profile_rows(settings) if r["ref"] == str(project.get("ssh_ref") or "")), "")
                or str(project.get("ssh_ref") or "")
            ) if project else "",
            "form_values": values,
            "field_errors": field_errors or {},
            "is_admin": _role(request) == "admin",
            "coding_agents": (
                _coding_agent_rows(deps.store, settings) if _role(request) == "admin" else []
            ),
            "llm_profiles": _llm_profile_rows(deps.read_raw_config()),
            "default_quota_bytes": int(
                getattr(cfg, "default_project_quota_bytes", DEFAULT_PROJECT_QUOTA_BYTES)
            ),
            "username": owner,
            "info": info,
            "error": error,
            "folder_preview": folder_preview,
            "uploads": _upload_rows(request, deps, owner, str(project["project_id"])) if project else [],
            "history": _history_rows(
                request, deps.store.list_dev_events(owner, str(project["project_id"]))
            ) if project else [],
            "archived_runs": _archived_run_rows(
                request, deps, owner, str(project["project_id"])
            ) if project else [],
        }

    def coding_agent_form_context(
        request: Request, *, agent: dict[str, Any] | None,
        form_values: dict[str, Any] | None = None,
        field_errors: dict[str, str] | None = None,
        info: str = "", error: str = "", return_to: str = "",
    ) -> dict[str, Any]:
        values = dict(agent or {})
        values.update(form_values or {})
        return {
            "title": (
                str(agent["ref"]) if agent
                else _text(request, "agents.new", "Create Coding-Agent connection")
            ),
            "agent": agent,
            "form_values": values,
            "field_errors": field_errors or {},
            "ssh_profiles": _ssh_profile_rows(deps.get_settings()),
            "info": info,
            "error": error,
            "return_to": _safe_return_to(return_to),
            "username": deps.get_username_from_request(request),
        }

    @app.get("/vibelab/agents/{agent_ref}/models")
    async def vibelab_agent_models(request: Request, agent_ref: str, refresh: int = 0) -> JSONResponse:
        _require_admin(request)
        agent = deps.store.get_coding_agent(agent_ref)
        if agent is None:
            return JSONResponse({"models": [], "error": "Coding-Agent nicht gefunden"}, status_code=404)
        if not refresh:
            cached = deps.store.get_agent_models(agent_ref, max_age_seconds=86400)
            if cached is not None:
                return JSONResponse({"models": cached, "cached": True})
        try:
            if deps.agent_sessions is None:
                raise RuntimeError("agent runtime unavailable")
            adapter = deps.agent_sessions.adapter_factory(str(agent.get("agent_type") or ""), agent)
            discover = getattr(adapter.transport, "discover_models", None)
            if not callable(discover):
                raise RuntimeError("model list unavailable")
            models = await discover()
            projected = [{
                "id": str(row.get("id") or row.get("model") or ""),
                "model": str(row.get("model") or row.get("id") or ""),
                "displayName": str(row.get("displayName") or row.get("model") or row.get("id") or ""),
                "isDefault": bool(row.get("isDefault")),
                "defaultReasoningEffort": str(row.get("defaultReasoningEffort") or ""),
                "supportedReasoningEfforts": [
                    str(item.get("reasoningEffort") or "") if isinstance(item, dict) else str(item)
                    for item in list(row.get("supportedReasoningEfforts") or ())
                    if (item.get("reasoningEffort") if isinstance(item, dict) else item)
                ],
                "inputModalities": [str(value) for value in list(row.get("inputModalities") or ())],
            } for row in models]
            deps.store.save_agent_models(agent_ref, projected)
            return JSONResponse({"models": projected, "cached": False})
        except Exception as exc:
            logger.warning("Vibe:Lab model discovery failed agent=%s: %s", agent_ref, exc)
            return JSONResponse({"models": [], "error": str(exc)[:160]})

    @app.get("/vibelab/projects", response_class=HTMLResponse)
    async def vibelab_projects(
        request: Request, info: str = "", error: str = "", cleanup_preview: str = "",
    ) -> HTMLResponse:
        owner = deps.get_username_from_request(request)
        projects: list[dict[str, Any]] = []
        settings = deps.get_settings()
        agents = {row["ref"]: row for row in _coding_agent_rows(deps.store, settings)}
        for source in deps.store.list_projects(owner):
            row = dict(source)
            row["agent"] = agents.get(str(row.get("coding_agent_ref") or ""))
            row["agents"] = [
                dict(
                    attached,
                    display_label=(
                        (agents.get(str(attached.get("coding_agent_ref") or "")) or {}).get("display_label")
                        or str(attached.get("coding_agent_ref") or "")
                    ),
                )
                for attached in (source.get("agents") or [])
            ]
            row["upload_usage"] = deps.store.upload_usage(owner, str(row["project_id"]))
            row["upload_usage_label"] = _mib_label(row["upload_usage"], _lang(request), decimals=1)
            row["quota_label"] = _mib_label(row.get("quota_bytes"), _lang(request), decimals=0)
            events = deps.store.list_dev_events(owner, str(row["project_id"]), limit=1)
            row["last_activity"] = events[0].get("created_at") if events else row.get("updated_at")
            row["worktree_count"] = 0
            row["worktree_size"] = 0
            row["worktree_size_label"] = _mib_label(0, _lang(request), decimals=1)
            agent = row.get("agent") or {}
            inspector = getattr(deps.service.remote, "worktree_inventory", None)
            if callable(inspector) and row.get("coding_agent_ref") and row.get("project_folder"):
                try:
                    project_path = str(row["project_folder"])
                    slug = str(row.get("project_slug") or "project")
                    recorded = deps.store.project_agent_worktrees(owner, str(row["project_id"]))
                    inventory = await inspector(
                        ssh_ref=str(agent["ssh_ref"]), project_path=project_path,
                        project_slug=slug, recorded_worktrees=recorded,
                    )
                    row["worktree_count"] = int(inventory.get("count", 0) or 0)
                    row["worktree_size"] = int(inventory.get("size", 0) or 0)
                    row["worktree_size_label"] = _mib_label(row["worktree_size"], _lang(request), decimals=1)
                    row["worktree_free_bytes"] = int(inventory.get("free", 0) or 0)
                    row["worktree_rows"] = list(inventory.get("rows") or ())
                    row["worktree_cleanup_rows"] = [
                        item for item in row["worktree_rows"]
                        if not bool(item.get("changed")) and bool(item.get("merged"))
                    ]
                except Exception:
                    row["worktree_inventory_error"] = True
            projects.append(row)
        return deps.templates.TemplateResponse(
            request=request, name=_template("vibelab_projects.html", "vibelab_projects.html"),
            context={
                "title": _text(request, "projects.title", "Connections & Agents"),
                "projects": projects, "info": info, "error": error,
                "is_admin": _role(request) == "admin", "username": owner,
                "cleanup_preview": cleanup_preview,
            },
        )

    @app.post("/vibelab/projects/{project_id}/worktrees/cleanup")
    async def vibelab_project_worktree_cleanup(
        request: Request, project_id: str, confirmation: str = Form(""),
    ) -> RedirectResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        project = deps.store.get_project(owner, project_id)
        if project is None:
            return _redirect("/vibelab/projects", error=_text(request, "project_missing", "Agent not found"))
        if confirmation != str(project["name"]):
            return RedirectResponse(
                url=f"/vibelab/projects?cleanup_preview={quote_plus(project_id)}&error={quote_plus(_text(request, 'worktrees.confirm', 'Type the agent name to confirm.'))}",
                status_code=303,
            )
        agent = deps.store.get_coding_agent(str(project.get("coding_agent_ref") or "")) or {}
        project_path = str(project.get("project_folder") or "")
        if not project_path:
            return _redirect("/vibelab/projects", error=_text(request, "worktrees.unavailable", "Worktree cleanup is unavailable."))
        slug = str(project.get("project_slug") or "project")
        recorded = deps.store.project_agent_worktrees(owner, project_id)
        inventory = await deps.service.remote.worktree_inventory(
            ssh_ref=str(agent["ssh_ref"]), project_path=project_path, project_slug=slug,
            recorded_worktrees=recorded,
        )
        paths = tuple(
            str(item.get("path") or "") for item in list(inventory.get("rows") or ())
            if not bool(item.get("changed")) and bool(item.get("merged")) and item.get("path")
        )
        result = await deps.service.remote.cleanup_agent_worktrees(
            ssh_ref=str(agent["ssh_ref"]), project_path=project_path, paths=paths,
        )
        removed = len(list(result.get("removed") or ()))
        return _redirect(
            "/vibelab/projects",
            info=_text(request, "worktrees.cleaned", "Removed {count} clean worktrees.", count=removed),
        )

    @app.post("/vibelab/projects/{project_id}/agents/attach")
    async def vibelab_project_agent_attach(
        request: Request, project_id: str, coding_agent_ref: str = Form(...),
    ) -> RedirectResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        try:
            deps.store.add_project_agent(
                owner_id=owner, project_id=project_id, coding_agent_ref=coding_agent_ref,
            )
        except Exception as exc:
            return _redirect(f"/vibelab/projects/{quote_plus(project_id)}", error=_error_text(request, exc))
        return _redirect(
            f"/vibelab/projects/{quote_plus(project_id)}",
            info=_text(request, "agents.attached_ok", "Coding agent attached."),
        )

    @app.post("/vibelab/projects/{project_id}/agents/detach")
    async def vibelab_project_agent_detach(
        request: Request, project_id: str, coding_agent_ref: str = Form(...),
    ) -> RedirectResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        project = deps.store.get_project(owner, project_id)
        if project is None:
            return _redirect("/vibelab/projects", error=_text(request, "project_missing", "Agent not found"))
        if str(project.get("coding_agent_ref") or "") == str(coding_agent_ref or ""):
            return _redirect(
                f"/vibelab/projects/{quote_plus(project_id)}",
                error=_text(request, "agents.detach_primary", "Change the default agent before detaching it."),
            )
        try:
            deps.store.remove_project_agent(
                owner_id=owner, project_id=project_id, coding_agent_ref=coding_agent_ref,
            )
        except Exception as exc:
            return _redirect(f"/vibelab/projects/{quote_plus(project_id)}", error=_error_text(request, exc))
        return _redirect(
            f"/vibelab/projects/{quote_plus(project_id)}",
            info=_text(request, "agents.detached_ok", "Coding agent detached."),
        )

    @app.post("/vibelab/projects/{project_id}/agents/settings")
    async def vibelab_project_agent_settings(
        request: Request, project_id: str, coding_agent_ref: str = Form(...),
        autonomy: str = Form("L0"), default_model: str = Form(""), default_effort: str = Form(""),
        sandbox: str = Form(""), sandbox_extra_rw: str = Form(""), confirm_sandbox_off: str = Form(""),
    ) -> RedirectResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        try:
            deps.store.update_project_agent(
                owner_id=owner, project_id=project_id, coding_agent_ref=coding_agent_ref,
                autonomy=autonomy, default_model=default_model, default_effort=default_effort,
                sandbox=sandbox or None, sandbox_extra_rw=sandbox_extra_rw if sandbox else None,
                confirm_sandbox_off=bool(confirm_sandbox_off),
            )
        except Exception as exc:
            return _redirect(f"/vibelab/projects/{quote_plus(project_id)}", error=_error_text(request, exc))
        return _redirect(
            f"/vibelab/projects/{quote_plus(project_id)}",
            info=_text(request, "agents.settings_ok", "Agent settings saved."),
        )

    @app.post("/vibelab/projects/{project_id}/agents/sandbox-off")
    async def vibelab_project_agent_sandbox_off(
        request: Request, project_id: str, coding_agent_ref: str = Form(...),
    ) -> JSONResponse:
        """The owner's one-click answer to "this host cannot sandbox": switch the attached agent's L3 protection off (confirmed by the click).
        Everything else of the agent's settings stays as it is."""
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        try:
            current = deps.store.get_project_agent(project_id, coding_agent_ref)
            if not current:
                raise ValueError("vibelab_coding_agent_not_found")
            deps.store.update_project_agent(
                owner_id=owner, project_id=project_id, coding_agent_ref=coding_agent_ref,
                autonomy=str(current.get("autonomy") or "L0"), default_model=str(current.get("default_model") or ""),
                default_effort=str(current.get("default_effort") or ""), sandbox="off", confirm_sandbox_off=True,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, "sandbox": "off"})

    @app.post("/vibelab/projects/{project_id}/agents/add")
    async def vibelab_project_agent_add(
        request: Request, project_id: str, agent_type: str = Form("codex"),
        binary_path: str = Form(""),
    ) -> RedirectResponse:
        """Add a coding agent straight onto the project's host: create (or reuse) the agent
        definition `<ssh>-<type>`, probe it once, and attach it. No separate connection page."""
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        back = f"/vibelab/projects/{quote_plus(project_id)}"
        try:
            project = deps.store.get_project(owner, project_id)
            if project is None:
                raise ValueError("vibelab_project_not_found")
            host = str(project.get("ssh_ref") or "")
            kind = str(agent_type or "").strip().lower()
            if not host:
                raise ValueError("vibelab_ssh_connection_not_found")
            if kind not in {"codex", "claude"}:
                raise ValueError("vibelab_coding_agent_type_invalid")
            ref = f"{host}-{kind}"
            if any(str(a.get("coding_agent_ref") or "") == ref for a in (project.get("agents") or [])):
                return _redirect(back, error=_text(request, "agents.add_exists", "This agent is already attached to the project."))
            existing = deps.store.get_coding_agent(ref)
            if existing is None:
                primary = deps.store.get_coding_agent(str(project.get("coding_agent_ref") or "")) or {}
                roots = list(primary.get("allowed_roots") or []) or [str(project.get("project_folder") or "")]
                deps.store.save_coding_agent(
                    actor_role=_role(request), ref=ref, ssh_ref=host, agent_type=kind,
                    binary_path=(binary_path or "").strip() or kind,
                    allowed_roots=[root for root in roots if root], budget_usd=0.0,
                )
            deps.store.add_project_agent(owner_id=owner, project_id=project_id, coding_agent_ref=ref)
            note = ""
            try:
                snapshot = await deps.service.test_coding_agent(actor_role=_role(request), ref=ref)
                if snapshot.get("available"):
                    note = " " + _text(request, "agent_test_ok", "Capability test complete: {version}", version=snapshot.get("version") or "unknown")
                else:
                    note = " " + _text(request, "agents.add_unavailable", "The agent is attached but not usable yet (not found or not logged in on the host).")
            except Exception as probe_exc:  # attached, but tell the owner why it is not usable yet
                note = " " + _error_text(request, probe_exc)
        except Exception as exc:
            return _redirect(back, error=_error_text(request, exc))
        return _redirect(back, info=_text(request, "agents.added_ok", "Coding agent added.") + note)

    @app.get("/vibelab/projects/new", response_class=HTMLResponse)
    async def vibelab_project_new(
        request: Request, coding_agent_ref: str = "", info: str = "", error: str = "",
    ) -> HTMLResponse:
        return deps.templates.TemplateResponse(
            request=request, name=_template("vibelab_project_form.html", "vibelab_project_form.html"),
            context=project_form_context(
                request, project=None, info=info, error=error,
                preselected_agent=coding_agent_ref,
            ),
        )

    @app.get("/vibelab/projects/{project_id}", response_class=HTMLResponse)
    async def vibelab_project_detail(request: Request, project_id: str, info: str = "", error: str = "") -> HTMLResponse:
        owner = deps.get_username_from_request(request)
        project = deps.store.get_project(owner, project_id)
        if project is None:
            return _redirect("/vibelab/projects", error=_text(request, "project_missing", "Agent not found"))
        return deps.templates.TemplateResponse(
            request=request, name=_template("vibelab_project_form.html", "vibelab_project_form.html"),
            context=project_form_context(
                request, project=project, info=info, error=error,
            ),
        )

    @app.post("/vibelab/projects/save")
    async def vibelab_project_save(
        request: Request, project_id: str = Form(""), name: str = Form(""),
        project_folder: str = Form(""), coding_agent_ref: str = Form(""),
        default_pane_type: str = Form("llm"), autonomy: str = Form("L0"),
        llm_profile: str = Form(""), thinking_mode: str = Form("concise"), quota_mib: int = Form(1024),
        default_model: str = Form(""), default_effort: str = Form(""),
        description: str = Form(""), auto_archive_days: int = Form(7),
    ) -> Any:
        if str(coding_agent_ref or "").strip():
            _require_admin(request)    # a coding-agent project reaches the dev host over SSH (folder checks happen before the store's own role check)
        owner = deps.get_username_from_request(request)
        form_values = {
            "project_id": project_id, "name": name, "description": description,
            "project_folder": project_folder,
            "coding_agent_ref": coding_agent_ref,
            "default_pane_type": default_pane_type, "autonomy": autonomy,
            "llm_profile": llm_profile, "quota_mib": quota_mib,
            "thinking_mode": thinking_mode,
            "default_model": default_model, "default_effort": default_effort,
            "auto_archive_days": auto_archive_days,
        }
        try:
            if any(
                str(row.get("name") or "").strip().casefold() == str(name or "").strip().casefold()
                and str(row.get("project_id") or "") != str(project_id or "")
                for row in deps.store.list_projects(owner)
            ):
                raise ValueError("vibelab_project_name_taken")
            if coding_agent_ref:
                project_folder, _workspace_info = await deps.service.normalize_project_workspace(
                    coding_agent_ref=coding_agent_ref,
                    repo_path=project_folder,
                )
                if str(default_pane_type).lower() == "agent":
                    await deps.service.validate_agent_repository(
                        coding_agent_ref=coding_agent_ref,
                        repo_relative_path=project_folder,
                    )
            else:
                # An LLM-only project has no remote host boundary yet. Keep
                # the field empty; selecting a Coding-Agent connection later
                # makes one absolute project folder mandatory.
                project_folder = ""
            values = {
                "owner_id": owner, "name": name, "repo_relative_path": ".",
                "project_folder": project_folder,
                "coding_agent_ref": coding_agent_ref, "default_pane_type": default_pane_type,
                "autonomy": autonomy, "llm_profile": llm_profile,
                "thinking_mode": thinking_mode,
                "default_model": default_model, "default_effort": default_effort,
                "description": description,
                "quota_bytes": max(1, int(quota_mib)) * 1024 * 1024,
                "actor_role": _role(request),
            }
            project = (
                deps.store.update_project(project_id=project_id, **values)
                if project_id else deps.store.create_project(**values)
            )
            if not project_id and not deps.store.list_workspaces(owner):
                deps.store.create_workspace(owner, name, bound_project_id=str(project["project_id"]), pane_type=default_pane_type)
            deps.store.set_project_auto_archive_days(
                owner, str(project["project_id"]), auto_archive_days,
            )
        except Exception as exc:
            project = deps.store.get_project(owner, project_id) if project_id else None
            message = _error_text(request, exc)
            field = _project_field_error(exc)
            if not str(name or "").strip():
                field = "name"
            elif not str(project_folder or "").strip():
                field = "project_folder"
            folder_preview = None
            if "vibelab_workspace_not_found" in str(exc) and coding_agent_ref and not project_id:
                agent = deps.store.get_coding_agent(coding_agent_ref) or {}
                profiles = {row["ref"]: row for row in _ssh_profile_rows(deps.get_settings())}
                ssh = profiles.get(str(agent.get("ssh_ref") or ""), {})
                folder_preview = {
                    "host": str(ssh.get("host") or agent.get("ssh_ref") or ""),
                    "root": str(PurePosixPath(project_folder).parent),
                    "path": project_folder,
                }
                message = _text(
                    request, "error.workspace_missing_on_host",
                    "The folder does not exist on {host}.", host=folder_preview["host"],
                )
            return deps.templates.TemplateResponse(
                request=request,
                name=_template("vibelab_project_form.html", "vibelab_project_form.html"),
                context=project_form_context(
                    request, project=project, form_values=form_values,
                    field_errors={field: message},
                    error=(message if field == "form" else _text(request, "project_form.fix_fields", "Please check the highlighted field.")),
                    folder_preview=folder_preview,
                ),
                status_code=422,
            )
        return _redirect(
            f"/vibelab/projects/{project['project_id']}",
            info=_text(request, "project_saved", "Agent saved"),
        )

    @app.post("/vibelab/projects/create-folder")
    async def vibelab_project_create_folder(
        request: Request, name: str = Form(""), project_folder: str = Form(""),
        coding_agent_ref: str = Form(""), default_pane_type: str = Form("llm"),
        autonomy: str = Form("L0"), llm_profile: str = Form(""),
        thinking_mode: str = Form("concise"),
        quota_mib: int = Form(1024), description: str = Form(""),
        git_init: bool = Form(False), confirm_create: str = Form(""),
    ) -> Any:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        values = {
            "name": name, "description": description, "project_folder": project_folder,
            "coding_agent_ref": coding_agent_ref, "default_pane_type": default_pane_type,
            "autonomy": autonomy, "llm_profile": llm_profile, "quota_mib": quota_mib,
            "thinking_mode": thinking_mode,
        }
        if confirm_create != "create":
            return deps.templates.TemplateResponse(
                request=request, name=_template("vibelab_project_form.html", "vibelab_project_form.html"),
                context=project_form_context(
                    request, project=None, form_values=values,
                    field_errors={"project_folder": _text(request, "folder.confirm_required", "Confirm folder creation first.")},
                    error=_text(request, "project_form.fix_fields", "Please check the highlighted field."),
                ), status_code=422,
            )
        try:
            relative, _info = await deps.service.create_project_workspace(
                coding_agent_ref=coding_agent_ref, repo_path=project_folder,
                git_init=git_init,
            )
            if str(default_pane_type).lower() == "agent":
                await deps.service.validate_agent_repository(
                    coding_agent_ref=coding_agent_ref,
                    repo_relative_path=relative,
                )
            project = deps.store.create_project(
                owner_id=owner, name=name, description=description,
                repo_relative_path=".", project_folder=relative, coding_agent_ref=coding_agent_ref,
                default_pane_type=default_pane_type, autonomy=autonomy,
                llm_profile=llm_profile, quota_bytes=max(1, quota_mib) * 1024 * 1024,
                thinking_mode=thinking_mode,
                actor_role=_role(request),
            )
            if not deps.store.list_workspaces(owner):
                deps.store.create_workspace(
                    owner, name, bound_project_id=str(project["project_id"]),
                    pane_type=default_pane_type,
                )
        except Exception as exc:
            return deps.templates.TemplateResponse(
                request=request, name=_template("vibelab_project_form.html", "vibelab_project_form.html"),
                context=project_form_context(
                    request, project=None, form_values=values,
                    field_errors={"project_folder": _error_text(request, exc)},
                    error=_text(request, "project_form.fix_fields", "Please check the highlighted field."),
                ), status_code=422,
            )
        return _redirect(
            f"/vibelab/projects/{project['project_id']}",
            info=_text(request, "folder.created", "Folder created and agent saved."),
        )

    @app.post("/vibelab/workspaces/create")
    async def vibelab_workspace_create(request: Request, name: str = Form(...)) -> RedirectResponse:
        owner = deps.get_username_from_request(request)
        try:
            workspace = deps.store.create_workspace(owner, name)
        except Exception as exc:
            return _redirect("/vibelab", error=_error_text(request, exc))
        return _redirect(f"/vibelab?workspace={quote_plus(str(workspace['workspace_id']))}")

    @app.post("/vibelab/workspaces/{workspace_id}/rename")
    async def vibelab_workspace_rename(
        request: Request, workspace_id: str, name: str = Form(...),
    ) -> RedirectResponse:
        owner = deps.get_username_from_request(request)
        try:
            deps.store.rename_workspace(owner, workspace_id, name)
        except Exception as exc:
            return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}", error=_error_text(request, exc))
        return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}")

    @app.post("/vibelab/workspaces/{workspace_id}/delete")
    async def vibelab_workspace_delete(request: Request, workspace_id: str) -> RedirectResponse:
        owner = deps.get_username_from_request(request)
        if not deps.store.delete_workspace(owner, workspace_id):
            return _redirect("/vibelab", error=_text(request, "workspace_not_found", "Workspace not found"))
        return _redirect("/vibelab")

    @app.get("/vibelab", response_class=HTMLResponse)
    async def vibelab_workspace(request: Request, workspace: str = "") -> HTMLResponse:
        deps.store.auto_archive_terminal_sessions()
        if deps.agent_sessions is not None:
            await deps.agent_sessions.expire_approvals()
        owner = deps.get_username_from_request(request)
        projects = deps.store.list_projects(owner)
        workspaces = deps.store.list_workspaces(owner)
        selected = deps.store.get_workspace(owner, workspace) if workspace else (workspaces[0] if workspaces else None)
        if selected is None:
            return deps.templates.TemplateResponse(
                request=request,
                name=_template("vibelab_empty.html", "vibelab_empty.html"),
                context={
                    "title": "Vibe:Lab", "projects": projects, "workspaces": workspaces,
                    "coding_agents": _coding_agent_rows(deps.store, deps.get_settings()),
                    "is_admin": _role(request) == "admin", "username": owner,
                },
            )
        layout = deps.store.ensure_layout_panes(owner, str(selected["workspace_id"]))
        all_history = deps.load_chat_history(owner)
        pane_projects: dict[str, dict[str, Any] | None] = {}
        agent_label_map = {row["ref"]: row for row in _coding_agent_rows(deps.store, deps.get_settings())}
        for pane in layout["panes"]:
            bound_id = str(pane.get("bound_project_id") or "")
            # Never silently retarget a window whose project was removed.
            # The pane must become visibly inert until its owner chooses a
            # project; otherwise uploads/history can cross project boundaries.
            bound = deps.store.get_project(owner, bound_id)
            pane["bound_project"] = bound
            # A Connection can run several coding agents; resolve this pane's
            # chosen agent (falling back to the primary) and offer the full
            # attached list so an agent pane can switch between them.
            pane_agent_ref = str(pane.get("bound_agent_ref") or "").strip() or (
                str(bound.get("coding_agent_ref") or "") if bound else ""
            )
            pane["bound_agent_ref"] = pane_agent_ref
            # The level that governs this window's runs is the attached agent's own (alpha1102), never the
            # Connection default the header used to print.
            pane["agent_autonomy"] = next((
                str(attached.get("autonomy") or "") for attached in list((bound or {}).get("agents") or ())
                if str(attached.get("coding_agent_ref") or "") == pane_agent_ref
            ), "") or str((bound or {}).get("autonomy") or "")
            pane["coding_agent"] = (
                deps.store.get_coding_agent(pane_agent_ref) if pane_agent_ref else None
            )
            pane["budget"] = None
            _limit = float((pane["coding_agent"] or {}).get("budget_usd") or 0.0)
            if bound and _limit > 0:
                _spent = deps.store.agent_project_cost(owner, str(bound["project_id"]), since=deps.store.month_start())
                _share = _spent / _limit
                pane["budget"] = {
                    "spent": f"{_spent:.2f}", "limit": f"{_limit:.2f}",
                    "state": "exhausted" if _share >= 1 else ("warn" if _share >= 0.8 else "ok"),
                }
            pane["project_agents"] = [
                dict(
                    attached,
                    display_label=(
                        (agent_label_map.get(str(attached.get("coding_agent_ref") or "")) or {}).get("display_label")
                        or str(attached.get("coding_agent_ref") or "")
                    ),
                    short_label=str(
                        (agent_label_map.get(str(attached.get("coding_agent_ref") or "")) or {}).get("short_label") or ""
                    ),
                )
                for attached in ((bound or {}).get("agents") or [])
            ]
            pane_projects[str(pane["pane_id"])] = bound
        pane_histories = {
            str(pane["pane_id"]): [
                row for row in all_history
                if str(pane.get("pane_type") or "") == "llm"
                or (
                    pane_projects[str(pane["pane_id"])] is not None
                    and str(row.get("project_id") or "") == str(pane_projects[str(pane["pane_id"])]["project_id"])
                    and str(row.get("pane_id") or "") == str(pane["pane_id"])
                )
            ][-30:]
            for pane in layout["panes"]
        }
        for rows in pane_histories.values():
            for row in rows:
                row["html"] = deps.render_assistant_html(str(row.get("text") or "")) if row.get("role") == "assistant" else ""
        unavailable_projects: set[str] = set()
        for project_id in {
            str(bound["project_id"])
            for bound in pane_projects.values()
            if bound is not None and str(bound.get("coding_agent_ref") or "").strip()
        }:
            try:
                await deps.service.migrate_project_uploads(owner_id=owner, project_id=project_id)
            except (TimeoutError, OSError, ValueError):
                unavailable_projects.add(project_id)
        pane_uploads = {
            str(pane["pane_id"]): (
                _upload_rows(request, deps, owner, str(pane_projects[str(pane["pane_id"])]["project_id"]))
                if pane_projects[str(pane["pane_id"])] is not None else []
            )
            for pane in layout["panes"]
        }
        pane_agent_sessions: dict[str, list[dict[str, Any]]] = {
            str(pane["pane_id"]): [] for pane in layout["panes"]
        }
        for pane in layout["panes"]:
            pane_id = str(pane["pane_id"])
            for session in deps.store.list_agent_sessions_for_pane(owner, pane_id):
                row = dict(session)
                row["updated_display"] = format_display_timestamp(
                    row.get("updated_at"), request_display_timezone(request, deps.get_settings()),
                    language=_lang(request),
                )
                row["result_html"] = deps.render_assistant_html(str(row.get("result") or ""))
                row["approvals"] = deps.store.list_agent_approvals(owner, str(row["session_id"]))
                for approval in row["approvals"]:
                    approval["action"] = _approval_display_action(
                        dict(approval.get("action") or {}), row.get("worktree"),
                    )
                    approval["action"]["display_why"] = _approval_why(request, approval["action"], row.get("autonomy"))
                    approval["decided_display"] = format_display_timestamp(
                        approval.get("decided_at"), request_display_timezone(request, deps.get_settings()),
                        language=_lang(request),
                    ) if approval.get("decided_at") else ""
                source_events = deps.store.list_agent_events(owner, str(row["session_id"]))
                uploads_by_path = {
                    str(upload.get("remote_path") or ""): upload
                    for upload in pane_uploads.get(pane_id, [])
                }
                for source_event in source_events:
                    if source_event.get("event_type") != "user_prompt":
                        continue
                    payload = dict(source_event.get("payload") or {})
                    payload["images"] = [
                        dict(image, upload_id=uploads_by_path[str(image.get("path") or "")]["upload_id"],
                             filename=uploads_by_path[str(image.get("path") or "")].get("filename"),
                             url=f"/vibelab/uploads/{uploads_by_path[str(image.get('path') or '')]['upload_id']}/image?project_id={pane_projects[pane_id]['project_id']}")
                        for image in list(payload.get("images") or ())
                        if str(image.get("path") or "") in uploads_by_path
                    ]
                    source_event["payload"] = payload
                row["events"] = _agent_event_rows(
                    request, source_events,
                    waiting_approval=str(row.get("status") or "") == "waiting_approval",
                )
                row["running_command"] = _running_command(row["events"])
                row["handover_hint_cost"] = _handover_hint_cost(deps.store, row)
                row["duration_seconds"] = _agent_active_seconds(row["events"])
                row["timeline_events"] = [
                    event for event in row["events"]
                    if event.get("event_type") in {"reasoning_summary", "command_execution", "file_change"}
                ]
                for event in row["timeline_events"]:
                    payload = dict(event.get("payload") or {})
                    if event.get("event_type") == "command_execution":
                        payload.setdefault(
                            "duration_ms",
                            int(payload.get("command_running_seconds") or 0) * 1000,
                        )
                        payload["command"] = _timeline_command(payload.get("command"))
                    elif event.get("event_type") == "file_change":
                        payload["changes"] = [
                            dict(change, path=_timeline_path(change.get("path"), row.get("worktree")))
                            for change in list(payload.get("changes") or ())
                        ]
                    event["payload"] = payload
                row["timeline_commands"] = sum(
                    1 for event in row["timeline_events"] if event.get("event_type") == "command_execution"
                )
                row["timeline_files"] = len({
                    str(change.get("path") or "")
                    for event in row["timeline_events"] if event.get("event_type") == "file_change"
                    for change in list((event.get("payload") or {}).get("changes") or ())
                })
                row["changed_file_count"] = row["timeline_files"]
                if deps.agent_sessions is not None and str(row.get("status") or "") in {"done", "merged"}:
                    try: row["merge_state"] = await deps.agent_sessions.merge_state(owner_id=owner, session_id=str(row["session_id"]))
                    except Exception: row["merge_state"] = {"pending": str(row.get("status")) == "done", "already_in_project": str(row.get("status")) == "merged"}
                row["timeline_items"] = [
                    {"kind": "event", "at": float(event.get("created_at") or 0), "row": event}
                    for event in row["timeline_events"]
                ] + [
                    {"kind": "approval", "at": float(approval.get("decided_at") or approval.get("created_at") or 0), "row": approval}
                    for approval in row["approvals"] if str(approval.get("state") or "") != "pending"
                ]
                row["timeline_items"].sort(key=lambda item: (item["at"], 0 if item["kind"] == "event" else 1))
                for event in row["events"]:
                    if event.get("event_type") == "assistant_delta":
                        payload = dict(event.get("payload") or {})
                        payload["html"] = _render_agent_markdown(deps, payload.get("text"), row.get("worktree"))
                        event["payload"] = payload
                    elif event.get("event_type") == "reasoning_summary":
                        payload = dict(event.get("payload") or {})
                        payload["parts_html"] = [
                            deps.render_assistant_html(_safe_agent_markdown(part, row.get("worktree")))
                            for part in list(payload.get("parts") or ()) if str(part).strip()
                        ]
                        event["payload"] = payload
                row["transcript"] = _agent_transcript(
                    request, source_events, row["approvals"],
                    terminal=str(row.get("status") or "") in {"done", "error", "interrupted", "cancelled"},
                    waiting_approval=str(row.get("status") or "") == "waiting_approval",
                )
                for item in row["transcript"]:
                    if item.get("kind") != "event":
                        continue
                    event = item.get("row") or {}
                    if event.get("event_type") != "assistant_delta":
                        continue
                    payload = dict(event.get("payload") or {})
                    payload["html"] = _render_agent_markdown(
                        deps, payload.get("text"), row.get("worktree")
                    )
                    event["payload"] = payload
                row["turns"] = _agent_turns(row["transcript"])
                pane_agent_sessions[pane_id].append(row)
        pane_destinations: dict[str, dict[str, Any]] = {}
        for pane in layout["panes"]:
            bound = pane_projects[str(pane["pane_id"])]
            if bound is None or not bound.get("coding_agent_ref"):
                continue
            agent = deps.store.get_coding_agent(str(bound.get("coding_agent_ref") or "")) or {}
            folder = str(bound.get("project_folder") or "")
            if folder:
                owner_scope = __import__("hashlib").sha256(owner.encode("utf-8")).hexdigest()[:12]
                pane_destinations[str(pane["pane_id"])] = {
                    "host": _ssh_host(deps.get_settings(), agent.get("ssh_ref")),
                    "path": f"{str(PurePosixPath(folder).parent).rstrip('/')}/.aria-vibelab/uploads/{owner_scope}/{bound['project_id']}/YYYY-MM-DD/",
                    "inside_repo": False, "git_ignored": False,
                }
        return deps.templates.TemplateResponse(
            request=request, name=_template("vibelab_workspace.html", "vibelab_workspace.html"),
            context={
                "title": "Vibe:Lab", "workspace": selected, "workspaces": workspaces,
                "projects": projects,
                "layout": layout, "pane_histories": pane_histories,
                "pane_agent_sessions": pane_agent_sessions,
                "archived_runs": [
                    run
                    for project_id in dict.fromkeys(
                        str(bound["project_id"]) for bound in pane_projects.values() if bound is not None
                    )
                    for run in _archived_run_rows(request, deps, owner, project_id)
                ],
                "pane_uploads": pane_uploads, "pane_destinations": pane_destinations,
                "pane_workspace_available": {
                    str(pane["pane_id"]): not pane_projects[str(pane["pane_id"])]
                    or str(pane_projects[str(pane["pane_id"])]["project_id"]) not in unavailable_projects
                    for pane in layout["panes"]
                },
                "pane_continue_targets": {
                    str(pane["pane_id"]): _continue_target(deps.store.continue_candidate_for_pane(
                        owner, str(pane["pane_id"]),
                        str(pane.get("bound_agent_ref") or (pane_projects.get(str(pane["pane_id"])) or {}).get("coding_agent_ref") or ""),
                    ))
                    for pane in layout["panes"]
                },
                "pane_histories_dev": {
                    str(pane["pane_id"]): (
                        _history_rows(request, deps.store.list_dev_events(
                            owner, str(pane_projects[str(pane["pane_id"])]["project_id"]), limit=40,
                        )) if pane_projects[str(pane["pane_id"])] is not None else []
                    )
                    for pane in layout["panes"]
                },
                "is_admin": _role(request) == "admin", "username": owner,
                "chat_quick_actions": (
                    deps.build_chat_quick_actions(_lang(request))
                    if deps.build_chat_quick_actions else []
                ),
            },
        )

    @app.post("/vibelab/panes/{pane_id}/workspace-retry")
    async def vibelab_workspace_retry(
        request: Request, pane_id: str, workspace_id: str = Form(""),
    ) -> JSONResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        _workspace, _pane, project = _resolve_window_project(
            deps.store, owner_id=owner, workspace_id=workspace_id, pane_id=pane_id,
        )
        try:
            await deps.service.migrate_project_uploads(owner_id=owner, project_id=str(project["project_id"]))
        except (TimeoutError, OSError, ValueError):
            return JSONResponse({"ok": False, "error": "coding_host_unreachable"}, status_code=503)
        return JSONResponse({"ok": True})

    @app.post("/vibelab/layout/save")
    async def vibelab_layout_save(
        request: Request, workspace_id: str = Form(...), pane_count: int = Form(...),
        revision: int = Form(...), active_pane: int = Form(0), ratios: str = Form(""),
        variant: str = Form(""), pane_order: str = Form(""),
    ) -> Response:
        owner = deps.get_username_from_request(request)
        try:
            parsed = [float(value.strip()) for value in ratios.split(",") if value.strip()]
            order = [value.strip() for value in pane_order.split(",") if value.strip()]
            layout = deps.store.save_layout(
                owner, workspace_id, pane_count=pane_count, ratios=parsed,
                active_pane=active_pane, expected_revision=revision,
                variant=variant, pane_order=order,
            )
        except Exception as exc:
            if request.headers.get("x-requested-with", "").lower() in {"fetch", "xmlhttprequest"}:
                return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=409)
            return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}", error=_error_text(request, exc))
        if request.headers.get("x-requested-with", "").lower() in {"fetch", "xmlhttprequest"}:
            return JSONResponse({
                "ok": True,
                "revision": int(layout["revision"]),
                "variant": str(layout["variant"]),
                "ratios": list(layout["ratios"]),
                "pane_order": [str(row["pane_id"]) for row in layout["panes"]],
            })
        return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}")

    @app.post("/vibelab/panes/{pane_id}/use-llm")
    async def vibelab_pane_use_llm(
        request: Request, pane_id: str, workspace_id: str = Form(...),
    ) -> RedirectResponse:
        owner = deps.get_username_from_request(request)
        try:
            deps.store.set_pane_type(owner, workspace_id, pane_id, "llm")
        except Exception as exc:
            return _redirect(
                f"/vibelab?workspace={quote_plus(workspace_id)}", error=_error_text(request, exc),
            )
        return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}")

    @app.post("/vibelab/panes/{pane_id}/type")
    async def vibelab_pane_type(
        request: Request, pane_id: str, workspace_id: str = Form(...), pane_type: str = Form("llm"),
    ) -> RedirectResponse:
        owner = deps.get_username_from_request(request)
        try:
            if pane_type in {"agent", "terminal"}:
                _require_admin(request)
            deps.store.set_pane_type(owner, workspace_id, pane_id, pane_type)
        except Exception as exc:
            return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}", error=_error_text(request, exc))
        return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}")

    @app.post("/vibelab/panes/{pane_id}/project")
    async def vibelab_pane_project(
        request: Request, pane_id: str, workspace_id: str = Form(...), project_id: str = Form(...),
    ) -> RedirectResponse:
        owner = deps.get_username_from_request(request)
        try:
            deps.store.set_pane_project(owner, workspace_id, pane_id, project_id)
        except Exception as exc:
            return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}", error=_error_text(request, exc))
        return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}")

    @app.post("/vibelab/panes/{pane_id}/coding-agent")
    async def vibelab_pane_coding_agent(
        request: Request, pane_id: str, workspace_id: str = Form(...), coding_agent_ref: str = Form(""),
    ) -> RedirectResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        try:
            deps.store.set_pane_agent(owner, workspace_id, pane_id, coding_agent_ref)
        except Exception as exc:
            return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}", error=_error_text(request, exc))
        return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}")

    @app.post("/vibelab/panes/{pane_id}/model")
    async def vibelab_pane_model(request: Request, pane_id: str) -> JSONResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        try:
            payload = await request.json()
            pane = deps.store.set_pane_model(
                owner, pane_id,
                model=str(payload.get("model") or ""),
                effort=str(payload.get("effort") or ""),
            )
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=404)
        except Exception:
            return JSONResponse({"ok": False, "error": "vibelab_model_invalid"}, status_code=422)
        return JSONResponse({"ok": True, "model": pane["model"], "effort": pane["effort"]})

    @app.get("/vibelab/panes/{pane_id}/queue")
    async def vibelab_pane_queue_get(request: Request, pane_id: str) -> JSONResponse:
        owner = deps.get_username_from_request(request)
        try:
            items = deps.store.get_pane_queue(owner, pane_id)
        except KeyError:
            return JSONResponse({"ok": False, "error": "vibelab_pane_not_found"}, status_code=404)
        return JSONResponse({"ok": True, "items": items})

    @app.post("/vibelab/panes/{pane_id}/queue")
    async def vibelab_pane_queue_replace(request: Request, pane_id: str) -> JSONResponse:
        owner = deps.get_username_from_request(request)
        try:
            payload = await request.json()
            items = payload.get("items")
            if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
                raise ValueError("vibelab_queue_invalid")
            deps.store.replace_pane_queue(owner, pane_id, items)
        except KeyError:
            return JSONResponse({"ok": False, "error": "vibelab_pane_not_found"}, status_code=404)
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "vibelab_queue_invalid"}, status_code=422)
        return JSONResponse({"ok": True})

    @app.post("/vibelab/panes/{pane_id}/message")
    async def vibelab_pane_message(
        request: Request, pane_id: str, project_id: str = Form(...), message: str = Form(...),
        workspace_id: str = Form(""),
        upload_id: str = Form(""),
    ) -> JSONResponse:
        owner = deps.get_username_from_request(request)
        try:
            _workspace, pane, project = _resolve_window_project(
                deps.store, owner_id=owner,
                workspace_id=workspace_id, pane_id=pane_id,
            )
        except ValueError:
            return JSONResponse({"ok": False, "error": "vibelab_pane_not_found"}, status_code=404)
        if str(project["project_id"]) != str(project_id):
            return JSONResponse({"ok": False, "error": "vibelab_window_project_mismatch"}, status_code=409)
        if str(pane["pane_type"]) != "llm":
            return JSONResponse({"ok": False, "error": "vibelab_pane_type_mismatch"}, status_code=409)
        clean_message = str(message or "").strip()
        if not clean_message:
            return JSONResponse({"ok": False, "error": "vibelab_message_required"}, status_code=422)
        # LLM windows are another view of the owner's active main chat.  A
        # pane may carry conversation_ref for a future/explicit binding, but
        # the default must never create a project-scoped shadow conversation.
        histories = deps.load_chat_history(owner)[-20:]
        context_rows = await deps.service.project_context(
            owner_id=owner, project_id=project_id, limit=6,
        )
        project_context = {
            "project": str(project.get("name") or "")[:160],
            "repo_path": str(project.get("project_folder") or project.get("repo_relative_path") or "")[:500],
            "coding_agent_connection": str(project.get("coding_agent_ref") or "")[:160],
            "recent_development": [
                str(row.get("summary") or "")[:180] for row in context_rows[:6]
            ],
        }
        turn_bindings: tuple[Any, ...] = ()
        if project.get("coding_agent_ref"):
            try:
                _project, agent, workspace = await deps.service.workspace_path(
                    owner_id=owner, project_id=project_id,
                )
                project_context.update({
                    "ssh_connection": str(agent.get("ssh_ref") or "")[:160],
                    "host": _ssh_host(deps.get_settings(), agent.get("ssh_ref"))[:160],
                    "project_boundary": workspace[:500],
                    "resolved_repo": workspace[:500],
                })
                turn_bindings = (project_read_binding(
                    deps.service, owner_id=owner, project_id=project_id,
                    language=_lang(request),
                ),)
            except Exception as exc:
                project_context["read_access"] = f"unavailable:{type(exc).__name__}"
        context_text = (
            "Vibe:Lab agent context for this turn (authoritative):\n"
            + "\n".join(f"{key}: {value}" for key, value in project_context.items())
            + "\nUse vibelab_project_read for working-folder facts. Never infer another host or repository. "
              "Working-folder access is read-only."
        )
        histories = [
            {"role": "user", "text": context_text},
            {"role": "assistant", "text": "I will use the scoped read-only working-folder source."},
            *histories,
        ]
        user_content: list[dict[str, Any]] | None = None
        user_images: list[dict[str, str]] = []
        if upload_id:
            upload = deps.store.get_upload(owner, project_id, upload_id)
            if upload is None:
                return JSONResponse({"ok": False, "error": "vibelab_upload_not_found"}, status_code=404)
            model = str(getattr(getattr(deps.get_settings(), "llm", None), "model", "") or "")
            try:
                vision_supported = bool(deps.supports_vision and deps.supports_vision(model))
            except Exception:
                vision_supported = False
            if not vision_supported:
                return JSONResponse({
                    "ok": False,
                    "error": _text(
                        request, "image_not_supported",
                        "This model cannot see images directly; the file remains stored at {path}.",
                        path=str(upload.get("remote_path") or "")[:500],
                    ),
                    "stored_path": str(upload.get("remote_path") or "")[:500],
                }, status_code=422)
            try:
                upload, payload = await deps.service.image_attachment(
                    owner_id=owner, project_id=project_id, upload_id=upload_id,
                )
            except Exception as exc:
                return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
            encoded = base64.b64encode(payload).decode("ascii")
            user_content = [
                {"type": "text", "text": clean_message},
                {"type": "image_url", "image_url": {"url": f"data:{upload['mime_type']};base64,{encoded}"}},
            ]
            user_images = [{
                "upload_id": str(upload["upload_id"]),
                "filename": str(upload.get("filename") or "image"),
                "url": f"/vibelab/uploads/{upload['upload_id']}/image?project_id={project_id}",
            }]
        pipeline = deps.get_pipeline()
        result = await pipeline.process(
            clean_message, user_id=owner, source="vibelab", language=_lang(request),
            recent_history=histories, auth_role=_role(request), user_content=user_content,
            turn_tool_bindings=turn_bindings,
            exclusive_turn_tool_bindings=bool(turn_bindings),
            job_delivery_context={
                "source_surface": "vibelab",
                "project_id": project_id,
                "pane_id": pane_id,
            },
        )
        deps.append_chat_history(
            owner, user_message=clean_message, assistant_message=result.text,
            badge_icon="chat", badge_intent="vibelab", badge_tokens=int(result.usage.get("total_tokens", 0) or 0),
            badge_cost_usd=(f"{result.total_cost_usd:.6f}" if result.total_cost_usd is not None else "n/a"),
            badge_duration=f"{result.duration_ms / 1000:.1f}", badge_details=list(result.detail_lines),
            request_id=result.request_id, agent_job_id=result.agent_job_id,
            project_id=project_id, pane_id=pane_id, source_surface="chat",
            user_images=user_images,
        )
        await deps.service.record_llm_turn(
            owner_id=owner, project_id=project_id,
            goal=clean_message, outcome=result.text,
        )
        return JSONResponse({
            "ok": True, "text": result.text,
            "html": deps.render_assistant_html(result.text),
            "job_id": result.agent_job_id,
            "user_images": user_images,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        })

    @app.get("/vibelab/panes/{pane_id}/jobs/{job_id}/notice")
    async def vibelab_pane_job_notice(
        request: Request, pane_id: str, job_id: str, project_id: str,
    ) -> JSONResponse:
        owner = deps.get_username_from_request(request)
        reconcile = getattr(deps.get_pipeline(), "reconcile_agent_job_notices", None)
        if callable(reconcile):
            try:
                await reconcile(owner, job_id=job_id)
            except Exception:
                pass
        notice = next((
            row for row in reversed(deps.load_chat_history(owner))
            if str(row.get("agent_job_id") or "") == job_id
            and str(row.get("project_id") or "") == project_id
            and str(row.get("pane_id") or "") == pane_id
            and bool(row.get("agent_job_notice"))
        ), None)
        if notice is None:
            return JSONResponse({"ok": True, "ready": False}, status_code=202)
        return JSONResponse({
            "ok": True, "ready": True,
            "event_key": str(notice.get("agent_job_event_key") or "terminal"),
            "html": deps.render_assistant_html(str(notice.get("text") or "")),
            "text": str(notice.get("text") or ""),
        })

    @app.post("/vibelab/uploads/add")
    async def vibelab_upload_add(
        request: Request, project_id: str = Form(...), upload: UploadFile = File(...),
        workspace_id: str = Form(""), pane_id: str = Form(""),
    ) -> Any:
        owner = deps.get_username_from_request(request)
        try:
            if workspace_id and pane_id:
                _workspace, _pane, bound = _resolve_window_project(
                    deps.store, owner_id=owner,
                    workspace_id=workspace_id, pane_id=pane_id,
                )
                if str(bound["project_id"]) != project_id:
                    raise ValueError("vibelab_window_project_mismatch")
            content = await upload.read(10 * 1024 * 1024 + 1)
            uploaded_row = await deps.service.upload_bytes(
                owner_id=owner, project_id=project_id, filename=upload.filename or "upload",
                content=content, mime_type=upload.content_type or "application/octet-stream",
            )
        except Exception as exc:
            code = str(exc or type(exc).__name__).partition(":")[0]
            project = deps.store.get_project(owner, project_id) or {}
            error = _error_text(
                request, exc,
                usage_bytes=deps.store.upload_usage(owner, project_id),
                quota_bytes=int(project.get("quota_bytes") or DEFAULT_PROJECT_QUOTA_BYTES),
            )
            if request.headers.get("x-requested-with") == "fetch":
                return JSONResponse({"ok": False, "code": code, "error": error, "detail": code}, status_code=400)
            return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}", error=error)
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"ok": True, "upload": uploaded_row})
        return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}", info=_text(request, "upload_saved", "File uploaded"))

    @app.post("/vibelab/uploads/delete")
    async def vibelab_upload_delete(
        request: Request, project_id: str = Form(...), upload_id: str = Form(...),
        workspace_id: str = Form(""), pane_id: str = Form(""),
    ) -> RedirectResponse:
        try:
            owner = deps.get_username_from_request(request)
            if workspace_id and pane_id:
                _workspace, _pane, bound = _resolve_window_project(
                    deps.store, owner_id=owner,
                    workspace_id=workspace_id, pane_id=pane_id,
                )
                if str(bound["project_id"]) != project_id:
                    raise ValueError("vibelab_window_project_mismatch")
            await deps.service.delete_upload(
                owner_id=owner, project_id=project_id, upload_id=upload_id,
            )
        except Exception as exc:
            return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}", error=_error_text(request, exc))
        return _redirect(f"/vibelab?workspace={quote_plus(workspace_id)}", info=_text(request, "upload_deleted", "File deleted"))

    @app.get("/vibelab/uploads/{upload_id}/image")
    async def vibelab_upload_image(request: Request, upload_id: str, project_id: str) -> Response:
        owner = deps.get_username_from_request(request)
        try:
            row, payload = await deps.service.image_attachment(owner_id=owner, project_id=project_id, upload_id=upload_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="vibelab_upload_not_found")
        return Response(payload, media_type=str(row.get("mime_type") or "application/octet-stream"), headers={"Cache-Control": "private, max-age=300"})

    @app.get("/vibelab/metrics")
    async def vibelab_metrics(
        request: Request, project_id: str, workspace_id: str = "", pane_id: str = "",
    ) -> JSONResponse:
        owner = deps.get_username_from_request(request)
        try:
            if workspace_id and pane_id:
                _workspace, _pane, bound = _resolve_window_project(
                    deps.store, owner_id=owner,
                    workspace_id=workspace_id, pane_id=pane_id,
                )
                if str(bound["project_id"]) != project_id:
                    raise ValueError("vibelab_window_project_mismatch")
            _project, agent, workspace = await deps.service.workspace_path(owner_id=owner, project_id=project_id)
            metrics = await deps.service.host_metrics(ssh_ref=str(agent["ssh_ref"]), project_path=workspace)
        except Exception as exc:
            return JSONResponse({"available": False, "error": type(exc).__name__})
        return JSONResponse(metrics)

    @app.get("/vibelab/panes/{pane_id}/files")
    async def vibelab_pane_files(
        request: Request, pane_id: str, workspace_id: str,
    ) -> JSONResponse:
        owner = deps.get_username_from_request(request)
        try:
            _workspace, pane, project = _resolve_window_project(
                deps.store, owner_id=owner, workspace_id=workspace_id,
                pane_id=pane_id,
            )
            _project, agent, project_root = await deps.service.workspace_path(
                owner_id=owner, project_id=str(project["project_id"]),
            )
            root = project_root
            if str(pane.get("pane_type")) == "agent":
                sessions = deps.store.list_agent_sessions_for_pane(owner, pane_id)
                if sessions:
                    root = str(sessions[-1].get("worktree") or root)
            cache_key = f"{agent['ssh_ref']}:{root}"
            cached = _FILE_CACHE.get(cache_key)
            if cached and cached[0] > time.time() - 30:
                files = cached[1]
            else:
                files = await deps.service.remote.list_project_files(
                    ssh_ref=str(agent["ssh_ref"]), root=root,
                )
                _FILE_CACHE[cache_key] = (time.time(), files)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, "files": files[:5000]})

    @app.post("/vibelab/panes/{pane_id}/agent")
    async def vibelab_agent_turn(
        request: Request, pane_id: str, project_id: str = Form(...),
        workspace_id: str = Form(""),
        message: str = Form(...), upload_id: list[str] = Form(default=[]),
        resume_session_id: str = Form(""), low_disk_confirmed: bool = Form(False),
        new_run: bool = Form(False),
        new_run_chosen: str = Form(""),
        model: str = Form(""), effort: str = Form(""), project_state_choice: str = Form(""),
        base_session_id: str = Form(""),
    ) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            return JSONResponse({
                "ok": False,
                "error": _text(request, "agent.unavailable", "The coding-agent service is unavailable."),
            }, status_code=503)
        owner = deps.get_username_from_request(request)
        try:
            _workspace, pane, bound = _resolve_window_project(
                deps.store, owner_id=owner,
                workspace_id=workspace_id, pane_id=pane_id,
            )
        except ValueError:
            return JSONResponse({"ok": False, "error": "vibelab_pane_not_found"}, status_code=404)
        if str(bound["project_id"]) != str(project_id):
            return JSONResponse({"ok": False, "error": "vibelab_window_project_mismatch"}, status_code=409)
        if not resume_session_id:
            picker_agent = str(pane.get("bound_agent_ref") or bound.get("coding_agent_ref") or "").strip()           # a run belongs to ITS agent: after the picker was switched the next prompt is a new run
            latest = deps.store.continue_candidate_for_pane(owner, pane_id, picker_agent)                              # newest NOT archived run of this window and agent
            resumable = bool(
                latest and latest.get("archived_at") is None
                and str(latest.get("status") or "") in {"done", "error", "interrupted", "cancelled", "merged"}
                and str(latest.get("provider_thread_id") or "").strip()
                and (not picker_agent or str(latest.get("agent_ref") or "") == picker_agent)
            )
            if resumable and not new_run:
                resume_session_id = str(latest["session_id"])
            elif resumable and new_run_chosen == "0":
                # The page says "not chosen": it only rendered "new run" because the run was still busy (or the page is stale).
                # A silent fresh run would lose the whole conversation, so the owner decides.
                return JSONResponse({
                    "ok": False, "requires_confirmation": "context_mismatch",
                    "session_id": str(latest["session_id"]),
                    "prompt": _redact_prompt_preview(latest.get("prompt")),
                    "error": _text(request, "agent.context_mismatch",
                                   "This window has a run that can be continued. Continue it or start a new run?"),
                }, status_code=409)
        model = str(model or pane.get("model") or "")
        effort = str(effort or pane.get("effort") or "")
        image_paths: tuple[str, ...] = ()
        if upload_id:
            uploads = [deps.store.get_upload(owner, project_id, value) for value in upload_id[:4]]
            if any(item is None for item in uploads):
                return JSONResponse({"ok": False, "error": _text(request, "upload_missing", "Datei nicht gefunden")}, status_code=404)
            image_paths = tuple(str(item.get("remote_path") or "") for item in uploads if item)
        try:
            if resume_session_id:
                existing = deps.store.get_agent_session(owner, resume_session_id)
                if existing is not None and str(existing.get("pane_id")) != pane_id and str(existing.get("project_id")) == str(project_id):
                    deps.store.reassign_agent_session_pane(owner, resume_session_id, pane_id)      # the window was re-created by a layout change: the run follows the window it is shown in
                    existing = deps.store.get_agent_session(owner, resume_session_id)
                if existing is None or str(existing.get("pane_id")) != pane_id:
                    raise ValueError("vibelab_agent_session_not_found")
                session = await deps.agent_sessions.resume(
                    owner_id=owner, actor_role=_role(request), session_id=resume_session_id,
                    prompt=message, image_paths=image_paths, background=True,
                    model=model, effort=effort,
                )
            else:
                session = await deps.agent_sessions.start(
                    owner_id=owner, actor_role=_role(request), project_id=project_id,
                    pane_id=pane_id, prompt=message, image_paths=image_paths, background=True,
                    low_disk_confirmed=low_disk_confirmed,
                    model=model, effort=effort, project_state_choice=project_state_choice,
                    base_session_id=base_session_id,
                )
        except ProjectStateDirty as exc:
            return JSONResponse({
                "ok": False, "requires_confirmation": "project_dirty", "preflight": exc.state,
                "error": _text(request, "agent.project_dirty",
                               "The project folder has changes that are not committed. The agent works in a copy and will not see them."),
            }, status_code=409)
        except SandboxUnavailable as exc:
            return JSONResponse({
                "ok": False, "requires_confirmation": "sandbox_unavailable", "sandbox_state": exc.state,
                "project_id": exc.project_id, "agent_ref": exc.agent_ref,
                "error": _text(request, "agent.sandbox_confirm",
                               "This host cannot start the sandbox for autonomy L3. Start without it?"),
            }, status_code=409)
        except Exception as exc:
            if "vibelab_agent_worktree_disk_low" in str(exc):
                return JSONResponse({
                    "ok": False, "requires_confirmation": "low_disk",
                    "error": _text(request, "agent.disk_low_confirm", "Less than 2 GiB is free on the development host. Start the run anyway?"),
                }, status_code=409)
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({
            "ok": True, "session": session,
            "approvals": deps.store.list_agent_approvals(owner, str(session["session_id"])),
        })

    @app.post("/vibelab/agent/{session_id}/approval/{token}")
    async def vibelab_agent_approval(
        request: Request, session_id: str, token: str, decision: str = Form(...),
    ) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        result = await deps.agent_sessions.decide_approval(
            owner_id=deps.get_username_from_request(request), session_id=session_id,
            token=token, decision=decision,
        )
        if result.get("status") == "approved":
            result["session"] = deps.store.get_agent_session(
                deps.get_username_from_request(request), session_id,
            )
        return JSONResponse(result)

    @app.get("/vibelab/agent/{session_id}/status")
    async def vibelab_agent_status(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        if deps.agent_sessions is not None:
            await deps.agent_sessions.expire_approvals()
        session = deps.store.get_agent_session(owner, session_id)
        if session is None:
            return JSONResponse({"ok": False, "error": _text(request, "agent.session_missing", "Agent-Sitzung nicht gefunden.")}, status_code=404)
        rendered_result = deps.render_assistant_html(str(session.get("result") or ""))
        events = _agent_event_rows(
            request, deps.store.list_agent_events(owner, session_id),
            waiting_approval=str(session.get("status") or "") == "waiting_approval",
        )
        for event in events:
            if event.get("event_type") == "assistant_delta":
                payload = dict(event.get("payload") or {})
                payload["html"] = _render_agent_markdown(deps, payload.get("text"), session.get("worktree"))
                event["payload"] = payload
            elif event.get("event_type") == "reasoning_summary":
                payload = dict(event.get("payload") or {})
                payload["parts_html"] = [
                    deps.render_assistant_html(_safe_agent_markdown(part, session.get("worktree")))
                    for part in list(payload.get("parts") or ()) if str(part).strip()
                ]
                event["payload"] = payload
        approvals = deps.store.list_agent_approvals(owner, session_id)
        for approval in approvals:
            approval["action"] = _approval_display_action(
                dict(approval.get("action") or {}), session.get("worktree"),
            )
            approval["action"]["display_why"] = _approval_why(request, approval["action"], session.get("autonomy"))
            approval["decided_display"] = format_display_timestamp(
                approval.get("decided_at"), request_display_timezone(request, deps.get_settings()),
                language=_lang(request),
            ) if approval.get("decided_at") else ""
        rendered_session = {
            **session, "result_html": rendered_result, "events": events, "approvals": approvals,
            "updated_display": format_display_timestamp(
                session.get("updated_at"), request_display_timezone(request, deps.get_settings()), language=_lang(request),
            ),
            "duration_seconds": _agent_active_seconds(events),
            "changed_file_count": 0,
        }
        rendered_session["running_command"] = _running_command(events)
        rendered_session["handover_hint_cost"] = _handover_hint_cost(deps.store, session)
        rendered_session["timeline_events"] = [
            event for event in events
            if event.get("event_type") in {"reasoning_summary", "command_execution", "file_change"}
        ]
        for event in rendered_session["timeline_events"]:
            payload = dict(event.get("payload") or {})
            if event.get("event_type") == "command_execution":
                payload.setdefault(
                    "duration_ms",
                    int(payload.get("command_running_seconds") or 0) * 1000,
                )
                payload["command"] = _timeline_command(payload.get("command"))
            elif event.get("event_type") == "file_change":
                payload["changes"] = [
                    dict(change, path=_timeline_path(change.get("path"), session.get("worktree")))
                    for change in list(payload.get("changes") or ())
                ]
            event["payload"] = payload
        rendered_session["timeline_commands"] = sum(
            event.get("event_type") == "command_execution" for event in rendered_session["timeline_events"]
        )
        rendered_session["timeline_files"] = len({
            str(change.get("path") or "")
            for event in rendered_session["timeline_events"] if event.get("event_type") == "file_change"
            for change in list((event.get("payload") or {}).get("changes") or ())
        })
        rendered_session["changed_file_count"] = rendered_session["timeline_files"]
        if deps.agent_sessions is not None and str(session.get("status") or "") in {"done", "merged"}:
            try: rendered_session["merge_state"] = await deps.agent_sessions.merge_state(owner_id=owner, session_id=session_id)
            except Exception: rendered_session["merge_state"] = {"pending": str(session.get("status")) == "done", "already_in_project": str(session.get("status")) == "merged"}
        rendered_session["timeline_items"] = [
            {"kind": "event", "at": float(event.get("created_at") or 0), "row": event}
            for event in rendered_session["timeline_events"]
        ] + [
            {"kind": "approval", "at": float(approval.get("decided_at") or approval.get("created_at") or 0), "row": approval}
            for approval in approvals if str(approval.get("state") or "") != "pending"
        ]
        rendered_session["timeline_items"].sort(
            key=lambda item: (item["at"], 0 if item["kind"] == "event" else 1)
        )
        status_events = deps.store.list_agent_events(owner, session_id)
        status_uploads = {str(upload.get("remote_path") or ""): upload for upload in deps.store.list_uploads(owner, str(session.get("project_id") or ""))}
        for status_event in status_events:
            if status_event.get("event_type") != "user_prompt":
                continue
            payload = dict(status_event.get("payload") or {})
            payload["images"] = [dict(image, upload_id=status_uploads[str(image.get("path") or "")]["upload_id"], filename=status_uploads[str(image.get("path") or "")].get("filename"), url=f"/vibelab/uploads/{status_uploads[str(image.get('path') or '')]['upload_id']}/image?project_id={session.get('project_id')}") for image in list(payload.get("images") or ()) if str(image.get("path") or "") in status_uploads]
            status_event["payload"] = payload
        rendered_session["transcript"] = _agent_transcript(
            request, status_events, approvals,
            terminal=str(session.get("status") or "") in {"done", "error", "interrupted", "cancelled"},
            waiting_approval=str(session.get("status") or "") == "waiting_approval",
        )
        for item in rendered_session["transcript"]:
            event = item.get("row") if item.get("kind") == "event" else None
            if not event:
                continue
            payload = dict(event.get("payload") or {})
            if event.get("event_type") == "assistant_delta":
                payload["html"] = _render_agent_markdown(deps, payload.get("text"), session.get("worktree"))
            elif event.get("event_type") == "reasoning_summary":
                payload["parts_html"] = [deps.render_assistant_html(_safe_agent_markdown(part, session.get("worktree"))) for part in list(payload.get("parts") or ()) if str(part).strip()]
            event["payload"] = payload
        rendered_session["turns"] = _agent_turns(rendered_session["transcript"])
        template = deps.templates.env.get_template("_vibelab_run_block.html")
        run_html = str(template.make_module({"request": request}).agent_run_body(
            request, rendered_session, deps.store.get_project(owner, str(session.get("project_id") or "")) or {},
        ))
        run_html = run_html.replace("1 Befehle", "1 Befehl")
        run_html = run_html.replace(
            'class="vibelab-timeline" data-vibelab-timeline',
            'class="vibelab-timeline" data-vibelab-timeline data-vibelab-open-key="timeline"',
        )
        for approval in approvals:
            token = str(approval.get("token") or "")
            if token:
                run_html = run_html.replace(
                    'class="vibelab-approval-preview"',
                    f'class="vibelab-approval-preview" data-vibelab-open-key="approval-{token}"',
                    1,
                )
        return JSONResponse({
            "ok": True,
            "session": rendered_session,
            "events": events,
            "approvals": approvals,
            "run_html": run_html,
        })

    @app.get("/vibelab/panes/{pane_id}/state")
    async def vibelab_pane_state(
        request: Request, pane_id: str, workspace_id: str = "",
    ) -> JSONResponse:
        """Cheap cross-window cursor; full run rendering stays on the status route."""
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        rows = deps.store.list_agent_sessions_for_pane(owner, pane_id)
        if workspace_id:
            try:
                _resolve_window_project(deps.store, owner_id=owner, workspace_id=workspace_id, pane_id=pane_id)
            except ValueError:
                rows = []
        latest = rows[-1] if rows else None
        if latest is None:
            return JSONResponse({"ok": True, "session": None, "version": "empty"})
        merge_state = None
        if deps.agent_sessions is not None and str(latest.get("status") or "") in {"done", "merged"}:
            try: merge_state = await deps.agent_sessions.merge_state(owner_id=owner, session_id=str(latest.get("session_id") or ""))
            except Exception: merge_state = None
        return JSONResponse({
            "ok": True,
            "session": {
                "session_id": latest.get("session_id"),
                "status": latest.get("status"),
                "created_at": latest.get("created_at"),
                "updated_at": latest.get("updated_at"),
                "merge_state": merge_state,
            },
            "version": f"{latest.get('session_id')}:{latest.get('status')}:{latest.get('updated_at')}:{bool((merge_state or {}).get('pending'))}",
        })

    @app.get("/vibelab/panes/{pane_id}/export.md")
    async def vibelab_agent_export(
        request: Request, pane_id: str, workspace_id: str = "",
    ) -> Response:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        workspace = deps.store.get_workspace(owner, workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="vibelab_project_not_found")
        _workspace, _pane, project = _resolve_window_project(
            deps.store, owner_id=owner, workspace_id=workspace_id, pane_id=pane_id,
        )
        sessions = deps.store.list_agent_sessions_for_pane(owner, pane_id)
        lines = ["# Vibe:Lab", "", f"- Agent: {project.get('name') or '—'}", "- Fenstertyp: Coding-Agent", ""]
        for index, session in enumerate(sessions, 1):
            status = _agent_status_text(request, session.get("status"))
            started = format_display_timestamp(session.get("created_at"), request_display_timezone(request, deps.get_settings()), language=_lang(request))
            ended = format_display_timestamp(session.get("updated_at"), request_display_timezone(request, deps.get_settings()), language=_lang(request))
            cost = f"~{float(session.get('cost_usd') or 0):.2f} $" if session.get("cost_usd") else (f"~{round(int(session.get('token_count') or 0) / 1000)}k Tokens" if session.get("token_count") else "—")
            used_effort = _text(request, f"effort.{session.get('effort_used') or 'default'}", str(session.get('effort_used') or 'default'))
            requested_effort = _text(request, f"effort.{session.get('effort') or 'default'}", str(session.get('effort') or 'default'))
            lines.extend((f"## Lauf {index}", "", f"- Agent: {session.get('agent_type') or '—'}", f"- Verwendetes Modell: {session.get('model_used') or 'Codex-Standard'} · {used_effort} · {cost}", f"- Angefordertes Modell: {session.get('model') or 'Codex-Standard'} · {requested_effort}", f"- Autonomie: {session.get('autonomy') or '—'}", f"- Session: {session.get('session_id') or '—'}", f"- Branch: {session.get('branch') or '—'}", f"- Beginn: {started}", f"- Ende: {ended}", f"- Status: {status}", ""))
            events = deps.store.list_agent_events(owner, str(session.get("session_id") or ""))
            approvals = deps.store.list_agent_approvals(owner, str(session.get("session_id") or ""))
            transcript = _agent_transcript(request, events, approvals, terminal=True)
            for turn_index, turn in enumerate(_agent_turns(transcript), 1):
                lines.extend((f"### Runde {turn_index}", "", "#### Auftrag", "", redact_text(((turn.get('prompt') or {}).get('payload') or {}).get('text') or ''), "", "#### Verlauf", ""))
                for item in turn.get("timeline_items") or ():
                    row = item.get("row") or {}
                    payload = dict(row.get("payload") or {})
                    kind = str(row.get("event_type") or "") if item.get("kind") == "event" else "approval"
                    if kind == "reasoning_summary":
                        lines.extend(f"- Gedanke: {redact_text(_safe_agent_markdown(part, session.get('worktree')))}" for part in list(payload.get("parts") or ()) if str(part).strip())
                    elif kind == "command_execution":
                        command = redact_text(_timeline_command(payload.get("command")))
                        lines.extend(("- Befehl:", "", "```sh", command, "```")) if "\n" in command else lines.append(f"- Befehl: {command}")
                    elif kind == "file_change":
                        lines.extend(f"- Datei: {_timeline_path(change.get('path'), session.get('worktree'))}" for change in list(payload.get("changes") or ()) if isinstance(change, dict))
                answers = turn.get("answers") or ()
                lines.extend(("", "#### Antwort", "", "\n".join(redact_text(_safe_agent_markdown((row.get("payload") or {}).get("text"), session.get("worktree"))) for row in answers), ""))
                turn_approvals = [item.get("row") or {} for item in turn.get("timeline_items") or () if item.get("kind") == "approval"]
                if turn_approvals:
                    lines.extend(("#### Freigaben", ""))
                for row in turn_approvals:
                    action = _approval_display_action(dict(row.get("action") or {}), session.get("worktree"))
                    target = action.get("command") or action.get("display_path") or action.get("reason") or action.get("protocol_method") or "Aktion"
                    decided = format_display_timestamp(row.get("decided_at") or row.get("created_at"), request_display_timezone(request, deps.get_settings()), language=_lang(request))
                    lines.append(f"- {'✓ erlaubt' if row.get('state') == 'approved' else '✗ abgelehnt'} · {redact_text(target)} · {decided}")
                    lines.append("")
        filename = f"aria-vibelab-{re.sub(r'[^a-z0-9]+', '-', str(project.get('name') or 'project').lower()).strip('-') or 'project'}.md"
        return Response("\n".join(lines) + "\n", media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.post("/vibelab/agent/{session_id}/resume")
    async def vibelab_agent_resume(
        request: Request, session_id: str, prompt: str = Form(""),
    ) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            owner_id = deps.get_username_from_request(request)
            existing = deps.store.get_agent_session(owner_id, session_id)
            if existing is None:
                raise ValueError("vibelab_agent_session_not_found")
            if not str(existing.get("provider_thread_id") or "").strip():
                raise ValueError("vibelab_agent_resume_thread_missing")
            deps.store.restore_agent_session(owner_id, session_id)
            session = await deps.agent_sessions.resume(
                owner_id=owner_id, actor_role=_role(request),
                session_id=session_id, prompt=prompt, background=True,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({
            "ok": True, "session": session,
            "approvals": deps.store.list_agent_approvals(
                owner_id, session_id,
            ),
        })

    @app.post("/vibelab/agent/{session_id}/interrupt")
    async def vibelab_agent_interrupt(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            await deps.agent_sessions.interrupt(
                owner_id=deps.get_username_from_request(request), session_id=session_id,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, "status": "cancelled"})

    @app.post("/vibelab/agent/{session_id}/rewind")
    async def vibelab_agent_rewind(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            result = await deps.agent_sessions.rewind(
                owner_id=deps.get_username_from_request(request), session_id=session_id,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, **result})

    @app.post("/vibelab/panes/{pane_id}/archive-all")
    async def vibelab_archive_all(request: Request, pane_id: str) -> JSONResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        sessions = deps.store.list_agent_sessions_for_pane(owner, pane_id)
        if any(str(row.get("status")) in {"running", "waiting_approval"} for row in sessions):
            return JSONResponse({"ok": False, "error": "Erst stoppen"}, status_code=409)
        identifiers = []
        for row in sessions:
            if deps.store.archive_agent_session(owner, str(row["session_id"]), reason="clear"):
                identifiers.append(str(row["session_id"]))
        return JSONResponse({"ok": True, "count": len(identifiers), "session_ids": identifiers})

    @app.post("/vibelab/agent/{session_id}/discard")
    async def vibelab_agent_discard(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            await deps.agent_sessions.discard_changes(
                owner_id=deps.get_username_from_request(request), session_id=session_id,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, "status": "discarded"})

    @app.post("/vibelab/agent/{session_id}/turn/hide")
    async def vibelab_agent_turn_hide(
        request: Request, session_id: str, prompt_event_id: int = Form(...),
    ) -> JSONResponse:
        """Remove one turn from the run view; the coding agent's own memory is not touched."""
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        try:
            hidden = deps.store.hide_agent_turn(owner, session_id, int(prompt_event_id))
        except ValueError as exc:
            status = 404 if "not_found" in str(exc) else 409
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=status)
        return JSONResponse({"ok": True, "hidden": hidden})

    @app.post("/vibelab/agent/{session_id}/handover")
    async def vibelab_agent_handover_request(request: Request, session_id: str) -> JSONResponse:
        """Ask the run's own agent for a short handover (a normal, visible turn)."""
        _require_admin(request)
        if deps.agent_sessions is None:
            return JSONResponse({"ok": False, "error": _text(request, "agent.unavailable", "The coding-agent service is unavailable.")}, status_code=503)
        owner = deps.get_username_from_request(request)
        prompt = _text(
            request, "handover.prompt",
            "Write a handover for a NEW, fresh run that continues this work without this conversation. Keep it short (about 40 lines at most), "
            "in these sections: Goal; Current state (what is done); Decisions and why; Open points; Important files; How to check the state "
            "(commands). Do not include credentials. Do not change any files in this turn.",
        )
        try:
            session = await deps.agent_sessions.request_handover(
                owner_id=owner, actor_role=_role(request), session_id=session_id, prompt=prompt,
            )
        except Exception as exc:
            status = 404 if "not_found" in str(exc) else 409
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=status)
        return JSONResponse({"ok": True, "session": {"session_id": session.get("session_id"), "status": session.get("status")}})

    @app.get("/vibelab/agent/{session_id}/handover")
    async def vibelab_agent_handover_brief(request: Request, session_id: str) -> JSONResponse:
        """The newest handover answer of this run (raw text) so the owner can review it in the new-run composer."""
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        session = deps.store.get_agent_session(owner, session_id)
        if session is None:
            return JSONResponse({"ok": False, "error": "vibelab_agent_session_not_found"}, status_code=404)
        events = deps.store.list_agent_events(owner, session_id)
        last_prompt = max((i for i, row in enumerate(events) if row.get("event_type") == "user_prompt" and (row.get("payload") or {}).get("kind") == "handover"), default=-1)
        if last_prompt < 0:
            return JSONResponse({"ok": False, "error": "vibelab_handover_missing"}, status_code=404)
        later = events[last_prompt + 1:]
        next_prompt = next((i for i, row in enumerate(later) if row.get("event_type") == "user_prompt"), len(later))
        answer = "\n".join(
            str((row.get("payload") or {}).get("text") or "")
            for row in later[:next_prompt]
            if row.get("event_type") == "assistant_delta" and (row.get("payload") or {}).get("phase") == "final_answer"
        ).strip()
        if not answer:
            return JSONResponse({"ok": False, "error": "vibelab_handover_missing", "pending": str(session.get("status") or "") == "running"}, status_code=404)
        return JSONResponse({"ok": True, "brief": redact_text(answer)[:12_000]})

    @app.post("/vibelab/agent/{session_id}/archive")
    async def vibelab_agent_archive(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        session = deps.store.get_agent_session(owner, session_id)
        if session is None:
            return JSONResponse({"ok": False, "error": "vibelab_agent_session_not_found"}, status_code=404)
        changed = deps.store.archive_agent_session(owner, session_id, reason="manual")
        await deps.service.record_run_management(
            owner_id=owner, project_id=str(session["project_id"]), action="archive",
            outcome="archived" if changed else "unchanged",
        )
        return JSONResponse({"ok": True, "archived": changed})

    @app.post("/vibelab/agent/{session_id}/note")
    async def vibelab_agent_save_note(request: Request, session_id: str) -> JSONResponse:
        """Save one finished run (task + result) as a note. Owner-scoped; the notes service is reached through a port."""
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        session = deps.store.get_agent_session(owner, session_id)
        if session is None:
            return JSONResponse({"ok": False, "error": "vibelab_agent_session_not_found"}, status_code=404)
        if deps.save_note is None:
            return JSONResponse({"ok": False, "error": "vibelab_notes_unavailable"}, status_code=503)
        prompt = str(session.get("prompt") or "").strip()
        result = str(session.get("result") or "").strip()
        if not result or result == "worker_restart":      # the restart sweep's marker is a status, not a result
            return JSONResponse({"ok": False, "error": "vibelab_agent_note_empty", "message": _text(request, "agent.note_empty", "Dieser Lauf hat noch kein Ergebnis zum Speichern.")}, status_code=409)
        project = deps.store.get_project(owner, str(session.get("project_id") or "")) if hasattr(deps.store, "get_project") else None
        project_name = str((project or {}).get("name") or "").strip()
        now = datetime.now(timezone.utc)
        stamp = now.strftime("%Y-%m-%d %H:%M")
        heading_task = _text(request, "agent.note_task", "Aufgabe")
        heading_result = _text(request, "agent.note_result", "Ergebnis")
        kind = str(session.get("agent_type") or "agent").capitalize()
        body = "\n".join([
            _text(request, "agent.note_intro", "Gespeichert aus einem Vibe:Lab-Lauf ({agent}) am {stamp} UTC.", agent=kind, stamp=stamp),
            "", f"## {heading_task}", "", prompt or "—", "", f"## {heading_result}", "", result, "",
        ])
        title = _text(request, "agent.note_title", "{project} · {agent} · {stamp}", project=project_name or "Vibe:Lab", agent=kind, stamp=stamp)
        try:
            note = deps.save_note(owner, title=title, body=body, folder=f"Vibe-Lab/{now:%Y-%m}", tags=["vibelab", "agent", str(session.get("agent_type") or "agent")])
        except Exception as error:  # noqa: BLE001 - surface the notes service's own message, never a stack trace
            return JSONResponse({"ok": False, "error": "vibelab_agent_note_failed", "message": str(error)[:200]}, status_code=409)
        return JSONResponse({"ok": True, "note_id": note.get("note_id"), "title": note.get("title"), "folder": note.get("folder"), "link": note.get("link")})

    @app.post("/vibelab/panes/{pane_id}/note")
    async def vibelab_llm_pane_save_note(request: Request, pane_id: str) -> JSONResponse:
        """Save an LLM window's conversation as a note (the pane's own history, owner-scoped)."""
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        if deps.save_note is None:
            return JSONResponse({"ok": False, "error": "vibelab_notes_unavailable"}, status_code=503)
        rows = [
            row for row in deps.load_chat_history(owner)
            if str(row.get("pane_id") or "") == pane_id and str(row.get("role") or "").lower() in {"user", "assistant"} and str(row.get("text") or "").strip()
        ]
        if not rows:
            return JSONResponse({"ok": False, "error": "vibelab_pane_note_empty", "message": _text(request, "pane.note_empty", "In diesem Fenster gibt es noch keinen Chat zum Speichern.")}, status_code=409)
        now = datetime.now(timezone.utc)
        stamp = now.strftime("%Y-%m-%d %H:%M")
        lines = [_text(request, "pane.note_intro", "Gespeichert aus einem Vibe:Lab-Chatfenster am {stamp} UTC.", stamp=stamp), ""]
        for row in rows:
            label = _text(request, "pane.note_user", "Du") if str(row.get("role")).lower() == "user" else "ARIA"
            lines += [f"### {label}", "", str(row.get("text") or "").strip(), ""]
        title = _text(request, "pane.note_title", "Vibe:Lab-Chat · {stamp}", stamp=stamp)
        try:
            note = deps.save_note(owner, title=title, body="\n".join(lines), folder=f"Vibe-Lab/{now:%Y-%m}", tags=["vibelab", "chat"])
        except Exception as error:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "vibelab_pane_note_failed", "message": str(error)[:200]}, status_code=409)
        return JSONResponse({"ok": True, "note_id": note.get("note_id"), "title": note.get("title"), "folder": note.get("folder"), "link": note.get("link")})

    @app.post("/vibelab/panes/{pane_id}/archive-older")
    async def vibelab_archive_older(request: Request, pane_id: str) -> JSONResponse:
        _require_admin(request)
        identifiers = deps.store.archive_older_agent_sessions(
            deps.get_username_from_request(request), pane_id,
        )
        return JSONResponse({"ok": True, "count": len(identifiers), "session_ids": identifiers})

    @app.post("/vibelab/agent/{session_id}/restore")
    async def vibelab_agent_restore(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        session = deps.store.get_agent_session(owner, session_id)
        if session is None:
            return JSONResponse({"ok": False, "error": "vibelab_agent_session_not_found"}, status_code=404)
        changed = deps.store.restore_agent_session(owner, session_id)
        await deps.service.record_run_management(
            owner_id=owner, project_id=str(session["project_id"]), action="restore",
            outcome="restored" if changed else "unchanged",
        )
        return JSONResponse({"ok": True, "restored": changed})

    @app.post("/vibelab/agent/{session_id}/delete-preview")
    async def vibelab_agent_delete_preview(
        request: Request, session_id: str, include_dev_history: bool = Form(False),
    ) -> JSONResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        try:
            preview = deps.store.preview_agent_session_delete(
                owner, session_id, include_dev_history=include_dev_history,
            )
            session = deps.store.get_agent_session(owner, session_id) or {}
            project, agent, workspace = await deps.service.workspace_path(
                owner_id=owner, project_id=str(session.get("project_id") or ""),
            )
            remote_preview = await deps.service.remote.preview_agent_run_cleanup(
                ssh_ref=str(agent["ssh_ref"]), project_path=workspace,
                worktree=str(preview["worktree"]), branch=str(preview["branch"]),
                provider_thread_id=str(preview["provider_thread_id"]),
            )
            if dict(session.get("diagnostic") or {}).get("merge_undone"):
                remote_preview = {**dict(remote_preview), "unmerged_warning": True}      # Git still calls an undone merge "merged"
            preview = deps.store.update_agent_session_delete_preview(
                owner, str(preview["preview_token"]), remote_preview,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, **preview})

    @app.post("/vibelab/agent/delete-preview-batch")
    async def vibelab_agent_delete_preview_batch(
        request: Request, session_ids: str = Form(""),
        include_dev_history: bool = Form(True),
    ) -> JSONResponse:
        """Build one owner-scoped preview for an archive selection.

        Each run keeps its own durable token and exact Qdrant event-id set, so
        the confirmation can be retried without broad project deletion.
        """
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        identifiers = tuple(dict.fromkeys(
            value.strip() for value in str(session_ids).split(",") if value.strip()
        ))[:50]
        if not identifiers:
            return JSONResponse({"ok": False, "error": _text(request, "archive.select_runs", "Select at least one run.")}, status_code=422)
        previews: list[dict[str, Any]] = []
        try:
            for session_id in identifiers:
                preview = deps.store.preview_agent_session_delete(
                    owner, session_id, include_dev_history=include_dev_history,
                )
                session = deps.store.get_agent_session(owner, session_id) or {}
                _project, agent, workspace = await deps.service.workspace_path(
                    owner_id=owner, project_id=str(session.get("project_id") or ""),
                )
                remote_preview = await deps.service.remote.preview_agent_run_cleanup(
                    ssh_ref=str(agent["ssh_ref"]), project_path=workspace,
                    worktree=str(preview["worktree"]), branch=str(preview["branch"]),
                    provider_thread_id=str(preview["provider_thread_id"]),
                )
                previews.append(deps.store.update_agent_session_delete_preview(
                    owner, str(preview["preview_token"]), remote_preview,
                ))
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({
            "ok": True, "items": previews,
            "totals": {
                "runs": len(previews),
                "events": sum(int(item.get("counts", {}).get("events", 0)) for item in previews),
                "approvals": sum(int(item.get("counts", {}).get("approvals", 0)) for item in previews),
                "dev_history": sum(int(item.get("dev_history_count", 0)) for item in previews),
                "session_files": sum(len(item.get("remote", {}).get("session_files", [])) for item in previews),
            },
        })

    @app.post("/vibelab/agent/delete")
    async def vibelab_agent_delete(
        request: Request, preview_token: str = Form(...), confirmation: str = Form("delete"),
        confirm_unmerged: bool = Form(False),
    ) -> JSONResponse:
        _require_admin(request)
        owner = deps.get_username_from_request(request)
        try:
            preview = deps.store.get_agent_session_delete_preview(owner, preview_token)
            if confirmation != "delete":
                raise ValueError("vibelab_delete_confirmation_invalid")
            session = deps.store.get_agent_session(owner, str(preview["session_id"])) or {}
            if str(session.get("status") or "") in {"running", "waiting_approval"}:
                raise ValueError("vibelab_agent_run_active")           # the dialog is not the only way here: enforce it on the server
            if bool(dict(preview.get("remote") or {}).get("unmerged_warning")) and not confirm_unmerged:
                raise ValueError("vibelab_delete_unmerged_confirmation_required")
            _project, agent, workspace = await deps.service.workspace_path(
                owner_id=owner, project_id=str(session.get("project_id") or ""),
            )
            remote = dict(preview.get("remote") or {})
            remote_result = await deps.service.remote.delete_agent_run_artifacts(
                ssh_ref=str(agent["ssh_ref"]), project_path=workspace,
                worktree=str(preview["worktree"]), branch=str(preview["branch"]),
                provider_thread_id=str(preview["provider_thread_id"]),
                session_files=tuple(str(value) for value in remote.get("session_files", [])),
            )
            result = deps.store.delete_archived_agent_session(owner, preview_token)
            if preview.get("include_dev_history") and deps.service.dev_history is not None:
                await deps.service.dev_history.delete_ids(
                    owner_id=owner, project_id=str(preview.get("project_id") or session.get("project_id") or ""),
                    event_ids=tuple(str(value) for value in preview.get("dev_event_ids") or ()),
                )
            await deps.service.record_run_management(
                owner_id=owner, project_id=str(session.get("project_id") or ""), action="delete",
                outcome=f"deleted run {preview['session_id']}",
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, "remote": remote_result, **result})

    @app.get("/vibelab/agent/{session_id}/diff")
    async def vibelab_agent_diff(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            diff = await deps.agent_sessions.diff(
                owner_id=deps.get_username_from_request(request), session_id=session_id,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        session = deps.store.get_agent_session(deps.get_username_from_request(request), session_id) or {}
        if not str(diff or "").strip():
            diff = _text(
                request, "agent.no_changes",
                "No changes in {branch} since {base}.",
                branch=session.get("branch") or "—",
                base=str(session.get("base_commit") or _text(request, "agent.base_commit_unknown", "unknown base commit"))[:80],
            )
        return JSONResponse({"ok": True, "diff": diff})

    @app.post("/vibelab/agent/{session_id}/merge-preview")
    async def vibelab_agent_merge_preview(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            result = await deps.agent_sessions.request_merge(
                owner_id=deps.get_username_from_request(request), session_id=session_id,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc), "code": str(exc).partition(":")[0]}, status_code=422)
        return JSONResponse({"ok": True, **result})

    @app.get("/vibelab/agent/{session_id}/project-state")
    async def vibelab_agent_project_state(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            files = await deps.agent_sessions.project_open_changes(
                owner_id=deps.get_username_from_request(request), session_id=session_id,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, "files": files})

    @app.post("/vibelab/agent/{session_id}/project-state/save")
    async def vibelab_agent_project_state_save(request: Request, session_id: str) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            result = await deps.agent_sessions.save_project_state(
                owner_id=deps.get_username_from_request(request), session_id=session_id,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, **result})

    @app.post("/vibelab/agent/merge/{token}")
    async def vibelab_agent_merge_confirm(request: Request, token: str) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            result = await deps.agent_sessions.confirm_merge(
                owner_id=deps.get_username_from_request(request), token=token,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, **result})

    @app.post("/vibelab/agent/{session_id}/merge-undo")
    async def vibelab_agent_merge_undo(request: Request, session_id: str, merge_hash: str = Form(...)) -> JSONResponse:
        _require_admin(request)
        if deps.agent_sessions is None:
            raise HTTPException(status_code=503, detail="vibelab_agent_unavailable")
        try:
            result = await deps.agent_sessions.undo_merge(
                owner_id=deps.get_username_from_request(request), session_id=session_id,
                merge_hash=merge_hash,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, **result})

    @app.websocket("/vibelab/terminal/{pane_id}")
    async def vibelab_terminal(websocket: WebSocket, pane_id: str) -> None:
        origin = str(websocket.headers.get("origin") or "")
        if origin and urlsplit(origin).netloc != str(websocket.headers.get("host") or ""):
            await websocket.close(code=4403)
            return
        auth = deps.get_auth_session(websocket) if deps.get_auth_session else None
        if not auth or str(auth.get("role") or "").lower() != "admin":
            await websocket.close(code=4403)
            return
        owner = str(auth.get("username") or "")
        if deps.get_user_record is not None:
            try:
                current = deps.get_user_record(owner)
            except Exception:
                current = None          # fail closed: a store error is not a reason to open a login shell
            if not current or not bool(current.get("active")) or str(current.get("role") or "").lower() != "admin":
                await websocket.close(code=4403)
                return
        workspace_id = str(websocket.query_params.get("workspace_id") or "")
        try:
            _workspace, pane, project = _resolve_window_project(
                deps.store, owner_id=owner, workspace_id=workspace_id, pane_id=pane_id,
            )
            if str(pane.get("pane_type")) != "terminal":
                raise ValueError("vibelab_terminal_wrong_pane_type")
        except Exception as exc:
            await websocket.accept()
            await websocket.send_json({
                "type": "error", "error": "terminal_window_unavailable",
                "message": _text(
                    websocket, "terminal.window_unavailable",
                    "Terminal window or project is unavailable.",
                ),
                "reason": str(exc),
            })
            await websocket.close(code=4404)
            return
        project_id = str(project["project_id"])
        lease = None
        terminal_key: tuple[str, ...] = (owner, pane_id, project_id)
        await websocket.accept()
        try:
            _project, agent, workspace = await deps.service.workspace_path(
                owner_id=owner, project_id=project_id,
            )
            terminal_key = (
                owner, pane_id, project_id, str(agent.get("ssh_ref") or ""), workspace,
            )
            async def open_terminal() -> Any:
                return await deps.service.remote.open_pty(
                    ssh_ref=str(agent["ssh_ref"]), cwd=workspace, columns=100, rows=30,
                )
            lease, reattached = await _TERMINALS.acquire(terminal_key, open_terminal)
            await websocket.send_json({
                "type": "session", "session_id": lease.session_id,
                "reattached": reattached,
            })
            for sequence, text_value in lease.replay():
                await websocket.send_json({"type": "output", "data": text_value, "sequence": sequence, "replay": True})
            await deps.service.record_terminal_session(
                owner_id=owner, project_id=project_id, state="reattached" if reattached else "started",
            )
            started = last_activity = time.monotonic()
            sent_sequence = lease.sequence
            receive_task = __import__("asyncio").create_task(websocket.receive_json())
            while not lease.transport.closed:
                if time.monotonic() - last_activity > 30 * 60 or time.monotonic() - started > 8 * 60 * 60:
                    await websocket.send_json({
                        "type": "closed", "reason": "timeout",
                        "message": _text(websocket, "terminal.timeout", "Terminal timed out. Reconnect."),
                    })
                    break
                output_task = __import__("asyncio").create_task(lease.output_ready.wait())
                done, _pending = await __import__("asyncio").wait(
                    {receive_task, output_task}, timeout=1.0,
                    return_when=__import__("asyncio").FIRST_COMPLETED,
                )
                packet = None
                if receive_task in done:
                    packet = receive_task.result()
                    receive_task = __import__("asyncio").create_task(websocket.receive_json())
                if output_task not in done:
                    output_task.cancel()
                if packet is not None:
                    last_activity = time.monotonic()
                    if packet.get("type") == "input":
                        await lease.transport.write(str(packet.get("data") or "").encode("utf-8")[:65_536])
                    elif packet.get("type") == "resize":
                        await lease.transport.resize(int(packet.get("cols") or 100), int(packet.get("rows") or 30))
                    elif packet.get("type") == "close":
                        await _TERMINALS.close(terminal_key)
                        await websocket.send_json({
                            "type": "closed", "reason": "user",
                            "message": _text(websocket, "terminal.ended", "Terminal session ended. You can reconnect."),
                        })
                        break
                for sequence, output in lease.replay(sent_sequence):
                    last_activity = time.monotonic()
                    sent_sequence = sequence
                    await websocket.send_json({"type": "output", "data": output, "sequence": sequence})
                lease.output_ready.clear()
            if not receive_task.done():
                receive_task.cancel()
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            try:
                await websocket.send_json({
                    "type": "error", "error": type(exc).__name__,
                    "message": _text(websocket, "terminal.interrupted", "Terminal connection interrupted. Reconnect."),
                })
            except Exception:
                pass
        finally:
            await _TERMINALS.release(terminal_key)
            await deps.service.record_terminal_session(
                owner_id=owner, project_id=project_id, state="detached",
            )

    @app.get("/vibelab/folders")
    async def vibelab_folders(
        request: Request, coding_agent_ref: str = "", ssh_ref: str = "",
        root: str = "", path: str = "",
    ) -> JSONResponse:
        _require_admin(request)
        try:
            if coding_agent_ref:
                listings = await deps.service.browse_project_directories(
                    coding_agent_ref=coding_agent_ref, path=path,
                )
            else:
                profiles = {
                    row["ref"] for row in _ssh_profile_rows(deps.get_settings())
                }
                if ssh_ref not in profiles:
                    raise ValueError("vibelab_ssh_connection_not_found")
                browser = getattr(deps.service.remote, "browse_directories", None)
                if not callable(browser):
                    raise RuntimeError("vibelab_folder_browser_unavailable")
                listings = [await browser(ssh_ref=ssh_ref, root=root, path=path)]
        except Exception as exc:
            return JSONResponse(
                {"ok": False, "error": _error_text(request, exc)}, status_code=422,
            )
        return JSONResponse({
            "ok": True,
            "roots": [
                {
                    "root": row.root,
                    "current_path": row.current_path,
                    "relative_path": row.relative_path,
                    "parent_path": row.parent_path,
                    "home_path": row.home_path,
                    "directories": list(row.directories),
                    "exists": row.exists,
                    "is_git_repo": row.is_git_repo,
                    "branch": row.branch,
                    "broad_root_warning": row.root in {"/", row.home_path},
                }
                for row in listings
            ],
        })

    @app.post("/vibelab/projects/git-setup-preview")
    async def vibelab_git_setup_preview(
        request: Request, coding_agent_ref: str = Form(...),
        project_folder: str = Form(...),
    ) -> JSONResponse:
        _require_admin(request)
        try:
            preview = await deps.service.git_setup_preview(
                coding_agent_ref=coding_agent_ref, project_folder=project_folder,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, **preview})

    @app.post("/vibelab/projects/git-setup-apply")
    async def vibelab_git_setup_apply(
        request: Request, coding_agent_ref: str = Form(...),
        project_folder: str = Form(...), ignores: str = Form(""),
        confirmation: str = Form(""),
    ) -> JSONResponse:
        _require_admin(request)
        try:
            result = await deps.service.git_setup_apply(
                coding_agent_ref=coding_agent_ref, project_folder=project_folder,
                ignores=tuple(value.strip() for value in ignores.splitlines() if value.strip()),
                confirmation=confirmation,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=422)
        return JSONResponse({"ok": True, **result})

    @app.get("/vibelab/history/context")
    async def vibelab_history_context(
        request: Request, project_id: str, limit: int = 20,
    ) -> JSONResponse:
        try:
            rows = await deps.service.project_context(
                owner_id=deps.get_username_from_request(request),
                project_id=project_id,
                limit=limit,
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": _error_text(request, exc)}, status_code=404)
        return JSONResponse({"ok": True, "items": rows})

    @app.post("/vibelab/history/preview")
    async def vibelab_history_preview(
        request: Request, project_id: str = Form(...), event_id: str = Form(""),
        event_type: str = Form(""), since: float | None = Form(None),
        before: float | None = Form(None), oldest: int = Form(0),
    ) -> JSONResponse:
        preview = await deps.service.preview_dev_delete(
            owner_id=deps.get_username_from_request(request), project_id=project_id,
            event_id=event_id, event_type=event_type, since=since, before=before, oldest=oldest,
        )
        return JSONResponse(preview)

    @app.post("/vibelab/history/delete")
    async def vibelab_history_delete(
        request: Request, project_id: str = Form(...), preview_token: str = Form(...),
    ) -> JSONResponse:
        removed = await deps.service.delete_dev_preview(
            owner_id=deps.get_username_from_request(request), project_id=project_id,
            preview_token=preview_token,
        )
        return JSONResponse({"ok": True, "removed": removed})

    @app.post("/vibelab/projects/delete")
    async def vibelab_project_delete(
        request: Request, project_id: str = Form(...), confirmation_name: str = Form(...),
        normal_chat_action: str = Form(...),
    ) -> RedirectResponse:
        try:
            await deps.service.delete_project(
                owner_id=deps.get_username_from_request(request), project_id=project_id,
                confirmation_name=confirmation_name, normal_chat_action=normal_chat_action,
            )
        except Exception as exc:
            return _redirect(f"/vibelab/projects/{project_id}", error=_error_text(request, exc))
        message_key = "project_deleted_unlinked" if normal_chat_action == "unlink" else "project_deleted"
        fallback = (
            "Project deleted; normal chats were kept without the project link."
            if normal_chat_action == "unlink"
            else "Project deleted; normal chat history was kept."
        )
        return _redirect("/vibelab/projects", info=_text(request, message_key, fallback))

    @app.get("/config/connections/coding-agent", response_class=HTMLResponse)
    async def coding_agent_connections(
        request: Request, info: str = "", error: str = "", return_to: str = "",
    ) -> HTMLResponse:
        _require_admin(request)
        return deps.templates.TemplateResponse(
            request=request, name=_template("config_connections_coding_agent.html", "config_connections_coding_agent.html"),
            context={
                "title": _text(request, "agents.title", "Coding-Agent connections"),
                "agents": _coding_agent_rows(deps.store, deps.get_settings()),
                "info": info, "error": error,
                "return_to": _safe_return_to(return_to),
                "username": deps.get_username_from_request(request),
            },
        )

    @app.get("/config/connections/coding-agent/new", response_class=HTMLResponse)
    async def coding_agent_new(request: Request, return_to: str = "") -> HTMLResponse:
        _require_admin(request)
        return deps.templates.TemplateResponse(
            request=request, name=_template("config_connections_coding_agent_form.html", "config_connections_coding_agent_form.html"),
            context=coding_agent_form_context(
                request, agent=None, return_to=return_to,
            ),
        )

    @app.get("/config/connections/coding-agent/{ref}", response_class=HTMLResponse)
    async def coding_agent_detail(
        request: Request, ref: str, info: str = "", error: str = "", return_to: str = "",
    ) -> HTMLResponse:
        _require_admin(request)
        agent = deps.store.get_coding_agent(ref)
        if agent is None:
            return _redirect("/config/connections/coding-agent", error=_text(request, "agent_missing", "Connection not found"))
        return deps.templates.TemplateResponse(
            request=request, name=_template("config_connections_coding_agent_form.html", "config_connections_coding_agent_form.html"),
            context=coding_agent_form_context(
                request, agent=agent, info=info, error=error, return_to=return_to,
            ),
        )

    @app.post("/config/connections/coding-agent/save")
    async def coding_agent_save(
        request: Request, ref: str = Form(""), ssh_ref: str = Form(""),
        agent_type: str = Form("codex"), binary_path: str = Form(""),
        allowed_roots: str = Form(""),
        budget_usd: float = Form(0.0),
        inactivity_timeout_minutes: int = Form(10), total_timeout_minutes: int = Form(60),
        handover_hint_usd: float = Form(1.0),
        return_to: str = Form(""),
    ) -> Any:
        form_values = {
            "ref": ref, "ssh_ref": ssh_ref, "agent_type": agent_type,
            "binary_path": binary_path,
            "allowed_roots": [value.strip() for value in allowed_roots.splitlines() if value.strip()],
            "budget_usd": budget_usd,
            "inactivity_timeout_minutes": inactivity_timeout_minutes,
            "total_timeout_minutes": total_timeout_minutes,
            "handover_hint_usd": handover_hint_usd,
        }
        try:
            _require_admin(request)
            settings = deps.get_settings()
            if ssh_ref not in (getattr(getattr(settings, "connections", None), "ssh", {}) or {}):
                raise ValueError("vibelab_ssh_connection_not_found")
            roots = [value.strip() for value in allowed_roots.splitlines() if value.strip()]
            row = deps.store.save_coding_agent(
                actor_role=_role(request), ref=ref, ssh_ref=ssh_ref, agent_type=agent_type,
                binary_path=binary_path or agent_type,
                allowed_roots=roots,
                budget_usd=budget_usd,
                inactivity_timeout_seconds=max(1, inactivity_timeout_minutes) * 60,
                total_timeout_seconds=max(1, total_timeout_minutes) * 60,
                handover_hint_usd=handover_hint_usd,
            )
            snapshot = await deps.service.test_coding_agent(
                actor_role=_role(request), ref=str(row["ref"]),
            )
        except Exception as exc:
            message = _error_text(request, exc)
            field = _coding_agent_field_error(exc)
            if not str(ref or "").strip():
                field = "ref"
            return deps.templates.TemplateResponse(
                request=request,
                name=_template("config_connections_coding_agent_form.html", "config_connections_coding_agent_form.html"),
                context=coding_agent_form_context(
                    request, agent=None, form_values=form_values,
                    field_errors={field: message}, error=message,
                    return_to=return_to,
                ),
                status_code=422,
            )
        message = _text(request, "agent_saved", "Connection saved")
        if snapshot.get("available"):
            message += " " + _text(
                request, "agent_test_ok", "Capability test complete: {version}",
                version=snapshot.get("version") or "unknown",
            )
        safe_return = _safe_return_to(return_to)
        if safe_return:
            return _redirect(
                _append_query(safe_return, coding_agent_ref=str(row["ref"])), info=message,
            )
        return _redirect(f"/config/connections/coding-agent/{row['ref']}", info=message)

    @app.post("/config/connections/coding-agent/test")
    async def coding_agent_test(request: Request, ref: str = Form(...)) -> RedirectResponse:
        try:
            _require_admin(request)
            snapshot = await deps.service.test_coding_agent(actor_role=_role(request), ref=ref)
        except Exception as exc:
            return _redirect(f"/config/connections/coding-agent/{ref}", error=_error_text(request, exc))
        state = _text(request, "agent_test_ok", "Capability test complete: {version}", version=snapshot.get("version") or "unknown")
        return _redirect(f"/config/connections/coding-agent/{ref}", info=state)
