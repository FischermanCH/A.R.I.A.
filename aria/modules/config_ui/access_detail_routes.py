from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import secrets
import time
from typing import Any
from urllib.parse import quote_plus

import yaml
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from datetime import datetime

from aria.channels import api_token
from aria.modules.platform_primitives.i18n import I18NStore
from aria.modules.runtime_guardrails.guardrails import (
    GUARDRAIL_CATALOG,
    evaluate_guardrail,
    guardrail_kind_label,
    guardrail_kind_options,
    normalize_guardrail_connection_kinds,
    normalize_guardrail_kind,
)
from aria.modules.action_draft_policy.guardrail_drafts import (
    build_guardrail_draft_context,
    guardrail_connection_kind_options,
    suggest_guardrail_with_llm,
)
from aria.modules.integration_support.runtime_endpoint import cookie_should_be_secure
from aria.modules import module_route_path, module_template_name


SettingsGetter = Callable[[], Any]
PipelineGetter = Callable[[], Any]
AuthManagerGetter = Callable[[], Any | None]
AuthSessionResolver = Callable[[Request], dict[str, Any] | None]
StringSanitizer = Callable[[str | None], str]
RoleSanitizer = Callable[[str | None], str]
ConfigPageContextBuilder = Callable[..., dict[str, Any]]
ConfigRedirector = Callable[..., RedirectResponse]
FriendlyRouteError = Callable[[str, Exception, str, str], str]
LocalizedMessage = Callable[[str, str, str], str]
RawConfigReader = Callable[[], dict[str, Any]]
RawConfigWriter = Callable[[dict[str, Any]], None]
RuntimeReloader = Callable[[], None]
ActiveAdminCounter = Callable[[list[dict[str, Any]]], int]
GuardrailReader = Callable[[], dict[str, dict[str, Any]]]
GuardrailOptionBuilder = Callable[[dict[str, dict[str, Any]]], list[dict[str, str]]]
SampleGuardrailRowsBuilder = Callable[[], list[dict[str, str]]]
SampleGuardrailImporter = Callable[[str], tuple[int, int]]
GuardrailTermSplitter = Callable[[str], list[str]]
SessionTimeoutLabelFormatter = Callable[[int, str], str]
DefaultCollectionResolver = Callable[[str], str]
AuthEncoder = Callable[[str, str], str]
IntGetter = Callable[[], int]
CookieNameResolver = Callable[[Request, str, str], str]
CookieScopeResolver = Callable[[Request], str]
_CONFIG_ACCESS_I18N = I18NStore(Path(__file__).resolve().parents[2] / "i18n")


def _config_access_text(lang: str | None, key: str, default: str = "", **values: object) -> str:
    template = _CONFIG_ACCESS_I18N.t(lang or "de", f"config_access_detail_routes.{key}", default or key)
    if not values:
        return template
    try:
        return template.format(**values)
    except Exception:
        return template


def _config_ui_template(template_name: str) -> str:
    resolved = module_template_name("config_ui", template_name)
    if resolved is None:
        raise RuntimeError(f"config_ui template is not registered: {template_name}")
    return resolved


def _config_ui_path(route_path: str) -> str:
    resolved = module_route_path("config_ui", route_path)
    if resolved is None:
        raise RuntimeError(f"config_ui route is not registered: {route_path}")
    return resolved


def _config_ui_query(route_path: str, **params: str) -> str:
    base = _config_ui_path(route_path)
    clean = [(key, str(value or "").strip()) for key, value in params.items() if str(value or "").strip()]
    if not clean:
        return base
    return f"{base}?{'&'.join(f'{key}={value}' for key, value in clean)}"


@dataclass(frozen=True)
class ConfigAccessDetailRouteDeps:
    templates: Jinja2Templates
    auth_cookie: str
    username_cookie: str
    memory_collection_cookie: str
    get_settings: SettingsGetter
    get_pipeline: PipelineGetter
    get_auth_manager: AuthManagerGetter
    get_auth_session_from_request: AuthSessionResolver
    sanitize_username: StringSanitizer
    sanitize_role: RoleSanitizer
    sanitize_connection_name: StringSanitizer
    build_config_page_context: ConfigPageContextBuilder
    redirect_with_return_to: ConfigRedirector
    friendly_route_error: FriendlyRouteError
    msg: LocalizedMessage
    read_raw_config: RawConfigReader
    write_raw_config: RawConfigWriter
    reload_runtime: RuntimeReloader
    active_admin_count: ActiveAdminCounter
    read_guardrails: GuardrailReader
    build_guardrail_ref_options: GuardrailOptionBuilder
    build_sample_guardrail_rows: SampleGuardrailRowsBuilder
    import_sample_guardrail_manifest: SampleGuardrailImporter
    split_guardrail_terms: GuardrailTermSplitter
    format_session_timeout_label: SessionTimeoutLabelFormatter
    default_memory_collection_for_user: DefaultCollectionResolver
    encode_auth_session: AuthEncoder
    get_auth_session_max_age_seconds: IntGetter
    cookie_name_for_request: CookieNameResolver
    cookie_scope_for_request: CookieScopeResolver
    get_secure_store: Callable[[], Any | None] | None = None


