from __future__ import annotations

from dataclasses import dataclass
import re
import shlex
from typing import Any


GUARDRAIL_CATALOG: dict[str, dict[str, Any]] = {
    "ssh_command": {
        "label": "SSH Command",
        "connection_kinds": {"ssh"},
    },
    "http_request": {
        "label": "HTTP Request",
        "connection_kinds": {"http_api", "webhook"},
    },
    "file_access": {
        "label": "File Access",
        "connection_kinds": {"sftp", "smb"},
    },
    "mqtt_publish": {
        "label": "MQTT Publish",
        "connection_kinds": {"mqtt"},
    },
}


@dataclass
class GuardrailDecision:
    allowed: bool
    reason: str = ""
    profile_ref: str = ""
    kind: str = ""


STANDARD_GUARDRAIL_CATALOG: dict[str, dict[str, Any]] = {
    "coding_agents_vibelab_only": {
        "version": 1,
        "scope": "ssh",
        "title": "Coding-Agents nur im Vibe:Lab",
        "title_en": "Coding agents only in Vibe:Lab",
    },
}


def _standard_guardrail_state(settings: Any, rule_id: str) -> tuple[bool, set[str]]:
    security = getattr(settings, "security", None)
    states = getattr(security, "standard_guardrails", {}) or {}
    state = states.get(rule_id) if isinstance(states, dict) else None
    # Missing state is the migration path for existing installations: built-in
    # safety rules are enabled unless an administrator deliberately disables one.
    if state is None:
        return True, set()
    if isinstance(state, dict):
        enabled = bool(state.get("enabled", True))
        source = state.get("connection_exceptions", ())
    else:
        enabled = bool(getattr(state, "enabled", True))
        source = getattr(state, "connection_exceptions", ())
    exceptions = {str(value or "").strip() for value in source or () if str(value or "").strip()}
    return enabled, exceptions


def _shell_executable_tokens(command: str) -> set[str]:
    """Return executable-looking tokens for deterministic security matching.

    This is protocol/security validation, not natural-language routing. Shell
    wrappers remain visible after tokenisation, including env, xargs, nohup and
    quoted ``sh -c``/``bash -lc`` payloads.
    """

    text = str(command or "").strip()
    if not text:
        return set()
    try:
        tokens = shlex.split(text, posix=True)
    except ValueError:
        tokens = text.split()
    rows: set[str] = set()
    pending = list(tokens)
    while pending:
        token = str(pending.pop(0) or "").strip().strip(";&|()")
        if not token or ("=" in token and not token.startswith("/")):
            continue
        rows.add(token.rsplit("/", 1)[-1].lower())
        # A quoted shell payload arrives as one token. Parse it once more so
        # an agent binary cannot hide behind ``bash -lc``.
        if any(char.isspace() for char in token):
            try:
                pending.extend(shlex.split(token, posix=True))
            except ValueError:
                pending.extend(token.split())
    return rows


def evaluate_standard_ssh_guardrails(
    *, settings: Any, connection_ref: str, command: str,
    configured_agent_binaries: tuple[str, ...] = (),
    controlled_vibelab: bool = False,
) -> GuardrailDecision:
    """Evaluate built-in SSH rules before profiles or confirmations.

    An active built-in deny is final. Confirmation callers must not convert it
    into a pending action. The controlled Vibe:Lab transport is the sole code
    path allowed to start coding-agent processes.
    """

    rule_id = "coding_agents_vibelab_only"
    if controlled_vibelab:
        return GuardrailDecision(True, profile_ref=rule_id, kind="ssh_command")
    enabled, exceptions = _standard_guardrail_state(settings, rule_id)
    if not enabled or str(connection_ref or "").strip() in exceptions:
        return GuardrailDecision(True, profile_ref=rule_id, kind="ssh_command")
    binaries = {"codex", "claude"}
    binaries.update(
        str(value or "").strip().rsplit("/", 1)[-1].lower()
        for value in configured_agent_binaries
        if str(value or "").strip()
    )
    if _shell_executable_tokens(command) & binaries:
        return GuardrailDecision(
            False,
            reason="standard_guardrail_coding_agents_vibelab_only",
            profile_ref=rule_id,
            kind="ssh_command",
        )
    return GuardrailDecision(True, profile_ref=rule_id, kind="ssh_command")


