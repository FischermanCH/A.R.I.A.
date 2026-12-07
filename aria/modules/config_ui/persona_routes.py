from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from aria.modules.configuration_foundations.config import UI_THEME_OPTIONS, normalize_appearance, normalize_scifi_hue, normalize_scifi_vivid, normalize_scifi_warm, discover_ui_background_files, normalize_ui_background, normalize_ui_theme
from aria.modules.platform_primitives.i18n import I18NStore
from aria.modules.platform_primitives.display_time import normalize_display_timezone
from aria.modules.integration_support.runtime_endpoint import cookie_should_be_secure
from aria.modules import module_route_path, module_template_name


SettingsGetter = Callable[[], Any]
RawConfigReader = Callable[[], dict[str, Any]]
RawConfigWriter = Callable[[dict[str, Any]], None]
RuntimeReloader = Callable[..., None]
ConfigPageContextBuilder = Callable[..., dict[str, Any]]
ConfigRedirector = Callable[..., RedirectResponse]
FriendlyRouteError = Callable[[str, Exception, str, str], str]
LocalizedMessage = Callable[[str, str, str], str]
CookieNameResolver = Callable[[Request, str, str], str]
PromptLister = Callable[[], list[dict[str, Any]]]
PromptResolver = Callable[[str], Path]
TextFileSaver = Callable[[Path, str], tuple[bool, str]]
LanguageRowsGetter = Callable[[], list[str]]
LanguageFlag = Callable[[str], str]
LanguageLabel = Callable[[str], str]
LanguageResolver = Callable[[str, str], str]
CacheClearer = Callable[[], None]
_CONFIG_PERSONA_I18N = I18NStore(Path(__file__).resolve().parents[2] / "i18n")


def _config_persona_text(lang: str | None, key: str, default: str = "", **values: object) -> str:
    template = _CONFIG_PERSONA_I18N.t(lang or "de", f"config_persona_routes.{key}", default or key)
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


@dataclass(frozen=True)
class ConfigPersonaRouteDeps:
    templates: Jinja2Templates
    base_dir: Path
    lang_cookie: str
    get_settings: SettingsGetter
    read_raw_config: RawConfigReader
    write_raw_config: RawConfigWriter
    reload_runtime: RuntimeReloader
    build_config_page_context: ConfigPageContextBuilder
    redirect_with_return_to: ConfigRedirector
    friendly_route_error: FriendlyRouteError
    msg: LocalizedMessage
    cookie_name_for_request: CookieNameResolver
    list_prompt_files: PromptLister
    resolve_prompt_file: PromptResolver
    save_text_file_and_maybe_reload: TextFileSaver
    lang_flag: LanguageFlag
    lang_label: LanguageLabel
    available_languages: LanguageRowsGetter
    resolve_lang: LanguageResolver
    clear_i18n_cache: CacheClearer