def register_config_access_detail_routes(app: FastAPI, deps: ConfigAccessDetailRouteDeps) -> None:
    def _standard_guardrail_rows() -> list[dict[str, Any]]:
        settings = deps.get_settings()
        states = getattr(settings.security, "standard_guardrails", {}) or {}
        state = states.get("coding_agents_vibelab_only") if isinstance(states, dict) else None
        exceptions = list(getattr(state, "connection_exceptions", ()) or ()) if state else []
        enabled = bool(getattr(state, "enabled", True)) if state else True
        ssh_rows = getattr(getattr(settings, "connections", None), "ssh", {}) or {}
        return [{
            "id": "coding_agents_vibelab_only",
            "enabled": enabled,
            "connection_exceptions": sorted(str(value) for value in exceptions),
            "connection_options": sorted(str(value) for value in ssh_rows.keys()) if isinstance(ssh_rows, dict) else [],
        }]

    def _journal_standard_guardrail_change(request: Request, summary: str) -> None:
        try:
            pipeline = deps.get_pipeline()
            finalize = getattr(pipeline, "_activity_journal_turn_finalizer", None)
            if not callable(finalize):
                return
            session = deps.get_auth_session_from_request(request) or {}
            lang = str(getattr(request.state, "lang", "de") or "de")
            now = time.time()
            finalize(
                user_id=str(session.get("username") or "admin"),
                turn_id="standard-guardrail-" + secrets.token_hex(8),
                started_at=now, finished_at=now,
                goal=_config_access_text(lang, "standard_guardrail_journal_goal", "Change default guardrail"),
                used_tool_names=("standard_guardrail_admin",), outcome_status="ok",
                outcome_phrase=summary, confirmations={"asked": 1, "approved": 1, "rejected": 0},
            )
        except Exception:
            # Audit writing is best-effort and must not corrupt the config transaction.
            pass

    def _security_page_context(
        request: Request,
        *,
        saved: int = 0,
        error: str = "",
        info: str = "",
        guardrail_ref: str = "",
        guardrail_draft: dict[str, Any] | None = None,
        guardrail_draft_instruction: str = "",
        guardrail_draft_kind: str = "ssh_command",
        guardrail_draft_connection_kind: str = "",
        guardrail_test_result: dict[str, Any] | None = None,
        guardrail_test_ref: str = "",
        guardrail_test_kind: str = "ssh_command",
        guardrail_test_text: str = "",
    ) -> dict[str, Any]:
        lang = str(getattr(request.state, "lang", "de") or "de")
        settings = deps.get_settings()
        guardrail_rows = deps.read_guardrails()
        guardrail_refs = sorted(guardrail_rows.keys())
        selected_guardrail_ref = deps.sanitize_connection_name(guardrail_ref) or (guardrail_refs[0] if guardrail_refs else "")
        selected_guardrail = guardrail_rows.get(selected_guardrail_ref, {})
        pipeline = deps.get_pipeline()
        recipe_loader = getattr(pipeline, "_load_stored_recipe_runtime", None)
        try:
            runtime_recipes = recipe_loader() if callable(recipe_loader) else []
        except (OSError, ValueError):
            runtime_recipes = []
        enabled_recipe_options = [
            {"id": str(row.get("id", "")).strip(), "name": str(row.get("name", "")).strip() or str(row.get("id", "")).strip()}
            for row in runtime_recipes
            if isinstance(row, dict) and bool(row.get("enabled", False)) and str(row.get("id", "")).strip()
        ]
        timeout_minutes = max(5, int(getattr(settings.security, "session_max_age_seconds", 60 * 60 * 12) or 0) // 60)
        context = deps.build_config_page_context(
            request,
            saved=saved,
            error=error,
            logical_back_fallback=_config_ui_path("/config/access"),
            page_return_to=_config_ui_path("/config/access"),
            config_nav="access",
            page_heading=deps.msg(lang, "Sicherheitsregeln", "Security guardrails"),
            info=info,
        )
        context.update(
            {
                "security_cfg": settings.security,
                "security_session_timeout_minutes": timeout_minutes,
                "security_session_timeout_display": deps.format_session_timeout_label(timeout_minutes, lang=lang),
                "guardrail_refs": guardrail_refs,
                "guardrail_ref_options": deps.build_guardrail_ref_options(guardrail_rows)[1:],
                "selected_guardrail_ref": selected_guardrail_ref,
                "guardrail_editing": bool(str(guardrail_ref or "").strip()) and selected_guardrail_ref in guardrail_rows,   # alpha1173: editor only after an explicit pick
                "selected_guardrail": selected_guardrail,
                "guardrail_kind_options": [{"value": kind, "label": guardrail_kind_label(kind)} for kind in guardrail_kind_options()],
                "guardrail_connection_kind_options": guardrail_connection_kind_options(),
                "guardrail_compatibility_rows": [
                    {
                        "kind": kind,
                        "label": guardrail_kind_label(kind),
                        "connections": ", ".join(sorted(GUARDRAIL_CATALOG.get(kind, {}).get("connection_kinds", set()))),
                    }
                    for kind in guardrail_kind_options()
                ],
                "guardrail_draft": guardrail_draft or {},
                "guardrail_draft_instruction": guardrail_draft_instruction,
                "guardrail_draft_kind": normalize_guardrail_kind(guardrail_draft_kind or "ssh_command"),
                "guardrail_draft_connection_kind": str(guardrail_draft_connection_kind or "").strip().lower().replace("-", "_"),
                "guardrail_test_result": guardrail_test_result or {},
                "guardrail_test_ref": deps.sanitize_connection_name(guardrail_test_ref) or selected_guardrail_ref,
                "guardrail_test_kind": normalize_guardrail_kind(guardrail_test_kind or (selected_guardrail.get("kind") if isinstance(selected_guardrail, dict) else "") or "ssh_command"),
                "guardrail_test_text": str(guardrail_test_text or ""),
                "sample_guardrail_rows": deps.build_sample_guardrail_rows(),
                "enabled_recipe_options": enabled_recipe_options,
            }
        )
        return context

    def _api_access_context(settings: Any) -> dict[str, Any]:
        """alpha1172: state of the API token for Settings. The plain token is handed out ONCE (take_pending) and never again."""
        store = deps.get_secure_store() if deps.get_secure_store is not None else None
        channel = getattr(getattr(settings, "channels", None), "api", None)
        state = api_token.status(store, str(getattr(channel, "auth_token", "") or ""))

        def _when(value: int) -> str:
            return datetime.fromtimestamp(value).strftime("%d.%m.%Y %H:%M") if value else ""

        return {
            "enabled": bool(getattr(channel, "enabled", False)),
            "source": state["source"],
            "created": _when(state["created_at"]),
            "last_used": _when(state["last_used_at"]),
            "token": api_token.take_pending(store),
            "can_regenerate": store is not None and state["source"] != "config",
        }

    def _guardrail_test_reason_label(reason: str, *, lang: str | None = None) -> str:
        clean = str(reason or "").strip()
        if clean == "guardrail_denied":
            return _config_access_text(lang, "guardrail_test_reason_denied", "Deny wording matched. The request would be blocked.")
        if clean == "guardrail_not_allowed":
            return _config_access_text(lang, "guardrail_test_reason_not_allowed", "Allow wording is set, but no allow term matched. The request would be blocked.")
        if clean.startswith("guardrail_kind_mismatch"):
            expected = clean.split(":", 1)[1] if ":" in clean else ""
            return _config_access_text(
                lang,
                "guardrail_test_reason_kind_mismatch",
                "Guardrail type mismatch. The selected profile is {expected}.",
                expected=expected or "unknown",
            )
        return _config_access_text(lang, "guardrail_test_reason_allowed", "No deny wording matched and allow wording permits this request.")

    async def _save_user_security_settings(
        request: Request,
        bootstrap_locked: str,
        session_timeout_minutes: int,
        return_to: str = "",
        *,
        target_path: str = "/config/users",
        error_de: str = "Benutzer- und Login-Einstellungen konnten nicht gespeichert werden.",
        error_en: str = "Could not save user and login settings.",
    ) -> RedirectResponse:
        try:
            active = str(bootstrap_locked).strip().lower() in {"1", "true", "on", "yes"}
            timeout_minutes = max(5, min(int(session_timeout_minutes or 0), 60 * 24 * 30))
            raw = deps.read_raw_config()
            raw.setdefault("security", {})
            if not isinstance(raw["security"], dict):
                raw["security"] = {}
            raw["security"]["bootstrap_locked"] = active
            raw["security"]["session_max_age_seconds"] = int(timeout_minutes * 60)
            deps.write_raw_config(raw)
            deps.reload_runtime()
            return deps.redirect_with_return_to(
                f"{target_path}?saved=1",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        except (OSError, ValueError) as exc:
            lang = str(getattr(request.state, "lang", "de") or "de")
            error_msg = deps.friendly_route_error(lang, exc, error_de, error_en)
            return deps.redirect_with_return_to(
                f"{target_path}?error={quote_plus(error_msg)}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )

    @app.get("/config/debug", response_class=HTMLResponse)
    async def config_debug_page(request: Request, saved: int = 0, error: str = "") -> HTMLResponse:
        _ = request, saved, error
        return deps.redirect_with_return_to(
            _config_ui_path("/config/admin-mode"),
            request,
            fallback=_config_ui_path("/config"),
        )

    async def _config_debug_save(
        request: Request,
        debug_mode: str = Form("0"),
        return_to: str = Form(""),
        *,
        target_path: str = "/config/users",
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            active = str(debug_mode).strip().lower() in {"1", "true", "on", "yes"}
            raw = deps.read_raw_config()
            raw.setdefault("ui", {})
            if not isinstance(raw["ui"], dict):
                raw["ui"] = {}
            raw["ui"]["debug_mode"] = active
            deps.write_raw_config(raw)
            deps.reload_runtime()
            info = (
                "Erweiterte Ansicht aktiviert. Erweiterte Systembereiche sind jetzt sichtbar."
                if active and lang.startswith("de")
                else "Admin mode enabled. Advanced system areas are now visible."
                if active
                else "Erweiterte Ansicht deaktiviert. Erweiterte Systembereiche sind jetzt ausgeblendet."
                if lang.startswith("de")
                else "Admin mode disabled. Advanced system areas are now hidden."
            )
            return deps.redirect_with_return_to(
                f"{target_path}?saved=1&info={quote_plus(info)}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        except (OSError, ValueError) as exc:
            return deps.redirect_with_return_to(
                f"{target_path}?error={quote_plus(str(exc))}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )

    @app.post("/config/debug/save")
    async def config_debug_save(request: Request, debug_mode: str = Form("0"), return_to: str = Form("")) -> RedirectResponse:
        return await _config_debug_save(request, debug_mode=debug_mode, return_to=return_to, target_path="/config/admin-mode")

    @app.post("/config/users/debug-save")
    async def config_users_debug_save(request: Request, debug_mode: str = Form("0"), return_to: str = Form("")) -> RedirectResponse:
        return await _config_debug_save(request, debug_mode=debug_mode, return_to=return_to)

    @app.get("/config/admin-mode", response_class=HTMLResponse)
    async def config_admin_mode_page(
        request: Request,
        saved: int = 0,
        error: str = "",
        info: str = "",
    ) -> HTMLResponse:
        lang = str(getattr(request.state, "lang", "de") or "de")
        settings = deps.get_settings()
        context = deps.build_config_page_context(
            request,
            saved=saved,
            error=error,
            info=info,
            logical_back_fallback=_config_ui_path("/config"),
            page_return_to=_config_ui_path("/config/admin-mode"),
            config_nav="overview",
            page_heading=deps.msg(lang, "Extended view", "Extended view"),
        )
        context.update({"debug_mode": bool(settings.ui.debug_mode)})
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_admin_mode.html"),
            context=context,
        )

    @app.post("/config/admin-mode/save")
    async def config_admin_mode_save(request: Request, debug_mode: str = Form("0"), return_to: str = Form("")) -> RedirectResponse:
        return await _config_debug_save(request, debug_mode=debug_mode, return_to=return_to, target_path="/config/admin-mode")

    @app.get("/config/security", response_class=HTMLResponse)
    async def config_security_page(
        request: Request,
        saved: int = 0,
        error: str = "",
        info: str = "",
        guardrail_ref: str = "",
    ) -> HTMLResponse:
        context = _security_page_context(request, saved=saved, error=error, info=info, guardrail_ref=guardrail_ref)
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_security.html"),
            context=context,
        )

    @app.get("/config/security/api", response_class=HTMLResponse)
    async def config_api_access_page(
        request: Request, saved: int = 0, error: str = "", info: str = "",
    ) -> HTMLResponse:
        lang = str(getattr(request.state, "lang", "de") or "de")
        context = deps.build_config_page_context(
            request, saved=saved, error=error, info=info,
            logical_back_fallback=_config_ui_path("/config/access"),
            page_return_to=_config_ui_path("/config/security/api"),
            config_nav="access",
            page_heading=deps.msg(lang, "API-Zugang", "API access"),
        )
        context["api_access"] = _api_access_context(deps.get_settings())
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_api_access.html"),
            context=context,
        )

    @app.get("/config/security/standard-guardrails", response_class=HTMLResponse)
    async def config_standard_guardrails_page(
        request: Request, saved: int = 0, error: str = "", info: str = "",
    ) -> HTMLResponse:
        lang = str(getattr(request.state, "lang", "de") or "de")
        context = deps.build_config_page_context(
            request, saved=saved, error=error, info=info,
            logical_back_fallback=_config_ui_path("/config/access"),
            page_return_to=_config_ui_path("/config/security/standard-guardrails"),
            config_nav="access",
            page_heading=deps.msg(lang, "Standard-Guardrails", "Default guardrails"),
        )
        context.update({"standard_guardrails": _standard_guardrail_rows()})
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_standard_guardrails.html"),
            context=context,
        )

    @app.post("/config/security/standard-guardrails/save")
    async def config_standard_guardrails_save(
        request: Request,
        rule_id: str = Form(...), enabled: str = Form("0"),
        connection_exceptions: list[str] = Form(default=[]),
        confirmation: str = Form(""), mode: str = Form("toggle"),
        exception_ref: str = Form(""),
    ) -> RedirectResponse:
        lang = str(getattr(request.state, "lang", "de") or "de")
        session = deps.get_auth_session_from_request(request) or {}
        if str(session.get("role") or "").lower() != "admin":
            return RedirectResponse("/config/security/standard-guardrails?error=admin_required", status_code=303)
        if rule_id != "coding_agents_vibelab_only":
            return RedirectResponse("/config/security/standard-guardrails?error=unknown_rule", status_code=303)
        active = str(enabled).lower() in {"1", "true", "on", "yes"}
        guardrail_row = _standard_guardrail_rows()[0]
        allowed_connections = set(guardrail_row["connection_options"])
        clean_exceptions = sorted({
            clean for value in connection_exceptions
            if (clean := deps.sanitize_connection_name(value)) in allowed_connections
        })
        current_exceptions = set(guardrail_row["connection_exceptions"])
        clean_exception_ref = deps.sanitize_connection_name(exception_ref)
        if mode == "add":
            if clean_exception_ref not in allowed_connections:
                return RedirectResponse("/config/security/standard-guardrails?error=unknown_connection", status_code=303)
            clean_exceptions = sorted(current_exceptions | {clean_exception_ref})
        elif mode == "remove":
            clean_exceptions = sorted(current_exceptions - {clean_exception_ref})
        weakening = not active or bool(clean_exceptions)
        if weakening and confirmation.strip() != rule_id:
            message = _config_access_text(
                lang, "standard_guardrail_confirmation_mismatch", "Confirmation does not match."
            )
            return RedirectResponse(f"/config/security/standard-guardrails?error={quote_plus(message)}", status_code=303)
        raw = deps.read_raw_config()
        security = raw.setdefault("security", {})
        if not isinstance(security, dict):
            security = raw["security"] = {}
        standard = security.setdefault("standard_guardrails", {})
        if not isinstance(standard, dict):
            standard = security["standard_guardrails"] = {}
        standard[rule_id] = {"enabled": active, "connection_exceptions": clean_exceptions}
        deps.write_raw_config(raw)
        deps.reload_runtime()
        _journal_standard_guardrail_change(
            request,
            f"{rule_id}: enabled={active}; exceptions={','.join(clean_exceptions) or '-'}",
        )
        info = deps.msg(lang, "Standard-Guardrail gespeichert.", "Default guardrail saved.")
        return RedirectResponse(f"/config/security/standard-guardrails?saved=1&info={quote_plus(info)}", status_code=303)

    @app.post("/config/security/guardrails/draft", response_class=HTMLResponse)
    async def config_security_guardrail_draft(
        request: Request,
        draft_instruction: str = Form(""),
        draft_kind: str = Form("ssh_command"),
        draft_connection_kind: str = Form(""),
        return_to: str = Form(""),
    ) -> HTMLResponse:
        _ = return_to
        lang = str(getattr(request.state, "lang", "de") or "de")
        clean_kind = normalize_guardrail_kind(draft_kind or "ssh_command")
        if clean_kind not in guardrail_kind_options():
            clean_kind = "ssh_command"
        clean_connection_kind = str(draft_connection_kind or "").strip().lower().replace("-", "_")
        try:
            raw = deps.read_raw_config()
            draft_context = build_guardrail_draft_context(raw, guardrail_kind=clean_kind, connection_kind=clean_connection_kind)
            session = deps.get_auth_session_from_request(request) or {}
            user_id = str(session.get("username", "") or "system")
            pipeline = deps.get_pipeline()
            draft = await suggest_guardrail_with_llm(
                llm_client=getattr(pipeline, "llm_client", None),
                instruction=draft_instruction,
                draft_context=draft_context,
                language=lang,
                user_id=user_id,
                request_id=str(getattr(request.state, "request_id", "") or ""),
            )
            if clean_connection_kind and not draft.get("connection_kinds"):
                draft["connection_kinds"] = [clean_connection_kind]
            context = _security_page_context(
                request,
                info=_config_access_text(lang, "guardrail_draft_ready", "Guardrail draft ready for review."),
                guardrail_draft=draft,
                guardrail_draft_instruction=draft_instruction,
                guardrail_draft_kind=clean_kind,
                guardrail_draft_connection_kind=clean_connection_kind,
            )
        except (OSError, ValueError) as exc:
            context = _security_page_context(
                request,
                error=deps.friendly_route_error(
                    lang,
                    exc,
                    _config_access_text(lang, "guardrail_draft_failed", "Could not create guardrail draft."),
                    "Could not create guardrail draft.",
                ),
                guardrail_draft_instruction=draft_instruction,
                guardrail_draft_kind=clean_kind,
                guardrail_draft_connection_kind=clean_connection_kind,
            )
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_security.html"),
            context=context,
        )

    @app.post("/config/security/guardrails/test", response_class=HTMLResponse)
    async def config_security_guardrail_test(
        request: Request,
        guardrail_ref: str = Form(""),
        kind: str = Form("ssh_command"),
        test_text: str = Form(""),
        return_to: str = Form(""),
    ) -> HTMLResponse:
        _ = return_to
        lang = str(getattr(request.state, "lang", "de") or "de")
        clean_ref = deps.sanitize_connection_name(guardrail_ref)
        clean_kind = normalize_guardrail_kind(kind or "ssh_command")
        if clean_kind not in guardrail_kind_options():
            clean_kind = "ssh_command"
        clean_text = str(test_text or "").strip()
        try:
            if not clean_ref:
                raise ValueError(_config_access_text(lang, "guardrail_test_missing_ref", "Choose a guardrail profile first."))
            if not clean_text:
                raise ValueError(_config_access_text(lang, "guardrail_test_missing_text", "Enter a request to test first."))
            rows = deps.read_guardrails()
            profile = rows.get(clean_ref)
            if not profile:
                raise ValueError(_config_access_text(lang, "guardrail_test_missing_profile", "Guardrail profile not found."))
            decision = evaluate_guardrail(profile_ref=clean_ref, profile=profile, kind=clean_kind, text=clean_text)
            action = "allow" if decision.allowed else "block"
            context = _security_page_context(
                request,
                guardrail_ref=clean_ref,
                guardrail_test_ref=clean_ref,
                guardrail_test_kind=clean_kind,
                guardrail_test_text=clean_text,
                guardrail_test_result={
                    "action": action,
                    "action_label": _config_access_text(lang, "guardrail_test_allow", "allow") if action == "allow" else _config_access_text(lang, "guardrail_test_block", "block"),
                    "reason": decision.reason or "guardrail_allowed",
                    "reason_label": _guardrail_test_reason_label(decision.reason, lang=lang),
                    "profile_ref": clean_ref,
                    "kind": decision.kind or clean_kind,
                },
            )
        except (OSError, ValueError) as exc:
            context = _security_page_context(
                request,
                error=deps.friendly_route_error(
                    lang,
                    exc,
                    _config_access_text(lang, "guardrail_test_failed", "Could not test guardrail."),
                    "Could not test guardrail.",
                ),
                guardrail_ref=clean_ref,
                guardrail_test_ref=clean_ref,
                guardrail_test_kind=clean_kind,
                guardrail_test_text=clean_text,
            )
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_security.html"),
            context=context,
        )

    @app.post("/config/security/save")
    async def config_security_save(
        request: Request,
        bootstrap_locked: str = Form("0"),
        session_timeout_minutes: int = Form(60 * 12 // 60),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        return await _save_user_security_settings(
            request,
            bootstrap_locked,
            session_timeout_minutes,
            return_to=return_to,
            target_path="/config/security",
            error_de="Security-Einstellungen konnten nicht gespeichert werden.",
            error_en="Could not save security settings.",
        )

    @app.post("/config/security/api-token/regenerate")
    async def config_security_api_token_regenerate(request: Request) -> RedirectResponse:
        store = deps.get_secure_store() if deps.get_secure_store is not None else None
        channel = getattr(getattr(deps.get_settings(), "channels", None), "api", None)
        if store is None or str(getattr(channel, "auth_token", "") or "").strip():
            return RedirectResponse(url=_config_ui_query("/config/security/api", error=quote_plus(deps.msg(str(getattr(request.state, "lang", "de") or "de"), "Das API-Token kommt aus der Umgebung oder config.yaml und kann hier nicht erneuert werden.", "The API token comes from the environment or config.yaml and cannot be renewed here."))), status_code=303)
        api_token.create_token(store)                       # the old token stops working at once; the new one shows once on the page
        return RedirectResponse(url=_config_ui_path("/config/security/api"), status_code=303)

    @app.post("/config/security/guardrails/save")
    async def config_security_guardrail_save(
        request: Request,
        guardrail_ref: str = Form(...),
        original_ref: str = Form(""),
        kind: str = Form("ssh_command"),
        connection_kinds: str = Form(""),
        title: str = Form(""),
        description: str = Form(""),
        allow_terms: str = Form(""),
        deny_terms: str = Form(""),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        try:
            raw = deps.read_raw_config()
            raw.setdefault("security", {})
            if not isinstance(raw["security"], dict):
                raw["security"] = {}
            raw["security"].setdefault("guardrails", {})
            if not isinstance(raw["security"]["guardrails"], dict):
                raw["security"]["guardrails"] = {}
            rows = raw["security"]["guardrails"]
            ref = deps.sanitize_connection_name(guardrail_ref)
            original_ref_clean = deps.sanitize_connection_name(original_ref)
            clean_kind = normalize_guardrail_kind(kind)
            if clean_kind not in guardrail_kind_options():
                raise ValueError("Unbekannter Guardrail-Typ.")
            if not ref:
                raise ValueError("Guardrail-Ref fehlt.")
            if ref != original_ref_clean and ref in rows:
                raise ValueError(f"Guardrail-Profil '{ref}' existiert bereits.")
            pipeline = deps.get_pipeline()
            recipe_loader = getattr(pipeline, "_load_stored_recipe_runtime", None)
            try:
                runtime_recipes = recipe_loader() if callable(recipe_loader) else []
            except (OSError, ValueError):
                runtime_recipes = []
            enabled_recipe_ids = {
                str(row.get("id", "")).strip()
                for row in runtime_recipes
                if isinstance(row, dict) and bool(row.get("enabled", False)) and str(row.get("id", "")).strip()
            }
            submitted_recipe_ids = [str(value or "").strip() for value in (await request.form()).getlist("allow_recipe_ids")]
            rows[ref] = {
                "kind": clean_kind,
                "connection_kinds": normalize_guardrail_connection_kinds(connection_kinds, guardrail_kind=clean_kind),
                "title": str(title).strip(),
                "description": str(description).strip(),
                "allow_terms": deps.split_guardrail_terms(allow_terms),
                "deny_terms": deps.split_guardrail_terms(deny_terms),
                "allow_recipe_ids": [recipe_id for recipe_id in dict.fromkeys(submitted_recipe_ids) if recipe_id in enabled_recipe_ids],
            }
            if original_ref_clean and original_ref_clean != ref:
                rows.pop(original_ref_clean, None)
            deps.write_raw_config(raw)
            deps.reload_runtime()
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/security')}?saved=1&guardrail_ref={quote_plus(ref)}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        except (OSError, ValueError) as exc:
            lang = str(getattr(request.state, "lang", "de") or "de")
            error = deps.friendly_route_error(
                lang,
                exc,
                _config_access_text(lang, "guardrail_save_failed", "Could not save guardrail."),
                "Could not save guardrail.",
            )
            suffix = f"&guardrail_ref={quote_plus(deps.sanitize_connection_name(original_ref) or deps.sanitize_connection_name(guardrail_ref))}" if (original_ref or guardrail_ref) else ""
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/security')}?error={quote_plus(error)}{suffix}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )

    @app.post("/config/security/guardrails/delete")
    async def config_security_guardrail_delete(
        request: Request,
        guardrail_ref: str = Form(...),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        try:
            ref = deps.sanitize_connection_name(guardrail_ref)
            if not ref:
                raise ValueError("Guardrail-Ref fehlt.")
            raw = deps.read_raw_config()
            raw.setdefault("security", {})
            if not isinstance(raw["security"], dict):
                raw["security"] = {}
            rows = raw["security"].get("guardrails", {})
            if not isinstance(rows, dict) or ref not in rows:
                raise ValueError("Guardrail-Profil nicht gefunden.")
            rows.pop(ref, None)
            connections = raw.get("connections", {})
            if isinstance(connections, dict):
                for connection_rows in connections.values():
                    if not isinstance(connection_rows, dict):
                        continue
                    for value in connection_rows.values():
                        if isinstance(value, dict) and str(value.get("guardrail_ref", "")).strip() == ref:
                            value["guardrail_ref"] = ""
            deps.write_raw_config(raw)
            deps.reload_runtime()
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/security')}?saved=1",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        except (OSError, ValueError) as exc:
            lang = str(getattr(request.state, "lang", "de") or "de")
            error = deps.friendly_route_error(
                lang,
                exc,
                _config_access_text(lang, "guardrail_delete_failed", "Could not delete guardrail."),
                "Could not delete guardrail.",
            )
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/security')}?error={quote_plus(error)}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )

    @app.post("/config/security/guardrails/import-sample")
    async def config_security_guardrail_import_sample(
        request: Request,
        sample_file: str = Form(""),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        if not bool(getattr(request.state, "can_access_advanced_config", False)):
            return RedirectResponse(url=_config_ui_query("/config", error="admin_mode_required"), status_code=303)
        try:
            imported_count, skipped_count = deps.import_sample_guardrail_manifest(sample_file)
            info = quote_plus(f"guardrail_sample_imported:{imported_count}:{skipped_count}")
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/security')}?saved=1&info={info}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        except (OSError, ValueError, yaml.YAMLError) as exc:
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/security')}?error={quote_plus(str(exc))}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )

    @app.get("/config/users", response_class=HTMLResponse)
    async def config_users_page(
        request: Request,
        saved: int = 0,
        error: str = "",
        info: str = "",
    ) -> HTMLResponse:
        lang = str(getattr(request.state, "lang", "de") or "de")
        settings = deps.get_settings()
        manager = deps.get_auth_manager()
        users: list[dict[str, Any]] = []
        if manager:
            try:
                users = manager.store.list_users()
            except Exception as exc:
                error = error or str(exc)
        else:
            error = error or "Security Store nicht aktiv."
        timeout_minutes = max(5, int(getattr(settings.security, "session_max_age_seconds", 60 * 60 * 12) or 0) // 60)
        context = deps.build_config_page_context(
            request,
            saved=saved,
            error=error,
            info=info,
            logical_back_fallback=_config_ui_path("/config/access"),
            page_return_to=_config_ui_path("/config/access"),
            config_nav="access",
            page_heading=deps.msg(lang, "Team & Access", "Team & access"),
        )
        context.update(
            {
                "users": users,
                "debug_mode": bool(settings.ui.debug_mode),
                "security_cfg": settings.security,
                "security_session_timeout_minutes": timeout_minutes,
                "security_session_timeout_display": deps.format_session_timeout_label(timeout_minutes, lang=lang),
            }
        )
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_users.html"),
            context=context,
        )

    @app.post("/config/users/security-save")
    async def config_users_security_save(
        request: Request,
        bootstrap_locked: str = Form("0"),
        session_timeout_minutes: int = Form(60 * 60 * 12 // 60),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        return await _save_user_security_settings(request, bootstrap_locked, session_timeout_minutes, return_to=return_to)

    @app.post("/config/users/create")
    async def config_users_create(
        request: Request,
        create_username: str = Form(...),
        create_password: str = Form(...),
        create_role: str = Form("user"),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        manager = deps.get_auth_manager()
        if not manager:
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/users')}?error=Security+Store+nicht+aktiv",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        try:
            clean_username = deps.sanitize_username(create_username)
            clean_role = deps.sanitize_role(create_role)
            if not clean_username:
                raise ValueError("Username darf nicht leer sein.")
            if manager.store.get_user(clean_username):
                raise ValueError("User existiert bereits.")
            manager.upsert_user(clean_username, create_password, role=clean_role)
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/users')}?saved=1&info=User+erstellt",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        except ValueError as exc:
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/users')}?error={quote_plus(str(exc))}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )

    @app.post("/config/users/update")
    async def config_users_update(
        request: Request,
        username_value: str = Form(...),
        new_username_value: str = Form(""),
        role_value: str = Form("user"),
        active_value: str = Form("0"),
        password_value: str = Form(""),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        manager = deps.get_auth_manager()
        if not manager:
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/users')}?error=Security+Store+nicht+aktiv",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        try:
            settings = deps.get_settings()
            auth = deps.get_auth_session_from_request(request) or {}
            current_username = deps.sanitize_username(auth.get("username"))
            old_username = deps.sanitize_username(username_value)
            clean_username = deps.sanitize_username(new_username_value) or old_username
            clean_role = deps.sanitize_role(role_value)
            target_active = str(active_value).strip().lower() in {"1", "true", "on", "yes"}
            new_password = str(password_value).strip()

            if not old_username or not clean_username:
                raise ValueError("Username darf nicht leer sein.")

            before = manager.store.get_user(old_username)
            if not before:
                raise ValueError("User nicht gefunden.")
            if clean_username != old_username and manager.store.get_user(clean_username):
                raise ValueError("Ziel-Username existiert bereits.")

            before_role = deps.sanitize_role(before.get("role"))
            before_active = bool(before.get("active"))
            if old_username == current_username and (clean_role != "admin" or not target_active):
                raise ValueError("Aktueller Admin darf sich nicht selbst deaktivieren oder degradieren.")

            users = manager.store.list_users()
            active_admins = deps.active_admin_count(users)
            removing_last_admin = (
                before_role == "admin"
                and before_active
                and active_admins <= 1
                and (clean_role != "admin" or not target_active)
            )
            if removing_last_admin:
                raise ValueError("Mindestens ein aktiver Admin muss erhalten bleiben.")

            if clean_username != old_username:
                manager.store.rename_user(old_username=old_username, new_username=clean_username)

            if new_password:
                manager.upsert_user(clean_username, new_password, role=clean_role)
            else:
                manager.store.set_user_role(clean_username, clean_role)

            manager.store.set_user_active(clean_username, target_active)
            response = deps.redirect_with_return_to(
                f"{_config_ui_path('/config/users')}?saved=1&info=User+aktualisiert",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
            if old_username == current_username:
                secure_cookie = cookie_should_be_secure(request, public_url=str(settings.aria.public_url or ""))
                response.set_cookie(
                    key=deps.cookie_name_for_request(request, "auth", deps.auth_cookie),
                    value=deps.encode_auth_session(clean_username, clean_role, scope=deps.cookie_scope_for_request(request)),
                    max_age=deps.get_auth_session_max_age_seconds(),
                    samesite="lax",
                    secure=secure_cookie,
                    httponly=True,
                )
                response.set_cookie(
                    key=deps.cookie_name_for_request(request, "username", deps.username_cookie),
                    value=clean_username,
                    max_age=60 * 60 * 24 * 365,
                    samesite="lax",
                    secure=secure_cookie,
                    httponly=False,
                )
                response.set_cookie(
                    key=deps.cookie_name_for_request(request, "memory_collection", deps.memory_collection_cookie),
                    value=deps.default_memory_collection_for_user(clean_username),
                    max_age=60 * 60 * 24 * 365,
                    samesite="lax",
                    secure=secure_cookie,
                    httponly=False,
                )
            return response
        except ValueError as exc:
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/users')}?error={quote_plus(str(exc))}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