def normalize_guardrail_kind(kind: str) -> str:
    return str(kind or "").strip().lower().replace("-", "_")


def guardrail_kind_label(kind: str) -> str:
    clean_kind = normalize_guardrail_kind(kind)
    spec = GUARDRAIL_CATALOG.get(clean_kind, {})
    return str(spec.get("label") or clean_kind or "Guardrail").strip()


def guardrail_kind_options() -> list[str]:
    return list(GUARDRAIL_CATALOG.keys())


def guardrail_is_compatible(kind: str, connection_kind: str) -> bool:
    clean_kind = normalize_guardrail_kind(kind)
    clean_connection_kind = str(connection_kind or "").strip().lower().replace("-", "_")
    spec = GUARDRAIL_CATALOG.get(clean_kind, {})
    allowed = spec.get("connection_kinds", set())
    return isinstance(allowed, set) and clean_connection_kind in allowed


def normalize_guardrail_connection_kinds(values: Any, *, guardrail_kind: str = "") -> list[str]:
    if isinstance(values, str):
        source = re.split(r"[\s,]+", values)
    elif isinstance(values, list):
        source = values
    else:
        source = []
    rows: list[str] = []
    seen: set[str] = set()
    for item in source:
        clean = str(item or "").strip().lower().replace("-", "_")
        if not clean or clean in seen:
            continue
        if guardrail_kind and not guardrail_is_compatible(guardrail_kind, clean):
            continue
        seen.add(clean)
        rows.append(clean)
    return rows


def guardrail_applies_to_connection(profile: dict[str, Any] | None, connection_kind: str) -> bool:
    if not isinstance(profile, dict):
        return False
    clean_kind = normalize_guardrail_kind(str(profile.get("kind", "") or "ssh_command"))
    clean_connection_kind = str(connection_kind or "").strip().lower().replace("-", "_")
    if not guardrail_is_compatible(clean_kind, clean_connection_kind):
        return False
    scoped_kinds = normalize_guardrail_connection_kinds(profile.get("connection_kinds"), guardrail_kind=clean_kind)
    return not scoped_kinds or clean_connection_kind in scoped_kinds


def _clean_term_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    rows: list[str] = []
    for item in values:
        text = str(item).strip().lower()
        if text:
            rows.append(text)
    return rows


def clean_guardrail_recipe_ids(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    rows: list[str] = []
    seen: set[str] = set()
    for item in values:
        value = str(item or "").strip()
        if value and value not in seen:
            seen.add(value)
            rows.append(value)
    return rows


_SSH_ABSOLUTE_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[;&|]\s*)rm\s+(?:-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r)\s+(?:--\s+)?(?:/(?:\s|$)|/home(?:/|\s|$)|~(?:/|\s|$))"),
    re.compile(r"(?:^|[;&|]\s*)dd\b[^;&|]*\bof\s*=\s*/dev/(?:sd[a-z]|nvme\d+n\d+|disk\S*)\b"),
    re.compile(r"(?:>|\btee\s+)(?:\s*)/dev/(?:sd[a-z]|nvme\d+n\d+|disk\S*)\b"),
    re.compile(r"(?:^|[;&|]\s*)(?:mkfs(?:\.\w+)?|mkswap)\b[^;&|]*/dev/(?:sd[a-z]|nvme\d+n\d+|disk\S*)\b"),
    re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
    re.compile(r"(?:^|[;&|]\s*)(?:shutdown|reboot|halt|poweroff)(?:\s|$)"),
    re.compile(r"(?:^|[;&|]\s*)init\s+[06](?:\s|$)"),
)


def ssh_command_hits_absolute_block(command: str) -> bool:
    normalized = " ".join(str(command or "").split()).strip().lower()
    return bool(normalized and any(pattern.search(normalized) for pattern in _SSH_ABSOLUTE_BLOCK_PATTERNS))


