from __future__ import annotations

import html
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from markupsafe import Markup

from aria.modules.action_contracts.capabilities import capability_badge
from aria.modules.action_contracts.capabilities import RECIPE_STATUS_BADGE_LABEL
from aria.modules.action_contracts.capabilities import STORED_RECIPE_BADGE_LABEL
from aria.modules.platform_primitives.i18n import I18NStore
from aria.modules import module_route_path, module_static_asset_path

try:
    import markdown as markdown_lib
except ModuleNotFoundError:  # pragma: no cover - runtime dependency fallback
    markdown_lib = None

LANGUAGE_LABELS = {
    "de": "Deutsch",
    "en": "English",
}
_BASE_DIR = Path(__file__).resolve().parents[3]
_MAIN_UI_I18N = I18NStore(Path(__file__).resolve().parents[2] / "i18n")

_MARKDOWN_LINK_RE = re.compile(r"\[(.+?)\]\(((?:https?://|/)[^\s)]+)\)")
_MARKDOWN_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
# `*italic*`: the markers must hug the text and may not touch a word character or another `*`
# (so `2*3*4` and `**bold**` stay untouched).
_MARKDOWN_ITALIC_RE = re.compile(r"(?<![*\w])\*(?![\s*])([^*\n]+?)(?<![\s*])\*(?![*\w])")
_MARKDOWN_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_BARE_URL_RE = re.compile(r"https?://(?:(?!&(?:quot|lt|gt|#x27);)[^\s<>\"])+")
_RENDERED_LINK_RE = re.compile(
    r'(<a href="[^"]*" target="_blank" rel="noopener noreferrer">.*?</a>)'
)


def is_web_source_no_reliable_error(errors: list[str] | None) -> bool:
    cleaned = [str(item or "").strip().lower() for item in list(errors or []) if str(item or "").strip()]
    localized_markers = [
        _MAIN_UI_I18N.t("de", "pipeline.web_search_no_reliable_sources", "").strip().lower(),
        _MAIN_UI_I18N.t("en", "pipeline.web_search_no_reliable_sources", "").strip().lower(),
    ]
    return any(
        item.startswith("web_source_no_reliable_sources")
        or any(marker and item.startswith(marker) for marker in localized_markers)
        for item in cleaned
    )


def _main_ui_text(language: str | None, key: str, default: str = "", **values: Any) -> str:
    template = _MAIN_UI_I18N.t(language or "de", f"main_ui.{key}", default or key)
    if not values:
        return template
    try:
        return template.format(**values)
    except Exception:
        return template


def _required_module_route_path(module_id: str, route_path: str) -> str:
    resolved = module_route_path(module_id, route_path)
    if resolved is None:
        raise RuntimeError(f"{module_id} route is not registered: {route_path}")
    return resolved


def _required_module_static_asset_url(module_id: str, asset_name: str) -> str:
    asset_key = str(asset_name or "").strip()
    if module_static_asset_path(module_id, asset_key, _BASE_DIR) is None:
        raise RuntimeError(f"{module_id} static asset is not registered: {asset_key}")
    return f"/static/{asset_key}"


def replace_agent_name(text: str, agent_name: str) -> str:
    raw = str(text or "")
    clean_name = str(agent_name or "").strip() or "ARIA"
    return re.sub(r"\b(?:ARIA|Aria)\b", clean_name, raw)


def daily_time_to_cron(value: str) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{2}:\d{2}", text):
        raise ValueError(_main_ui_text("de", "time_format_error", "Time must use HH:MM format."))
    hour = int(text[:2])
    minute = int(text[3:5])
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        raise ValueError(_main_ui_text("de", "time_range_error", "Time is outside valid bounds."))
    return f"{minute} {hour} * * *"


def daily_time_from_cron(value: str) -> str:
    raw = str(value or "").strip()
    match = re.fullmatch(r"(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+\*", raw)
    if not match:
        return ""
    minute = int(match.group(1))
    hour = int(match.group(2))
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        return ""
    return f"{hour:02d}:{minute:02d}"


