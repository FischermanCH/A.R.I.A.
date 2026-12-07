from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
import secrets
import time
from fastapi.templating import Jinja2Templates

from aria.modules import module_template_name
from aria.modules.chat_surface.actions import build_chat_quick_actions
from aria.modules.platform_primitives.display_time import (
    format_display_timestamp,
    request_display_timezone_with_source,
)
from aria.modules.platform_primitives.i18n import I18NStore


SettingsGetter = Callable[[], Any]
UsernameResolver = Callable[[Request], str]
AuthSessionResolver = Callable[[Request], dict[str, Any] | None]
SessionIdResolver = Callable[[Request], str]
StoredRecipeManifestLoader = Callable[[], tuple[list[dict[str, Any]], list[str]]]
RoleSanitizer = Callable[[str | None], str]
StoredRecipeProgressHintsBuilder = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
ChatHistoryLoader = Callable[[str], list[dict[str, Any]]]
AgentJobNoticeReconciler = Callable[[str], Awaitable[int]]
AgentJobLister = Callable[[str], list[dict[str, Any]]]
TurnMemoryPreviewer = Callable[[str, list[str]], Awaitable[list[dict[str, str]]]]
TurnMemoryForgetter = Callable[[str, list[str]], Awaitable[int]]
MemoryDayGetter = Callable[[], str]
CookieSecureResolver = Callable[..., bool]
CookieValueResolver = Callable[[Request, str], str]
CookieSetter = Callable[..., None]
_CHAT_SURFACE_I18N = I18NStore(Path(__file__).resolve().parents[2] / "i18n")