def _normalize_guardrail_text(value: str) -> str:
    return " ".join(str(value or "").split()).strip().lower()


def _guardrail_term_matches(text: str, term: str) -> bool:
    clean_text = _normalize_guardrail_text(text)
    clean_term = _normalize_guardrail_text(term)
    if not clean_text or not clean_term:
        return False
    if "/" in clean_term or "\\" in clean_term:
        return clean_term in clean_text
    pattern = re.escape(clean_term)
    pattern = re.sub(r"\\\s+", r"\\s+", pattern)
    if clean_term[0].isalnum() or clean_term[0] == "_":
        pattern = r"(?<![a-z0-9_])" + pattern
    if clean_term[-1].isalnum() or clean_term[-1] == "_":
        pattern = pattern + r"(?![a-z0-9_])"
    return re.search(pattern, clean_text, flags=re.IGNORECASE) is not None


def _any_guardrail_term_matches(text: str, terms: list[str]) -> bool:
    return any(_guardrail_term_matches(text, token) for token in terms)


def resolve_guardrail_profile(settings: Any, ref: str) -> dict[str, Any] | None:
    clean_ref = str(ref or "").strip()
    if not clean_ref:
        return None
    security_cfg = getattr(settings, "security", object())
    profiles = getattr(security_cfg, "guardrails", {}) or {}
    profile = profiles.get(clean_ref) if isinstance(profiles, dict) else None
    if profile is None:
        return None
    if isinstance(profile, dict):
        kind = normalize_guardrail_kind(str(profile.get("kind", "")).strip() or "ssh_command")
        return {
            "kind": kind,
            "title": str(profile.get("title", "")).strip(),
            "description": str(profile.get("description", "")).strip(),
            "allow_terms": _clean_term_list(profile.get("allow_terms", [])),
            "deny_terms": _clean_term_list(profile.get("deny_terms", [])),
            "allow_recipe_ids": clean_guardrail_recipe_ids(profile.get("allow_recipe_ids", [])),
        }
    return {
        "kind": normalize_guardrail_kind(str(getattr(profile, "kind", "")).strip() or "ssh_command"),
        "title": str(getattr(profile, "title", "")).strip(),
        "description": str(getattr(profile, "description", "")).strip(),
        "allow_terms": _clean_term_list(getattr(profile, "allow_terms", [])),
        "deny_terms": _clean_term_list(getattr(profile, "deny_terms", [])),
        "allow_recipe_ids": clean_guardrail_recipe_ids(getattr(profile, "allow_recipe_ids", [])),
    }


def evaluate_guardrail(*, profile_ref: str, profile: dict[str, Any] | None, kind: str, text: str) -> GuardrailDecision:
    clean_kind = normalize_guardrail_kind(kind)
    if not profile:
        return GuardrailDecision(allowed=True, profile_ref=profile_ref, kind=clean_kind)
    profile_kind = normalize_guardrail_kind(str(profile.get("kind", "")).strip() or clean_kind)
    if profile_kind != clean_kind:
        return GuardrailDecision(
            allowed=False,
            reason=f"guardrail_kind_mismatch:{profile_kind}",
            profile_ref=profile_ref,
            kind=profile_kind,
        )

    lowered = _normalize_guardrail_text(text)
    deny_terms = _clean_term_list(profile.get("deny_terms", []))
    allow_terms = _clean_term_list(profile.get("allow_terms", []))

    if deny_terms and _any_guardrail_term_matches(lowered, deny_terms):
        return GuardrailDecision(
            allowed=False,
            reason="guardrail_denied",
            profile_ref=profile_ref,
            kind=profile_kind,
        )
    if allow_terms and not _any_guardrail_term_matches(lowered, allow_terms):
        return GuardrailDecision(
            allowed=False,
            reason="guardrail_not_allowed",
            profile_ref=profile_ref,
            kind=profile_kind,
        )
    return GuardrailDecision(allowed=True, profile_ref=profile_ref, kind=profile_kind)
