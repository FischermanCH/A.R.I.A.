from __future__ import annotations

import asyncio
import importlib
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from aria.channels import api_token
from aria.channels.api import register_api_routes
import aria.modules.auth_ui.session as auth_session_helpers
from aria.modules.auth_ui.middleware import AuthMiddlewareDeps, register_auth_middleware
from aria.modules.auth_ui.routes import AuthSurfaceRouteDeps, register_auth_surface_routes
from aria.modules.activity_journal.runtime import wire_activity_journal
from aria.modules.activity_journal.routes import register_activity_journal_routes
from aria.modules.chat_execution_composition.flow import ChatExecutionDeps
from aria.modules.chat_execution_composition.routes import ChatExecutionRouteDeps, register_chat_execution_routes
from aria.modules.chat_surface.routes import ChatSurfaceRouteDeps, register_chat_surface_routes
from aria.modules.static_help_docs.routes import DocsSurfaceRouteDeps, register_docs_surface_routes
from aria.modules.inbound_event_storage.routes import InboundEventRouteDeps, register_inbound_event_routes
from aria.modules.config_ui.main_helpers import MainConfigHelperDeps, build_main_config_helpers
from aria.modules.navigation_shell.request_helpers import MainRequestHelperDeps, build_main_request_helpers
from aria.modules.navigation_shell.webapp import register_navigation_shell_public_routes
from aria.modules.runtime_bootstrap.support_helpers import MainRuntimeSupportDeps, build_main_runtime_support_helpers
from aria.modules.runtime_bootstrap.memory_helpers import MemoryRuntimeHelperDeps, build_memory_runtime_helpers
import aria.modules.runtime_bootstrap.manager as runtime_manager
from aria.modules.release_update.routes import SystemUpdateRouteDeps, register_system_update_routes
from aria.modules.stats_ui.activities import register_activities_routes
from aria.modules.auth_ui.cookies import CookieHelper
from aria.modules.config_ui.routes import ConfigRouteDeps, register_config_routes
from aria.modules.recipes_ui.stored_ui import build_client_recipe_progress_hints as _build_client_recipe_progress_hints
from aria.modules.navigation_shell.ui_helpers import (
    current_memory_day as _current_memory_day,
    daily_time_from_cron as _daily_time_from_cron,
    daily_time_to_cron as _daily_time_to_cron,
    exception_response as _exception_response,
    friendly_error_text as _friendly_error_text,
    intent_badge as _intent_badge,
    lang_flag as _lang_flag,
    lang_label as _lang_label,
    localized_doc_path as _localized_doc_path,
    parse_collection_day_suffix as _parse_collection_day_suffix,
    read_doc_text as _read_doc_text,
    render_assistant_message_html as _render_assistant_message_html,
    render_markdown_doc as _render_markdown_doc,
    replace_agent_name as _replace_agent_name,
)


class VersionedStaticFiles(StaticFiles):
    """Cache immutable, release-versioned static assets in the browser."""

    async def get_response(self, path: str, scope: dict[str, Any]) -> Response:
        response = await super().get_response(path, scope)
        query = scope.get("query_string", b"")
        if response.status_code == 200 and any(part.startswith(b"v=") and len(part) > 2 for part in query.split(b"&")):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response
from aria.modules.memory_admin_ui.routes import register_memories_routes
from aria.modules.navigation_shell.navigation import admin_nav_groups, canonical_parent_href, canonical_parent_section, config_hub_groups, context_nav_context, context_nav_items, nav_section_items, page_header_context, settings_nav_groups
from aria.modules.notes.routes import NotesRouteDeps, register_notes_routes
from aria.modules.native_toolcall_selftest.routes import NativeToolcallRouteDeps, register_native_toolcall_selftest_routes
from aria.modules.native_agent.trace_store import NativeTraceStore
from aria.modules.native_agent.pending_store import NativePendingStore
from aria.modules.native_agent.pipeline_bridge import warm_native_agent_local_state
from aria.modules.recipes_ui.routes import register_recipe_routes
from aria.modules.stats_ui.routes import _refresh_pricing_snapshot
from aria.modules import module_catalog_entries, module_route_path, module_route_prefix_path, module_shell_slots, module_static_asset_path
from aria.modules.stats_ui.routes import register_stats_routes
from aria.modules.vibelab.dev_history import QdrantDevHistory
from aria.modules.ssh_runtime.vibelab_workspace import SSHRemoteWorkspaceAdapter
from aria.modules.vibelab.routes import VibeLabRouteDeps, register_vibelab_routes, send_vibelab_event_alert
from aria.modules.chat_surface.actions import build_chat_quick_actions
from aria.modules.vibelab.service import VibeLabService
from aria.modules.vibelab.store import VibeLabStore
from aria.modules.vibelab.agent_runtime import AgentSessionService, ClaudeAgentAdapter, CodexAgentAdapter
from aria.modules.ssh_runtime.vibelab_agents import SSHStructuredAgentTransport
from aria.modules.auth_policy.access_policy import (
    can_access_advanced_config,
    can_access_settings,
    can_access_users,
    is_advanced_config_path,
    is_admin_only_path,
)
from aria.modules.action_confirmation.ledger import ActionConfirmationLedger
from aria.modules.chat_history_storage.store import FileChatHistoryStore
from aria.modules.capability_context.store import CapabilityContextStore
from aria.modules.connections_profiles.admin import (
    create_connection_profile,
    delete_connection_profile,
    get_inbound_webhook_token,
    list_connection_refs,
    resolve_connection_target,
    update_connection_profile,
)
from aria.modules.configuration_foundations.config import (
    Settings,
    get_master_key,
    get_or_create_runtime_secret,
    load_settings,
    normalize_ui_background,
    normalize_ui_theme,
    resolve_ui_background_asset_url,
)
from aria.modules.config_backup.backup import build_config_backup_payload
from aria.modules.config_backup.backup import summarize_config_backup_payload
from aria.modules.inbound_event_storage.store import InboundEventStore
from aria.modules.notes.index import NotesIndex
from aria.modules.notes.links import note_editor_path as _note_editor_path
from aria.modules.notes.store import NotesStore
from aria.modules.recipe_store.manifests import (
    _load_stored_recipe_manifests,
    _recipe_manifest_file,
    _refresh_recipe_trigger_index,
    _sanitize_recipe_id,
    _save_stored_recipe_manifest,
)
from aria.modules.discord_alerting.alerts import runtime_host_line, send_discord_alerts
from aria.modules.platform_primitives.i18n import I18NStore
from aria.modules.system_inventory.admin import rebuild_inventory_index
from aria.modules.runtime_diagnostics.runtime import build_runtime_diagnostics_with_retry
from aria.modules.system_inventory.managed_action_catalog import ensure_managed_action_catalog
from aria.modules.model_usage_observability.llm_audit import GLOBAL_LLM_AUDIT_LOG
from aria.modules.pipeline_orchestrator.pipeline import Pipeline
from aria.modules.connection_routing.admin import ensure_connection_routing_index_ready
from aria.modules.runtime_diagnostics.runtime import build_runtime_diagnostics
from aria.modules.integration_support.runtime_endpoint import cookie_should_be_secure
from aria.modules.release_update.helper_client import fetch_update_helper_status
from aria.modules.release_update.helper_client import helper_status_visual
from aria.modules.release_update.helper_client import resolve_update_helper_config
from aria.modules.release_update.helper_client import trigger_update_helper_run
from aria.modules.release_update.update_check import GITHUB_TOKEN_SECRET, run_update_check


BASE_DIR = Path(__file__).resolve().parent.parent


def _save_note_for_modules(owner: str, *, title: str, body: str, folder: str = "", tags: list[str] | None = None) -> dict[str, str]:
    """Neutral notes port for modules (Vibe:Lab saves a finished run through it; no module imports another module's store)."""
    note = NotesStore(BASE_DIR / "data" / "notes").save_note(owner, title=title, body=body, folder=folder, tags=list(tags or []))
    return {"note_id": note.note_id, "title": note.title, "folder": note.folder, "link": _note_editor_path(note.note_id)}