def render_assistant_message_html(text: str) -> Markup:
    def _plain_inline(raw_value: str) -> str:
        escaped_line = html.escape(str(raw_value or ""))

        def _replace_link(match: re.Match[str]) -> str:
            # The complete line is already escaped and the URL pattern accepts
            # only http(s) or an absolute local path.
            label = match.group(1)
            url = match.group(2)
            return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{label}</a>'

        rendered_line = _MARKDOWN_LINK_RE.sub(_replace_link, escaped_line)
        def _link_bare_urls(part: str) -> str:
            def _bare(match: re.Match[str]) -> str:
                url = match.group(0)
                tail = ""
                while url:
                    last = url[-1]
                    if last in ".,:!?*":
                        pass
                    elif last == ")" and url.count(")") > url.count("("):
                        pass
                    elif last == ";" and not re.search(r"&#?\w+;$", url):
                        pass
                    else:
                        break
                    tail = last + tail
                    url = url[:-1]
                if len(url) <= len("https://"):
                    return match.group(0)
                return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a>{tail}'

            return _BARE_URL_RE.sub(_bare, part)

        def _render_text_part(part: str) -> str:
            # Bold first so `**https://x**` keeps its URL out of the bold markers.
            bold = _MARKDOWN_BOLD_RE.sub(r"<strong>\1</strong>", part)
            bold = _MARKDOWN_ITALIC_RE.sub(r"<em>\1</em>", bold)
            return "".join(
                chunk if chunk.startswith("<a ") else _link_bare_urls(chunk)
                for chunk in re.split(r"(<a href=\"[^\"]*\" target=\"_blank\" rel=\"noopener noreferrer\">.*?</a>)", bold)
            )

        return "".join(
            part if part.startswith("<a ") else _render_text_part(part)
            for part in _RENDERED_LINK_RE.split(rendered_line)
        )

    def _inline(raw_value: str) -> str:
        parts = re.split(r"(`[^`\n]+`)", str(raw_value or ""))
        segments = [
            f"<code>{html.escape(part[1:-1])}</code>"
            if len(part) >= 2 and part.startswith("`") and part.endswith("`")
            else _plain_inline(part)
            for part in parts
        ]
        # Bold may wrap inline code (``**`pwd`:**``): its markers then sit in
        # different text parts. Pair the leftover markers across the parts and
        # never touch the inside of a rendered code span.
        is_code = [len(part) >= 2 and part.startswith("`") and part.endswith("`") for part in parts]
        markers = sum(segment.count("**") for segment, code in zip(segments, is_code) if not code)
        if markers < 2:
            return "".join(segments)
        pairs_left = markers // 2 * 2
        seen = 0
        out: list[str] = []
        for segment, code in zip(segments, is_code):
            if code or "**" not in segment:
                out.append(segment)
                continue
            pieces = segment.split("**")
            rebuilt = pieces[0]
            for piece in pieces[1:]:
                if seen < pairs_left:
                    rebuilt += ("<strong>" if seen % 2 == 0 else "</strong>") + piece
                else:
                    rebuilt += "**" + piece
                seen += 1
            out.append(rebuilt)
        return "".join(out)

    raw_lines = str(text or "").splitlines()
    rendered: list[str] = []
    index = 0
    while index < len(raw_lines):
        line = raw_lines[index]
        if line.strip().startswith("```"):
            index += 1
            code_lines: list[str] = []
            while index < len(raw_lines) and not raw_lines[index].strip().startswith("```"):
                code_lines.append(raw_lines[index])
                index += 1
            if index < len(raw_lines):
                index += 1
            rendered.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
            continue
        is_table = (
            index + 1 < len(raw_lines)
            and "|" in line
            and re.fullmatch(r"\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*", raw_lines[index + 1])
        )
        if is_table:
            headers = [value.strip() for value in line.strip().strip("|").split("|")]
            index += 2
            body: list[list[str]] = []
            while index < len(raw_lines) and "|" in raw_lines[index] and raw_lines[index].strip():
                values = [value.strip() for value in raw_lines[index].strip().strip("|").split("|")]
                body.append((values + [""] * len(headers))[:len(headers)])
                index += 1
            rendered.append(
                '<div class="assistant-table-wrap"><table><thead><tr>'
                + "".join(f"<th>{_inline(value)}</th>" for value in headers)
                + "</tr></thead><tbody>"
                + "".join(
                    "<tr>" + "".join(f"<td>{_inline(value)}</td>" for value in values) + "</tr>"
                    for values in body
                )
                + "</tbody></table></div>"
            )
            continue
        heading = _MARKDOWN_HEADING_RE.match(line)
        if heading:
            level = len(heading.group(1))
            rendered.append(
                f'<div class="assistant-heading assistant-h{level}" role="heading" aria-level="{level + 1}">'
                f"{_inline(heading.group(2))}</div>"
            )
            index += 1
            continue
        unordered = re.match(r"^\s*[-*+]\s+(.+)$", line)
        if unordered:
            items: list[str] = []
            while index < len(raw_lines):
                match = re.match(r"^\s*[-*+]\s+(.+)$", raw_lines[index])
                if not match:
                    break
                items.append(_inline(match.group(1)))
                index += 1
            rendered.append("<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>")
            continue
        ordered = re.match(r"^\s*\d+[.)]\s+(.+)$", line)
        if ordered:
            start_number = int(re.match(r"^\s*(\d+)", line).group(1))
            items = []
            while index < len(raw_lines):
                match = re.match(r"^\s*\d+[.)]\s+(.+)$", raw_lines[index])
                if not match:
                    break
                items.append(_inline(match.group(1)))
                index += 1
            start_attr = f' start="{start_number}"' if start_number != 1 else ""
            rendered.append(f"<ol{start_attr}>" + "".join(f"<li>{item}</li>" for item in items) + "</ol>")
            continue
        rendered.append(_inline(line))
        index += 1
    # Block elements (lists, code, tables, headings) carry their own spacing. Text lines are joined by one
    # line break; any run of blank lines is ONE paragraph gap. A blank line next to a block adds nothing
    # (alpha1124: every blank line used to become a `<br>`, which stacked up to ~200 px of empty space).
    pieces: list[str] = []
    previous = ""
    gap = False
    for part in rendered:
        if not part:
            gap = True
            continue
        is_block = part.startswith(("<pre>", "<ul>", "<ol", '<div class="assistant-'))
        if is_block:
            pieces.append(part)
            previous = "block"
        else:
            if previous == "text":
                pieces.append("<br><br>" if gap else "<br>")
            elif previous == "block" and not gap:
                pieces.append("<br>")      # a continuation line right under a list item
            pieces.append(part)
            previous = "text"
        gap = False
    return Markup("".join(pieces))