def register_config_persona_routes(app: FastAPI, deps: ConfigPersonaRouteDeps) -> None:
    @app.get("/config/appearance", response_class=HTMLResponse)
    async def config_appearance_page(request: Request, saved: int = 0, error: str = "") -> HTMLResponse:
        lang = str(getattr(request.state, "lang", "de") or "de")
        settings = deps.get_settings()
        raw = deps.read_raw_config()
        ui_cfg = raw.get("ui", {})
        if not isinstance(ui_cfg, dict):
            ui_cfg = {}
        current_theme = normalize_ui_theme(ui_cfg.get("theme") or getattr(settings.ui, "theme", "matrix"))
        static_dir = deps.base_dir / "aria" / "static"
        current_background = normalize_ui_background(
            ui_cfg.get("background") or getattr(settings.ui, "background", "grid"),
            static_dir=static_dir,
        )
        theme_rows = [
            {"value": "matrix", "label_key": "config_appearance.theme_matrix", "fallback": "Matrix Green"},
            {"value": "sunset", "label_key": "config_appearance.theme_sunset", "fallback": "Sunset Amber"},
            {"value": "harbor", "label_key": "config_appearance.theme_harbor", "fallback": "Harbor Blue"},
            {"value": "paper", "label_key": "config_appearance.theme_paper", "fallback": "Paper Ink"},
            {"value": "cyberpunk", "label_key": "config_appearance.theme_cyberpunk", "fallback": "CyberPunk Classic"},
            {"value": "cyberpunk-neo", "label_key": "config_appearance.theme_cyberpunk_neo", "fallback": "CyberPunk Neo"},
            {"value": "nyan-cat", "label_key": "config_appearance.theme_nyan_cat", "fallback": "Nyan Cat"},
            {"value": "puke-unicorn", "label_key": "config_appearance.theme_puke_unicorn", "fallback": "Puke Unicorn"},
            {"value": "pixel", "label_key": "config_appearance.theme_pixel", "fallback": "8-Bit Arcade"},
            {"value": "crt-amber", "label_key": "config_appearance.theme_crt_amber", "fallback": "Amber CRT"},
            {"value": "deep-space", "label_key": "config_appearance.theme_deep_space", "fallback": "Deep Space"},
            {"value": "steampunk", "label_key": "config_appearance.theme_steampunk", "fallback": "Steampunk Lab"},
            {"value": "fischerman", "label_key": "config_appearance.theme_fischerman", "fallback": "Fischerman Terminal"},
            {"value": "scifi", "label_key": "config_appearance.theme_scifi", "fallback": "Warp Core"},
        ]
        background_rows = discover_ui_background_files(static_dir)
        appearance_preset_rows = [
            {
                "value": "matrix-grid-signal",
                "theme": "matrix",
                "background": "grid-signal",
                "label_key": "config_appearance.preset_matrix_grid",
                "fallback": "Matrix Green / Grid Signal",
            },
            {
                "value": "sunset-mesh-weave",
                "theme": "sunset",
                "background": "mesh-weave",
                "label_key": "config_appearance.preset_sunset_mesh",
                "fallback": "Sunset Amber / Mesh Weave",
            },
            {
                "value": "harbor-ai-lobby",
                "theme": "harbor",
                "background": "ai-lobby",
                "label_key": "config_appearance.preset_harbor_lobby",
                "fallback": "Harbor Blue / AI Lobby",
            },
            {
                "value": "paper-ai-lobby",
                "theme": "paper",
                "background": "ai-lobby",
                "label_key": "config_appearance.preset_paper_lobby",
                "fallback": "Paper Ink / AI Lobby",
            },
            {
                "value": "cyberpunk-side-circuits",
                "theme": "cyberpunk",
                "background": "side-circuits",
                "label_key": "config_appearance.preset_cyberpunk_side",
                "fallback": "CyberPunk Classic / Side Circuits",
            },
            {
                "value": "cyberpunk-neo-aria-thinking",
                "theme": "cyberpunk-neo",
                "background": "aria-thinking",
                "label_key": "config_appearance.preset_cyberpunk_neo_thinking",
                "fallback": "CyberPunk Neo / ARIA Thinking",
            },
            {
                "value": "nyan-cat-8-bit-arcade",
                "theme": "nyan-cat",
                "background": "8-bit-arcade",
                "label_key": "config_appearance.preset_nyan_arcade",
                "fallback": "Nyan Cat",
            },
            {
                "value": "puke-unicorn-puke-unicorn",
                "theme": "puke-unicorn",
                "background": "puke-unicorn",
                "label_key": "config_appearance.preset_puke_unicorn",
                "fallback": "Puke Unicorn / Puke Unicorn",
            },
            {
                "value": "pixel-8-bit-arcade",
                "theme": "pixel",
                "background": "8-bit-arcade",
                "label_key": "config_appearance.preset_pixel_arcade",
                "fallback": "8-Bit Arcade / 8-Bit Arcade",
            },
            {
                "value": "crt-amber-grid-signal",
                "theme": "crt-amber",
                "background": "grid-signal",
                "label_key": "config_appearance.preset_crt_grid",
                "fallback": "Amber CRT / Grid Signal",
            },
            {
                "value": "deep-space-space-station",
                "theme": "deep-space",
                "background": "space-station",
                "label_key": "config_appearance.preset_deep_space_station",
                "fallback": "Deep Space / Space Station",
            },
            {
                "value": "steampunk-grid-signal",
                "theme": "steampunk",
                "background": "grid-signal",
                "label_key": "config_appearance.preset_steampunk_grid",
                "fallback": "Steampunk Lab",
            },
            {
                "value": "fischerman-grid-signal",
                "theme": "fischerman",
                "background": "grid-signal",
                "label_key": "config_appearance.preset_fischerman_grid",
                "fallback": "Fischerman Terminal",
            },
            {
                "value": "scifi-grid-signal",
                "theme": "scifi",
                "background": "grid-signal",
                "label_key": "config_appearance.preset_scifi_grid",
                "fallback": "Warp Core",
            },
        ]
        background_values = {row["value"] for row in background_rows}
        appearance_preset_rows = [
            row
            for row in appearance_preset_rows
            if row["theme"] in UI_THEME_OPTIONS and row["background"] in background_values
        ]
        current_appearance_preset = next(
            (
                row["value"]
                for row in appearance_preset_rows
                if row["theme"] == current_theme and row["background"] == current_background
            ),
            "",
        )
        context = deps.build_config_page_context(
            request,
            saved=saved,
            error=error,
            logical_back_fallback=_config_ui_path("/config/persona"),
            page_return_to=_config_ui_path("/config/persona"),
            config_nav="appearance",
            page_heading=deps.msg(lang, "Erscheinungsbild & Theme", "Appearance & theme"),
        )
        context.update(
            {
                "theme_rows": [row for row in theme_rows if row["value"] in UI_THEME_OPTIONS],
                "background_rows": background_rows,
                "appearance_preset_rows": appearance_preset_rows,
                "current_appearance_preset": current_appearance_preset,
                "current_theme": current_theme,
                "current_background": current_background,
                "current_appearance": normalize_appearance(ui_cfg.get("appearance", getattr(settings.ui, "appearance", {}))),
                "current_scifi_hue": normalize_scifi_hue(ui_cfg.get("scifi_hue", getattr(settings.ui, "scifi_hue", 210))),
                "current_scifi_warm": normalize_scifi_warm(ui_cfg.get("scifi_warm") or getattr(settings.ui, "scifi_warm", "")),
                "current_scifi_vivid": normalize_scifi_vivid(ui_cfg.get("scifi_vivid", getattr(settings.ui, "scifi_vivid", 0))),
            }
        )
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_appearance.html"),
            context=context,
        )

    @app.post("/config/appearance/save")
    async def config_appearance_save(
        request: Request,
        theme: str = Form("matrix"),
        background: str = Form("grid"),
        scifi_hue: str = Form(""),
        scifi_warm: str = Form(""),
        scifi_vivid: str = Form(""),
        appearance_json: str = Form(""),
        appearance_reset: str = Form(""),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        try:
            raw = deps.read_raw_config()
            raw.setdefault("ui", {})
            if not isinstance(raw["ui"], dict):
                raw["ui"] = {}
            raw["ui"]["theme"] = normalize_ui_theme(theme)
            raw["ui"]["background"] = normalize_ui_background(background, static_dir=deps.base_dir / "aria" / "static")
            if scifi_hue.strip():
                raw["ui"]["scifi_hue"] = normalize_scifi_hue(scifi_hue)
            if scifi_warm.strip():
                raw["ui"]["scifi_warm"] = normalize_scifi_warm(scifi_warm)
            if scifi_vivid.strip():
                raw["ui"]["scifi_vivid"] = normalize_scifi_vivid(scifi_vivid)
            if appearance_reset.strip() == "1" and not appearance_json.strip():
                raw["ui"]["appearance"] = {}
            elif appearance_json.strip():
                try:
                    raw["ui"]["appearance"] = normalize_appearance(json.loads(appearance_json))
                except ValueError:
                    pass
            deps.write_raw_config(raw)
            deps.reload_runtime(ui_only=True)
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/appearance')}?saved=1",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        except (OSError, ValueError) as exc:
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/appearance')}?error={quote_plus(str(exc))}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )

    @app.get("/config/language", response_class=HTMLResponse)
    async def config_language_page(request: Request, saved: int = 0, error: str = "", file: str = "") -> HTMLResponse:
        lang = str(getattr(request.state, "lang", "de") or "de")
        settings = deps.get_settings()
        raw = deps.read_raw_config()
        ui_cfg = raw.get("ui", {})
        if not isinstance(ui_cfg, dict):
            ui_cfg = {}
        default_language = str(ui_cfg.get("language", settings.ui.language or "de")).strip().lower() or "de"
        display_timezone = str(
            ui_cfg.get("display_timezone", getattr(settings.ui, "display_timezone", "")) or ""
        ).strip()
        language_rows = [
            {"code": code, "flag": deps.lang_flag(code), "label": deps.lang_label(code)}
            for code in deps.available_languages()
        ]
        selected_file = str(file or "").strip().lower() or f"{default_language}.json"
        if not selected_file.endswith(".json"):
            selected_file += ".json"
        target = deps.base_dir / "aria" / "i18n" / selected_file
        editor_content = ""
        if target.exists():
            try:
                editor_content = target.read_text(encoding="utf-8")
            except OSError:
                editor_content = ""
        context = deps.build_config_page_context(
            request,
            saved=saved,
            error=error,
            logical_back_fallback=_config_ui_path("/config/persona"),
            page_return_to=_config_ui_path("/config/persona"),
            config_nav="language",
            page_heading=deps.msg(lang, "Sprache", "Language"),
        )
        context.update(
            {
                "language_rows": language_rows,
                "default_language": default_language,
                "display_timezone": display_timezone,
                "selected_file": selected_file,
                "editor_content": editor_content,
            }
        )
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_language.html"),
            context=context,
        )

    @app.post("/config/language/save")
    async def config_language_save(
        request: Request,
        default_language: str = Form(...),
        display_timezone: str = Form(""),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        try:
            settings = deps.get_settings()
            code = deps.resolve_lang(str(default_language).strip().lower(), settings.ui.language)
            raw = deps.read_raw_config()
            raw.setdefault("ui", {})
            if not isinstance(raw["ui"], dict):
                raw["ui"] = {}
            raw["ui"]["language"] = code
            clean_timezone = str(display_timezone or "").strip()
            if clean_timezone and not normalize_display_timezone(clean_timezone):
                raise ValueError(
                    _config_persona_text(
                        str(getattr(request.state, "lang", "de") or "de"),
                        "invalid_display_timezone",
                        "Unknown display timezone.",
                    )
                )
            raw["ui"]["display_timezone"] = clean_timezone
            deps.write_raw_config(raw)
            deps.reload_runtime()
            request.state.lang = code
            response = deps.redirect_with_return_to(
                f"{_config_ui_path('/config/language')}?saved=1",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
            response.set_cookie(
                key=deps.cookie_name_for_request(request, "lang", deps.lang_cookie),
                value=code,
                max_age=60 * 60 * 24 * 365,
                samesite="lax",
                secure=cookie_should_be_secure(request, public_url=str(settings.aria.public_url or "")),
                httponly=False,
            )
            return response
        except (OSError, ValueError) as exc:
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/language')}?error={quote_plus(str(exc))}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )

    @app.post("/config/language/file/save")
    async def config_language_file_save(
        request: Request,
        file_name: str = Form(...),
        content: str = Form(...),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        try:
            clean = str(file_name).strip().lower()
            if not re.fullmatch(r"[a-z0-9_-]+\.json", clean):
                lang = str(getattr(request.state, "lang", "de") or "de")
                raise ValueError(_config_persona_text(lang, "invalid_file_name", "Invalid file name."))
            target = deps.base_dir / "aria" / "i18n" / clean
            payload = json.loads(content)
            if not isinstance(payload, dict):
                raise ValueError("Sprachdatei muss ein JSON-Objekt sein.")
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            deps.clear_i18n_cache()
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/language')}?file={quote_plus(clean)}&saved=1",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/language')}?file={quote_plus(str(file_name))}&error={quote_plus(str(exc))}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )

    @app.get("/config/prompts", response_class=HTMLResponse)
    async def config_prompts_page(
        request: Request,
        file: str | None = None,
        saved: int = 0,
        error: str = "",
    ) -> HTMLResponse:
        lang = str(getattr(request.state, "lang", "de") or "de")
        rows = deps.list_prompt_files()
        selected = file or (rows[0]["path"] if rows else "")
        content = ""
        if selected:
            try:
                selected_path = deps.resolve_prompt_file(selected)
                if not selected_path.exists():
                    raise ValueError("Datei existiert nicht.")
                content = selected_path.read_text(encoding="utf-8")
            except (OSError, ValueError) as exc:
                error = deps.friendly_route_error(
                    lang,
                    exc,
                    "Prompt-Datei konnte nicht geladen werden.",
                    "Could not load prompt file.",
                )
                content = ""
        selected_row = next((row for row in rows if row.get("path") == selected), None)
        context = deps.build_config_page_context(
            request,
            saved=saved,
            error=error,
            logical_back_fallback=_config_ui_path("/config/persona"),
            page_return_to=_config_ui_path("/config/persona"),
            config_nav="prompts",
            page_heading=deps.msg(lang, "Prompt Studio", "Prompt studio"),
        )
        context.update(
            {
                "rows": rows,
                "selected_file": selected,
                "selected_row": selected_row,
                "file_content": content,
            }
        )
        return deps.templates.TemplateResponse(
            request=request,
            name=_config_ui_template("config_prompts.html"),
            context=context,
        )

    @app.post("/config/prompts/save")
    async def config_prompts_save(
        request: Request,
        file: str = Form(...),
        content: str = Form(...),
        return_to: str = Form(""),
    ) -> RedirectResponse:
        try:
            target = deps.resolve_prompt_file(file)
            if not target.exists():
                raise ValueError("Datei existiert nicht.")
            _saved, reload_message = deps.save_text_file_and_maybe_reload(target, content)
            target_url = f"{_config_ui_path('/config/prompts')}?file={quote_plus(file)}&saved=1"
            if reload_message:
                target_url += f"&error={quote_plus(reload_message)}"
            return deps.redirect_with_return_to(
                target_url,
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
        except (OSError, ValueError) as exc:
            lang = str(getattr(request.state, "lang", "de") or "de")
            error = deps.friendly_route_error(
                lang,
                exc,
                "Prompt-Datei konnte nicht gespeichert werden.",
                "Could not save prompt file.",
            )
            return deps.redirect_with_return_to(
                f"{_config_ui_path('/config/prompts')}?file={quote_plus(file)}&error={quote_plus(error)}",
                request,
                fallback=_config_ui_path("/config"),
                return_to=return_to,
            )