CHAT_HISTORY_DIR = BASE_DIR / "data" / "chat_history"
CAPABILITY_CONTEXT_PATH = BASE_DIR / "data" / "runtime" / "capability_context.json"
_RAW_CONFIG_CACHE: dict[str, Any] = {
    "path": "",
    "mtime_ns": -1,
    "size": -1,
    "data": None,
}
TEMPLATES = Jinja2Templates(directory=str(BASE_DIR / "aria" / "templates"))
USERNAME_COOKIE = "aria_username"
MEMORY_COLLECTION_COOKIE = "aria_memory_collection"
SESSION_COOKIE = "aria_session_id"
FORGET_PENDING_COOKIE = "aria_forget_pending"
CONNECTION_DELETE_PENDING_COOKIE = "aria_connection_delete_pending"
CONNECTION_CREATE_PENDING_COOKIE = "aria_connection_create_pending"
CONNECTION_UPDATE_PENDING_COOKIE = "aria_connection_update_pending"
UPDATE_PENDING_COOKIE = "aria_update_pending"
ROUTED_ACTION_PENDING_COOKIE = "aria_routed_action_pending"
AUTH_COOKIE = "aria_auth_session"
CSRF_COOKIE = "aria_csrf_token"
LANG_COOKIE = "aria_lang"
COOKIE_NAME_BASES: dict[str, str] = {
    "username": USERNAME_COOKIE,
    "memory_collection": MEMORY_COLLECTION_COOKIE,
    "session": SESSION_COOKIE,
    "forget_pending": FORGET_PENDING_COOKIE,
    "connection_delete_pending": CONNECTION_DELETE_PENDING_COOKIE,
    "connection_create_pending": CONNECTION_CREATE_PENDING_COOKIE,
    "connection_update_pending": CONNECTION_UPDATE_PENDING_COOKIE,
    "update_pending": UPDATE_PENDING_COOKIE,
    "routed_action_pending": ROUTED_ACTION_PENDING_COOKIE,
    "auth": AUTH_COOKIE,
    "csrf": CSRF_COOKIE,
    "lang": LANG_COOKIE,
}
COOKIE_KEY_BY_BASE = {value: key for key, value in COOKIE_NAME_BASES.items()}
LEGACY_COOKIE_FALLBACK_BASES: set[str] = {
    LANG_COOKIE,
}
AUTH_RELATED_COOKIE_BASES: tuple[str, ...] = (
    AUTH_COOKIE,
    CSRF_COOKIE,
    USERNAME_COOKIE,
    MEMORY_COLLECTION_COOKIE,
    SESSION_COOKIE,
    FORGET_PENDING_COOKIE,
    CONNECTION_DELETE_PENDING_COOKIE,
    CONNECTION_CREATE_PENDING_COOKIE,
    CONNECTION_UPDATE_PENDING_COOKIE,
    UPDATE_PENDING_COOKIE,
    ROUTED_ACTION_PENDING_COOKIE,
)
PREFERENCE_COOKIE_BASES: tuple[str, ...] = (
    LANG_COOKIE,
)
_COOKIE_HELPER = CookieHelper(
    cookie_name_bases=COOKIE_NAME_BASES,
    cookie_key_by_base=COOKIE_KEY_BY_BASE,
    legacy_cookie_fallback_bases=LEGACY_COOKIE_FALLBACK_BASES,
)
_cookie_scope_source = _COOKIE_HELPER.cookie_scope_source
_cookie_name = _COOKIE_HELPER.cookie_name
_cookie_names_for_request = _COOKIE_HELPER.cookie_names_for_request
_request_cookie_name = _COOKIE_HELPER.request_cookie_name
_request_cookie_value = _COOKIE_HELPER.request_cookie_value
_set_response_cookie = _COOKIE_HELPER.set_response_cookie
_delete_response_cookie = _COOKIE_HELPER.delete_response_cookie
_delete_response_cookie_variants = _COOKIE_HELPER.delete_response_cookie_variants
_clear_auth_related_cookies = partial(
    _COOKIE_HELPER.clear_auth_related_cookies,
    auth_related_cookie_bases=AUTH_RELATED_COOKIE_BASES,
    preference_cookie_bases=PREFERENCE_COOKIE_BASES,
)
_AUTH_SESSION_HELPER = auth_session_helpers.AuthSessionHelper(
    auth_cookie_name=AUTH_COOKIE,
    get_signing_secret=lambda: AUTH_SIGNING_SECRET,
    get_max_age_seconds=lambda: AUTH_SESSION_MAX_AGE_SECONDS,
    sanitize_username=lambda value: globals()["_sanitize_username"](value),
    sanitize_role=lambda value: globals()["_sanitize_role"](value),
    request_cookie_value=lambda request, base_name: _request_cookie_value(request, base_name),
    cookie_scope_source=lambda request=None, public_url="": _cookie_scope_source(request, public_url=public_url),
)
_encode_auth_session = _AUTH_SESSION_HELPER.encode_auth_session
_decode_auth_session = _AUTH_SESSION_HELPER.decode_auth_session
_decode_auth_session_with_reason = _AUTH_SESSION_HELPER.decode_auth_session_with_reason
_get_auth_session_from_request = _AUTH_SESSION_HELPER.get_auth_session_from_request
_get_auth_session_from_request_with_reason = _AUTH_SESSION_HELPER.get_auth_session_from_request_with_reason
_sanitize_auth_session_max_age_seconds = lambda value: auth_session_helpers.sanitize_auth_session_max_age_seconds(
    value,
    default_seconds=DEFAULT_AUTH_SESSION_MAX_AGE_SECONDS,
)
_new_csrf_token = auth_session_helpers.new_csrf_token
PROMPT_FILE_EDITOR_CATALOG: tuple[dict[str, str], ...] = (
    {
        "path": "prompts/persona.md",
        "label": "Persona",
        "group": "prompts",
        "mode": "edit",
    },
    {
        "path": "prompts/recipes/memory.md",
        "label": "Memory Prompt",
        "group": "prompts",
        "mode": "edit",
    },
    {
        "path": "prompts/recipes/memory_compress.md",
        "label": "Memory Compress Prompt",
        "group": "prompts",
        "mode": "edit",
    },
)
HELP_FILE_EDITOR_CATALOG: tuple[dict[str, Any], ...] = module_catalog_entries(
    "static_help_docs",
    "file_editor_entries",
)
if not HELP_FILE_EDITOR_CATALOG:
    raise RuntimeError("static_help_docs file_editor_entries catalog is not registered")
FILE_EDITOR_CATALOG: tuple[dict[str, Any], ...] = PROMPT_FILE_EDITOR_CATALOG + HELP_FILE_EDITOR_CATALOG
PRODUCT_DOC_CATALOG: tuple[dict[str, Any], ...] = module_catalog_entries("static_help_docs", "product_docs")
if not PRODUCT_DOC_CATALOG:
    raise RuntimeError("static_help_docs product_docs catalog is not registered")
PRODUCT_DOC_MAP = {entry["id"]: entry for entry in PRODUCT_DOC_CATALOG}
HELP_DOC_CATALOG: tuple[dict[str, Any], ...] = module_catalog_entries("static_help_docs", "help_docs")
if not HELP_DOC_CATALOG:
    raise RuntimeError("static_help_docs help_docs catalog is not registered")
HELP_DOC_MAP = {entry["id"]: entry for entry in HELP_DOC_CATALOG}
HELP_DOC_GROUPS: tuple[dict[str, Any], ...] = module_catalog_entries(
    "static_help_docs",
    "help_doc_groups",
    require_path=False,
)
if not HELP_DOC_GROUPS:
    raise RuntimeError("static_help_docs help_doc_groups catalog is not registered")
CONFIG_PATH = BASE_DIR / "config" / "config.yaml"
ERROR_INTERPRETER_PATH = BASE_DIR / "config" / "error_interpreter.yaml"
FORGET_SIGNING_SECRET = secrets.token_hex(32)
AUTH_SIGNING_SECRET = secrets.token_hex(32)
PENDING_ACTION_SIGNING_SECRET = secrets.token_hex(32)
DEFAULT_AUTH_SESSION_MAX_AGE_SECONDS = 60 * 60 * 12
AUTH_SESSION_MAX_AGE_SECONDS = DEFAULT_AUTH_SESSION_MAX_AGE_SECONDS
CONNECTION_PENDING_MAX_AGE_SECONDS = 60 * 10
LOGGER = logging.getLogger(__name__)
I18N = I18NStore(BASE_DIR / "aria" / "i18n")
CUSTOM_SKILL_DESC_I18N_FALLBACKS: dict[str, dict[str, str]] = {
    "Fuehrt apt Update/Upgrade auf zwei konfigurierten Servern aus und fasst das Ergebnis zusammen.": {
        "en": "Runs apt update/upgrade on two configured servers and summarizes the result.",
    },
}


class _DynamicProxy:
    def __init__(self, getter) -> None:  # type: ignore[no-untyped-def]
        self._getter = getter

    def __getattr__(self, name: str) -> Any:
        return getattr(self._getter(), name)

    def __bool__(self) -> bool:
        return bool(self._getter())

    def __repr__(self) -> str:
        return repr(self._getter())


def _schedule_mcp_startup_warmup(pipeline: Any, settings: Any) -> asyncio.Task[None] | None:
    config = getattr(settings, "agentic_loop", None)
    if not bool(getattr(config, "native_agent_mcp_enabled", False)):
        return None
    manager = getattr(pipeline, "_native_mcp_client", None)
    servers = getattr(manager, "servers", {})
    if manager is None or not any(
        bool(getattr(server, "enabled", False)) for server in dict(servers or {}).values()
    ):
        return None

    async def warmup() -> None:
        try:
            await manager.discover_all(refresh=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("MCP startup discovery failed (%s)", type(exc).__name__)

    return asyncio.create_task(warmup(), name="mcp-startup-discovery")


def _schedule_recipe_startup_warmup(pipeline: Any) -> asyncio.Task[None] | None:
    """Warm only the deterministic local recipe manifest cache."""

    refresh = getattr(pipeline, "_refresh_stored_recipe_runtime", None)
    if not callable(refresh):
        refresh = getattr(pipeline, "_load_stored_recipe_runtime", None)
    snapshot = getattr(pipeline, "_stored_recipe_runtime_snapshot", None)
    if not callable(refresh):
        return None

    async def warmup() -> None:
        try:
            loop = asyncio.get_running_loop()
            started = loop.time()
            rows = await asyncio.to_thread(refresh)
            cold_ms = max(0, round((loop.time() - started) * 1000))
            started = loop.time()
            if callable(snapshot):
                snapshot()
            else:
                await asyncio.to_thread(refresh)
            warm_ms = max(0, round((loop.time() - started) * 1000))
            pipeline._native_recipe_warmup = {
                "loaded": len(rows), "cold_ms": cold_ms, "warm_ms": warm_ms,
                "provider_calls": 0, "embedding_calls": 0,
            }
            LOGGER.info(
                "Recipe runtime cache warmup loaded=%s cold_ms=%s warm_ms=%s",
                len(rows), cold_ms, warm_ms,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("Recipe runtime cache warmup failed (%s)", type(exc).__name__)

    task = asyncio.create_task(warmup(), name="recipe-runtime-cache-warmup")
    pipeline._native_recipe_warmup_task = task
    return task


async def _close_mcp_sessions(pipeline: Any) -> None:
    manager = getattr(pipeline, "_native_mcp_client", None)
    close = getattr(manager, "close", None)
    if not callable(close):
        return
    try:
        await close()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        LOGGER.warning("MCP session shutdown failed (%s)", type(exc).__name__)

LLM_PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "ollama": {
        "label": "Ollama",
        "default_model": "ollama_chat/qwen3:8b",
        "default_api_base": "http://localhost:11434",
    },
    "litellm": {
        "label": "LiteLLM Proxy",
        "default_model": "openai/<modellname>",
        "default_api_base": "http://localhost:4000",
    },
    "openai": {
        "label": "OpenAI",
        "default_model": "openai/gpt-4o-mini",
        "default_api_base": "",
    },
    "anthropic": {
        "label": "Anthropic",
        "default_model": "anthropic/claude-3-5-sonnet-latest",
        "default_api_base": "",
    },
    "google": {
        "label": "Google",
        "default_model": "gemini/gemini-2.0-flash",
        "default_api_base": "",
    },
    "mistral": {
        "label": "Mistral",
        "default_model": "mistral/mistral-large-latest",
        "default_api_base": "",
    },
    "groq": {
        "label": "Groq",
        "default_model": "groq/llama-3.3-70b-versatile",
        "default_api_base": "",
    },
    "openrouter": {
        "label": "OpenRouter",
        "default_model": "openrouter/openai/gpt-4o-mini",
        "default_api_base": "https://openrouter.ai/api/v1",
    },
}

EMBEDDING_PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "ollama": {
        "label": "Ollama",
        "default_model": "ollama/nomic-embed-text",
        "default_api_base": "http://localhost:11434",
    },
    "litellm": {
        "label": "LiteLLM Proxy",
        "default_model": "openai/<embedding-model>",
        "default_api_base": "http://localhost:4000",
    },
    "openai": {
        "label": "OpenAI",
        "default_model": "text-embedding-3-small",
        "default_api_base": "",
    },
    "openrouter": {
        "label": "OpenRouter",
        "default_model": "openai/<embedding-model>",
        "default_api_base": "https://openrouter.ai/api/v1",
    },
}

