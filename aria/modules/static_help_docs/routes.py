from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from aria.modules import module_asset_path, module_template_name


SettingsGetter = Callable[[], Any]
UsernameResolver = Callable[[Request], str]
LocalizedDocPathResolver = Callable[[Path, str, str], str]
DocTextReader = Callable[[Path, str], str]
MarkdownRenderer = Callable[[str], Any]
Translator = Callable[[Request, str, str], str]


@dataclass(frozen=True)
class DocsSurfaceRouteDeps:
    templates: Jinja2Templates
    base_dir: Path
    get_settings: SettingsGetter
    get_username_from_request: UsernameResolver
    localized_doc_path: LocalizedDocPathResolver
    read_doc_text: DocTextReader
    render_markdown_doc: MarkdownRenderer
    translate: Translator
    help_doc_catalog: tuple[dict[str, Any], ...]
    help_doc_map: dict[str, dict[str, Any]]
    help_doc_groups: tuple[dict[str, Any], ...]
    product_doc_catalog: tuple[dict[str, Any], ...]
    product_doc_map: dict[str, dict[str, Any]]


def register_docs_surface_routes(app: FastAPI, deps: DocsSurfaceRouteDeps) -> None:
    def _static_help_docs_template(template_name: str) -> str:
        resolved = module_template_name("static_help_docs", template_name)
        if resolved is None:
            raise RuntimeError(f"static_help_docs template is not registered: {template_name}")
        return resolved

    def _without_leading_document_title(rendered: Any) -> Markup:
        html = str(rendered or "")
        return Markup(re.sub(r"^\s*<h1(?:\s[^>]*)?>.*?</h1>\s*", "", html, count=1, flags=re.DOTALL))

    def _help_sections() -> list[dict[str, Any]]:
        return [
            {
                **group,
                "docs": [entry for entry in deps.help_doc_catalog if entry.get("group") == group["id"]],
            }
            for group in deps.help_doc_groups
        ]

    @app.get("/help", response_class=HTMLResponse)
    async def help_page(request: Request, doc: str = "home") -> HTMLResponse:
        settings = deps.get_settings()
        username = deps.get_username_from_request(request)
        lang = str(getattr(request.state, "lang", "de") or "de").strip().lower()
        selected_doc = deps.help_doc_map.get(doc) if doc != "home" else None
        localized_help_path = deps.localized_doc_path(deps.base_dir, selected_doc["path"], lang) if selected_doc else ""
        help_text = deps.read_doc_text(deps.base_dir, localized_help_path) if selected_doc else ""
        help_sections = _help_sections()
        flat_docs = list(deps.help_doc_catalog)
        selected_index = flat_docs.index(selected_doc) if selected_doc in flat_docs else -1
        return deps.templates.TemplateResponse(
            request=request,
            name=_static_help_docs_template("help.html"),
            context={
                "title": settings.ui.title,
                "username": username,
                "help_docs": deps.help_doc_catalog,
                "help_sections": help_sections,
                "selected_doc": selected_doc,
                "help_path": localized_help_path,
                "help_text": help_text,
                "help_html": _without_leading_document_title(deps.render_markdown_doc(help_text)),
                "previous_doc": flat_docs[selected_index - 1] if selected_index > 0 else None,
                "next_doc": flat_docs[selected_index + 1] if 0 <= selected_index < len(flat_docs) - 1 else None,
            },
        )

    @app.get("/product-info", response_class=HTMLResponse)
    async def product_info_page(request: Request, doc: str = "overview") -> HTMLResponse:
        settings = deps.get_settings()
        username = deps.get_username_from_request(request)
        lang = str(getattr(request.state, "lang", "de") or "de").strip().lower()
        selected_doc = deps.product_doc_map.get(doc) or deps.product_doc_catalog[0]
        localized_product_path = deps.localized_doc_path(deps.base_dir, selected_doc["path"], lang)
        doc_text = deps.read_doc_text(deps.base_dir, localized_product_path)
        return deps.templates.TemplateResponse(
            request=request,
            name=_static_help_docs_template("product_info.html"),
            context={
                "title": settings.ui.title,
                "username": username,
                "product_docs": deps.product_doc_catalog,
                "selected_doc": selected_doc,
                "doc_path": localized_product_path,
                "doc_text": doc_text,
                "doc_html": deps.render_markdown_doc(doc_text),
            },
        )

    @app.get("/licenses", response_class=HTMLResponse)
    async def licenses_page(request: Request) -> HTMLResponse:
        settings = deps.get_settings()
        username = deps.get_username_from_request(request)
        aria_license_text = ""
        try:
            aria_license_text = (deps.base_dir / "LICENSE").read_text(encoding="utf-8")
        except OSError:
            aria_license_text = ""
        license_entries = [
            {
                "name": "A.R.I.A.",
                "license": "MIT",
                "source": "LICENSE",
                "url": "https://github.com/FischermanCH/A.R.I.A./blob/main/LICENSE",
                "icon": "product",
                "summary": deps.translate(request, "licenses.aria_summary", "The local project license for A.R.I.A. itself."),
            },
            {
                "name": "Qdrant",
                "license": "Apache-2.0",
                "source": "github.com/qdrant/qdrant",
                "url": "https://github.com/qdrant/qdrant",
                "icon": "memories",
                "summary": deps.translate(request, "licenses.qdrant_summary", "Vector and retrieval store for memory, documents, and routing indexes."),
            },
        ]
        return deps.templates.TemplateResponse(
            request=request,
            name=_static_help_docs_template("licenses.html"),
            context={
                "title": settings.ui.title,
                "username": username,
                "license_entries": license_entries,
                "aria_license_text": aria_license_text,
                "help_sections": _help_sections(),
            },
        )

    @app.get("/product-info/assets/{asset_name}")
    async def product_info_asset(asset_name: str) -> Response:
        asset_path = module_asset_path(
            "static_help_docs",
            asset_name,
            deps.base_dir,
            asset_field="product_info_assets",
        )
        if not asset_path or not asset_path.exists():
            return Response(status_code=404)
        try:
            return Response(
                content=asset_path.read_text(encoding="utf-8"),
                media_type="image/svg+xml; charset=utf-8",
            )
        except OSError:
            return Response(status_code=404)
