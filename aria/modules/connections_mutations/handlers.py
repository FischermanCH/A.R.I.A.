from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

from fastapi import File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse, Response

from aria.modules.connections_profiles.admin import ConnectionAdminError
from aria.modules.runtime_guardrails.guardrails import guardrail_applies_to_connection
from aria.modules.connections_profiles.admin import friendly_connection_admin_error_text
from aria.modules.platform_primitives.i18n import I18NStore
from aria.modules.sftp_admin_ui.mutations import handle_sftp_save
from aria.modules.ssh_admin_ui.mutations import handle_ssh_key_exchange
from aria.modules.ssh_admin_ui.mutations import handle_ssh_keygen
from aria.modules.ssh_admin_ui.mutations import handle_ssh_save
from aria.modules.ssh_admin_ui.mutations import handle_ssh_test

_CONNECTION_MUTATION_I18N = I18NStore(Path(__file__).resolve().parents[2] / "i18n")


def _connection_mutation_text(language: str | None, key: str, **values: Any) -> str:
    template = _CONNECTION_MUTATION_I18N.t(str(language or "de"), f"connection_mutation.{key}", key)
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return template


def _friendly_connection_mutation_error(language: str | None, exc: Exception, *, kind: str = "") -> str:
    if isinstance(exc, ConnectionAdminError):
        mutation_text = _connection_mutation_text(language, str(exc.code), **exc.params)
        if mutation_text != exc.code:
            return mutation_text
        return friendly_connection_admin_error_text(exc, kind=kind, language=language)
    return str(exc)


@dataclass(frozen=True)
class ConnectionMutationHandlerDeps:
    base_dir: Path
    msg: Any
    get_settings: Any
    get_secure_store: Any
    read_raw_config: Any
    write_raw_config: Any
    reload_runtime: Any
    redirect_with_return_to: Any
    canonicalize_ui_redirect: Any
    connection_canonical_url: Any
    sanitize_connection_name: Any
    delete_connection_profile: Any
    get_connection_delete_spec: Any
    trigger_connection_routing_refresh: Any
    prepare_connection_save: Any
    read_guardrails: Any
    guardrail_is_compatible: Any
    autofill_service_connection_metadata: Any
    build_connection_metadata: Any
    connection_saved_test_info: Any
    perform_ssh_key_exchange: Any
    derive_matching_sftp_ref: Any
    finalize_connection_save: Any
    build_connection_status_row: Any
    friendly_ssh_setup_error: Any
    read_ssh_connections: Any
    read_discord_connections: Any
    read_sftp_connections: Any
    read_smb_connections: Any
    read_webhook_connections: Any
    read_email_connections: Any
    read_imap_connections: Any
    read_http_api_connections: Any
    read_google_calendar_connections: Any
    read_website_connections: Any
    normalize_rss_feed_url_for_dedupe: Any
    read_rss_poll_interval_minutes: Any
    read_rss_connections: Any
    build_opml_document: Any
    parse_opml_feeds: Any
    next_rss_import_ref: Any
    is_valid_csrf_submission: Any
    read_mqtt_connections: Any
    ssh_keys_dir: Any
    ensure_ssh_keypair: Any
    autofill_website_connection_metadata: Any


@dataclass(frozen=True)
class ConnectionMutationHandlers:
    rss_poll_interval_save: Any
    connection_delete: Any
    credential_rotate: Any
    ssh_save: Any
    discord_save: Any
    sftp_save: Any
    smb_save: Any
    webhook_save: Any
    webhook_test: Any
    smtp_save: Any
    imap_save: Any
    http_api_save: Any
    google_calendar_save: Any
    rss_save: Any
    website_save: Any
    rss_export_opml: Any
    rss_import_opml: Any
    rss_ping_now: Any
    mqtt_save: Any
    ssh_keygen: Any
    ssh_key_exchange: Any
    ssh_test: Any