def _build_app() -> FastAPI:
    global AUTH_SIGNING_SECRET, FORGET_SIGNING_SECRET, PENDING_ACTION_SIGNING_SECRET
    initial_settings: Settings = load_settings(CONFIG_PATH)
    global AUTH_SESSION_MAX_AGE_SECONDS
    AUTH_SESSION_MAX_AGE_SECONDS = _sanitize_auth_session_max_age_seconds(
        getattr(initial_settings.security, "session_max_age_seconds", DEFAULT_AUTH_SESSION_MAX_AGE_SECONDS)
    )
    get_or_create_runtime_secret("ARIA_MASTER_KEY", CONFIG_PATH)
    AUTH_SIGNING_SECRET = get_or_create_runtime_secret("ARIA_AUTH_SIGNING_SECRET", CONFIG_PATH)
    FORGET_SIGNING_SECRET = get_or_create_runtime_secret("ARIA_FORGET_SIGNING_SECRET", CONFIG_PATH)
    PENDING_ACTION_SIGNING_SECRET = get_or_create_runtime_secret("ARIA_PENDING_ACTION_SIGNING_SECRET", CONFIG_PATH)
    capability_context_store = CapabilityContextStore(CAPABILITY_CONTEXT_PATH)
    runtime_manager_instance = runtime_manager.RuntimeManager(
        base_dir=BASE_DIR,
        config_path=CONFIG_PATH,
        initial_settings=initial_settings,
        capability_context_store=capability_context_store,
    )
    settings = _DynamicProxy(runtime_manager_instance.get_settings)
    prompt_loader = _DynamicProxy(runtime_manager_instance.get_prompt_loader)
    usage_meter = _DynamicProxy(runtime_manager_instance.get_usage_meter)
    pipeline = _DynamicProxy(runtime_manager_instance.get_pipeline)
    _chat_lang = str(getattr(runtime_manager_instance.get_settings().ui, "language", "en") or "en")
    chat_history_store = FileChatHistoryStore(
        CHAT_HISTORY_DIR, max_messages=80,
        migrated_title=I18N.t(_chat_lang, "chat.migrated_history", "Bisheriger Verlauf"),
        new_chat_title=I18N.t(_chat_lang, "chat.new_chat", "Neuer Chat"),
    )
    vibelab_store = VibeLabStore(BASE_DIR / "data" / "modules" / "vibelab" / "vibelab.sqlite3")

    async def _append_agent_job_notice(user_id: str, **payload: Any) -> bool:
        job_id = str(payload.get("job_id") or "")
        # The detached exchange is persisted by the web route just after the
        # pipeline returns. A very fast background completion must follow it,
        # rather than racing ahead of it or being overwritten.
        if not str(payload.get("source_surface") or "").strip():
            for _ in range(40):
                if any(
                    str(row.get("agent_job_id") or "") == job_id
                    for row in chat_history_store.load_history(user_id)
                ):
                    break
                await asyncio.sleep(0.05)
        chat_history_store.append_assistant_notice(user_id, **payload)
        return chat_history_store.has_notice(
            user_id,
            job_id=job_id,
            event_key=str(payload.get("event_key") or ""),
        )

    def _wire_agent_job_notifier(target_pipeline: Pipeline) -> None:
        target_pipeline._agent_job_notifier = _append_agent_job_notice
        wire_activity_journal(target_pipeline)

    _wire_agent_job_notifier(runtime_manager_instance.get_pipeline())

    def _get_runtime_settings() -> Settings:
        return runtime_manager_instance.get_settings()

    def _get_runtime_pipeline() -> Pipeline:
        return runtime_manager_instance.get_pipeline()

    def _reload_runtime(*, ui_only: bool = False) -> None:
        global AUTH_SESSION_MAX_AGE_SECONDS
        if ui_only:      # alpha1170: appearance changes only need the new settings, not a rebuilt pipeline (that made saving slow)
            runtime_manager_instance.reload_settings_only()
            return
        try:
            previous_pipeline = runtime_manager_instance.get_pipeline()
            previous_mcp = getattr(previous_pipeline, "_native_mcp_client", None)
            new_settings = runtime_manager_instance.reload_runtime()
            reloaded_pipeline = runtime_manager_instance.get_pipeline()
            reloaded_pipeline._native_agent_secure_store_getter = _get_secure_store
            reloaded_pipeline._runtime_reload_callback = _reload_runtime
            _wire_agent_job_notifier(reloaded_pipeline)
            reloaded_mcp = getattr(reloaded_pipeline, "_native_mcp_client", None)
            inherit_cache = getattr(reloaded_mcp, "inherit_discovery_cache", None)
            if callable(inherit_cache) and previous_mcp is not None:
                inherit_cache(previous_mcp)
            _schedule_mcp_startup_warmup(reloaded_pipeline, new_settings)
            _schedule_recipe_startup_warmup(reloaded_pipeline)
            close_previous = getattr(previous_mcp, "close", None)
            if callable(close_previous):
                asyncio.create_task(close_previous(), name="mcp-runtime-reload-close")
            AUTH_SESSION_MAX_AGE_SECONDS = _sanitize_auth_session_max_age_seconds(
                getattr(new_settings.security, "session_max_age_seconds", DEFAULT_AUTH_SESSION_MAX_AGE_SECONDS)
            )
        except Exception as exc:
            LOGGER.exception("Runtime reload failed")
            lang = str(getattr(runtime_manager_instance.get_settings().ui, "language", "en") or "en")
            template = I18N.t(lang, "app.runtime_reload_failed", "Runtime reload failed: {error}")
            raise ValueError(template.format(error=exc)) from exc

    runtime_manager_instance.get_pipeline()._runtime_reload_callback = _reload_runtime

    _main_request_helpers = build_main_request_helpers(
        MainRequestHelperDeps(
            translate=lambda lang, key, default: I18N.t(lang, key, default),
            stored_recipe_desc_i18n_fallbacks=CUSTOM_SKILL_DESC_I18N_FALLBACKS,
            get_auth_session_from_request=lambda request: _get_auth_session_from_request(request),
            request_cookie_value=lambda request, base_name: _request_cookie_value(request, base_name),
            username_cookie=USERNAME_COOKIE,
        )
    )
    _format_recipe_routing_info = _main_request_helpers.format_recipe_routing_info
    _localize_stored_recipe_description = _main_request_helpers.localize_stored_recipe_description
    _sanitize_username = _main_request_helpers.sanitize_username
    _get_username_from_request = _main_request_helpers.get_username_from_request
    _sanitize_role = _main_request_helpers.sanitize_role
    _sanitize_collection_name = _main_request_helpers.sanitize_collection_name
    _sanitize_session_id = _main_request_helpers.sanitize_session_id
    _sanitize_csrf_token = _main_request_helpers.sanitize_csrf_token

    _memory_runtime_helpers = build_memory_runtime_helpers(
        MemoryRuntimeHelperDeps(
            base_dir=BASE_DIR,
            get_settings=_get_runtime_settings,
            sanitize_collection_name=_sanitize_collection_name,
            request_cookie_value=_request_cookie_value,
            session_cookie=SESSION_COOKIE,
            memory_collection_cookie=MEMORY_COLLECTION_COOKIE,
        )
    )
    _default_memory_collection_for_user = _memory_runtime_helpers.default_memory_collection_for_user
    _ensure_session_id = _memory_runtime_helpers.ensure_session_id
    _get_effective_memory_collection = _memory_runtime_helpers.get_effective_memory_collection
    _qdrant_dashboard_url = _memory_runtime_helpers.qdrant_dashboard_url
    _qdrant_overview = _memory_runtime_helpers.qdrant_overview

    _main_config_helpers = build_main_config_helpers(
        MainConfigHelperDeps(
            get_base_dir=lambda: BASE_DIR,
            get_config_path=lambda: CONFIG_PATH,
            get_error_interpreter_path=lambda: ERROR_INTERPRETER_PATH,
            file_editor_catalog=FILE_EDITOR_CATALOG,
            raw_config_cache=_RAW_CONFIG_CACHE,
        )
    )
    _list_file_editor_entries = _main_config_helpers.list_file_editor_entries
    _resolve_file_editor_entry = _main_config_helpers.resolve_file_editor_entry
    _resolve_file_editor_file = _main_config_helpers.resolve_file_editor_file
    _is_allowed_edit_path = _main_config_helpers.is_allowed_edit_path
    _list_editable_files = _main_config_helpers.list_editable_files
    _resolve_edit_file = _main_config_helpers.resolve_edit_file
    _resolve_prompt_file = _main_config_helpers.resolve_prompt_file
    _clear_raw_config_cache = _main_config_helpers.clear_raw_config_cache
    _read_raw_config = _main_config_helpers.read_raw_config
    _write_raw_config = _main_config_helpers.write_raw_config
    _enable_bootstrap_admin_mode_in_raw_config = _main_config_helpers.enable_bootstrap_admin_mode_in_raw_config
    _read_error_interpreter_raw = _main_config_helpers.read_error_interpreter_raw
    _parse_lines = _main_config_helpers.parse_lines
    _is_ollama_model = _main_config_helpers.is_ollama_model
    _sanitize_profile_name = _main_config_helpers.sanitize_profile_name
    _normalize_model_key = _main_config_helpers.normalize_model_key
    _sanitize_connection_name = _main_config_helpers.sanitize_connection_name
    _resolve_pricing_entry = _main_config_helpers.resolve_pricing_entry
    _load_models_from_api_base = _main_config_helpers.load_models_from_api_base
    _read_release_meta = _main_config_helpers.read_release_meta
    _get_update_status = lambda current_label, ttl_seconds=60 * 60 * 6: _main_config_helpers.get_update_status(
        current_label,
        ttl_seconds,
    )
    globals().update(
        {
            "_format_recipe_routing_info": _format_recipe_routing_info,
            "_localize_stored_recipe_description": _localize_stored_recipe_description,
            "_sanitize_username": _sanitize_username,
            "_get_username_from_request": _get_username_from_request,
            "_sanitize_role": _sanitize_role,
            "_sanitize_collection_name": _sanitize_collection_name,
            "_sanitize_session_id": _sanitize_session_id,
            "_sanitize_csrf_token": _sanitize_csrf_token,
            "_list_file_editor_entries": _list_file_editor_entries,
            "_resolve_file_editor_entry": _resolve_file_editor_entry,
            "_resolve_file_editor_file": _resolve_file_editor_file,
            "_is_allowed_edit_path": _is_allowed_edit_path,
            "_list_editable_files": _list_editable_files,
            "_resolve_edit_file": _resolve_edit_file,
            "_resolve_prompt_file": _resolve_prompt_file,
            "_clear_raw_config_cache": _clear_raw_config_cache,
            "_read_raw_config": _read_raw_config,
            "_write_raw_config": _write_raw_config,
            "_enable_bootstrap_admin_mode_in_raw_config": _enable_bootstrap_admin_mode_in_raw_config,
            "_read_error_interpreter_raw": _read_error_interpreter_raw,
            "_parse_lines": _parse_lines,
            "_is_ollama_model": _is_ollama_model,
            "_sanitize_profile_name": _sanitize_profile_name,
            "_normalize_model_key": _normalize_model_key,
            "_sanitize_connection_name": _sanitize_connection_name,
            "_resolve_pricing_entry": _resolve_pricing_entry,
            "_load_models_from_api_base": _load_models_from_api_base,
            "_read_release_meta": _read_release_meta,
            "_get_update_status": _get_update_status,
        }
    )

    _main_runtime_support_helpers = build_main_runtime_support_helpers(
        MainRuntimeSupportDeps(
            base_dir=BASE_DIR,
            config_path=CONFIG_PATH,
            read_raw_config=lambda: _read_raw_config(),
            get_settings=_get_runtime_settings,
            get_master_key=lambda path: globals().get("get_master_key", get_master_key)(path),
            sanitize_role=_sanitize_role,
            get_auth_session_from_request=lambda request: _get_auth_session_from_request(request),
            get_or_refresh_startup_diagnostics=runtime_manager_instance.get_or_refresh_startup_diagnostics,
            build_runtime_diagnostics=lambda: build_runtime_diagnostics(BASE_DIR, settings, usage_meter=usage_meter),
        )
    )
    _list_prompt_files = _main_runtime_support_helpers.list_prompt_files
    _get_profiles = _main_runtime_support_helpers.get_profiles
    _get_active_profile_name = _main_runtime_support_helpers.get_active_profile_name
    _set_active_profile = _main_runtime_support_helpers.set_active_profile
    _get_secure_store = _main_runtime_support_helpers.get_secure_store
    runtime_manager_instance.get_pipeline()._native_agent_secure_store_getter = _get_secure_store
    _get_auth_manager = _main_runtime_support_helpers.get_auth_manager
    _active_admin_count = _main_runtime_support_helpers.active_admin_count
    _get_runtime_preflight_data = _main_runtime_support_helpers.get_runtime_preflight_data
    _update_finished_after_session = _main_runtime_support_helpers.update_finished_after_session

    def _cron_part_matches(part: str, value: int, *, minimum: int, maximum: int) -> bool:
        clean = str(part or "").strip()
        if not clean:
            return False
        for raw_item in clean.split(","):
            item = raw_item.strip()
            if not item:
                continue
            step = 1
            base = item
            if "/" in item:
                base, raw_step = item.split("/", 1)
                try:
                    step = max(1, int(raw_step))
                except ValueError:
                    continue
            if base in {"", "*"}:
                start, end = minimum, maximum
            elif "-" in base:
                raw_start, raw_end = base.split("-", 1)
                try:
                    start, end = int(raw_start), int(raw_end)
                except ValueError:
                    continue
            else:
                try:
                    start = end = int(base)
                except ValueError:
                    continue
            start = max(minimum, start)
            end = min(maximum, end)
            if start <= value <= end and (value - start) % step == 0:
                return True
        return False

    def _cron_matches_now(cron: str, now: datetime) -> bool:
        parts = str(cron or "").strip().split()
        if len(parts) != 5:
            return False
        minute, hour, day, month, weekday = parts
        cron_weekday = (now.weekday() + 1) % 7
        weekday_matches = _cron_part_matches(weekday, cron_weekday, minimum=0, maximum=7)
        if not weekday_matches and cron_weekday == 0:
            weekday_matches = _cron_part_matches(weekday, 7, minimum=0, maximum=7)
        return (
            _cron_part_matches(minute, now.minute, minimum=0, maximum=59)
            and _cron_part_matches(hour, now.hour, minimum=0, maximum=23)
            and _cron_part_matches(day, now.day, minimum=1, maximum=31)
            and _cron_part_matches(month, now.month, minimum=1, maximum=12)
            and weekday_matches
        )

    async def _run_inventory_reindex_once(source: str) -> None:
        current_settings = _get_runtime_settings()
        cfg = getattr(current_settings, "inventory_index", None)
        if not bool(getattr(cfg, "enabled", True)):
            return
        LOGGER.info("Inventory index rebuild started source=%s", source)
        result = await rebuild_inventory_index(
            current_settings,
            usage_meter=getattr(pipeline, "usage_meter", None),
        )
        status = str(result.get("status", "unknown") or "unknown")
        message = str(result.get("message", "") or "")
        LOGGER.info("Inventory index rebuild finished source=%s status=%s message=%s", source, status, message)
        detail = str(result.get("detail", "") or "")
        if status == "error" and detail:
            LOGGER.warning("Inventory index rebuild detail source=%s detail=%s", source, detail)

    async def _run_inventory_reindex_scheduler() -> None:
        last_run_key = ""
        startup_checked = False
        while True:
            try:
                current_settings = _get_runtime_settings()
                cfg = getattr(current_settings, "inventory_index", None)
                if not bool(getattr(cfg, "enabled", True)):
                    await asyncio.sleep(60)
                    continue
                if not startup_checked:
                    startup_checked = True
                    if bool(getattr(cfg, "run_on_startup", False)):
                        await _run_inventory_reindex_once("startup")
                cron = str(getattr(cfg, "cron", "") or "").strip()
                timezone_name = str(getattr(cfg, "timezone", "") or "").strip() or "Europe/Zurich"
                try:
                    now = datetime.now(ZoneInfo(timezone_name))
                except ZoneInfoNotFoundError:
                    now = datetime.now(ZoneInfo("Europe/Zurich"))
                run_key = now.strftime("%Y%m%d%H%M")
                if cron and run_key != last_run_key and _cron_matches_now(cron, now):
                    last_run_key = run_key
                    await _run_inventory_reindex_once("schedule")
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning("Inventory index scheduler failed: %s", exc)
                await asyncio.sleep(60)

    startup_maintenance_task: asyncio.Task[None] | None = None
    inventory_reindex_task: asyncio.Task[None] | None = None
    mcp_warmup_task: asyncio.Task[None] | None = None
    recipe_warmup_task: asyncio.Task[None] | None = None
    data_hygiene_task: asyncio.Task[None] | None = None
    release_update_task: asyncio.Task[None] | None = None
    vibelab_agent_sessions: AgentSessionService | None = None

    async def _run_data_hygiene(source: str) -> dict[str, int]:
        current_settings = _get_runtime_settings()
        trace_cfg = getattr(current_settings, "native_trace", None)
        counts: dict[str, int] = {}
        trace_stats = await asyncio.to_thread(
            NativeTraceStore(
                BASE_DIR / "data" / "modules" / "native_agent",
                detail_level=str(getattr(trace_cfg, "detail_level", "minimal") or "minimal"),
                retention_days=int(getattr(trace_cfg, "retention_days", 7) or 7),
                max_mebibytes=int(getattr(trace_cfg, "max_mebibytes", 50) or 50),
            ).sweep
        )
        counts["traces"] = int(trace_stats.get("removed_retention", 0)) + int(trace_stats.get("removed_size", 0))
        token_days = int(getattr(current_settings.token_tracking, "retention_days", 90) or 0)
        token_stats = await pipeline.token_tracker.prune_old_entries(token_days)
        archive_stats = await asyncio.to_thread(pipeline.token_tracker.prune_archives)
        counts["token_rows"] = int(token_stats.get("removed", 0) or 0)
        counts["token_archives"] = int(archive_stats.get("removed", 0) or 0)
        audit_stats = await asyncio.to_thread(GLOBAL_LLM_AUDIT_LOG.prune_old_entries, 30)
        counts["llm_audit"] = int(audit_stats.get("removed", 0) or 0)
        inbound_stats = await asyncio.to_thread(
            inbound_event_store.prune_expired, retention_days=30, max_events_per_source=1000,
        )
        counts["inbound"] = int(inbound_stats.get("removed_age", 0)) + int(inbound_stats.get("removed_cap", 0))
        pending = getattr(pipeline, "_native_pending_store", None)
        if pending is None:
            pending = NativePendingStore(BASE_DIR / "data" / "runtime" / "native_pending_actions.sqlite3")
            pipeline._native_pending_store = pending
        counts["pending"] = int(await asyncio.to_thread(pending.prune_expired))
        ledger = getattr(pipeline, "_native_confirmation_ledger", None) or action_confirmation_ledger
        counts["confirmations"] = int(await asyncio.to_thread(ledger.prune_expired))
        chat_days = int(getattr(current_settings.agentic_loop, "chat_archive_retention_days", 90) or 90)
        counts["archived_chats"] = int(await asyncio.to_thread(chat_history_store.cleanup_archived, retention_days=chat_days))
        evidence = getattr(pipeline, "web_evidence_store", None)
        if evidence is not None:
            evidence_stats = await evidence.prune_expired()
            counts["web_evidence"] = int(evidence_stats.get("removed", 0) or 0)
        LOGGER.info(
            "Data hygiene sweep source=%s counts=%s", source,
            " ".join(f"{key}={value}" for key, value in sorted(counts.items())),
        )
        return counts

    async def _run_data_hygiene_scheduler() -> None:
        while True:
            try:
                current_settings = _get_runtime_settings()
                interval = max(
                    60, int(getattr(getattr(current_settings, "native_trace", None), "sweep_interval_seconds", 3600) or 3600),
                )
                await asyncio.sleep(interval)
                await _run_data_hygiene("periodic")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning("Data hygiene periodic sweep failed: %s", exc)
                await asyncio.sleep(60)

    def _github_update_token() -> str:
        store = _get_secure_store()
        return str(store.get_secret(GITHUB_TOKEN_SECRET, default="") or "") if store else ""

    def _release_check_interval() -> int:
        cfg = getattr(_get_runtime_settings(), "release_update", None)
        return min(
            6 * 60 * 60,
            max(60 * 60, int(getattr(cfg, "check_interval_seconds", 6 * 60 * 60) or 6 * 60 * 60)),
        )

    def _run_release_update_check(current_label: str, *, manual: bool = False) -> dict[str, Any]:
        return run_update_check(
            BASE_DIR,
            current_label=current_label,
            interval_seconds=_release_check_interval(),
            manual=manual,
            token_getter=_github_update_token,
        )

    async def _run_release_update_scheduler() -> None:
        while True:
            try:
                current_label = str(_read_release_meta(BASE_DIR).get("label", "") or "")
                await asyncio.to_thread(_run_release_update_check, current_label)
                await asyncio.sleep(_release_check_interval())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning("Release update background check failed: %s", exc)
                await asyncio.sleep(60 * 60)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):  # noqa: ANN202
        nonlocal inventory_reindex_task, mcp_warmup_task, recipe_warmup_task, startup_maintenance_task, data_hygiene_task, release_update_task
        try:
            interrupted_agent_jobs = pipeline.sweep_stale_agent_jobs()
        except Exception as exc:
            interrupted_agent_jobs = 0
            LOGGER.warning("Agent job startup sweep failed: %s", exc)
        if interrupted_agent_jobs:
            LOGGER.warning(
                "Marked %s stale native-agent jobs interrupted after worker restart",
                interrupted_agent_jobs,
            )
        warm_native_agent_local_state(
            pipeline,
            confirmation_ledger=action_confirmation_ledger,
        )
        if vibelab_agent_sessions is not None:
            interrupted_vibelab_sessions = vibelab_agent_sessions.sweep_orphaned()
            if interrupted_vibelab_sessions:
                LOGGER.warning(
                    "Marked %s stale Vibe:Lab agent sessions interrupted after worker restart",
                    interrupted_vibelab_sessions,
                )
        mcp_warmup_task = _schedule_mcp_startup_warmup(pipeline, settings)
        recipe_warmup_task = _schedule_recipe_startup_warmup(pipeline)
        # Persistent recipe storage can have slow metadata latency.  Warm it
        # out of band just like MCP discovery; a Native turn consumes only the
        # in-memory snapshot and may wait for this task for a small bounded
        # interval, never for a full directory scan.
        async def _run_startup_maintenance() -> None:
            try:
                # Publish the startup snapshot first.  Data-hygiene and pricing
                # maintenance can take seconds on an upgraded installation and
                # must not leave /stats with synthetic "missing" checks meanwhile.
                startup_diagnostics = await build_runtime_diagnostics_with_retry(
                    BASE_DIR,
                    settings,
                    usage_meter=usage_meter,
                )
                runtime_manager_instance.set_startup_diagnostics(startup_diagnostics)
                diag_lines = [
                    f"{row.get('id')}: {row.get('status')} - {row.get('summary')} - {row.get('detail', '')}"
                    for row in startup_diagnostics.get("checks", [])
                ]
                LOGGER.info(
                    "Startup diagnostics status=%s :: %s",
                    startup_diagnostics.get("status", "warn"),
                    " | ".join(diag_lines),
                )
                await _run_data_hygiene("startup")
                pricing_snapshot = await _refresh_pricing_snapshot(
                    settings,
                    BASE_DIR,
                    force_litellm_refresh=False,
                )
                pricing_cache = dict(pricing_snapshot.get("litellm_cache", {}) or {})
                LOGGER.info(
                    "Pricing cache status source=%s refreshed=%s used_cache=%s cache=%s errors=%s",
                    pricing_snapshot.get("default_source_name", ""),
                    pricing_cache.get("refreshed", False),
                    pricing_cache.get("used_cache", False),
                    pricing_cache.get("cache_file", ""),
                    " | ".join(str(error) for error in pricing_snapshot.get("errors", []) or []),
                )
                routing_refresh = await ensure_connection_routing_index_ready(
                    settings,
                    embedding_client=pipeline.embedding_client,
                    usage_meter=usage_meter,
                    wait=True,
                )
                routing_status = dict(routing_refresh.get("status", {}) or {})
                if bool(routing_refresh.get("refresh_attempted")):
                    LOGGER.info(
                        "Startup routing index refresh status=%s :: %s",
                        routing_status.get("status", "warn"),
                        routing_status.get("message", ""),
                    )
                managed_action_catalog = await ensure_managed_action_catalog(
                    settings,
                    embedding_client=pipeline.embedding_client,
                )
                LOGGER.info(
                    "Managed action catalog ensure status=%s documents=%s detail=%s",
                    managed_action_catalog.get("status", "unknown"),
                    managed_action_catalog.get("documents", 0),
                    managed_action_catalog.get("detail", ""),
                )
                memory_ops = 0
                if pipeline.memory_skill:
                    lifecycle_factory = getattr(pipeline.memory_skill, "document_lifecycle_service", None)
                    if callable(lifecycle_factory):
                        lifecycle_backfill = await lifecycle_factory().backfill_manifest()
                        LOGGER.info(
                            "Document lifecycle manifest backfill registered=%s skipped=%s error=%s",
                            lifecycle_backfill.get("registered", 0),
                            lifecycle_backfill.get("skipped_count", 0),
                            lifecycle_backfill.get("error", ""),
                        )
                    doc_meta_stats = await pipeline.memory_skill.rebuild_document_meta_catalogs_for_known_users()
                    removed_empty = await pipeline.memory_skill.cleanup_empty_collections_global()
                    memory_ops = (
                        int(doc_meta_stats.get("documents", 0) or 0)
                        + len(removed_empty)
                    )

                log_retention_days = int(getattr(settings.token_tracking, "retention_days", 90) or 0)
                await pipeline.token_tracker.prune_old_entries(log_retention_days)
                GLOBAL_LLM_AUDIT_LOG.prune_old_entries(30)
                await pipeline.token_tracker.log(
                    request_id=str(uuid4()),
                    user_id="system",
                    intents=["memory_compress_startup"],
                    router_level=0,
                    usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                    chat_model=settings.llm.model,
                    embedding_model=settings.embeddings.model,
                    embedding_usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0},
                    chat_cost_usd=None,
                    embedding_cost_usd=None,
                    total_cost_usd=None,
                    duration_ms=0,
                    source="startup",
                    skill_errors=[],
                    extraction_model="compression",
                    extraction_usage={
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "calls": memory_ops,
                    },
                )
                await asyncio.to_thread(
                    send_discord_alerts,
                    settings,
                    category="system_events",
                    title=I18N.t(
                        str(getattr(settings.ui, "language", "en") or "en"),
                        "app.startup_alert_title",
                        "{agent_name} started",
                    ).format(agent_name=_agent_name_value()),
                    lines=[
                        runtime_host_line(settings),
                        f"Version: {_read_release_meta(BASE_DIR).get('label', 'unknown')}",
                        I18N.t(
                            str(getattr(settings.ui, "language", "en") or "en"),
                            "app.startup_alert_memory_operations",
                            "Startup memory operations: {count}",
                        ).format(count=memory_ops),
                        f"LLM: {settings.llm.model}",
                        f"Embeddings: {settings.embeddings.model}",
                        f"Memory: {settings.memory.backend}",
                        f"Preflight: {startup_diagnostics.get('status', 'warn')}",
                    ],
                    level="info",
                )
            except Exception as exc:
                LOGGER.warning("Startup maintenance failed: %s", exc)

        startup_maintenance_task = asyncio.create_task(_run_startup_maintenance())
        inventory_reindex_task = asyncio.create_task(_run_inventory_reindex_scheduler())
        data_hygiene_task = asyncio.create_task(_run_data_hygiene_scheduler())
        release_update_task = asyncio.create_task(_run_release_update_scheduler())
        try:
            yield
        finally:
            if mcp_warmup_task and not mcp_warmup_task.done():
                mcp_warmup_task.cancel()
                with suppress(asyncio.CancelledError):
                    await mcp_warmup_task
            if recipe_warmup_task and not recipe_warmup_task.done():
                recipe_warmup_task.cancel()
                with suppress(asyncio.CancelledError):
                    await recipe_warmup_task
            await _close_mcp_sessions(pipeline)
            if inventory_reindex_task and not inventory_reindex_task.done():
                inventory_reindex_task.cancel()
                with suppress(asyncio.CancelledError):
                    await inventory_reindex_task
            if data_hygiene_task and not data_hygiene_task.done():
                data_hygiene_task.cancel()
                with suppress(asyncio.CancelledError):
                    await data_hygiene_task
            if release_update_task and not release_update_task.done():
                release_update_task.cancel()
                with suppress(asyncio.CancelledError):
                    await release_update_task
            if startup_maintenance_task and not startup_maintenance_task.done():
                startup_maintenance_task.cancel()
                with suppress(asyncio.CancelledError):
                    await startup_maintenance_task

    app = FastAPI(title=prompt_loader.get_persona_name(default=settings.ui.title or "ARIA"), lifespan=_lifespan)
    app.mount("/static", VersionedStaticFiles(directory=str(BASE_DIR / "aria" / "static")), name="static")
    register_navigation_shell_public_routes(app, BASE_DIR)
    inbound_event_store = InboundEventStore(BASE_DIR / "data" / "runtime" / "inbound_events.sqlite3")
    pipeline._inbound_event_store = inbound_event_store
    action_confirmation_ledger = ActionConfirmationLedger(
        BASE_DIR / "data" / "runtime" / "action_confirmations.sqlite3"
    )

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        asset_path = module_static_asset_path("navigation_shell", "favicon.ico", BASE_DIR)
        if asset_path is None:
            return Response(status_code=404)
        return FileResponse(
            asset_path,
            media_type="image/x-icon",
        )

    @app.get("/update-reconnect-sw.js", include_in_schema=False)
    async def update_reconnect_service_worker() -> Response:
        asset_path = module_static_asset_path("release_update", "update-reconnect-sw.js", BASE_DIR)
        if asset_path is None:
            return Response(status_code=404)
        health_path = module_route_path("release_update", "/health")
        if health_path is None:
            return Response(status_code=404)
        template = asset_path.read_text(encoding="utf-8")

        def reconnect_labels(language: str) -> dict[str, str]:
            prefix = "updates.reconnect_shell"
            return {
                "language": language,
                "kicker": I18N.t(language, f"{prefix}.kicker", "Update in progress"),
                "title": I18N.t(language, f"{prefix}.title", "ARIA is restarting."),
                "body": I18N.t(
                    language,
                    f"{prefix}.body",
                    "The container is briefly replaced during the update. This is expected; this waiting page checks automatically when ARIA is reachable again.",
                ),
                "target": I18N.t(language, f"{prefix}.target", "Target page:"),
                "status": I18N.t(language, f"{prefix}.status", "Waiting for /health ..."),
                "retry": I18N.t(language, f"{prefix}.retry", "Check again now"),
                "online": I18N.t(language, f"{prefix}.online", "ARIA is reachable again. Reloading ..."),
                "waiting": I18N.t(language, f"{prefix}.waiting", "Still waiting for ARIA to come back ..."),
            }

        labels = {"de": reconnect_labels("de"), "en": reconnect_labels("en")}
        script = template.replace("__ARIA_RECONNECT_LABELS__", json.dumps(labels, ensure_ascii=False)).replace(
            "__ARIA_RECONNECT_HEALTH_URL__",
            json.dumps(health_path, ensure_ascii=False),
        )
        return Response(
            content=script,
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )
    if settings.channels.api.enabled:
        try:
            api_token.ensure_token(_get_secure_store(), settings.channels.api.auth_token)      # alpha1172: a fresh install is never open
        except Exception:
            LOGGER.exception("API token could not be created")
        register_api_routes(
            app, pipeline=pipeline, auth_token=settings.channels.api.auth_token,
            get_store=lambda: _get_secure_store(), require_token=True,
        )
    register_inbound_event_routes(
        app,
        InboundEventRouteDeps(
            get_settings=_get_runtime_settings,
            get_token=lambda ref: get_inbound_webhook_token(BASE_DIR, ref),
            event_store=inbound_event_store,
        ),
    )

    def _agent_name_value() -> str:
        try:
            return prompt_loader.get_persona_name(default=settings.ui.title or "ARIA")
        except Exception:
            fallback = str(settings.ui.title or "ARIA").strip()
            return fallback or "ARIA"

    def _tr(request: Request, key: str, default: str = "") -> str:
        lang = "de"
        agent_name = _agent_name_value()
        if request is not None and hasattr(request, "state"):
            lang = str(getattr(request.state, "lang", "") or "de")
            agent_name = str(getattr(request.state, "agent_name", "") or agent_name)
        return _replace_agent_name(I18N.t(lang, key, default), agent_name)

    def _agent_name(request: Request | None = None, fallback: str = "") -> str:
        if request is not None and hasattr(request, "state"):
            value = str(getattr(request.state, "agent_name", "") or "").strip()
            if value:
                return value
        return _agent_name_value() or (str(fallback or "").strip() or "ARIA")

    def _agent_text(request: Request | None, text: str, fallback: str = "") -> str:
        base = str(text or fallback or "")
        return _replace_agent_name(base, _agent_name(request, fallback))

    def _module_route_path(module_id: str, route_path: str) -> str:
        return module_route_path(module_id, route_path) or ""

    def _required_module_route_path(module_id: str, route_path: str) -> str:
        resolved = module_route_path(module_id, route_path)
        if resolved is None:
            raise RuntimeError(f"{module_id} route is not registered: {route_path}")
        return resolved

    def _module_route_prefix_path(module_id: str, route_path: str) -> str:
        return module_route_prefix_path(module_id, route_path) or ""

    def _module_static_asset_url(module_id: str, asset_name: str) -> str:
        asset_key = str(asset_name or "").strip()
        if module_static_asset_path(module_id, asset_key, BASE_DIR) is None:
            return ""
        return f"/static/{asset_key}"

    TEMPLATES.env.globals["tr"] = _tr
    TEMPLATES.env.globals["agent_name"] = _agent_name
    TEMPLATES.env.globals["agent_text"] = _agent_text
    TEMPLATES.env.globals["module_route_path"] = _module_route_path
    TEMPLATES.env.globals["required_module_route_path"] = _required_module_route_path
    TEMPLATES.env.globals["module_route_prefix_path"] = _module_route_prefix_path
    TEMPLATES.env.globals["module_static_asset_url"] = _module_static_asset_url
    TEMPLATES.env.globals["module_shell_slots"] = module_shell_slots
    TEMPLATES.env.globals["lang_flag"] = _lang_flag
    TEMPLATES.env.globals["lang_label"] = _lang_label
    TEMPLATES.env.globals["nav_section_items"] = nav_section_items
    TEMPLATES.env.globals["context_nav_items"] = context_nav_items
    TEMPLATES.env.globals["context_nav_context"] = context_nav_context
    TEMPLATES.env.globals["page_header_context"] = page_header_context
    TEMPLATES.env.globals["canonical_parent_section"] = canonical_parent_section
    TEMPLATES.env.globals["canonical_parent_href"] = canonical_parent_href
    TEMPLATES.env.globals["admin_nav_groups"] = admin_nav_groups
    TEMPLATES.env.globals["settings_nav_groups"] = settings_nav_groups
    TEMPLATES.env.globals["config_hub_groups"] = config_hub_groups
    TEMPLATES.env.globals["render_assistant_message_html"] = _render_assistant_message_html

    register_auth_middleware(
        app,
        AuthMiddlewareDeps(
            base_dir=BASE_DIR,
            get_settings=lambda: settings,
            cookie_should_be_secure=cookie_should_be_secure,
            cookie_scope_source=_cookie_scope_source,
            cookie_names_for_request=_cookie_names_for_request,
            request_cookie_value=_request_cookie_value,
            translate=_tr,
            read_release_meta=lambda base_dir: globals()["_read_release_meta"](base_dir),
            get_update_status=lambda current_label: globals()["_get_update_status"](current_label),
            get_auth_session_from_request_with_reason=_get_auth_session_from_request_with_reason,
            get_auth_manager=_get_auth_manager,
            get_agent_name=_agent_name_value,
            sanitize_username=_sanitize_username,
            sanitize_role=_sanitize_role,
            sanitize_csrf_token=_sanitize_csrf_token,
            new_csrf_token=_new_csrf_token,
            set_response_cookie=_set_response_cookie,
            clear_auth_related_cookies=_clear_auth_related_cookies,
            available_languages=I18N.available_languages,
            resolve_lang=lambda code, default_lang: I18N.resolve_lang(code, default_lang=default_lang),
            normalize_ui_theme=normalize_ui_theme,
            normalize_ui_background=normalize_ui_background,
            resolve_ui_background_asset_url=resolve_ui_background_asset_url,
            can_access_settings=lambda role: globals().get("can_access_settings", can_access_settings)(role),
            can_access_users=lambda role: globals().get("can_access_users", can_access_users)(role),
            can_access_advanced_config=lambda role, debug_mode: globals().get(
                "can_access_advanced_config", can_access_advanced_config
            )(role, debug_mode),
            is_admin_only_path=lambda path: globals().get("is_admin_only_path", is_admin_only_path)(path),
            is_advanced_config_path=lambda path: globals().get(
                "is_advanced_config_path", is_advanced_config_path
            )(path),
            encode_auth_session=_encode_auth_session,
            auth_cookie=AUTH_COOKIE,
            csrf_cookie=CSRF_COOKIE,
            username_cookie=USERNAME_COOKIE,
            lang_cookie=LANG_COOKIE,
            auth_session_max_age_seconds=AUTH_SESSION_MAX_AGE_SECONDS,
        ),
    )

    register_auth_surface_routes(
        app,
        AuthSurfaceRouteDeps(
            templates=TEMPLATES,
            get_settings=lambda: settings,
            get_auth_manager=_get_auth_manager,
            get_auth_session_from_request=_get_auth_session_from_request,
            sanitize_username=_sanitize_username,
            sanitize_role=_sanitize_role,
            set_response_cookie=_set_response_cookie,
            clear_auth_related_cookies=_clear_auth_related_cookies,
            cookie_should_be_secure=cookie_should_be_secure,
            read_raw_config=_read_raw_config,
            write_raw_config=_write_raw_config,
            enable_bootstrap_admin_mode_in_raw_config=_enable_bootstrap_admin_mode_in_raw_config,
            reload_runtime=_reload_runtime,
            default_memory_collection_for_user=_default_memory_collection_for_user,
            encode_auth_session=_encode_auth_session,
            auth_cookie=AUTH_COOKIE,
            username_cookie=USERNAME_COOKIE,
            memory_collection_cookie=MEMORY_COLLECTION_COOKIE,
            session_cookie=SESSION_COOKIE,
            auth_session_max_age_seconds=AUTH_SESSION_MAX_AGE_SECONDS,
            logger=LOGGER,
        ),
    )

    register_chat_surface_routes(
        app,
        ChatSurfaceRouteDeps(
            base_dir=BASE_DIR,
            templates=TEMPLATES,
            get_settings=lambda: settings,
            get_username_from_request=_get_username_from_request,
            get_auth_session_from_request=_get_auth_session_from_request,
            ensure_session_id=_ensure_session_id,
            load_stored_recipe_manifests=_load_stored_recipe_manifests,
            sanitize_role=_sanitize_role,
            build_client_recipe_progress_hints=_build_client_recipe_progress_hints,
            load_chat_history=lambda username: chat_history_store.load_history(username, include_turn_ids=True),
            reconcile_agent_job_notices=lambda username: pipeline.reconcile_agent_job_notices(username),
            list_agent_jobs=lambda username: pipeline.list_agent_jobs(username, limit=100),
            current_memory_day=_current_memory_day,
            cookie_should_be_secure=cookie_should_be_secure,
            request_cookie_value=_request_cookie_value,
            set_response_cookie=_set_response_cookie,
            session_cookie=SESSION_COOKIE,
            chat_store=chat_history_store,
            preview_turn_memories=lambda username, turn_ids: pipeline.memory_skill.memories_with_turn_provenance(username, turn_ids),
            forget_turn_memories=lambda username, turn_ids: pipeline.memory_skill.forget_memories_by_turn_provenance(username, turn_ids),
        ),
    )

    register_docs_surface_routes(
        app,
        DocsSurfaceRouteDeps(
            templates=TEMPLATES,
            base_dir=BASE_DIR,
            get_settings=lambda: settings,
            get_username_from_request=_get_username_from_request,
            localized_doc_path=_localized_doc_path,
            read_doc_text=_read_doc_text,
            render_markdown_doc=_render_markdown_doc,
            translate=_tr,
            help_doc_catalog=HELP_DOC_CATALOG,
            help_doc_map=HELP_DOC_MAP,
            help_doc_groups=HELP_DOC_GROUPS,
            product_doc_catalog=PRODUCT_DOC_CATALOG,
            product_doc_map=PRODUCT_DOC_MAP,
        ),
    )

    register_system_update_routes(
        app,
        SystemUpdateRouteDeps(
            templates=TEMPLATES,
            base_dir=BASE_DIR,
            get_settings=lambda: settings,
            get_username_from_request=_get_username_from_request,
            get_auth_session_from_request=_get_auth_session_from_request,
            get_secure_store=_get_secure_store,
            clear_auth_related_cookies=_clear_auth_related_cookies,
            get_runtime_preflight=_get_runtime_preflight_data,
            update_finished_after_session=_update_finished_after_session,
            read_release_meta=lambda base_dir: globals()["_read_release_meta"](base_dir),
            get_update_status=lambda current_label: globals()["_get_update_status"](current_label, ttl_seconds=0),
            manual_update_check=lambda current_label: _run_release_update_check(current_label, manual=True),
            resolve_update_helper_config=lambda *, secure_store=None: resolve_update_helper_config(secure_store=secure_store),
            fetch_update_helper_status=lambda helper_config: fetch_update_helper_status(helper_config),
            trigger_update_helper_run=lambda helper_config: trigger_update_helper_run(helper_config),
            helper_status_visual=helper_status_visual,
        ),
    )

    register_stats_routes(
        app,
        templates=TEMPLATES,
        get_pipeline=_get_runtime_pipeline,
        get_settings=_get_runtime_settings,
        get_username_from_request=_get_username_from_request,
        resolve_pricing_entry=_resolve_pricing_entry,
        get_runtime_preflight=_get_runtime_preflight_data,
        get_secure_store=_get_secure_store,
    )
    register_activities_routes(
        app,
        templates=TEMPLATES,
        get_pipeline=_get_runtime_pipeline,
        get_settings=_get_runtime_settings,
        get_username_from_request=_get_username_from_request,
    )

    register_recipe_routes(
        app,
        templates=TEMPLATES,
        get_settings=_get_runtime_settings,
        get_username_from_request=_get_username_from_request,
        get_auth_session_from_request=_get_auth_session_from_request,
        sanitize_role=_sanitize_role,
        read_raw_config=_read_raw_config,
        write_raw_config=_write_raw_config,
        reload_runtime=_reload_runtime,
        translate=lambda lang, key, default: I18N.t(lang, key, default),
        localize_stored_recipe_description=_localize_stored_recipe_description,
        format_recipe_routing_info=_format_recipe_routing_info,
        daily_time_to_cron=_daily_time_to_cron,
        daily_time_from_cron=_daily_time_from_cron,
    )

    register_memories_routes(
        app,
        templates=TEMPLATES,
        get_settings=_get_runtime_settings,
        get_pipeline=_get_runtime_pipeline,
        get_username_from_request=_get_username_from_request,
        get_auth_session_from_request=_get_auth_session_from_request,
        sanitize_role=_sanitize_role,
        qdrant_overview=_qdrant_overview,
        qdrant_dashboard_url=_qdrant_dashboard_url,
        parse_collection_day_suffix=_parse_collection_day_suffix,
        sanitize_collection_name=_sanitize_collection_name,
        default_memory_collection_for_user=_default_memory_collection_for_user,
        get_effective_memory_collection=_get_effective_memory_collection,
        read_raw_config=_read_raw_config,
        write_raw_config=_write_raw_config,
        reload_runtime=_reload_runtime,
        resolve_prompt_file=_resolve_prompt_file,
        get_secure_store=_get_secure_store,
        memory_collection_cookie=MEMORY_COLLECTION_COOKIE,
    )

    register_activity_journal_routes(
        app,
        templates=TEMPLATES,
        get_pipeline=_get_runtime_pipeline,
        get_settings=_get_runtime_settings,
        get_username_from_request=_get_username_from_request,
        read_raw_config=_read_raw_config,
        write_raw_config=_write_raw_config,
        reload_runtime=_reload_runtime,
    )

    async def _write_vibelab_journal(entry: dict[str, Any]) -> None:
        from aria.modules.activity_journal.runtime import activity_journal_store_for
        from aria.modules.activity_journal.service import build_turn_entry

        projected = build_turn_entry(
            user_id=str(entry.get("user_id") or ""),
            turn_id=str(entry.get("id") or ""),
            started_at=float(entry.get("started_at") or time.time()),
            finished_at=float(entry.get("finished_at") or time.time()),
            goal=str(entry.get("goal") or ""),
            used_tool_names=tuple(str(name) for name in dict(entry.get("tools") or {})),
            outcome_status=str(entry.get("outcome_status") or "ok"),
            outcome_phrase=str(entry.get("outcome_phrase") or ""),
            connection_kinds=tuple(str(value) for value in entry.get("connection_kinds", ())),
            connection_refs=tuple(str(value) for value in entry.get("connection_refs", ())),
        )
        if projected is not None:
            await asyncio.to_thread(activity_journal_store_for(_get_runtime_pipeline()).write, projected)

    vibelab_remote = SSHRemoteWorkspaceAdapter(_get_runtime_settings)
    vibelab_service = VibeLabService(
        store=vibelab_store,
        remote=vibelab_remote,
        dev_history=QdrantDevHistory(
            _DynamicProxy(lambda: getattr(_get_runtime_pipeline().memory_skill, "qdrant"))
        ),
        journal_write=_write_vibelab_journal,
        chat_history_unlink=chat_history_store.unlink_project,
        max_upload_bytes=int(
            getattr(getattr(_get_runtime_settings(), "vibelab", None), "max_upload_bytes", 10 * 1024 * 1024)
        ),
    )
    # Neutral injection: SSH owns execution and guardrail evaluation; Vibe:Lab
    # remains the authoritative store for configured coding-agent binaries.
    _get_runtime_pipeline()._ssh_runtime.standard_guardrail_binaries = lambda: tuple(
        str(row.get("binary_path") or "") for row in vibelab_store.list_coding_agents()
    )
    def _notify_vibelab_event(**event: Any) -> int:
        class _AlertDeps:
            get_settings = staticmethod(_get_runtime_settings)

        return send_vibelab_event_alert(_AlertDeps(), **event)

    vibelab_agent_sessions = AgentSessionService(
        store=vibelab_store,
        pending_store=NativePendingStore(
            BASE_DIR / "data" / "runtime" / "native_pending_actions.sqlite3",
            ttl_seconds=15 * 60,
        ),
        ledger=action_confirmation_ledger,
        dev_history=vibelab_service.dev_history,
        event_notifier=_notify_vibelab_event,
        adapter_factory=lambda agent_type, agent: (
            ClaudeAgentAdapter(SSHStructuredAgentTransport(vibelab_remote, agent))
            if agent_type == "claude"
            else CodexAgentAdapter(SSHStructuredAgentTransport(vibelab_remote, agent))
        ),
        workspace=vibelab_remote,
        worktree_retention_days=int(
            getattr(getattr(_get_runtime_settings(), "vibelab", None), "worktree_retention_days", 7)
        ),
    )
    register_vibelab_routes(
        app,
        VibeLabRouteDeps(
            templates=TEMPLATES,
            store=vibelab_store,
            service=vibelab_service,
            get_pipeline=_get_runtime_pipeline,
            get_settings=_get_runtime_settings,
            read_raw_config=_read_raw_config,
            get_username_from_request=_get_username_from_request,
            load_chat_history=chat_history_store.load_history,
            append_chat_history=chat_history_store.append_exchange,
            render_assistant_html=lambda text: str(_render_assistant_message_html(text)),
            supports_vision=lambda model: bool(
                getattr(importlib.import_module("litellm"), "supports_vision", lambda *_: False)(model)
            ),
            agent_sessions=vibelab_agent_sessions,
            get_auth_session=_get_auth_session_from_request,
            get_user_record=lambda username: (lambda manager: manager.store.get_user(username) if manager else {"active": True, "role": "admin"})(_get_auth_manager()),
            build_chat_quick_actions=build_chat_quick_actions,
            save_note=_save_note_for_modules,
        ),
    )

    register_notes_routes(
        app,
        NotesRouteDeps(
            templates=TEMPLATES,
            base_dir=BASE_DIR,
            get_settings=_get_runtime_settings,
            get_username_from_request=_get_username_from_request,
            build_notes_store=lambda root_dir: NotesStore(root_dir),
            build_notes_index=lambda runtime_settings: NotesIndex(
                runtime_settings.memory,
                runtime_settings.embeddings,
                usage_meter=getattr(runtime_settings, "_aria_usage_meter", None),
            ),
        ),
    )

    register_native_toolcall_selftest_routes(
        app,
        NativeToolcallRouteDeps(
            templates=TEMPLATES,
            get_llm_config=lambda: _get_runtime_settings().llm,
        ),
    )

    register_config_routes(
        app,
        ConfigRouteDeps(
            templates=TEMPLATES,
            base_dir=BASE_DIR,
            error_interpreter_path=ERROR_INTERPRETER_PATH,
            llm_provider_presets=LLM_PROVIDER_PRESETS,
            embedding_provider_presets=EMBEDDING_PROVIDER_PRESETS,
            auth_cookie=AUTH_COOKIE,
            lang_cookie=LANG_COOKIE,
            username_cookie=USERNAME_COOKIE,
            memory_collection_cookie=MEMORY_COLLECTION_COOKIE,
            get_auth_session_max_age_seconds=lambda: AUTH_SESSION_MAX_AGE_SECONDS,
            get_settings=_get_runtime_settings,
            get_pipeline=_get_runtime_pipeline,
            get_username_from_request=_get_username_from_request,
            get_auth_session_from_request=_get_auth_session_from_request,
            sanitize_role=_sanitize_role,
            sanitize_username=_sanitize_username,
            sanitize_connection_name=_sanitize_connection_name,
            sanitize_skill_id=_sanitize_recipe_id,
            sanitize_profile_name=_sanitize_profile_name,
            default_memory_collection_for_user=_default_memory_collection_for_user,
            encode_auth_session=_encode_auth_session,
            get_auth_manager=_get_auth_manager,
            active_admin_count=_active_admin_count,
            read_raw_config=_read_raw_config,
            write_raw_config=_write_raw_config,
            reload_runtime=_reload_runtime,
            read_error_interpreter_raw=_read_error_interpreter_raw,
            parse_lines=_parse_lines,
            is_ollama_model=_is_ollama_model,
            resolve_prompt_file=_resolve_prompt_file,
            list_prompt_files=_list_prompt_files,
            list_editable_files=_list_editable_files,
            resolve_edit_file=_resolve_edit_file,
            list_file_editor_entries=_list_file_editor_entries,
            resolve_file_editor_file=_resolve_file_editor_file,
            load_models_from_api_base=_load_models_from_api_base,
            get_profiles=_get_profiles,
            get_active_profile_name=_get_active_profile_name,
            set_active_profile=_set_active_profile,
            get_secure_store=_get_secure_store,
            lang_flag=_lang_flag,
            lang_label=_lang_label,
            available_languages=I18N.available_languages,
            resolve_lang=lambda code, default_lang: I18N.resolve_lang(code, default_lang=default_lang),
            clear_i18n_cache=I18N.clear_cache,
            load_stored_recipe_manifests=_load_stored_recipe_manifests,
            stored_recipe_file=_recipe_manifest_file,
            save_stored_recipe_manifest=_save_stored_recipe_manifest,
            refresh_skill_trigger_index=_refresh_recipe_trigger_index,
            format_recipe_routing_info=_format_recipe_routing_info,
        ),
    )

    register_chat_execution_routes(
        app,
        ChatExecutionRouteDeps(
            templates=TEMPLATES,
            get_settings=lambda: settings,
            get_username_from_request=_get_username_from_request,
            ensure_session_id=_ensure_session_id,
            cookie_should_be_secure=cookie_should_be_secure,
            request_cookie_value=_request_cookie_value,
            set_response_cookie=_set_response_cookie,
            delete_response_cookie=_delete_response_cookie,
            sanitize_username=_sanitize_username,
            sanitize_connection_name=_sanitize_connection_name,
            sanitize_role=_sanitize_role,
            intent_badge=_intent_badge,
            friendly_error_text=_friendly_error_text,
            execution_deps=ChatExecutionDeps(
                base_dir=BASE_DIR,
                pipeline=pipeline,
                settings=settings,
                intent_badge=_intent_badge,
                friendly_error_text=_friendly_error_text,
                alert_sender=lambda *args, **kwargs: send_discord_alerts(*args, **kwargs),
                claim_action_confirmation=action_confirmation_ledger.claim,
                pending_signing_secret=PENDING_ACTION_SIGNING_SECRET,
                forget_signing_secret=FORGET_SIGNING_SECRET,
                sanitize_username=_sanitize_username,
                sanitize_connection_name=_sanitize_connection_name,
                sanitize_collection_name=_sanitize_collection_name,
                list_connection_refs=lambda base_dir: list_connection_refs(base_dir),
                resolve_connection_target=lambda *args, **kwargs: resolve_connection_target(*args, **kwargs),
                delete_connection_profile=lambda *args, **kwargs: delete_connection_profile(*args, **kwargs),
                create_connection_profile=lambda *args, **kwargs: create_connection_profile(*args, **kwargs),
                update_connection_profile=lambda *args, **kwargs: update_connection_profile(*args, **kwargs),
                reload_runtime=_reload_runtime,
                resolve_update_helper_config=lambda **kwargs: resolve_update_helper_config(**kwargs),
                trigger_update_helper_run=lambda helper_config: trigger_update_helper_run(helper_config),
                fetch_update_helper_status=lambda helper_config: fetch_update_helper_status(helper_config),
                helper_status_visual=lambda *args, **kwargs: helper_status_visual(*args, **kwargs),
                get_secure_store=_get_secure_store,
                build_config_backup_payload=lambda *args, **kwargs: globals().get(
                    "build_config_backup_payload", build_config_backup_payload
                )(*args, **kwargs),
                summarize_config_backup_payload=lambda payload: globals().get(
                    "summarize_config_backup_payload", summarize_config_backup_payload
                )(payload),
                read_raw_config=lambda: globals()["_read_raw_config"](),
            ),
            append_chat_history=chat_history_store.append_exchange,
            load_chat_history=chat_history_store.load_history,
            clear_chat_history=chat_history_store.clear_history,
            clear_capability_context=capability_context_store.clear_user,
            session_cookie=SESSION_COOKIE,
            forget_pending_cookie=FORGET_PENDING_COOKIE,
            connection_delete_pending_cookie=CONNECTION_DELETE_PENDING_COOKIE,
            connection_create_pending_cookie=CONNECTION_CREATE_PENDING_COOKIE,
            connection_update_pending_cookie=CONNECTION_UPDATE_PENDING_COOKIE,
            update_pending_cookie=UPDATE_PENDING_COOKIE,
            routed_action_pending_cookie=ROUTED_ACTION_PENDING_COOKIE,
            connection_pending_max_age_seconds=CONNECTION_PENDING_MAX_AGE_SECONDS,
            forget_signing_secret=FORGET_SIGNING_SECRET,
            pending_signing_secret=PENDING_ACTION_SIGNING_SECRET,
            active_chat_id=lambda username: str(chat_history_store._active_chat_id(username) or ""),
        ),
    )

    @app.exception_handler(ValueError)
    async def handle_config_error(request: Request, exc: ValueError) -> Response:
        # Starlette's ExceptionMiddleware resolves registered handlers inside
        # BaseHTTPMiddleware.call_next().  Route middleware therefore receives
        # the generated 500 response, not the original exception.  Log here,
        # at the boundary that still owns the traceback, so Vibe:Lab render
        # failures can never disappear behind the generic ValueError page.
        if request.url.path == "/vibelab" or request.url.path.startswith("/vibelab/"):
            LOGGER.exception(
                "Unhandled Vibe:Lab request error on %s", request.url.path,
                exc_info=exc,
            )
        return _exception_response(request, detail=str(exc), status_code=500)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> Response:
        LOGGER.exception("Unhandled request error on %s", request.url.path, exc_info=exc)
        return _exception_response(
            request,
            detail=_tr(request, "app.unexpected_error", "Unexpected error. Please try again or check the logs."),
            status_code=500,
        )

    return app


app = _build_app()