def _chat_groups(chats: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups = {"pinned": [], "today": [], "week": [], "older": []}
    now = datetime.now(timezone.utc)
    for chat in chats:
        if bool(chat.get("pinned")):
            groups["pinned"].append(chat)
            continue
        try:
            updated = datetime.fromisoformat(str(chat.get("updated_at") or "").replace("Z", "+00:00"))
            updated = updated if updated.tzinfo else updated.replace(tzinfo=timezone.utc)
            age_days = (now.date() - updated.astimezone(timezone.utc).date()).days
        except (TypeError, ValueError):
            age_days = 999999
        groups["today" if age_days <= 0 else "week" if age_days <= 7 else "older"].append(chat)
    return groups


_FOLDER_ERRORS = {"chat_folder_name_required", "chat_folder_name_exists", "chat_folder_depth_exceeded", "chat_folder_cycle", "chat_folder_not_found", "chat_not_found"}


def _safe_return(value: object, default: str = "/chats") -> str:
    """Only same-site absolute paths are valid redirect targets (never ``//host`` or a scheme)."""
    text = str(value or "").strip()
    return text if text.startswith("/") and not text.startswith("//") and "\\" not in text and "\n" not in text and "\r" not in text else default


def _with_query(url: str, **params: str) -> str:
    base, _, query = url.partition("?")
    pairs = [part for part in query.split("&") if part and part.split("=", 1)[0] not in params]
    pairs += [f"{key}={value}" for key, value in params.items() if value]
    return base + ("?" + "&".join(pairs) if pairs else "")


def _folder_view(folders: list[dict[str, Any]], chats: list[dict[str, Any]], *, prune_empty: bool) -> dict[str, Any]:
    """Nested folder tree + flat option list for the /chats page. ``prune_empty`` drops folders without a shown chat."""
    by_id = {str(row["id"]): row for row in folders}
    children_of: dict[str | None, list[dict[str, Any]]] = {}
    for row in folders:
        parent = row.get("parent_id") if row.get("parent_id") in by_id else None
        children_of.setdefault(parent, []).append(row)
    own: dict[str, list[dict[str, Any]]] = {}
    loose: list[dict[str, Any]] = []
    for chat in chats:
        folder_id = str(chat.get("folder_id") or "")
        (own.setdefault(folder_id, []) if folder_id in by_id else loose).append(chat)

    def build(row: dict[str, Any], depth: int, prefix: list[str], seen: frozenset[str]) -> dict[str, Any] | None:
        folder_id = str(row["id"])
        if folder_id in seen:
            return None
        names = prefix + [str(row["name"])]
        kids = [node for child in children_of.get(folder_id, []) if (node := build(child, depth + 1, names, seen | {folder_id}))]
        mine = own.get(folder_id, [])
        total = len(mine) + sum(int(kid["total"]) for kid in kids)
        if prune_empty and total == 0:
            return None
        ids = {folder_id}.union(*[kid["ids"] for kid in kids]) if kids else {folder_id}
        return {"folder": row, "depth": depth, "path": " / ".join(names), "children": kids, "chats": mine, "total": total, "ids": ids}

    roots = [node for row in children_of.get(None, []) if (node := build(row, 1, [], frozenset()))]
    options: list[dict[str, Any]] = []

    def flatten(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            options.append({"id": str(node["folder"]["id"]), "path": node["path"], "depth": node["depth"], "ids": node["ids"]})
            flatten(node["children"])

    flatten(roots)
    return {"roots": roots, "loose": loose, "options": options, "has_folders": bool(folders)}


def _localise_job_notice(row: dict[str, Any], language: str) -> None:
    """Render durable job state in the viewer's language, including old notices."""
    intent = str(row.get("badge_intent") or "")
    text = str(row.get("text") or "")
    job_id = str(row.get("agent_job_id") or "").strip()
    link_label = _CHAT_SURFACE_I18N.t(language, "pipeline.agent_job_link", "View job →")
    if job_id:
        link = f"[{link_label}](/jobs/panel?job={job_id}#job-{job_id})"
    else:
        old_link = text[text.rfind("\n\n") + 2 :] if "\n\n" in text else ""
        target = old_link.rsplit("](", 1)[-1].rstrip(")") if "](" in old_link else "/jobs/panel"
        link = f"[{link_label}]({target})"
    if intent == "agent_job_cancelled":
        template = _CHAT_SURFACE_I18N.t(language, "pipeline.agent_job_cancelled_notice", "⏹ Background task cancelled. Steps already completed remain in place.\n\n{link}")
        row["text"] = template.format(link=link)
    elif intent == "agent_job_error":
        first = text.split("\n\n", 1)[0]
        reason = first.split(":", 1)[1].strip() if ":" in first else first.lstrip("⚠️ ")
        template = _CHAT_SURFACE_I18N.t(language, "pipeline.agent_job_error_notice", "⚠️ Background task failed: {reason}\n\n{link}")
        row["text"] = template.format(reason=reason or "unknown_error", link=link)
    elif intent == "agent_job_done":
        # The stored body IS the answer (shown in full since alpha1105). The old code rebuilt the
        # notice from the FIRST paragraph only (and everything after its first ":"), which cut a
        # multi-paragraph answer down to a teaser — or to nothing when that paragraph ended with
        # ":" — every time the chat was reloaded. Keep the body untouched; only swap the trailing
        # job-link paragraph for the viewer-language one.
        head, separator, tail = text.rpartition("\n\n")
        if separator and tail.lstrip().startswith("[") and "](" in tail:
            body = head
            # Notices stored before alpha1105 wrap the result in the localised "✅ … finished:"
            # template. Recognise that wrapper from the i18n template itself (in every shipped
            # language), keep the WHOLE result (not just the first paragraph) and re-wrap it in
            # the viewer's language. A body without that wrapper IS the answer and stays as is.
            for known in _CHAT_SURFACE_I18N.available_languages():
                template = _CHAT_SURFACE_I18N.t(known, "pipeline.agent_job_done_notice", "")
                prefix = template.split("{result}", 1)[0] if "{result}" in template else ""
                if prefix and body.startswith(prefix):
                    wrapper = _CHAT_SURFACE_I18N.t(language, "pipeline.agent_job_done_notice", template)
                    body = wrapper.format(result=body[len(prefix):].strip(), warning="", link="").rstrip()
                    break
            row["text"] = f"{body}\n\n{link}"


@dataclass(frozen=True)
class ChatSurfaceRouteDeps:
    base_dir: Path
    templates: Jinja2Templates
    get_settings: SettingsGetter
    get_username_from_request: UsernameResolver
    get_auth_session_from_request: AuthSessionResolver
    ensure_session_id: SessionIdResolver
    load_stored_recipe_manifests: StoredRecipeManifestLoader
    sanitize_role: RoleSanitizer
    build_client_recipe_progress_hints: StoredRecipeProgressHintsBuilder
    load_chat_history: ChatHistoryLoader
    reconcile_agent_job_notices: AgentJobNoticeReconciler
    current_memory_day: MemoryDayGetter
    cookie_should_be_secure: CookieSecureResolver
    request_cookie_value: CookieValueResolver
    set_response_cookie: CookieSetter
    session_cookie: str
    list_agent_jobs: AgentJobLister | None = None
    chat_store: Any | None = None
    preview_turn_memories: TurnMemoryPreviewer | None = None
    forget_turn_memories: TurnMemoryForgetter | None = None


def reattach_active_chat_jobs(
    chat_history: list[dict[str, Any]], *, active_chat_id: str,
    jobs: list[dict[str, Any]], language: str,
) -> list[dict[str, Any]]:
    """Append missing in-flight jobs belonging to the active chat exactly once."""

    history_agent_job_ids = {
        str(item.get("agent_job_id") or "")
        for item in chat_history
        if isinstance(item, dict) and str(item.get("agent_job_id") or "").strip()
    }
    recovered_text = _CHAT_SURFACE_I18N.t(
        language, "chat.agent_job_recovered", "The task is continuing in the background.",
    )
    for job in reversed(jobs):
        job_id = str(job.get("job_id") or "").strip()
        context = job.get("delivery_context") or {}
        if (
            not job_id or job_id in history_agent_job_ids
            or str(job.get("status") or "") not in {"running", "detached"}
            or not isinstance(context, dict)
            or str(context.get("chat_id") or "") != str(active_chat_id)
        ):
            continue
        timestamp = float(job.get("updated_at") or time.time())
        chat_history.extend([
            {
                "role": "user", "text": str(job.get("goal") or ""),
                "timestamp": timestamp, "agent_job_id": "",
            },
            {
                "role": "assistant", "text": recovered_text,
                "badge_icon": "⏳", "badge_intent": "agent_job_detached",
                "badge_tokens": 0, "badge_cost_usd": "n/a", "badge_duration": "0.0",
                "badge_details": [], "timestamp": timestamp,
                "agent_job_id": job_id, "agent_job_notice": False,
            },
        ])
        history_agent_job_ids.add(job_id)
    return chat_history


def register_chat_surface_routes(app: FastAPI, deps: ChatSurfaceRouteDeps) -> None:
    pending_turn_deletions: dict[str, dict[str, Any]] = {}
    def _chat_surface_template(template_name: str) -> str:
        resolved = module_template_name("chat_surface", template_name)
        if resolved is None:
            raise RuntimeError(f"chat_surface template is not registered: {template_name}")
        return resolved

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        settings = deps.get_settings()
        secure_cookie = deps.cookie_should_be_secure(request, public_url=str(settings.aria.public_url or ""))
        username = deps.get_username_from_request(request)
        session_id = deps.ensure_session_id(request)
        auth = deps.get_auth_session_from_request(request) or {}
        stored_recipe_manifests, _ = deps.load_stored_recipe_manifests()
        recipe_trigger_hints: list[str] = []
        seen_hints: set[str] = set()
        lang = str(getattr(request.state, "lang", "de") or "de")
        for manifest in stored_recipe_manifests:
            recipe_name = str(manifest.get("name", "") or "").strip()
            recipe_id = str(manifest.get("id", "") or "").strip()
            names = [value for value in [recipe_name.lower(), recipe_id.replace("-", " ").lower()] if value]
            for item in names:
                if not item or len(item) < 3 or item in seen_hints:
                    continue
                seen_hints.add(item)
                recipe_trigger_hints.append(item)
        if username:
            try:
                await deps.reconcile_agent_job_notices(username)
            except Exception:
                pass
        chat_history = [
            row for row in (deps.load_chat_history(username) if username else [])
            if str(row.get("source_surface") or "") != "vibelab"
        ]
        chats = deps.chat_store.list_chats(username) if username and deps.chat_store else []
        active_chat_id = deps.chat_store._active_chat_id(username) if username and deps.chat_store else ""
        active_chat = next((row for row in chats if row["id"] == active_chat_id), None)
        if username and active_chat_id and deps.list_agent_jobs:
            try:
                active_jobs = deps.list_agent_jobs(username)
            except Exception:
                active_jobs = []
            chat_history = reattach_active_chat_jobs(
                chat_history, active_chat_id=active_chat_id,
                jobs=active_jobs, language=lang,
            )
        terminal_agent_job_ids = {
            str(item.get("agent_job_id", "") or "")
            for item in chat_history
            if isinstance(item, dict)
            and str(item.get("badge_intent", "") or "") in {
                "agent_job_done", "agent_job_error", "agent_job_cancelled",
            }
        }
        display_timezone, display_timezone_source = request_display_timezone_with_source(
            request, settings
        )
        for item in chat_history:
            if not isinstance(item, dict):
                continue
            _localise_job_notice(item, lang)
            item["display_timestamp"] = format_display_timestamp(
                item.get("timestamp"),
                display_timezone,
                language=lang,
            )
        auth_role = deps.sanitize_role(auth.get("role"))
        client_recipe_progress_hints = deps.build_client_recipe_progress_hints(stored_recipe_manifests)
        chat_quick_actions = build_chat_quick_actions(lang)
        response = deps.templates.TemplateResponse(
            request=request,
            name=_chat_surface_template("chat.html"),
            context={
                "title": settings.ui.title,
                "username": username,
                "recipe_trigger_hints": sorted(recipe_trigger_hints, key=len, reverse=True),
                "recipe_progress_hints": client_recipe_progress_hints,
                "skill_trigger_hints": sorted(recipe_trigger_hints, key=len, reverse=True),
                "skill_progress_hints": client_recipe_progress_hints,
                "chat_quick_actions": chat_quick_actions,
                "terminal_agent_job_ids": terminal_agent_job_ids,
                "active_memory_day": deps.current_memory_day(),
                "debug_mode": bool(settings.ui.debug_mode),
                "active_session_id": session_id,
                "auth_role": auth_role,
                "chat_history": chat_history,
                "display_timezone": display_timezone,
                "display_timezone_source": display_timezone_source,
                "chats": chats,
                "chat_groups": _chat_groups(chats),
                "active_chat": active_chat,
            },
        )
        if not deps.request_cookie_value(request, deps.session_cookie):
            deps.set_response_cookie(
                response,
                request,
                deps.session_cookie,
                session_id,
                max_age=60 * 60 * 24 * 7,
                secure=secure_cookie,
                httponly=False,
            )
        return response

    def _owner(request: Request) -> str:
        owner = deps.get_username_from_request(request)
        if not owner:
            raise KeyError("chat_owner_missing")
        return owner

    @app.post("/chats/new")
    async def chat_new(request: Request) -> RedirectResponse:
        form = await request.form()
        try:
            deps.chat_store.create_chat(_owner(request), make_active=True, folder_id=str(form.get("folder_id") or "") or None)
        except KeyError:
            return RedirectResponse(_with_query("/chats", folder_error="chat_folder_not_found"), status_code=303)
        return RedirectResponse("/", status_code=303)

    def _folder_redirect(form: Any, error: str = "") -> RedirectResponse:
        target = _safe_return(form.get("return_to"), "/chats")
        return RedirectResponse(_with_query(target, folder_error=error if error in _FOLDER_ERRORS else ""), status_code=303)

    @app.post("/chats/folders/new")
    async def chat_folder_new(request: Request) -> RedirectResponse:
        form = await request.form(); error = ""
        try:
            deps.chat_store.create_folder(_owner(request), str(form.get("name") or ""), parent_id=str(form.get("parent_id") or "") or None)
        except (KeyError, ValueError) as exc:
            error = str(exc.args[0] if exc.args else "")
        return _folder_redirect(form, error)

    @app.post("/chats/folders/{folder_id}/rename")
    async def chat_folder_rename(request: Request, folder_id: str) -> RedirectResponse:
        form = await request.form(); error = ""
        try:
            deps.chat_store.rename_folder(_owner(request), folder_id, str(form.get("name") or ""))
        except (KeyError, ValueError) as exc:
            error = str(exc.args[0] if exc.args else "")
        return _folder_redirect(form, error)

    @app.post("/chats/folders/{folder_id}/move")
    async def chat_folder_move(request: Request, folder_id: str) -> RedirectResponse:
        form = await request.form(); error = ""
        try:
            deps.chat_store.move_folder(_owner(request), folder_id, str(form.get("parent_id") or "") or None)
        except (KeyError, ValueError) as exc:
            error = str(exc.args[0] if exc.args else "")
        return _folder_redirect(form, error)

    @app.post("/chats/folders/{folder_id}/delete")
    async def chat_folder_delete(request: Request, folder_id: str) -> RedirectResponse:
        form = await request.form(); error = ""
        try:
            deps.chat_store.delete_folder(_owner(request), folder_id)
        except KeyError as exc:
            error = str(exc.args[0] if exc.args else "")
        return _folder_redirect(form, error)

    @app.post("/chats/{chat_id}/activate")
    async def chat_activate(request: Request, chat_id: str) -> RedirectResponse:
        deps.chat_store.set_active_chat(_owner(request), chat_id)
        return RedirectResponse("/", status_code=303)

    @app.get("/chats/{chat_id}/queue")
    async def chat_queue_get(request: Request, chat_id: str) -> JSONResponse:
        owner = _owner(request)
        if not deps.chat_store.get_chat(owner, chat_id):
            return JSONResponse({"ok": False, "error": "chat_not_found"}, status_code=404)
        return JSONResponse({"ok": True, "items": deps.chat_store.get_queue(owner, chat_id)})

    @app.post("/chats/{chat_id}/queue")
    async def chat_queue_replace(request: Request, chat_id: str) -> JSONResponse:
        owner = _owner(request)
        try:
            payload = await request.json()
            items = payload.get("items")
            if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
                raise ValueError("chat_queue_invalid")
            deps.chat_store.replace_queue(owner, chat_id, items)
        except KeyError:
            return JSONResponse({"ok": False, "error": "chat_not_found"}, status_code=404)
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "chat_queue_invalid"}, status_code=422)
        return JSONResponse({"ok": True})

    @app.post("/chats/{chat_id}/action")
    async def chat_action(request: Request, chat_id: str) -> RedirectResponse:
        form = await request.form(); action = str(form.get("action") or "")
        owner = _owner(request)
        if action == "rename": deps.chat_store.rename_chat(owner, chat_id, str(form.get("title") or ""))
        elif action == "pin": deps.chat_store.pin_chat(owner, chat_id, str(form.get("pinned") or "1") == "1")
        elif action == "archive": deps.chat_store.archive_chat(owner, chat_id)
        elif action == "delete": deps.chat_store.delete_chat(owner, chat_id)
        elif action == "move":
            try: deps.chat_store.set_chat_folder(owner, chat_id, str(form.get("folder_id") or "") or None)
            except KeyError as exc: return _folder_redirect(form, str(exc.args[0] if exc.args else ""))
        return RedirectResponse(_safe_return(form.get("return_to"), "/"), status_code=303)

    @app.post("/chats/bulk")
    async def chats_bulk(request: Request) -> RedirectResponse:
        form = await request.form(); owner = _owner(request); action = str(form.get("action") or "")
        error = ""
        for chat_id in [str(value) for value in form.getlist("chat_id")]:
            if action == "archive": deps.chat_store.archive_chat(owner, chat_id)
            elif action == "delete": deps.chat_store.delete_chat(owner, chat_id)
            elif action == "move":
                try: deps.chat_store.set_chat_folder(owner, chat_id, str(form.get("folder_id") or "") or None)
                except KeyError as exc: error = str(exc.args[0] if exc.args else "")
        target = "/chats" + ("?filter=archived" if str(form.get("filter") or "") == "archived" else "")
        return RedirectResponse(_with_query(target, folder_error=error if error in _FOLDER_ERRORS else ""), status_code=303)

    @app.post("/chats/turns/delete-preview")
    async def chat_turn_delete_preview(request: Request) -> JSONResponse:
        form = await request.form(); owner = _owner(request)
        turn_id = str(form.get("turn_id") or "").strip(); through_end = str(form.get("through_end") or "0") == "1"
        preview = deps.chat_store.preview_round_deletion(owner, turn_id, through_end=through_end)
        turn_ids = [str(value) for value in preview["turn_ids"]]
        provenance_turn_ids = [str(value) for value in preview.get("provenance_turn_ids", turn_ids)]
        memories = await deps.preview_turn_memories(owner, provenance_turn_ids) if deps.preview_turn_memories else []
        token = secrets.token_urlsafe(24)
        pending_turn_deletions[token] = {"owner": owner, "turn_id": turn_id, "through_end": through_end, "turn_ids": turn_ids, "provenance_turn_ids": provenance_turn_ids, "expires": time.monotonic() + 30}
        return JSONResponse({"ok": True, "token": token, "turn_count": len(turn_ids), "memory_count": len(memories), "agent_job_ids": preview["agent_job_ids"]})

    @app.post("/chats/turns/delete-commit")
    async def chat_turn_delete_commit(request: Request) -> JSONResponse:
        form = await request.form(); owner = _owner(request); token = str(form.get("token") or "")
        pending = pending_turn_deletions.pop(token, None)
        if not pending or pending["owner"] != owner or float(pending["expires"]) < time.monotonic():
            return JSONResponse({"ok": False, "error": "turn_delete_token_invalid"}, status_code=409)
        current = deps.chat_store.preview_round_deletion(owner, pending["turn_id"], through_end=bool(pending["through_end"]))
        if list(current["turn_ids"]) != list(pending["turn_ids"]):
            return JSONResponse({"ok": False, "error": "turn_delete_state_changed"}, status_code=409)
        deps.chat_store.delete_round(owner, pending["turn_id"], through_end=bool(pending["through_end"]))
        forgotten = await deps.forget_turn_memories(owner, list(pending["provenance_turn_ids"])) if deps.forget_turn_memories else 0
        return JSONResponse({"ok": True, "removed": len(pending["turn_ids"]), "forgotten": forgotten})

    @app.post("/chats/turns/delete-cancel")
    async def chat_turn_delete_cancel(request: Request) -> JSONResponse:
        form = await request.form(); owner = _owner(request); token = str(form.get("token") or "")
        pending = pending_turn_deletions.get(token)
        if pending and pending["owner"] == owner:
            pending_turn_deletions.pop(token, None)
        return JSONResponse({"ok": True})

    @app.get("/chats", response_class=HTMLResponse)
    async def chats_page(request: Request) -> HTMLResponse:
        owner = _owner(request); archived = request.query_params.get("filter") == "archived"; query = str(request.query_params.get("q") or "").strip()
        rows = deps.chat_store.search_chats(owner, query) if query else deps.chat_store.list_chats(owner, include_archived=archived)
        rows = [row for row in rows if bool(row.get("archived_at")) == archived]
        language = str(getattr(request.state, "lang", "de") or "de")
        folders = deps.chat_store.list_folders(owner)
        view = _folder_view(folders, rows, prune_empty=archived)
        all_options = _folder_view(folders, [], prune_empty=False)["options"]
        if query:                       # search = flat result list; each hit names its folder
            names = {str(row["id"]): row for row in folders}
            for chat in rows:
                chain, current, seen = [], str(chat.get("folder_id") or ""), set()
                while current and current in names and current not in seen:
                    seen.add(current); chain.append(str(names[current]["name"])); current = str(names[current].get("parent_id") or "")
                chat["folder_path"] = " / ".join(reversed(chain))
        folder_error = str(request.query_params.get("folder_error") or "")
        return deps.templates.TemplateResponse(request=request, name=_chat_surface_template("chats.html"), context={"title": _CHAT_SURFACE_I18N.t(language, "chat_management.all_chats", "Alle Chats"), "username": owner, "chats": rows, "archived": archived, "query": query, "folder_view": view, "folder_options": all_options, "folder_error": folder_error if folder_error in _FOLDER_ERRORS else ""})