def intent_badge(intents: list[str], recipe_errors: list[str] | None = None) -> tuple[str, str]:
    from aria.modules.recipe_runtime.contracts import is_recipe_intent
    from aria.modules.recipe_runtime.contracts import is_recipe_status_intent

    if recipe_errors:
        text = " ".join(recipe_errors).lower()
        if is_web_source_no_reliable_error(recipe_errors):
            return "🔎", "web_search_error"
        if "external_http_api_status" in text:
            for intent in intents:
                if not str(intent).startswith("capability:"):
                    continue
                badge = capability_badge(str(intent).split(":", 1)[1])
                if badge:
                    return badge
        if "memory_unavailable" in text:
            return "⚠", "memory_unavailable"
        if "embedding_failed" in text:
            return "⚠", "embedding_failed"
        if "memory_error" in text:
            return "⚠", "memory_error"
        if "capability_" in text:
            for intent in intents:
                if not str(intent).startswith("capability:"):
                    continue
                badge = capability_badge(str(intent).split(":", 1)[1])
                if badge:
                    return badge
            return "⚠", "capability_error"
        return "⚠", "agent_error"
    if "notes_search" in intents:
        return "📝", "notes_search"
    if "docs_search" in intents:
        return "📄", "docs_search"
    if "memory_recall" in intents:
        return "🧠", "memory_recall"
    if "memory_store" in intents:
        return "💾", "memory_store"
    if any(is_recipe_status_intent(intent) for intent in intents):
        return "🧩", RECIPE_STATUS_BADGE_LABEL
    for intent in intents:
        if is_recipe_intent(str(intent)):
            return "🧩", STORED_RECIPE_BADGE_LABEL
    for intent in intents:
        if not str(intent).startswith("capability:"):
            continue
        badge = capability_badge(str(intent).split(":", 1)[1])
        if badge:
            return badge
    if "connection_delete" in intents:
        return "🗑", "connection_delete"
    if "connection_create" in intents:
        return "🧩", "connection_create"
    if "connection_update" in intents:
        return "🛠", "connection_update"
    return "💬", "chat"


def friendly_error_text(recipe_errors: list[str] | None, *, language: str = "de") -> str:
    text = " ".join(recipe_errors or []).lower()
    if is_web_source_no_reliable_error(recipe_errors):
        return ""
    if "external_http_api_status" in text:
        return ""
    if "_guardrail_blocked" in text:
        return ""
    if "memory_unavailable" in text:
        return _main_ui_text(language, "memory_unavailable", "Memory service is unavailable. I will answer without stored knowledge.")
    if "embedding_failed" in text:
        return _main_ui_text(language, "embedding_failed", "Text processing failed. Please check the embedding model/API key.")
    if "memory_error" in text:
        return _main_ui_text(language, "memory_error", "Memory processing failed. I will answer without memory context.")
    if "capability_" in text:
        return _main_ui_text(language, "capability_error", "The action could not be completed. Please check profile, target, and access rights.")
    return ""


def should_alert_recipe_errors(recipe_errors: list[str] | None) -> bool:
    cleaned = [str(item or "").strip().lower() for item in list(recipe_errors or []) if str(item or "").strip()]
    if not cleaned:
        return False
    if is_web_source_no_reliable_error(recipe_errors):
        return False
    quiet_prefixes = ("external_http_api_status",)
    quiet_markers = ("_guardrail_blocked",)
    return any(
        not item.startswith(quiet_prefixes) and not any(marker in item for marker in quiet_markers)
        for item in cleaned
    )