def build_connection_mutation_handlers(deps: ConnectionMutationHandlerDeps) -> ConnectionMutationHandlers:
    BASE_DIR = deps.base_dir
    _read_raw_config = deps.read_raw_config
    _write_raw_config = deps.write_raw_config
    _reload_runtime = deps.reload_runtime
    _base_redirect_with_return_to = deps.redirect_with_return_to

    def _redirect_with_return_to(url: str, request: Request, **kwargs: Any) -> RedirectResponse:
        return _base_redirect_with_return_to(
            deps.canonicalize_ui_redirect(url),
            request,
            **kwargs,
        )
    _sanitize_connection_name = deps.sanitize_connection_name
    _delete_connection_profile = deps.delete_connection_profile
    _get_connection_delete_spec = deps.get_connection_delete_spec
    _trigger_connection_routing_refresh = deps.trigger_connection_routing_refresh
    _prepare_connection_save = deps.prepare_connection_save
    _read_guardrails = deps.read_guardrails
    _autofill_service_connection_metadata = deps.autofill_service_connection_metadata
    _build_connection_metadata = deps.build_connection_metadata
    _connection_saved_test_info = deps.connection_saved_test_info
    _perform_ssh_key_exchange = deps.perform_ssh_key_exchange
    _derive_matching_sftp_ref = deps.derive_matching_sftp_ref
    _finalize_connection_save = deps.finalize_connection_save
    build_connection_status_row = deps.build_connection_status_row
    _friendly_ssh_setup_error = deps.friendly_ssh_setup_error
    _read_ssh_connections = deps.read_ssh_connections
    _read_discord_connections = deps.read_discord_connections
    _read_sftp_connections = deps.read_sftp_connections
    _read_smb_connections = deps.read_smb_connections
    _read_webhook_connections = deps.read_webhook_connections
    _read_email_connections = deps.read_email_connections
    _read_imap_connections = deps.read_imap_connections
    _read_http_api_connections = deps.read_http_api_connections
    _read_google_calendar_connections = deps.read_google_calendar_connections
    _read_website_connections = deps.read_website_connections
    _normalize_rss_feed_url_for_dedupe = deps.normalize_rss_feed_url_for_dedupe
    _read_rss_poll_interval_minutes = deps.read_rss_poll_interval_minutes
    _read_rss_connections = deps.read_rss_connections
    build_opml_document = deps.build_opml_document
    parse_opml_feeds = deps.parse_opml_feeds
    _next_rss_import_ref = deps.next_rss_import_ref
    _is_valid_csrf_submission = deps.is_valid_csrf_submission
    _read_mqtt_connections = deps.read_mqtt_connections
    _ssh_keys_dir = deps.ssh_keys_dir
    _ensure_ssh_keypair = deps.ensure_ssh_keypair
    _autofill_website_connection_metadata = deps.autofill_website_connection_metadata
    _google_calendar_default_ref = "primary-calendar"

    def _validated_guardrail_ref(guardrail_ref: str, *, connection_kind: str, label: str) -> str:
        selected_guardrail_ref = _sanitize_connection_name(guardrail_ref)
        if not selected_guardrail_ref:
            return ""
        guardrail_rows = _read_guardrails()
        if selected_guardrail_ref not in guardrail_rows:
            raise ConnectionAdminError("guardrail_unknown")
        if not guardrail_applies_to_connection(guardrail_rows.get(selected_guardrail_ref), connection_kind):
            raise ConnectionAdminError("guardrail_incompatible", kind=label)
        return selected_guardrail_ref

    async def _persist_google_calendar_profile(
        *,
        connection_ref: str,
        original_ref: str,
        connection_title: str,
        connection_description: str,
        connection_aliases: str,
        connection_tags: str,
        ical_url: str,
        timeout_seconds: int,
    ) -> tuple[str, str, Any]:
        raw, store, rows, ref, original_ref_clean, _is_create = _prepare_connection_save(
            "google_calendar",
            connection_ref,
            original_ref,
        )
        if not store:
            raise ConnectionAdminError("security_store_required")
        existing_secret_ref = original_ref_clean or ref
        clean_ical_url = str(ical_url).strip() or store.get_secret(
            f"connections.google_calendar.{existing_secret_ref}.ical_url",
            default="",
        )
        if not clean_ical_url:
            raise ConnectionAdminError("google_ical_url_missing")
        row_value = {
            "calendar_id": "ical",
            "timeout_seconds": max(5, int(timeout_seconds)),
            **_build_connection_metadata(
                connection_title,
                connection_description,
                connection_aliases,
                connection_tags,
            ),
        }
        await _finalize_connection_save(
            "google_calendar",
            raw=raw,
            rows=rows,
            ref=ref,
            original_ref=original_ref_clean,
            row_value=row_value,
            store=store,
            secret_renames=[
                (
                    f"connections.google_calendar.{original_ref_clean}.ical_url",
                    f"connections.google_calendar.{ref}.ical_url",
                ),
            ] if original_ref_clean and original_ref_clean != ref else [],
        )
        store.set_secret(f"connections.google_calendar.{ref}.ical_url", clean_ical_url)
        return ref, original_ref_clean, store

    async def config_connection_credential_rotate(request: Request) -> RedirectResponse:
        form = await request.form()
        kind = str(form.get("kind", "") or "").strip().lower()
        ref = _sanitize_connection_name(str(form.get("connection_ref", "") or ""))
        allowed = {
            "discord": {"webhook_url": "webhook_url"},
            "sftp": {"password": "password"},
            "smb": {"password": "password"},
            "webhook": {"url": "url"},
            "email": {"password": "password"},
            "imap": {"password": "password"},
            "http_api": {"auth_token": "auth_token"},
            "google_calendar": {"ical_url": "ical_url"},
            "mqtt": {"password": "password"},
        }
        try:
            if kind not in allowed or not ref:
                raise ConnectionAdminError("invalid_ref")
            raw, store, rows, _, _, _ = _prepare_connection_save(kind, ref, ref)
            if ref not in rows or not store:
                raise ConnectionAdminError("profile_not_found")
            changed = False
            for field_name, secret_name in allowed[kind].items():
                value = str(form.get(field_name, "") or "").strip()
                if not value:
                    continue
                store.set_secret(f"connections.{kind}.{ref}.{secret_name}", value[:4096])
                changed = True
            if kind == "sftp":
                key_path = str(form.get("key_path", "") or "").strip()
                if key_path:
                    rows[ref] = {**dict(rows[ref]), "key_path": key_path[:1024]}
                    raw.setdefault("connections", {})[kind] = rows
                    _write_raw_config(raw)
                    changed = True
            if not changed:
                raise ConnectionAdminError("secret_required")
            _reload_runtime()
            lang = str(getattr(request.state, "lang", "de") or "de")
            return _base_redirect_with_return_to(
                deps.connection_canonical_url(
                    kind,
                    "detail",
                    connection_ref=ref,
                    query={"info": _connection_mutation_text(lang, "credentials_updated")},
                ),
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            target = deps.connection_canonical_url(kind, "detail", connection_ref=ref) if kind in allowed and ref else "/config/connections"
            return _base_redirect_with_return_to(
                f"{target}?error={quote_plus(_friendly_connection_mutation_error(getattr(request.state, 'lang', 'de'), exc, kind=kind))}",
                request,
                fallback="/config",
            )

    def _normalize_website_url(value: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            return ""
        parsed = urlparse(clean)
        if not parsed.scheme and parsed.netloc:
            clean = f"https:{clean}"
            parsed = urlparse(clean)
        if not parsed.scheme and parsed.path and "." in parsed.path and " " not in parsed.path:
            clean = f"https://{clean}"
            parsed = urlparse(clean)
        if parsed.scheme not in {"http", "https"}:
            raise ConnectionAdminError("url_http_required")
        if not parsed.netloc:
            raise ConnectionAdminError("url_incomplete")
        return clean

    def _infer_website_group_name(
        *,
        url: str,
        title: str,
        tags: str,
        existing_group_name: str,
        lang: str,
    ) -> str:
        manual = str(existing_group_name or "").strip()
        if manual:
            return manual[:64]
        parsed = urlparse(url)
        host = str(parsed.netloc or "").strip().lower()
        if host.startswith("www."):
            host = host[4:]
        if host:
            root = host.split(".", 1)[0].replace("-", " ").strip()
            if root:
                return root[:64]
        return _connection_mutation_text(lang, "website_group_general")[:64]
    async def config_connections_rss_poll_interval_save(
        request: Request,
        poll_interval_minutes: int = Form(60),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            poll_interval = max(1, min(int(poll_interval_minutes), 10080))
            raw = _read_raw_config()
            raw.setdefault("rss", {})
            if not isinstance(raw["rss"], dict):
                raw["rss"] = {}
            raw["rss"]["poll_interval_minutes"] = poll_interval
            connections = raw.setdefault("connections", {})
            if not isinstance(connections, dict):
                raw["connections"] = {}
                connections = raw["connections"]
            rss_rows = connections.setdefault("rss", {})
            if not isinstance(rss_rows, dict):
                connections["rss"] = {}
                rss_rows = connections["rss"]
            for row in rss_rows.values():
                if isinstance(row, dict):
                    row["poll_interval_minutes"] = poll_interval
            _write_raw_config(raw)
            _reload_runtime()
            return _redirect_with_return_to(
                "/config/connections/rss?saved=1&mode=edit"
                f"&info={quote_plus(_connection_mutation_text(lang, 'message_361', poll_interval=poll_interval))}",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            return _redirect_with_return_to(
                f"/config/connections/rss?mode=edit&error={quote_plus(_friendly_connection_mutation_error(lang, exc))}",
                request,
                fallback="/config",
            )

    async def config_connections_delete(
        request: Request,
        kind: str = Form(...),
        connection_ref: str = Form(...),
    ) -> RedirectResponse:
        try:
            spec = _delete_connection_profile(kind, connection_ref)
            await _trigger_connection_routing_refresh(wait=True)
            return _redirect_with_return_to(
                f"{spec['page']}?saved=1&info={quote_plus(str(spec['success_message']))}",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            lang = str(getattr(request.state, "lang", "de") or "de")
            try:
                spec = _get_connection_delete_spec(kind)
                ref_query = str(spec.get("ref_query", "")).strip()
                ref_suffix = f"&{ref_query}={quote_plus(connection_ref)}" if ref_query else ""
                target_page = str(spec.get("page", "/config"))
            except ValueError:
                target_page = "/config"
                ref_suffix = ""
            return _redirect_with_return_to(
                f"{target_page}?error={quote_plus(_friendly_connection_mutation_error(lang, exc))}{ref_suffix}",
                request,
                fallback="/config",
            )

    async def config_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        host: str = Form(""),
        port: int = Form(22),
        user: str = Form(""),
        service_url: str = Form(""),
        login_user: str = Form(""),
        login_password: str = Form(""),
        run_key_exchange: str = Form("1"),
        create_matching_sftp: str = Form("0"),
        key_path: str = Form(""),
        timeout_seconds: int = Form(20),
        strict_host_key_checking: str = Form("accept-new"),
        guardrail_ref: str = Form(""),
        allow_commands: str = Form(""),
    ) -> RedirectResponse:
        return await handle_ssh_save(
            request=request,
            connection_ref=connection_ref,
            original_ref=original_ref,
            connection_title=connection_title,
            connection_description=connection_description,
            connection_aliases=connection_aliases,
            connection_tags=connection_tags,
            host=host,
            port=port,
            user=user,
            service_url=service_url,
            login_user=login_user,
            login_password=login_password,
            run_key_exchange=run_key_exchange,
            create_matching_sftp=create_matching_sftp,
            key_path=key_path,
            timeout_seconds=timeout_seconds,
            strict_host_key_checking=strict_host_key_checking,
            guardrail_ref=guardrail_ref,
            allow_commands=allow_commands,
            base_dir=BASE_DIR,
            sanitize_connection_name=_sanitize_connection_name,
            prepare_connection_save=_prepare_connection_save,
            read_guardrails=_read_guardrails,
            autofill_service_connection_metadata=_autofill_service_connection_metadata,
            build_connection_metadata=_build_connection_metadata,
            perform_ssh_key_exchange=_perform_ssh_key_exchange,
            derive_matching_sftp_ref=_derive_matching_sftp_ref,
            finalize_connection_save=_finalize_connection_save,
            build_connection_status_row=build_connection_status_row,
            redirect_with_return_to=_redirect_with_return_to,
            connection_mutation_text=_connection_mutation_text,
            friendly_ssh_setup_error=_friendly_ssh_setup_error,
        )

    async def config_discord_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        webhook_url: str = Form(""),
        timeout_seconds: int = Form(10),
        send_test_messages: str = Form("0"),
        allow_skill_messages: str = Form("0"),
        alert_skill_errors: str = Form("0"),
        alert_connection_changes: str = Form("0"),
        alert_system_events: str = Form("0"),
        alert_vibelab_events: str = Form("0"),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw, store, rows, ref, original_ref_clean, _is_create = _prepare_connection_save("discord", connection_ref, original_ref)
            clean_webhook = str(webhook_url).strip()
            if not store:
                raise ConnectionAdminError("security_store_required")
            existing_secret_ref = original_ref_clean or ref
            existing_webhook = store.get_secret(f"connections.discord.{existing_secret_ref}.webhook_url", default="")
            if not clean_webhook:
                clean_webhook = existing_webhook
            if not clean_webhook:
                raise ConnectionAdminError("discord_webhook_missing")
            row_value = {
                "timeout_seconds": max(5, int(timeout_seconds)),
                "send_test_messages": str(send_test_messages).strip().lower() in {"1", "true", "on", "yes"},
                "allow_skill_messages": str(allow_skill_messages).strip().lower() in {"1", "true", "on", "yes"},
                "alert_skill_errors": str(alert_skill_errors).strip().lower() in {"1", "true", "on", "yes"},
                "alert_connection_changes": str(alert_connection_changes).strip().lower() in {"1", "true", "on", "yes"},
                "alert_system_events": str(alert_system_events).strip().lower() in {"1", "true", "on", "yes"},
                "alert_vibelab_events": str(alert_vibelab_events).strip().lower() in {"1", "true", "on", "yes"},
                **_build_connection_metadata(connection_title, connection_description, connection_aliases, connection_tags),
            }
            store.set_secret(f"connections.discord.{ref}.webhook_url", clean_webhook)
            await _finalize_connection_save(
                "discord",
                raw=raw,
                rows=rows,
                ref=ref,
                original_ref=original_ref_clean,
                row_value=row_value,
                store=store,
                secret_renames=[
                    (
                        f"connections.discord.{original_ref_clean}.webhook_url",
                        f"connections.discord.{ref}.webhook_url",
                    )
                ] if original_ref_clean and original_ref_clean != ref else [],
            )
            test_row = _read_discord_connections().get(ref, {})
            test_result = build_connection_status_row("discord", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                return _redirect_with_return_to(
                    f"/config/connections/discord?saved=1&info={quote_plus(_connection_saved_test_info('Discord', lang, success=True))}"
                    f"&discord_ref={quote_plus(ref)}&discord_test_status=ok",
                    request,
                    fallback="/config",
                )
            return _redirect_with_return_to(
                f"/config/connections/discord?saved=1&info={quote_plus(_connection_saved_test_info('Discord', lang, success=False))}"
                f"&error={quote_plus(test_result['message'])}&discord_ref={quote_plus(ref)}&discord_test_status=error",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            ref_hint = _sanitize_connection_name(original_ref) or _sanitize_connection_name(connection_ref)
            return _redirect_with_return_to(
                f"/config/connections/discord?error={quote_plus(_friendly_connection_mutation_error(lang, exc, kind='discord'))}&discord_ref={quote_plus(ref_hint)}",
                request,
                fallback="/config",
            )

    async def config_sftp_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        host: str = Form(""),
        service_url: str = Form(""),
        port: int = Form(22),
        user: str = Form(""),
        password: str = Form(""),
        key_path: str = Form(""),
        timeout_seconds: int = Form(10),
        root_path: str = Form(""),
        guardrail_ref: str = Form(""),
    ) -> RedirectResponse:
        return await handle_sftp_save(
            request=request,
            connection_ref=connection_ref,
            original_ref=original_ref,
            connection_title=connection_title,
            connection_description=connection_description,
            connection_aliases=connection_aliases,
            connection_tags=connection_tags,
            host=host,
            service_url=service_url,
            port=port,
            user=user,
            password=password,
            key_path=key_path,
            timeout_seconds=timeout_seconds,
            root_path=root_path,
            guardrail_ref=guardrail_ref,
            base_dir=BASE_DIR,
            sanitize_connection_name=_sanitize_connection_name,
            prepare_connection_save=_prepare_connection_save,
            read_guardrails=_read_guardrails,
            autofill_service_connection_metadata=_autofill_service_connection_metadata,
            build_connection_metadata=_build_connection_metadata,
            finalize_connection_save=_finalize_connection_save,
            read_sftp_connections=_read_sftp_connections,
            build_connection_status_row=build_connection_status_row,
            redirect_with_return_to=_redirect_with_return_to,
            connection_mutation_text=_connection_mutation_text,
            connection_saved_test_info=_connection_saved_test_info,
            friendly_connection_mutation_error=_friendly_connection_mutation_error,
        )

    async def config_smb_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        host: str = Form(""),
        share: str = Form(""),
        port: int = Form(445),
        user: str = Form(""),
        password: str = Form(""),
        timeout_seconds: int = Form(10),
        root_path: str = Form(""),
        guardrail_ref: str = Form(""),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw, store, rows, ref, original_ref_clean, _is_create = _prepare_connection_save("smb", connection_ref, original_ref)
            if not store:
                raise ConnectionAdminError("security_store_required")
            existing_secret_ref = original_ref_clean or ref
            existing_password = store.get_secret(f"connections.smb.{existing_secret_ref}.password", default="")
            clean_password = str(password).strip() or existing_password
            if not clean_password:
                raise ConnectionAdminError("smb_password_missing")
            selected_guardrail_ref = _validated_guardrail_ref(guardrail_ref, connection_kind="smb", label="SMB")
            row_value = {
                "host": str(host).strip(),
                "share": str(share).strip(),
                "port": max(1, int(port)),
                "user": str(user).strip(),
                "timeout_seconds": max(5, int(timeout_seconds)),
                "root_path": str(root_path).strip(),
                "guardrail_ref": selected_guardrail_ref,
                **_build_connection_metadata(connection_title, connection_description, connection_aliases, connection_tags),
            }
            store.set_secret(f"connections.smb.{ref}.password", clean_password)
            await _finalize_connection_save(
                "smb",
                raw=raw,
                rows=rows,
                ref=ref,
                original_ref=original_ref_clean,
                row_value=row_value,
                store=store,
                secret_renames=[
                    (
                        f"connections.smb.{original_ref_clean}.password",
                        f"connections.smb.{ref}.password",
                    )
                ] if original_ref_clean and original_ref_clean != ref else [],
            )
            test_row = _read_smb_connections().get(ref, {})
            test_result = build_connection_status_row("smb", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                return _redirect_with_return_to(
                    f"/config/connections/smb?saved=1&info={quote_plus(_connection_saved_test_info('SMB', lang, success=True))}&smb_ref={quote_plus(ref)}&smb_test_status=ok",
                    request,
                    fallback="/config",
                )
            return _redirect_with_return_to(
                f"/config/connections/smb?saved=1&info={quote_plus(_connection_saved_test_info('SMB', lang, success=False))}&error={quote_plus(test_result['message'])}&smb_ref={quote_plus(ref)}&smb_test_status=error",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            ref_hint = _sanitize_connection_name(original_ref) or _sanitize_connection_name(connection_ref)
            return _redirect_with_return_to(
                f"/config/connections/smb?error={quote_plus(_friendly_connection_mutation_error(lang, exc, kind='smb'))}&smb_ref={quote_plus(ref_hint)}",
                request,
                fallback="/config",
            )

    async def config_webhook_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        url: str = Form(""),
        timeout_seconds: int = Form(10),
        method: str = Form("POST"),
        content_type: str = Form("application/json"),
        guardrail_ref: str = Form(""),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw, store, rows, ref, original_ref_clean, _is_create = _prepare_connection_save("webhook", connection_ref, original_ref)
            if not store:
                raise ConnectionAdminError("security_store_required")
            existing_secret_ref = original_ref_clean or ref
            existing_url = store.get_secret(f"connections.webhook.{existing_secret_ref}.url", default="")
            clean_url = str(url).strip() or existing_url
            if not clean_url:
                raise ConnectionAdminError("webhook_url_missing")
            selected_guardrail_ref = _validated_guardrail_ref(guardrail_ref, connection_kind="webhook", label="Webhook")
            row_value = {
                "timeout_seconds": max(5, int(timeout_seconds)),
                "method": str(method).strip().upper() or "POST",
                "content_type": str(content_type).strip() or "application/json",
                "guardrail_ref": selected_guardrail_ref,
                **_build_connection_metadata(connection_title, connection_description, connection_aliases, connection_tags),
            }
            store.set_secret(f"connections.webhook.{ref}.url", clean_url)
            await _finalize_connection_save(
                "webhook",
                raw=raw,
                rows=rows,
                ref=ref,
                original_ref=original_ref_clean,
                row_value=row_value,
                store=store,
                secret_renames=[
                    (
                        f"connections.webhook.{original_ref_clean}.url",
                        f"connections.webhook.{ref}.url",
                    )
                ] if original_ref_clean and original_ref_clean != ref else [],
            )
            test_row = _read_webhook_connections().get(ref, {})
            test_result = build_connection_status_row("webhook", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                return _redirect_with_return_to(
                    f"/config/connections/webhook?saved=1&info={quote_plus(_connection_saved_test_info('Webhook', lang, success=True))}&webhook_ref={quote_plus(ref)}&webhook_test_status=ok",
                    request,
                    fallback="/config",
                )
            return _redirect_with_return_to(
                f"/config/connections/webhook?saved=1&info={quote_plus(_connection_saved_test_info('Webhook', lang, success=False))}&error={quote_plus(test_result['message'])}&webhook_ref={quote_plus(ref)}&webhook_test_status=error",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            ref_hint = _sanitize_connection_name(original_ref) or _sanitize_connection_name(connection_ref)
            return _redirect_with_return_to(
                f"/config/connections/webhook?error={quote_plus(_friendly_connection_mutation_error(lang, exc, kind='webhook'))}&webhook_ref={quote_plus(ref_hint)}",
                request,
                fallback="/config",
            )

    async def config_webhook_connections_test(
        request: Request,
        connection_ref: str,
    ) -> RedirectResponse:
        lang = str(getattr(request.state, "lang", "de") or "de")
        try:
            ref = _sanitize_connection_name(connection_ref)
            if not ref:
                raise ConnectionAdminError("invalid_ref")
            row = _read_webhook_connections().get(ref)
            if not row:
                raise ConnectionAdminError("profile_not_found")
            result = build_connection_status_row(
                "webhook",
                ref,
                row,
                page_probe=False,
                base_dir=BASE_DIR,
                lang=lang,
            )
            if result["status"] != "ok":
                raise ValueError(result["message"])
            return _redirect_with_return_to(
                f"/config/connections/webhook?saved=1&info={quote_plus(result['message'])}&webhook_ref={quote_plus(ref)}&webhook_test_status=ok",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            return _redirect_with_return_to(
                f"/config/connections/webhook?error={quote_plus(_friendly_connection_mutation_error(lang, exc, kind='webhook'))}&webhook_ref={quote_plus(connection_ref)}&webhook_test_status=error",
                request,
                fallback="/config",
            )

    async def config_smtp_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        smtp_host: str = Form(""),
        port: int = Form(587),
        user: str = Form(""),
        password: str = Form(""),
        from_email: str = Form(""),
        to_email: str = Form(""),
        timeout_seconds: int = Form(10),
        starttls: str = Form("1"),
        use_ssl: str = Form("0"),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw, store, rows, ref, original_ref_clean, _is_create = _prepare_connection_save("email", connection_ref, original_ref)
            if not store:
                raise ConnectionAdminError("security_store_required")
            existing_secret_ref = original_ref_clean or ref
            existing_password = store.get_secret(f"connections.email.{existing_secret_ref}.password", default="")
            clean_password = str(password).strip() or existing_password
            if not clean_password:
                raise ConnectionAdminError("smtp_password_missing")
            row_value = {
                "smtp_host": str(smtp_host).strip(),
                "port": max(1, int(port)),
                "user": str(user).strip(),
                "from_email": str(from_email).strip(),
                "to_email": str(to_email).strip(),
                "timeout_seconds": max(5, int(timeout_seconds)),
                "starttls": str(starttls).strip().lower() in {"1", "true", "on", "yes"},
                "use_ssl": str(use_ssl).strip().lower() in {"1", "true", "on", "yes"},
                **_build_connection_metadata(connection_title, connection_description, connection_aliases, connection_tags),
            }
            store.set_secret(f"connections.email.{ref}.password", clean_password)
            await _finalize_connection_save(
                "email",
                raw=raw,
                rows=rows,
                ref=ref,
                original_ref=original_ref_clean,
                row_value=row_value,
                store=store,
                secret_renames=[
                    (
                        f"connections.email.{original_ref_clean}.password",
                        f"connections.email.{ref}.password",
                    )
                ] if original_ref_clean and original_ref_clean != ref else [],
            )
            test_row = _read_email_connections().get(ref, {})
            test_result = build_connection_status_row("email", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                return _redirect_with_return_to(
                    f"/config/connections/smtp?saved=1&info={quote_plus(_connection_saved_test_info('SMTP', lang, success=True))}&email_ref={quote_plus(ref)}&email_test_status=ok",
                    request,
                    fallback="/config",
                )
            return _redirect_with_return_to(
                f"/config/connections/smtp?saved=1&info={quote_plus(_connection_saved_test_info('SMTP', lang, success=False))}&error={quote_plus(test_result['message'])}&email_ref={quote_plus(ref)}&email_test_status=error",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            ref_hint = _sanitize_connection_name(original_ref) or _sanitize_connection_name(connection_ref)
            return _redirect_with_return_to(
                f"/config/connections/smtp?error={quote_plus(_friendly_connection_mutation_error(lang, exc, kind='email'))}&email_ref={quote_plus(ref_hint)}",
                request,
                fallback="/config",
            )

    async def config_imap_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        host: str = Form(""),
        port: int = Form(993),
        user: str = Form(""),
        password: str = Form(""),
        mailbox: str = Form("INBOX"),
        timeout_seconds: int = Form(10),
        use_ssl: str = Form("1"),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw, store, rows, ref, original_ref_clean, _is_create = _prepare_connection_save("imap", connection_ref, original_ref)
            if not store:
                raise ConnectionAdminError("security_store_required")
            existing_secret_ref = original_ref_clean or ref
            existing_password = store.get_secret(f"connections.imap.{existing_secret_ref}.password", default="")
            clean_password = str(password).strip() or existing_password
            if not clean_password:
                raise ConnectionAdminError("imap_password_missing")
            row_value = {
                "host": str(host).strip(),
                "port": max(1, int(port)),
                "user": str(user).strip(),
                "mailbox": str(mailbox).strip() or "INBOX",
                "timeout_seconds": max(5, int(timeout_seconds)),
                "use_ssl": str(use_ssl).strip().lower() in {"1", "true", "on", "yes"},
                **_build_connection_metadata(connection_title, connection_description, connection_aliases, connection_tags),
            }
            store.set_secret(f"connections.imap.{ref}.password", clean_password)
            await _finalize_connection_save(
                "imap",
                raw=raw,
                rows=rows,
                ref=ref,
                original_ref=original_ref_clean,
                row_value=row_value,
                store=store,
                secret_renames=[
                    (
                        f"connections.imap.{original_ref_clean}.password",
                        f"connections.imap.{ref}.password",
                    )
                ] if original_ref_clean and original_ref_clean != ref else [],
            )
            test_row = _read_imap_connections().get(ref, {})
            test_result = build_connection_status_row("imap", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                return _redirect_with_return_to(
                    f"/config/connections/imap?saved=1&info={quote_plus(_connection_saved_test_info('IMAP', lang, success=True))}&imap_ref={quote_plus(ref)}&imap_test_status=ok",
                    request,
                    fallback="/config",
                )
            return _redirect_with_return_to(
                f"/config/connections/imap?saved=1&info={quote_plus(_connection_saved_test_info('IMAP', lang, success=False))}&error={quote_plus(test_result['message'])}&imap_ref={quote_plus(ref)}&imap_test_status=error",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            ref_hint = _sanitize_connection_name(original_ref) or _sanitize_connection_name(connection_ref)
            return _redirect_with_return_to(
                f"/config/connections/imap?error={quote_plus(_friendly_connection_mutation_error(lang, exc, kind='imap'))}&imap_ref={quote_plus(ref_hint)}",
                request,
                fallback="/config",
            )

    async def config_http_api_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        base_url: str = Form(""),
        auth_token: str = Form(""),
        timeout_seconds: int = Form(10),
        health_path: str = Form("/"),
        method: str = Form("GET"),
        guardrail_ref: str = Form(""),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw, store, rows, ref, original_ref_clean, _is_create = _prepare_connection_save("http_api", connection_ref, original_ref)
            if not store:
                raise ConnectionAdminError("security_store_required")
            existing_secret_ref = original_ref_clean or ref
            existing_token = store.get_secret(f"connections.http_api.{existing_secret_ref}.auth_token", default="")
            clean_token = str(auth_token).strip() or existing_token
            selected_guardrail_ref = _validated_guardrail_ref(guardrail_ref, connection_kind="http_api", label="HTTP API")
            row_value = {
                "base_url": str(base_url).strip(),
                "timeout_seconds": max(5, int(timeout_seconds)),
                "health_path": str(health_path).strip() or "/",
                "method": str(method).strip().upper() or "GET",
                "guardrail_ref": selected_guardrail_ref,
                **_build_connection_metadata(connection_title, connection_description, connection_aliases, connection_tags),
            }
            store.set_secret(f"connections.http_api.{ref}.auth_token", clean_token)
            await _finalize_connection_save(
                "http_api",
                raw=raw,
                rows=rows,
                ref=ref,
                original_ref=original_ref_clean,
                row_value=row_value,
                store=store,
                secret_renames=[
                    (
                        f"connections.http_api.{original_ref_clean}.auth_token",
                        f"connections.http_api.{ref}.auth_token",
                    )
                ] if original_ref_clean and original_ref_clean != ref else [],
            )
            test_row = _read_http_api_connections().get(ref, {})
            test_result = build_connection_status_row("http_api", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                return _redirect_with_return_to(
                    f"/config/connections/http-api?saved=1&info={quote_plus(_connection_saved_test_info('HTTP API', lang, success=True))}&http_api_ref={quote_plus(ref)}&http_api_test_status=ok",
                    request,
                    fallback="/config",
                )
            return _redirect_with_return_to(
                f"/config/connections/http-api?saved=1&info={quote_plus(_connection_saved_test_info('HTTP API', lang, success=False))}&error={quote_plus(test_result['message'])}&http_api_ref={quote_plus(ref)}&http_api_test_status=error",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            ref_hint = _sanitize_connection_name(original_ref) or _sanitize_connection_name(connection_ref)
            return _redirect_with_return_to(
                f"/config/connections/http-api?error={quote_plus(_friendly_connection_mutation_error(lang, exc, kind='http_api'))}&http_api_ref={quote_plus(ref_hint)}",
                request,
                fallback="/config",
            )

    async def config_google_calendar_connections_save(
        request: Request,
        connection_ref: str = Form(""),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        ical_url: str = Form(""),
        timeout_seconds: int = Form(10),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            effective_ref = str(connection_ref).strip() or str(original_ref).strip() or _google_calendar_default_ref
            ref, original_ref_clean, store = await _persist_google_calendar_profile(
                connection_ref=effective_ref,
                original_ref=original_ref,
                connection_title=connection_title,
                connection_description=connection_description,
                connection_aliases=connection_aliases,
                connection_tags=connection_tags,
                ical_url=ical_url,
                timeout_seconds=timeout_seconds,
            )
            _reload_runtime()
            test_row = _read_google_calendar_connections().get(ref, {})
            test_result = build_connection_status_row("google_calendar", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                return _redirect_with_return_to(
                    f"/config/connections/google-calendar?saved=1&info={quote_plus(_connection_saved_test_info('Google Calendar', lang, success=True))}&google_calendar_ref={quote_plus(ref)}&google_calendar_test_status=ok",
                    request,
                    fallback="/config",
                )
            return _redirect_with_return_to(
                f"/config/connections/google-calendar?saved=1&info={quote_plus(_connection_saved_test_info('Google Calendar', lang, success=False))}&error={quote_plus(test_result['message'])}&google_calendar_ref={quote_plus(ref)}&google_calendar_test_status=error",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            ref_hint = _sanitize_connection_name(original_ref) or _sanitize_connection_name(connection_ref) or _google_calendar_default_ref
            return _redirect_with_return_to(
                f"/config/connections/google-calendar?error={quote_plus(_friendly_connection_mutation_error(lang, exc, kind='google_calendar'))}&google_calendar_ref={quote_plus(ref_hint)}",
                request,
                fallback="/config",
            )

    async def config_rss_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        feed_url: str = Form(""),
        group_name: str = Form(""),
        timeout_seconds: int = Form(10),
        poll_interval_minutes: int = Form(60),
    ) -> RedirectResponse:
        try:
            del poll_interval_minutes
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw, _store, rows, ref, original_ref_clean, create_new_mode = _prepare_connection_save("rss", connection_ref, original_ref)
            clean_feed_url = _normalize_rss_feed_url_for_dedupe(feed_url)
            if not clean_feed_url:
                raise ConnectionAdminError("feed_url_missing")
            for existing_ref, row in rows.items():
                if existing_ref == original_ref_clean:
                    continue
                existing_feed_url = _normalize_rss_feed_url_for_dedupe(str(row.get("feed_url", "")).strip())
                if existing_feed_url and existing_feed_url == clean_feed_url:
                    raise ConnectionAdminError("rss_feed_url_duplicate", ref=existing_ref)
            row_value = {
                "feed_url": clean_feed_url,
                "group_name": str(group_name or "").strip()[:64],
                "timeout_seconds": max(5, int(timeout_seconds)),
                "poll_interval_minutes": _read_rss_poll_interval_minutes(raw),
                **_build_connection_metadata(connection_title, connection_description, connection_aliases, connection_tags),
            }
            await _finalize_connection_save(
                "rss",
                raw=raw,
                rows=rows,
                ref=ref,
                original_ref=original_ref_clean,
                row_value=row_value,
            )
            test_row = _read_rss_connections().get(ref, {})
            test_result = build_connection_status_row("rss", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                target_url = (
                    f"/config/connections/rss?saved=1&info={quote_plus(_connection_saved_test_info('RSS', lang, success=True))}"
                    f"&rss_test_status=ok&rss_ref={quote_plus(ref)}&mode=edit"
                )
                return _redirect_with_return_to(target_url, request, fallback="/config")
            target_url = (
                f"/config/connections/rss?saved=1&info={quote_plus(_connection_saved_test_info('RSS', lang, success=False))}"
                f"&error={quote_plus(test_result['message'])}&rss_test_status=error&rss_ref={quote_plus(ref)}&mode=edit"
            )
            return _redirect_with_return_to(target_url, request, fallback="/config")
        except (OSError, ValueError) as exc:
            original_ref_clean = _sanitize_connection_name(original_ref)
            target_url = f"/config/connections/rss?error={quote_plus(_friendly_connection_mutation_error(lang, exc))}"
            if original_ref_clean:
                target_url += f"&rss_ref={quote_plus(original_ref_clean)}"
            else:
                target_url += "&create_new=1"
            return _redirect_with_return_to(target_url, request, fallback="/config")

    async def config_website_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        url: str = Form(""),
        group_name: str = Form(""),
        timeout_seconds: int = Form(10),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw, _store, rows, ref, original_ref_clean, _create_new_mode = _prepare_connection_save("website", connection_ref, original_ref)
            clean_url = _normalize_website_url(url)
            if not clean_url:
                raise ConnectionAdminError("url_missing")
            for existing_ref, row in rows.items():
                if existing_ref == original_ref_clean:
                    continue
                existing_url_raw = str(row.get("url", "")).strip()
                existing_url = _normalize_website_url(existing_url_raw) if existing_url_raw else ""
                if existing_url and existing_url == clean_url:
                    raise ConnectionAdminError("website_url_duplicate", ref=existing_ref)
            metadata, metadata_autofilled = await _autofill_website_connection_metadata(
                connection_ref=ref,
                url=clean_url,
                current_title=connection_title,
                current_description=connection_description,
                current_aliases=connection_aliases,
                current_tags=connection_tags,
                group_name=group_name,
                lang=lang,
            )
            resolved_group_name = _infer_website_group_name(
                url=clean_url,
                title=metadata["title"],
                tags=metadata["tags"],
                existing_group_name=group_name,
                lang=lang,
            )
            row_value = {
                "url": clean_url,
                "group_name": resolved_group_name,
                "timeout_seconds": max(5, int(timeout_seconds)),
                **_build_connection_metadata(
                    metadata["title"],
                    metadata["description"],
                    metadata["aliases"],
                    metadata["tags"],
                ),
            }
            await _finalize_connection_save(
                "website",
                raw=raw,
                rows=rows,
                ref=ref,
                original_ref=original_ref_clean,
                row_value=row_value,
            )
            test_row = _read_website_connections().get(ref, {})
            test_result = build_connection_status_row("website", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            saved_info = _connection_saved_test_info("Website", lang, success=test_result["status"] == "ok")
            if metadata_autofilled:
                saved_info = f"{saved_info} · {_connection_mutation_text(lang, 'message_1561')}"
            if test_result["status"] == "ok":
                target_url = (
                    f"/config/connections/websites?saved=1&info={quote_plus(saved_info)}"
                    f"&website_test_status=ok&website_ref={quote_plus(ref)}&mode=edit"
                )
                return _redirect_with_return_to(target_url, request, fallback="/config")
            target_url = (
                f"/config/connections/websites?saved=1&info={quote_plus(saved_info)}"
                f"&error={quote_plus(test_result['message'])}&website_test_status=error&website_ref={quote_plus(ref)}&mode=edit"
            )
            return _redirect_with_return_to(target_url, request, fallback="/config")
        except (OSError, ValueError) as exc:
            original_ref_clean = _sanitize_connection_name(original_ref)
            target_url = f"/config/connections/websites?error={quote_plus(_friendly_connection_mutation_error(lang, exc))}"
            if original_ref_clean:
                target_url += f"&website_ref={quote_plus(original_ref_clean)}"
            else:
                target_url += "&create_new=1"
            return _redirect_with_return_to(target_url, request, fallback="/config")

    async def config_rss_connections_export_opml() -> Response:
        rows = _read_rss_connections()
        xml_payload = build_opml_document(
            [{"ref": ref, **row} for ref, row in rows.items()],
            title="ARIA RSS Export",
        )
        return Response(
            content=xml_payload,
            media_type="application/xml",
            headers={"Content-Disposition": 'attachment; filename="aria-rss-feeds.opml"'},
        )

    async def config_rss_connections_import_opml(
        request: Request,
        opml_file: UploadFile = File(...),
        poll_interval_minutes: int = Form(60),
        csrf_token: str = Form(""),
    ) -> RedirectResponse:
        expected_csrf = str(getattr(getattr(request, "state", object()), "csrf_token", "") or "")
        if not _is_valid_csrf_submission(csrf_token, expected_csrf):
            return _redirect_with_return_to(
                "/config/connections/rss?create_new=1&error=csrf_failed",
                request,
                fallback="/config",
            )
        try:
            del poll_interval_minutes
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw = _read_raw_config()
            raw.setdefault("connections", {})
            if not isinstance(raw["connections"], dict):
                raw["connections"] = {}
            raw["connections"].setdefault("rss", {})
            if not isinstance(raw["connections"]["rss"], dict):
                raw["connections"]["rss"] = {}
            rows = raw["connections"]["rss"]
            existing_urls = {
                _normalize_rss_feed_url_for_dedupe(str(value.get("feed_url", "")).strip())
                for value in rows.values()
                if isinstance(value, dict) and _normalize_rss_feed_url_for_dedupe(str(value.get("feed_url", "")).strip())
            }
            payload = (await opml_file.read()).decode("utf-8", errors="replace")
            entries = parse_opml_feeds(payload)
            imported_count = 0
            default_poll_interval = _read_rss_poll_interval_minutes(raw)
            for entry in entries:
                normalized_feed_url = _normalize_rss_feed_url_for_dedupe(entry.feed_url)
                if not normalized_feed_url or normalized_feed_url in existing_urls:
                    continue
                ref = _next_rss_import_ref(rows, entry.title, normalized_feed_url)
                group_name = str(entry.tags[0]).strip()[:64] if entry.tags else ""
                rows[ref] = {
                    "feed_url": normalized_feed_url,
                    "group_name": group_name,
                    "timeout_seconds": 10,
                    "poll_interval_minutes": default_poll_interval,
                    "title": entry.title,
                    "description": "",
                    "aliases": [],
                    "tags": list(entry.tags[1:] if group_name else entry.tags),
                }
                existing_urls.add(normalized_feed_url)
                imported_count += 1
            _write_raw_config(raw)
            _reload_runtime()
            return _redirect_with_return_to(
                "/config/connections/rss?saved=1&mode=edit"
                f"&info={quote_plus(_connection_mutation_text(lang, 'message_1649', imported_count=imported_count))}",
                request,
                fallback="/config",
            )
        except Exception as exc:  # noqa: BLE001
            return _redirect_with_return_to(
                f"/config/connections/rss?create_new=1&error={quote_plus(_friendly_connection_mutation_error(lang, exc))}",
                request,
                fallback="/config",
            )

    async def config_rss_connections_ping_now(
        request: Request,
        rss_ref: str = Form(...),
    ) -> RedirectResponse:
        ref = _sanitize_connection_name(rss_ref)
        lang = str(getattr(request.state, "lang", "de") or "de")
        if not ref:
            return _redirect_with_return_to(
                "/config/connections/rss?error=Connection-Ref+ist+ung%C3%BCltig.",
                request,
                fallback="/config",
            )
        try:
            test_row = _read_rss_connections().get(ref)
            if not isinstance(test_row, dict):
                raise ConnectionAdminError("profile_not_found")
            test_result = build_connection_status_row("rss", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                return _redirect_with_return_to(
                    "/config/connections/rss?mode=edit"
                    f"&rss_ref={quote_plus(ref)}"
                    f"&rss_test_status=ok"
                    f"&info={quote_plus(str(test_result['message']))}",
                    request,
                    fallback="/config",
                )
            return _redirect_with_return_to(
                "/config/connections/rss?mode=edit"
                f"&rss_ref={quote_plus(ref)}"
                f"&rss_test_status=error"
                f"&error={quote_plus(str(test_result['message']))}",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            return _redirect_with_return_to(
                f"/config/connections/rss?mode=edit&rss_ref={quote_plus(ref)}&rss_test_status=error&error={quote_plus(_friendly_connection_mutation_error(lang, exc))}",
                request,
                fallback="/config",
            )

    async def config_mqtt_connections_save(
        request: Request,
        connection_ref: str = Form(...),
        original_ref: str = Form(""),
        connection_title: str = Form(""),
        connection_description: str = Form(""),
        connection_aliases: str = Form(""),
        connection_tags: str = Form(""),
        host: str = Form(""),
        port: int = Form(1883),
        user: str = Form(""),
        password: str = Form(""),
        topic: str = Form(""),
        timeout_seconds: int = Form(10),
        use_tls: str = Form("0"),
    ) -> RedirectResponse:
        try:
            lang = str(getattr(request.state, "lang", "de") or "de")
            raw, store, rows, ref, original_ref_clean, _is_create = _prepare_connection_save("mqtt", connection_ref, original_ref)
            if not store:
                raise ConnectionAdminError("security_store_required")
            existing_secret_ref = original_ref_clean or ref
            existing_password = store.get_secret(f"connections.mqtt.{existing_secret_ref}.password", default="")
            clean_password = str(password).strip() or existing_password
            if not clean_password:
                raise ConnectionAdminError("mqtt_password_missing")
            row_value = {
                "host": str(host).strip(),
                "port": max(1, int(port)),
                "user": str(user).strip(),
                "topic": str(topic).strip(),
                "timeout_seconds": max(5, int(timeout_seconds)),
                "use_tls": str(use_tls).strip().lower() in {"1", "true", "on", "yes"},
                **_build_connection_metadata(connection_title, connection_description, connection_aliases, connection_tags),
            }
            store.set_secret(f"connections.mqtt.{ref}.password", clean_password)
            await _finalize_connection_save(
                "mqtt",
                raw=raw,
                rows=rows,
                ref=ref,
                original_ref=original_ref_clean,
                row_value=row_value,
                store=store,
                secret_renames=[
                    (
                        f"connections.mqtt.{original_ref_clean}.password",
                        f"connections.mqtt.{ref}.password",
                    )
                ] if original_ref_clean and original_ref_clean != ref else [],
            )
            test_row = _read_mqtt_connections().get(ref, {})
            test_result = build_connection_status_row("mqtt", ref, test_row, page_probe=False, base_dir=BASE_DIR, lang=lang)
            if test_result["status"] == "ok":
                return _redirect_with_return_to(
                    f"/config/connections/mqtt?saved=1&info={quote_plus(_connection_saved_test_info('MQTT', lang, success=True))}&mqtt_ref={quote_plus(ref)}&mqtt_test_status=ok",
                    request,
                    fallback="/config",
                )
            return _redirect_with_return_to(
                f"/config/connections/mqtt?saved=1&info={quote_plus(_connection_saved_test_info('MQTT', lang, success=False))}&error={quote_plus(test_result['message'])}&mqtt_ref={quote_plus(ref)}&mqtt_test_status=error",
                request,
                fallback="/config",
            )
        except (OSError, ValueError) as exc:
            ref_hint = _sanitize_connection_name(original_ref) or _sanitize_connection_name(connection_ref)
            return _redirect_with_return_to(
                f"/config/connections/mqtt?error={quote_plus(_friendly_connection_mutation_error(lang, exc, kind='mqtt'))}&mqtt_ref={quote_plus(ref_hint)}",
                request,
                fallback="/config",
            )

    async def config_connections_keygen(
        request: Request,
        connection_ref: str = Form(...),
        overwrite: str = Form("0"),
    ) -> RedirectResponse:
        return await handle_ssh_keygen(
            request=request,
            connection_ref=connection_ref,
            overwrite=overwrite,
            sanitize_connection_name=_sanitize_connection_name,
            ssh_keys_dir=_ssh_keys_dir,
            ensure_ssh_keypair=_ensure_ssh_keypair,
            read_raw_config=_read_raw_config,
            write_raw_config=_write_raw_config,
            reload_runtime=_reload_runtime,
            redirect_with_return_to=_redirect_with_return_to,
            connection_mutation_text=_connection_mutation_text,
            friendly_connection_mutation_error=_friendly_connection_mutation_error,
            friendly_ssh_setup_error=_friendly_ssh_setup_error,
        )

    async def config_connections_key_exchange(
        request: Request,
        connection_ref: str = Form(...),
        login_user: str = Form(""),
        login_password: str = Form(""),
    ) -> RedirectResponse:
        return await handle_ssh_key_exchange(
            request=request,
            connection_ref=connection_ref,
            login_user=login_user,
            login_password=login_password,
            sanitize_connection_name=_sanitize_connection_name,
            read_ssh_connections=_read_ssh_connections,
            perform_ssh_key_exchange=_perform_ssh_key_exchange,
            read_raw_config=_read_raw_config,
            write_raw_config=_write_raw_config,
            reload_runtime=_reload_runtime,
            redirect_with_return_to=_redirect_with_return_to,
            connection_mutation_text=_connection_mutation_text,
            friendly_connection_mutation_error=_friendly_connection_mutation_error,
            friendly_ssh_setup_error=_friendly_ssh_setup_error,
        )

    async def config_connections_test(
        request: Request,
        connection_ref: str = Form(...),
    ) -> RedirectResponse:
        return await handle_ssh_test(
            request=request,
            connection_ref=connection_ref,
            base_dir=BASE_DIR,
            sanitize_connection_name=_sanitize_connection_name,
            read_ssh_connections=_read_ssh_connections,
            build_connection_status_row=build_connection_status_row,
            redirect_with_return_to=_redirect_with_return_to,
            friendly_connection_mutation_error=_friendly_connection_mutation_error,
        )

    return ConnectionMutationHandlers(
        rss_poll_interval_save=config_connections_rss_poll_interval_save,
        connection_delete=config_connections_delete,
        credential_rotate=config_connection_credential_rotate,
        ssh_save=config_connections_save,
        discord_save=config_discord_connections_save,
        sftp_save=config_sftp_connections_save,
        smb_save=config_smb_connections_save,
        webhook_save=config_webhook_connections_save,
        webhook_test=config_webhook_connections_test,
        smtp_save=config_smtp_connections_save,
        imap_save=config_imap_connections_save,
        http_api_save=config_http_api_connections_save,
        google_calendar_save=config_google_calendar_connections_save,
        rss_save=config_rss_connections_save,
        website_save=config_website_connections_save,
        rss_export_opml=config_rss_connections_export_opml,
        rss_import_opml=config_rss_connections_import_opml,
        rss_ping_now=config_rss_connections_ping_now,
        mqtt_save=config_mqtt_connections_save,
        ssh_keygen=config_connections_keygen,
        ssh_key_exchange=config_connections_key_exchange,
        ssh_test=config_connections_test,
    )