def discord_alert_error_lines(recipe_errors: list[str] | None, *, limit: int = 4) -> str:
    cleaned_rows: list[str] = []
    for raw in list(recipe_errors or [])[: max(1, int(limit or 4))]:
        text = str(raw or "").strip()
        if not text:
            continue
        first_line = ""
        for line in text.splitlines():
            candidate = str(line or "").strip()
            if not candidate:
                continue
            if candidate.startswith("====================") or candidate.startswith("SMB Header:") or candidate.startswith("SMB Data Packet"):
                break
            first_line = candidate
            break
        if not first_line:
            first_line = text.splitlines()[0].strip() if text.splitlines() else text
        first_line = re.sub(r"\s+", " ", first_line).strip()
        if len(first_line) > 220:
            first_line = first_line[:220].rstrip() + "…"
        cleaned_rows.append(first_line)
    return " | ".join(cleaned_rows)


def exception_response(request: Request, *, detail: str, status_code: int = 500) -> Response:
    lang = str(getattr(request.state, "lang", "de") or "de")
    clean_detail = str(detail or "").strip() or _main_ui_text(lang, "unexpected_error", "Unexpected error.")
    path = str(request.url.path or "").strip()
    accept = str(request.headers.get("accept", "") or "").lower()
    agent_name = str(getattr(request.state, "agent_name", "") or "ARIA").strip() or "ARIA"
    if path == "/chat":
        return JSONResponse(status_code=status_code, content={"detail": clean_detail})
    if "text/html" in accept:
        stylesheet_url = _required_module_static_asset_url("navigation_shell", "style.css")
        chat_url = _required_module_route_path("chat_surface", "/")
        html_body = (
            f"<!DOCTYPE html><html lang='{html.escape(lang[:2] or 'de')}'><head><meta charset='UTF-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1.0'>"
            f"<title>{html.escape(_main_ui_text(lang, 'error_title', '{agent_name} error', agent_name=agent_name))}</title><link rel='stylesheet' href='{html.escape(stylesheet_url)}'></head>"
            "<body><main class='config-layout'><section class='config-card'>"
            f"<h2>{html.escape(_main_ui_text(lang, 'page_load_failed', '{agent_name} could not load this page cleanly.', agent_name=agent_name))}</h2>"
            f"<p>{html.escape(clean_detail)}</p>"
            f"<p><a class='nav-link' href='{html.escape(chat_url)}'>{html.escape(_main_ui_text(lang, 'back_to_chat', 'Back to chat'))}</a></p>"
            "</section></main></body></html>"
        )
        return HTMLResponse(status_code=status_code, content=html_body)
    return JSONResponse(status_code=status_code, content={"detail": clean_detail})


def lang_flag(code: str) -> str:
    lang = str(code or "").strip().lower()
    if lang.startswith("de"):
        return "🇩🇪"
    if lang.startswith("en"):
        return "🇬🇧"
    if len(lang) >= 2 and lang[:2].isalpha():
        pair = lang[:2].upper()
        return chr(ord(pair[0]) + 127397) + chr(ord(pair[1]) + 127397)
    return "🏳️"


def lang_label(code: str) -> str:
    lang = str(code or "").strip().lower()
    return LANGUAGE_LABELS.get(lang, lang.upper() or "LANG")


def current_memory_day() -> str:
    return datetime.now().strftime("%y%m%d")


def parse_collection_day_suffix(name: str) -> datetime | None:
    raw = str(name).strip()
    if len(raw) < 6:
        return None
    suffix = raw[-6:]
    if not suffix.isdigit():
        return None
    try:
        return datetime.strptime(suffix, "%y%m%d")
    except ValueError:
        return None


def read_doc_text(base_dir: Path, relative_path: str) -> str:
    doc_path = base_dir / relative_path
    if not doc_path.exists():
        return ""
    try:
        return doc_path.read_text(encoding="utf-8")
    except OSError:
        return ""


def localized_doc_path(base_dir: Path, relative_path: str, lang: str) -> str:
    clean_lang = str(lang or "").strip().lower()
    if not clean_lang:
        return relative_path
    doc_path = Path(relative_path)
    if doc_path.suffix.lower() != ".md":
        return relative_path
    lang_code = clean_lang[:2]
    if lang_code not in {"de", "en"}:
        return relative_path
    localized_name = f"{doc_path.stem}.{lang_code}{doc_path.suffix}"
    localized_path = doc_path.with_name(localized_name)
    if (base_dir / localized_path).exists():
        return localized_path.as_posix()
    return relative_path


def render_markdown_doc(text: str) -> Markup:
    if not text.strip():
        return Markup("")
    if markdown_lib is None:
        return Markup(f"<pre>{html.escape(text)}</pre>")
    rendered = markdown_lib.markdown(
        text,
        extensions=["fenced_code", "tables", "sane_lists"],
        output_format="html5",
    )
    return Markup(rendered)
