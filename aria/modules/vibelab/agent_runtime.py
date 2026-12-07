"""Structured Vibe:Lab coding-agent sessions and ARIA-owned safety floor.

Adapters consume the official structured protocol emitted by Claude Code and
the Codex App Server.  They intentionally do not interpret terminal prose.
"""

from __future__ import annotations

from dataclasses import dataclass
import asyncio
import inspect
import json
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex
import time
from typing import Any, AsyncIterator, Callable, Protocol

from aria.modules.action_confirmation.ledger import CLAIMED, REPLAYED
from aria.modules.platform_primitives.i18n import I18NStore
from aria.modules.platform_primitives.secret_redaction import redact_text
from aria.modules.platform_primitives.sandbox_paths import clean_extra_paths

from .store import VibeLabStore

MODEL_PRICES_USD_PER_MILLION = {
    "gpt-5-codex": {"input": 1.25, "cached": 0.125, "output": 10.0},
    "gpt-5.6-sol": {"input": 1.25, "cached": 0.125, "output": 10.0},
}
_I18N = I18NStore(Path(__file__).resolve().parents[2] / "i18n")


def _safe_output(value: object, limit: int = 8000) -> str:
    return redact_text(value or "", limit=limit)


HANDOVER_SOURCE_STATUSES = frozenset({"done", "merged", "error", "interrupted"})


_MODEL_REJECTED = ("issue with the selected model", "model not supported", "model_not_found", "does not exist or you do not have access", "unsupported model")


def model_was_rejected(payload: Any) -> bool:
    """True when an agent error says the requested MODEL is the problem (no name rules: whatever model the agent refuses is dropped)."""
    text = str(payload).lower()
    return any(marker in text for marker in _MODEL_REJECTED)


@dataclass(frozen=True, slots=True)
class AgentEvent:
    kind: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    decision: str
    reason: str


class StructuredAgentTransport(Protocol):
    async def stream(self, request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]: ...
    async def respond(self, session_id: str, request_id: str, decision: str) -> None: ...
    async def interrupt(self, session_id: str) -> None: ...
    async def resume(self, request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]: ...


def _split_command(command: str) -> tuple[list[str], bool]:
    """Split a shell command into argv. A command that cannot be split (an apostrophe in a heredoc or comment)
    is reported as unreadable instead of raising: the floor then asks the owner."""
    if not command:
        return [], False
    try:
        return shlex.split(command), False
    except ValueError:
        return [], True


_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
_WRAPPERS = {"env", "command", "exec", "nohup", "time", "nice", "setsid", "stdbuf", "xargs", "timeout", "builtin"}
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def _strip_heredocs(text: str) -> tuple[str, bool]:
    """Heredoc bodies are data, not commands. Returns the text without them and whether a heredoc feeds a shell."""
    kept: list[str] = []
    waiting: list[tuple[str, bool]] = []
    feeds_shell = False
    for line in text.split("\n"):
        if waiting:
            delimiter, dashed = waiting[0]
            if (line.strip() if dashed else line.rstrip("\r")) == delimiter:
                waiting.pop(0)
            continue
        kept.append(line)
        for match in _HEREDOC.finditer(line):
            waiting.append((match.group(2), "<<-" in match.group(0)))
            head = line[: match.start()].split()
            if head and PurePosixPath(head[-1].lstrip("(")).name in _SHELLS:
                feeds_shell = True
    return "\n".join(kept), feeds_shell


def _extract_substitutions(text: str) -> tuple[str, list[str], bool]:
    """Replace $(...) and `...` by a placeholder and return their inner texts (analysed on their own)."""
    out: list[str] = []
    inner: list[str] = []
    index, single, broken = 0, False, False
    while index < len(text):
        char = text[index]
        if char == "'":
            single = not single
        if not single and char == "$" and text[index + 1:index + 2] == "(" and text[index + 2:index + 3] != "(":
            depth, cursor = 1, index + 2
            while cursor < len(text) and depth:
                depth += (text[cursor] == "(") - (text[cursor] == ")")
                cursor += 1
            if depth:
                broken = True
                break
            inner.append(text[index + 2:cursor - 1])
            out.append(" __SUB__ ")
            index = cursor
            continue
        if not single and char == "`":
            end = text.find("`", index + 1)
            if end < 0:
                broken = True
                break
            inner.append(text[index + 1:end])
            out.append(" __SUB__ ")
            index = end + 1
            continue
        out.append(char)
        index += 1
    return "".join(out), inner, broken


def _analyze_shell(command: str, depth: int = 0) -> tuple[list[list[str]], set[str]]:
    """Every simple command inside a shell command line (pipes, lists, substitutions, `bash -c`, wrappers).

    Deterministic parsing of a command protocol, not interpretation of language. Flags: `unreadable` (could not be
    parsed safely), `pipe_to_shell` (something is piped or fed into a shell/interpreter). Anything unclear = flag.
    """
    commands: list[list[str]] = []
    flags: set[str] = set()
    if depth > 3:
        return commands, {"unreadable"}
    text, feeds_shell = _strip_heredocs(str(command or ""))
    if feeds_shell:
        flags.add("pipe_to_shell")
    text, inner, broken = _extract_substitutions(text)
    if broken:
        flags.add("unreadable")
    for part in inner:
        sub_commands, sub_flags = _analyze_shell(part, depth + 1)
        commands.extend(sub_commands)
        flags |= sub_flags
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|<>()\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return commands, flags | {"unreadable"}
    segments: list[list[str]] = [[]]
    piped_into: list[bool] = [False]
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if token and set(token) <= set("<>"):
            skip_next = True            # a redirection and its target are not part of the command
            continue
        if token and set(token) <= set(";&|()\n"):
            if segments[-1]:
                segments.append([])
                piped_into.append("|" in token)
            elif "|" in token:
                piped_into[-1] = True
            continue
        segments[-1].append(token)
    for words, was_piped in zip(segments, piped_into):
        argv = list(words)
        while argv and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argv[0]):
            argv.pop(0)
        for _ in range(6):
            if not argv:
                break
            name = PurePosixPath(argv[0]).name.lower()
            if name in _SHELLS:
                break
            if name not in _WRAPPERS:
                break
            argv.pop(0)
            while argv and (argv[0].startswith("-") or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argv[0]) or (name == "timeout" and re.fullmatch(r"[0-9.]+[smhd]?", argv[0]))):
                argv.pop(0)
        if not argv:
            continue
        name = PurePosixPath(argv[0]).name.lower()
        if name in _SHELLS:
            script_index = next((i for i, value in enumerate(argv[1:], 1) if value.startswith("-") and not value.startswith("--") and "c" in value[1:]), 0)
            if script_index and script_index + 1 < len(argv):
                sub_commands, sub_flags = _analyze_shell(argv[script_index + 1], depth + 1)
                commands.extend(sub_commands)
                flags |= sub_flags
                commands.append(argv[:1])
                continue
            if was_piped or len(argv) == 1:
                flags.add("pipe_to_shell")
        commands.append(argv)
    return commands, flags


def _git_subcommand(argv: list[str]) -> str:
    """The git subcommand after global options such as `-C dir`, `-c k=v`, `--no-pager`."""
    skip_value = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"}
    index = 1
    while index < len(argv):
        value = argv[index]
        if value in skip_value:
            index += 2
            continue
        if value.startswith("-"):
            index += 1
            continue
        return value.lower()
    return ""


class HardFloorPolicy:
    """The non-bypassable floor that applies at every autonomy level."""

    _SECRET_NAMES = {
        ".env", ".netrc", ".npmrc", ".pypirc", "credentials",
        "credentials.json", ".credentials.json", "id_rsa", "id_ed25519", ".git-credentials",
    }
    # Writing here changes what runs later (git hooks) or how the agent itself is governed (its settings).
    _SENSITIVE_DIRS = {".git", ".claude", ".codex"}
    _FORBIDDEN_GIT = {"push", "merge", "tag"}
    _FORBIDDEN_COMMANDS = {
        "rm", "mkfs", "fdisk", "shutdown", "reboot", "poweroff",
        "docker", "kubectl", "systemctl", "sudo", "su", "doas",
    }

    @staticmethod
    def _inside(path: str, worktree: str) -> bool:
        """Lexical containment (the host is remote, symlinks cannot be resolved here): `..` segments are folded first."""
        import posixpath
        root = posixpath.normpath(worktree)
        target = posixpath.normpath(path if posixpath.isabs(path) else posixpath.join(root, path))
        return target == root or target.startswith(root.rstrip("/") + "/")

    def decide(self, autonomy: str, action: dict[str, Any]) -> PolicyDecision:
        level = str(autonomy or "L0").upper()
        kind = str(action.get("kind") or action.get("tool") or "").lower()
        argv = [str(value) for value in action.get("argv", ())]
        path = str(action.get("path") or action.get("target") or "")
        parts = {part.lower() for part in PurePosixPath(path or ".").parts}
        name = PurePosixPath(path or ".").name.lower()
        if name in self._SECRET_NAMES or name.startswith(".env.") or parts & {".ssh", ".gnupg", ".aws"}:
            return PolicyDecision("deny", "secret_path_refused")
        worktree = str(action.get("cwd") or "")
        outside = bool(path and worktree and not self._inside(path, worktree))
        sensitive = bool(path and (parts & {value for value in self._SENSITIVE_DIRS}))
        raw_command = action.get("command") if isinstance(action.get("command"), str) else ""
        if raw_command:
            commands, flags = _analyze_shell(raw_command)
        elif argv:
            commands, flags = _analyze_shell(" ".join(shlex.quote(value) for value in argv))
        else:
            commands, flags = [], set()
        for words in commands:
            command = PurePosixPath(words[0]).name.lower()
            if command == "git" and _git_subcommand(words) in self._FORBIDDEN_GIT:
                return PolicyDecision("deny", "git_publish_refused")
            if command in self._FORBIDDEN_COMMANDS:
                return PolicyDecision("deny", "destructive_or_host_command_refused")
        lowered = (raw_command or " ".join(argv)).lower()
        if "--dangerously-bypass" in lowered or "--full-auto" in lowered or "--yolo" in lowered:
            return PolicyDecision("deny", "bypass_mode_refused")
        if kind in {"deploy", "push", "merge", "tag", "host_admin"}:
            return PolicyDecision("deny", "hard_floor_refused")
        if kind == "shell" and "unreadable" in flags:
            return PolicyDecision("confirm", "command_unreadable_confirm")
        if kind == "shell" and "pipe_to_shell" in flags:
            return PolicyDecision("confirm", "pipe_to_shell_confirm")
        if outside and kind in {"read", "search", "write"}:
            return PolicyDecision("confirm", "outside_worktree_confirm")
        if sensitive and kind == "write":
            return PolicyDecision("confirm", "sensitive_path_confirm")
        if kind in {"read", "search", "git_status", "git_log", "git_diff"}:
            if level == "L0":
                return PolicyDecision("confirm", "autonomy_l0_every_action")
            return PolicyDecision("allow", "worktree_read_allowed")
        if level == "L3" and kind in {"write", "shell", "test"}:
            return PolicyDecision("allow", "autonomy_l3")
        if level == "L2" and kind in {"write", "test"}:
            return PolicyDecision("allow", "autonomy_l2")
        return PolicyDecision("confirm", "aria_confirmation_required")


class _BaseAdapter:
    name = "agent"

    def __init__(self, transport: StructuredAgentTransport) -> None:
        self.transport = transport

    async def start(self, request: dict[str, Any]) -> AsyncIterator[AgentEvent]:
        async for source in self.transport.stream(request):
            event = self._normalize(source)
            if event is not None:
                yield event

    async def resume(self, request: dict[str, Any]) -> AsyncIterator[AgentEvent]:
        async for source in self.transport.resume(request):
            event = self._normalize(source)
            if event is not None:
                yield event

    async def respond_approval(self, session_id: str, request_id: str, decision: str) -> None:
        await self.transport.respond(session_id, request_id, decision)

    async def interrupt(self, session_id: str) -> None:
        await self.transport.interrupt(session_id)

    def _normalize(self, source: dict[str, Any]) -> AgentEvent | None:
        raise NotImplementedError


class ClaudeAgentAdapter(_BaseAdapter):
    name = "claude"

    def __init__(self, transport: StructuredAgentTransport) -> None:
        super().__init__(transport)
        self._streamed_text = False
        self._interrupt_requested = False
        self._answer_round = 0
        self._round_has_text = False
        self._need_text_break = False

    async def interrupt(self, session_id: str) -> None:
        self._interrupt_requested = True
        await self.transport.interrupt(session_id)

    @staticmethod
    def _tool_action(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        lowered = tool.lower()
        action: dict[str, Any] = {"tool": tool, "arguments": arguments}
        if lowered in {"read", "glob", "grep", "ls"}:
            action["kind"] = "read" if lowered == "read" else "search"
            path = str(arguments.get("file_path") or arguments.get("path") or "")
            if path:
                action["path"] = path
        elif lowered in {"write", "edit", "multiedit", "notebookedit"}:
            action.update({"kind": "write", "path": str(arguments.get("file_path") or arguments.get("path") or "")})
        elif lowered in {"bash", "shell", "powershell"}:
            command = str(arguments.get("command") or "")
            argv, unreadable = _split_command(command)
            action.update({"kind": "shell", "command": command, "argv": argv, "unparsed": unreadable})
        else:
            action["kind"] = "tool"
        return action

    def _normalize(self, source: dict[str, Any]) -> AgentEvent | None:
        method = str(source.get("method") or "")
        params = dict(source.get("params") or {})
        if method in {"aria/progress", "aria/heartbeat", "aria/diagnostic"}:
            return AgentEvent(method.removeprefix("aria/"), params)
        if method == "aria/error":
            return AgentEvent("error", {"error": params.get("reason") or "agent_protocol_error", **params})
        kind = str(source.get("type") or "")
        if kind == "system" and source.get("subtype") == "init":
            self._streamed_text = False
            self._round_has_text = False
            self._need_text_break = False
            self._answer_round += 1
            return AgentEvent("thread", {
                "thread_id": str(source.get("session_id") or ""),
                "model_used": str(source.get("model") or ""),
                "model_provider": "anthropic",
            })
        if kind == "stream_event":
            event = source.get("event") if isinstance(source.get("event"), dict) else {}
            delta = event.get("delta") if isinstance(event.get("delta"), dict) else {}
            block = event.get("content_block") if isinstance(event.get("content_block"), dict) else {}
            if event.get("type") == "content_block_start" and block.get("type") == "text" and self._round_has_text:
                # A new text block after tool calls is a new paragraph, not a
                # continuation: without a break the rounds run together.
                self._need_text_break = True
                return None
            if event.get("type") == "content_block_start" and block.get("type") == "thinking":
                # The real stream carries the thinking block but an EMPTY text (only a token estimate follows),
                # so there is nothing to display except the fact that the model is thinking.
                return AgentEvent("activity", {"kind": "thinking"})
            if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                self._streamed_text = True
                text = str(delta.get("text") or "")
                if self._need_text_break and text:
                    text = "\n\n" + text.lstrip("\n")
                    self._need_text_break = False
                if text.strip():
                    self._round_has_text = True
                return AgentEvent("assistant_delta", {
                    "text": text, "item_id": f"claude-answer-{self._answer_round}",
                    "phase": "final_answer",
                })
            return None
        if kind == "assistant":
            message = source.get("message") if isinstance(source.get("message"), dict) else {}
            content = list(message.get("content") or ())
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                tool = str(block.get("name") or "")
                action = self._tool_action(tool, dict(block.get("input") or {}))
                action["item_id"] = str(block.get("id") or "")
                if action["kind"] == "write":
                    return AgentEvent("file_change", {
                        "item_id": action["item_id"], "status": "started",
                        "changes": [{"path": action.get("path", ""), "kind": "update", "diff": ""}],
                    })
                return AgentEvent("command_execution", {
                    **action, "command": str(action.get("command") or tool),
                    "status": "started", "output": "", "duration_ms": 0,
                })
            if not self._streamed_text:
                text = "".join(str(block.get("text") or "") for block in content if isinstance(block, dict) and block.get("type") == "text")
                if text:
                    return AgentEvent("assistant_delta", {"text": text, "item_id": str(message.get("id") or f"claude-answer-{self._answer_round}"), "phase": "final_answer", "complete": True})
            return None
        if kind == "control_request":
            request = source.get("request") if isinstance(source.get("request"), dict) else {}
            if request.get("subtype") != "can_use_tool":
                return AgentEvent("error", {
                    "error": _I18N.t("de", "vibelab.agent.claude_control_unsupported", "Unsupported Claude control request"),
                    "subtype": request.get("subtype"),
                })
            tool = str(request.get("tool_name") or "")
            payload = self._tool_action(tool, dict(request.get("input") or {}))
            payload.update({"request_id": str(source.get("request_id") or ""), "tool": tool})
            return AgentEvent("approval_requested", payload)
        if kind == "result":
            subtype = str(source.get("subtype") or "").lower()
            if self._interrupt_requested and subtype == "error_during_execution" and bool(source.get("is_error")):
                self._interrupt_requested = False
                return AgentEvent("interrupted", {
                    "status": "interrupted",
                    "message": _I18N.t("de", "vibelab.agent.status_interrupted", "Interrupted"),
                    "subtype": subtype,
                })
            if bool(source.get("is_error")) or subtype in {"error", "error_during_execution"}:
                return AgentEvent("error", {
                    "cost_usd": float(source.get("total_cost_usd") or 0.0),
                    "error": "Claude Code konnte den Lauf nicht abschliessen.",
                    "detail": _safe_output(source.get("result") or source.get("errors") or ""),
                    "subtype": str(source.get("subtype") or "error"),
                })
            usage = dict(source.get("usage") or {})
            usage["cost_usd"] = float(source.get("total_cost_usd") or 0.0)
            return AgentEvent("completed", {
                "result": str(source.get("result") or ""), "usage": usage,
                "session_id": str(source.get("session_id") or ""),
                "model": str(source.get("model") or ""), "subtype": str(source.get("subtype") or ""),
            })
        if kind == "rate_limit_event":
            return self._claude_quota_event(source)
        if kind == "user":
            return None
        return None

    @staticmethod
    def _claude_quota_event(source: dict[str, Any]) -> AgentEvent | None:
        """Claude Code reports the subscription's usage windows in ``rate_limit_event`` frames.

        ``utilization`` is 0..1; the 5-hour window is the one that limits a working session, the 7-day window rides along.
        The frame is mapped to the same snapshot shape Codex uses, so the chips/stats need no Claude-specific path.
        Nothing is invented: a frame without a usable window yields no event.
        """
        info = dict(source.get("rate_limit_info") or {})
        windows = dict(info.get("unifiedWindows") or {})

        def window(name: str, minutes: int) -> dict[str, Any] | None:
            row = windows.get(name)
            if not isinstance(row, dict) or row.get("utilization") is None:
                return None
            try:
                used = float(row["utilization"]) * 100.0
                resets = int(row.get("resetsAt") or 0)
            except (TypeError, ValueError):
                return None
            return {"usedPercent": max(0.0, min(100.0, used)), "windowDurationMins": minutes, "resetsAt": resets}

        five_hour, seven_day = window("five_hour", 300), window("seven_day", 10080)
        primary = five_hour or seven_day
        if primary is None:
            return None
        payload: dict[str, Any] = {"limitId": "claude", "primary": primary}
        if five_hour and seven_day:
            payload["secondary"] = seven_day
        return AgentEvent("quota_updated", payload)


class CodexAgentAdapter(_BaseAdapter):
    name = "codex"

    def __init__(self, transport: StructuredAgentTransport) -> None:
        super().__init__(transport)
        self._file_changes: dict[str, dict[str, Any]] = {}
        self._reasoning_summaries: dict[str, list[str]] = {}
        self._commands: dict[str, dict[str, Any]] = {}
        self._message_phases: dict[str, str] = {}
        self._current_model = ""

    @staticmethod
    def _file_change_details(item: dict[str, Any]) -> dict[str, Any]:
        changes = []
        for raw in list(item.get("changes") or ())[:40]:
            if not isinstance(raw, dict):
                continue
            path = str(raw.get("path") or raw.get("filePath") or raw.get("file_path") or "")[:800]
            raw_kind = raw.get("kind") or raw.get("type") or "update"
            if isinstance(raw_kind, dict):
                kind = str(raw_kind.get("type") or raw_kind.get("kind") or "update")[:40]
                move_path = str(raw_kind.get("move_path") or raw_kind.get("movePath") or "")[:800]
            else:
                kind, move_path = str(raw_kind)[:40], ""
            diff = str(raw.get("diff") or raw.get("unifiedDiff") or raw.get("patch") or "")
            changes.append({"path": path, "kind": kind, "move_path": move_path, "diff": "\n".join(diff.splitlines()[:20])})
        return {"changes": changes, "item_id": str(item.get("id") or item.get("itemId") or "")}

    def _normalize(self, source: dict[str, Any]) -> AgentEvent | None:
        method = str(source.get("method") or "")
        params = dict(source.get("params") or {})
        if method == "thread/started":
            thread = dict(params.get("thread") or {})
            self._current_model = str(thread.get("model") or self._current_model)
            return None
        if method in {"item/started", "item/updated"}:
            item = dict(params.get("item") or {})
            item_id = str(item.get("id") or item.get("itemId") or params.get("itemId") or "")
            if item_id and str(item.get("type") or "") == "agentMessage":
                self._message_phases[item_id] = str(item.get("phase") or "")
            if item_id and str(item.get("type") or "") == "fileChange":
                existing = dict(self._file_changes.get(item_id) or {})
                existing.update(self._file_change_details(item))
                self._file_changes[item_id] = existing
                return AgentEvent("progress", {
                    "message": "file_change_details", "item_id": item_id,
                    **existing,
                })
            if item_id and str(item.get("type") or "") == "commandExecution":
                command = {
                    "item_id": item_id, "command": str(item.get("command") or "")[:2000],
                    "output": _safe_output(item.get("aggregatedOutput")),
                    "duration_ms": max(0, int(item.get("durationMs") or 0)),
                    "status": str(item.get("status") or "inProgress")[:40],
                }
                self._commands[item_id] = command
                return AgentEvent("command_execution", command)
        if method == "item/agentMessage/delta":
            item_id = str(params.get("itemId") or params.get("item_id") or "agent-message")
            return AgentEvent("assistant_delta", {
                "text": str(params.get("delta") or ""),
                "item_id": item_id,
                "phase": self._message_phases.get(item_id, ""),
            })
        if method in {
            "item/commandExecution/requestApproval", "item/fileChange/requestApproval",
            "execCommandApproval", "applyPatchApproval",
            "item/permissions/requestApproval", "item/tool/requestUserInput",
            "mcpServer/elicitation/request",
        }:
            # JSON-RPC ids belong to the server.  Preserve an integer 0 as
            # faithfully as a string id; `or` used to lose that value.
            raw_request_id = source["id"] if "id" in source else params.get("request_id", "")
            params["request_id"] = str(raw_request_id)
            params["protocol_method"] = method
            if method == "item/fileChange/requestApproval":
                item_id = str(params.get("itemId") or params.get("item_id") or "")
                details = dict(self._file_changes.get(item_id) or {})
                params.update(details)
                if not details.get("changes"):
                    params["details_pending"] = True
            kinds = {
                "item/commandExecution/requestApproval": "shell",
                "item/fileChange/requestApproval": "write",
                "execCommandApproval": "shell",
                "applyPatchApproval": "write",
                "item/permissions/requestApproval": "permission",
                "item/tool/requestUserInput": "user_input",
                "mcpServer/elicitation/request": "elicitation",
            }
            params.setdefault("kind", kinds[method])
            command = params.get("command") or ()
            if isinstance(command, str):
                argv, unreadable = _split_command(command)
                params.setdefault("argv", argv)
                if unreadable:
                    params.setdefault("unparsed", True)
            else:
                params.setdefault("argv", [str(value) for value in command])
            return AgentEvent("approval_requested", params)
        # A server request unknown to this ARIA version is never silently
        # discarded.  It becomes a conservative approval card; the transport
        # returns a JSON-RPC refusal if the user declines or it times out.
        if method and source.get("id") is not None:
            return AgentEvent("approval_requested", {
                "request_id": str(source.get("id")), "protocol_method": method,
                "kind": "unknown_server_request", "raw": params,
            })
        if method in {"item/reasoning/summaryTextDelta", "item/reasoning/summary_text_delta"}:
            item_id = str(params.get("itemId") or params.get("item_id") or "reasoning")
            index = max(0, int(params.get("summaryIndex") or params.get("summary_index") or 0))
            parts = self._reasoning_summaries.setdefault(item_id, [])
            while len(parts) <= index:
                parts.append("")
            parts[index] += str(params.get("delta") or params.get("text") or "")
            return AgentEvent("reasoning_summary_delta", {"item_id": item_id, "parts": list(parts)})
        if method in {"item/reasoning/summaryPartAdded", "item/reasoning/summary_part_added"}:
            item_id = str(params.get("itemId") or params.get("item_id") or "reasoning")
            index = max(0, int(params.get("summaryIndex") or params.get("summary_index") or 0))
            parts = self._reasoning_summaries.setdefault(item_id, [])
            while len(parts) <= index:
                parts.append("")
            supplied = str(params.get("text") or params.get("summary") or "")
            if supplied:
                parts[index] = supplied
            return AgentEvent("reasoning_summary_part", {"item_id": item_id, "parts": list(parts)})
        if method in {"turn/plan/updated", "turn/planUpdated"}:
            raw_plan = params.get("plan") or params.get("steps") or ()
            if isinstance(raw_plan, dict):
                raw_plan = raw_plan.get("steps") or ()
            return AgentEvent("plan_updated", {
                "steps": [dict(step) for step in raw_plan if isinstance(step, dict)][:40],
            })
        if method in {"item/reasoning/delta", "item/reasoning/textDelta"}:
            return AgentEvent("reasoning_delta", {
                "text": str(params.get("delta") or params.get("text") or ""),
                "item_id": str(params.get("itemId") or "reasoning"),
            })
        if method == "item/commandExecution/outputDelta":
            item_id = str(params.get("itemId") or params.get("item_id") or "")
            command = dict(self._commands.get(item_id) or {"item_id": item_id})
            command["output"] = _safe_output(str(command.get("output") or "") + str(params.get("delta") or ""))
            self._commands[item_id] = command
            return AgentEvent("command_execution", command)
        if method == "thread/tokenUsage/updated":
            usage = dict(params.get("tokenUsage") or {})
            if usage.get("estimatedUsageUsdMicros") is None:
                total = dict(usage.get("total") or {})
                input_tokens = max(0, int(total.get("inputTokens") or 0))
                cached_tokens = max(0, int(total.get("cachedInputTokens") or 0))
                output_tokens = max(0, int(total.get("outputTokens") or 0))
                usage.setdefault("model", self._current_model)
                prices = MODEL_PRICES_USD_PER_MILLION.get(str(usage.get("model") or ""))
                if prices:
                    usd = ((input_tokens - min(input_tokens, cached_tokens)) * prices["input"] + cached_tokens * prices["cached"] + output_tokens * prices["output"]) / 1_000_000
                    usage["estimatedUsageUsdMicros"] = int(round(max(0.0, usd) * 1_000_000))
            return AgentEvent("token_usage", usage)
        if method == "account/rateLimits/updated":
            return AgentEvent("quota_updated", dict(params.get("rateLimits") or {}))
        if method == "turn/completed":
            turn = dict(params.get("turn") or {})
            if str(turn.get("status") or "completed") != "completed":
                return AgentEvent("error", {"error": turn.get("error") or turn.get("status") or "turn_failed"})
            return AgentEvent("completed", {**params, **turn})
        if method == "aria/thread":
            # Codex uses camelCase on the wire. Normalize it once so the
            # persisted event contract has one canonical key.
            return AgentEvent("thread", {
                "thread_id": str(params.get("threadId") or params.get("thread_id") or ""),
                "model_used": str(params.get("modelUsed") or ""),
                "effort_used": str(params.get("effortUsed") or ""),
                "requested_model": str(params.get("requestedModel") or ""),
                "requested_effort": str(params.get("requestedEffort") or ""),
                "model_provider": str(params.get("modelProvider") or ""),
            })
        if method in {"aria/progress", "aria/heartbeat", "aria/diagnostic"}:
            return AgentEvent(method.removeprefix("aria/"), params)
        if method == "aria/error":
            return AgentEvent("error", {"error": params.get("reason") or "agent_protocol_error", **params})
        if method == "item/completed":
            item = dict(params.get("item") or {})
            if str(item.get("type") or "") == "agentMessage":
                item_id = str(item.get("id") or item.get("itemId") or "agent-message")
                phase = str(item.get("phase") or self._message_phases.get(item_id) or "")
                self._message_phases[item_id] = phase
                return AgentEvent("assistant_delta", {
                    "item_id": item_id, "phase": phase, "complete": True,
                    "text": str(item.get("text") or item.get("content") or ""),
                })
            if str(item.get("type") or "") == "commandExecution":
                item_id = str(item.get("id") or item.get("itemId") or "")
                command = {
                    "item_id": item_id, "command": str(item.get("command") or "")[:2000],
                    "output": _safe_output(item.get("aggregatedOutput") or self._commands.get(item_id, {}).get("output")),
                    "duration_ms": max(0, int(item.get("durationMs") or 0)),
                    "status": str(item.get("status") or "completed")[:40],
                }
                self._commands[item_id] = command
                return AgentEvent("command_execution", command)
            if str(item.get("type") or "") == "fileChange":
                return AgentEvent("file_change", {**self._file_change_details(item), "status": str(item.get("status") or "completed")})
            if str(item.get("type") or "") == "reasoning":
                item_id = str(item.get("id") or item.get("itemId") or "reasoning")
                parts = [str(part) for part in list(item.get("summary") or ())]
                self._reasoning_summaries[item_id] = parts
                return AgentEvent("reasoning_summary", {
                    "item_id": item_id, "parts": parts, "complete": True,
                })
            return AgentEvent("event", params)
        if method in {"turn/failed", "error", "thread/usage/updated"}:
            return AgentEvent("error" if method in {"turn/failed", "error"} else "event", params)
        return None


class SandboxUnavailable(ValueError):
    """Autonomy L3 was requested, the host cannot confine the agent and the attached agent has not been switched to ``off``.

    The owner decides in the browser (start without sandbox, which sets the agent to ``off``), so this carries only identifiers and the probe state."""

    def __init__(self, *, state: str, project_id: str, agent_ref: str) -> None:
        super().__init__("vibelab_sandbox_unavailable")
        self.state = str(state or "")
        self.project_id = str(project_id)
        self.agent_ref = str(agent_ref)


class ProjectStateDirty(ValueError):
    """The project folder holds changes a fresh worktree would not contain; the owner must choose first.

    Carries counts and names only (never file contents). Raised before any worktree, snapshot or session exists.
    """

    def __init__(self, state: dict[str, Any]) -> None:
        super().__init__("vibelab_agent_project_dirty")
        self.state = dict(state)


# A snapshot copies the uncommitted state into the agent's worktree, so it must stay small and explicit.
SNAPSHOT_MAX_BYTES = 100 * 1024 * 1024
PROJECT_STATE_CHOICES = frozenset({"proceed_dirty", "snapshot"})


def _sandbox_tmp_reminder() -> str:
    """alpha1170: one line for every follow-up turn of an L3 run (a run begun before the full note existed never saw it)."""
    return (
        "[ARIA note, not written by the user] Sandbox: /tmp is emptied every turn. Keep reusable tools in `~/.cache/aria-agent-tools/<project>/` "
        "and check there before installing again. Do not run `git commit`: the sandbox keeps the repository's refs read-only on purpose, and ARIA saves your changes as a commit when the run ends. Background jobs end with your turn: do not start one and wait for a later notification, finish the work or report its state before you answer."
    )


def _sandbox_tmp_note() -> str:
    """alpha1170: at autonomy L3 /tmp is a fresh private tmpfs on every turn, so agents rebuilt their test tools each time (time and tokens)."""
    return (
        "[ARIA note, not written by the user] In this sandboxed run /tmp is a fresh, empty folder for every turn: anything you put there "
        "(node_modules, a browser test setup, helper scripts) is gone in the next turn. Keep reusable tools in `~/.cache/aria-agent-tools/<project>/` instead: "
        "that folder survives turns and runs and is outside the git worktree, so it is never committed. "
        "Check whether your tools are already there before you install them again. "
        "Do not run `git commit` (it fails here by design: the repository's refs are read-only in the sandbox): leave your changes in the working tree, ARIA saves them as a commit when the run ends. "
        "Background jobs end with your turn: do not start one and wait for a later notification, finish the work or report its state before you answer."
    )


def _handover_environment_note(*, new_worktree: str, old_worktree: str, project_path: str) -> str:
    """alpha1170: what a handover run must know about its NEW folder (the owner's dev server kept serving the old one). Added to the agent's prompt only, not to the visible chat."""
    return (
        "[ARIA note, not written by the user] This run works in a NEW git worktree:\n"
        f"  new folder: {new_worktree}\n"
        f"  previous run's folder: {old_worktree} (still on disk, but this run does not use it)\n"
        f"  main project folder: {project_path}\n"
        "- A dev server started in the previous folder keeps serving the OLD state. Start any server you need from the NEW folder. "
        "Before starting one, check which ports are taken and in which folder they run (`ss -ltnp`, `readlink /proc/<pid>/cwd`); "
        "never stop a server you did not start yourself.\n"
        "- Git-ignored files (node_modules, .env, build output) are not part of a worktree. Check `ls -ld node_modules`; if it is missing, "
        "either link the main project's copy (`ln -s <main project folder>/node_modules node_modules`; this shares the packages with the main project and every other run) "
        "or install the packages here.\n"
        "- When you finish, tell the user the new folder path, the exact start command and the port."
    )


class AgentSessionService:
    def __init__(
        self, *, store: VibeLabStore, pending_store: Any, ledger: Any,
        adapter_factory: Callable[[str], Any], workspace: Any,
        dev_history: Any | None = None,
        event_notifier: Callable[..., Any] | None = None,
        approval_ttl_seconds: int = 15 * 60, worktree_retention_days: int = 7,
    ) -> None:
        self.store = store
        self.pending_store = pending_store
        self.ledger = ledger
        self.adapter_factory = adapter_factory
        self.workspace = workspace
        self.dev_history = dev_history
        self.event_notifier = event_notifier
        self.policy = HardFloorPolicy()
        self.approval_ttl_seconds = max(60, min(int(approval_ttl_seconds), 15 * 60))
        self.worktree_retention_days = max(1, min(int(worktree_retention_days), 365))
        self._adapters: dict[str, Any] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._delivery_tasks: dict[str, asyncio.Task[None]] = {}
        self._stream_buffers: dict[tuple[str, str], dict[str, Any]] = {}

    async def _notify(self, session: dict[str, Any], *, event_key: str, status: str) -> None:
        if self.event_notifier is None:
            return
        try:
            current = self.store.get_agent_session(
                str(session["owner_id"]), str(session["session_id"]),
            ) or session
            project = self.store.get_project(
                str(session["owner_id"]), str(session["project_id"]),
            ) or {}
            await self._call(
                self.event_notifier,
                event_key=event_key,
                project=str(project.get("name") or "Vibe:Lab"),
                window=str(current.get("pane_id") or session.get("pane_id") or ""),
                status=status,
                duration=max(0, int(time.time() - float(current.get("created_at") or time.time()))),
                cost=max(0.0, float(current.get("cost_usd") or 0.0)),
                pane_id=str(current.get("pane_id") or session.get("pane_id") or ""),
            )
        except Exception:
            return

    @staticmethod
    async def _call(callable_value: Any, **kwargs: Any) -> Any:
        result = callable_value(**kwargs)
        return await result if inspect.isawaitable(result) else result

    async def _project_state_preflight(
        self, *, ssh_ref: str, project_path: str, choice: str,
    ) -> dict[str, Any]:
        """Compare the project folder with what a fresh worktree (cut from HEAD) would contain.

        Advisory and read-only: a failing check never blocks the start (it is recorded and shown as a small
        warning). A dirty folder blocks until the owner chose; the choice is recorded. Returns the diagnostic
        summary (counts and names only); `choice == "snapshot"` asks the caller to create the snapshot later.
        """
        scanner = getattr(self.workspace, "project_state_scan", None)
        if not callable(scanner):
            return {}
        try:
            state = dict(await self._call(scanner, ssh_ref=ssh_ref, project_path=project_path))
        except Exception as exc:  # advisory check: never blocks, never silent
            return {"status": "unavailable", "error": str(exc)[:160]}
        if not state.get("is_git_repo") or not state.get("has_commit"):
            return {}           # the existing start errors report a missing repository / commit
        summary = {key: state.get(key) for key in ("branch", "head", "tracked", "untracked", "bytes", "truncated")}
        if not state.get("dirty"):
            return {"status": "clean", **summary}
        snapshot_allowed = not state.get("truncated") and int(state.get("bytes") or 0) <= SNAPSHOT_MAX_BYTES
        if choice not in PROJECT_STATE_CHOICES:
            raise ProjectStateDirty({
                **summary, "files": list(state.get("files") or ())[:20], "snapshot_allowed": snapshot_allowed,
            })
        if choice == "snapshot" and not snapshot_allowed:
            raise ValueError("vibelab_agent_snapshot_too_large")
        return {"status": "dirty", "choice": choice, **summary}

    async def _sandbox_request(
        self, *, autonomy: str, project_id: str, agent_ref: str, agent: dict[str, Any], ssh_ref: str,
    ) -> tuple[dict[str, Any] | None, str]:
        """The sandbox part of an agent request and its label ("bwrap" / "off" / ""), decided for autonomy L3 only (L0-L2 ask for every action).

        ``auto`` (default): the agent runs inside bubblewrap; a host that cannot do that refuses the run instead of silently running
        unsandboxed. ``off`` (per attached agent, confirmed when it was chosen): no sandbox, and the run says so."""
        if str(autonomy or "").upper() != "L3":
            return None, ""
        config = self.store.get_project_agent(project_id, agent_ref) or {}
        if str(config.get("sandbox") or "auto") == "off":
            return None, "off"
        probe = getattr(self.workspace, "probe_sandbox", None)
        if not callable(probe):
            return None, ""                                       # a workspace without host access (fixtures); the real adapter always has it
        snapshot = dict(agent.get("capability_snapshot") or {})
        state = str(snapshot.get("sandbox") or "")
        if not state:                                             # the agent was tested before the sandbox existed: ask the host once
            state = str(await self._call(probe, ssh_ref=ssh_ref) or "")
            if state:
                capabilities = set(snapshot.get("capabilities") or ()) | ({"sandbox"} if state == "ok" else set())
                self.store.save_capability_snapshot(str(agent["ref"]), {**snapshot, "sandbox": state, "capabilities": sorted(capabilities)})
        if state != "ok":
            raise SandboxUnavailable(state=state, project_id=project_id, agent_ref=agent_ref)
        return {"extra_rw": clean_extra_paths(config.get("sandbox_extra_rw"))}, "bwrap"

    async def _handover_base(
        self, *, owner_id: str, project_id: str, base_session_id: str, ssh_ref: str,
    ) -> tuple[str, dict[str, Any]]:
        """Validate the run a handover continues from and return its worktree commit. Nothing is created here."""
        source = self.store.get_agent_session(owner_id, base_session_id)
        if source is None or str(source.get("project_id")) != str(project_id) or not str(source.get("worktree") or ""):
            raise ValueError("vibelab_handover_source_invalid")
        if str(source.get("status") or "") in {"running", "waiting_approval"}:
            raise ValueError("vibelab_agent_run_active")
        try:
            await self._commit_session_changes(source)      # work the old run left uncommitted must be part of the base
            head = str(await self._call(self.workspace.worktree_head, ssh_ref=ssh_ref, worktree=str(source["worktree"])))
        except Exception as exc:
            raise ValueError("vibelab_handover_uncommitted") from exc
        return head, {"choice": "handover", "status": "ok", "from": base_session_id[:40], "base": head[:12]}

    async def request_handover(self, *, owner_id: str, actor_role: str, session_id: str, prompt: str) -> dict[str, Any]:
        """Ask the SAME agent (it holds the context) for a short handover, as a normal visible turn marked ``handover``."""
        if str(actor_role).lower() != "admin":
            raise PermissionError("vibelab_admin_required")
        session = self.store.get_agent_session(owner_id, session_id)
        if session is None:
            raise ValueError("vibelab_agent_session_not_found")
        # A run is "finished" for a handover in every end state that keeps its agent thread: done, merged into the
        # project folder, ended by an error (e.g. the total timeout) or interrupted. Not while it is still active.
        if session.get("archived_at") is not None or str(session.get("status") or "") not in HANDOVER_SOURCE_STATUSES:
            raise ValueError("vibelab_handover_run_not_finished")
        return await self.resume(
            owner_id=owner_id, actor_role=actor_role, session_id=session_id, prompt=str(prompt),
            background=True, turn_kind="handover",
        )

    async def start(
        self, *, owner_id: str, actor_role: str, project_id: str, pane_id: str,
        prompt: str, image_paths: tuple[str, ...] = (), background: bool = False,
        low_disk_confirmed: bool = False,
        model: str = "", effort: str = "", project_state_choice: str = "", base_session_id: str = "",
    ) -> dict[str, Any]:
        if str(actor_role).lower() != "admin":
            raise PermissionError("vibelab_admin_required")
        project = self.store.get_project(owner_id, project_id)
        if project is None:
            raise ValueError("vibelab_project_not_found")
        pane = self.store.get_pane(owner_id, pane_id)
        if pane is None:
            raise ValueError("vibelab_pane_not_found")
        if str(pane.get("bound_project_id") or "") != str(project_id):
            raise ValueError("vibelab_pane_project_mismatch")
        # A Connection can have several attached coding agents; honour the
        # pane's chosen agent and fall back to the Connection's primary.
        pane_agent_ref = str(pane.get("bound_agent_ref") or "").strip() or str(project.get("coding_agent_ref") or "")
        agent = self.store.get_coding_agent(pane_agent_ref)
        if agent is None:
            raise ValueError("vibelab_coding_agent_required")
        snapshot = dict(agent.get("capability_snapshot") or {})
        required = {"app-server"} if agent["agent_type"] == "codex" else {
            "stream-json", "partial-messages", "permission-prompt-tool",
            "verbose", "model", "resume",
        }
        if not snapshot.get("available") or not required.issubset(set(snapshot.get("capabilities") or ())):
            raise ValueError("vibelab_agent_incompatible_or_missing")
        budget = float(agent.get("budget_usd") or 0.0)
        spent = self.store.agent_project_cost(owner_id, project_id, since=self.store.month_start())
        if budget > 0 and spent >= budget:
            raise ValueError(f"vibelab_agent_budget_exhausted:{spent:.2f}:{budget:.2f}")
        session_id = "vas-" + secrets.token_hex(10)
        branch_slug = str(project.get("project_slug") or "project")
        recorded_worktrees = self.store.project_agent_worktrees(owner_id, project_id)
        project_path = str(project.get("project_folder") or "")
        if not project_path:
            roots = list(agent.get("allowed_roots") or ())
            if not roots:
                raise ValueError("vibelab_project_folder_required")
            project_path = str(PurePosixPath(str(roots[0])) / str(project["repo_relative_path"]))
        state_ssh_ref = str((project or {}).get("ssh_ref") or agent["ssh_ref"])
        early_cfg = self.store.get_project_agent(project_id, pane_agent_ref) or {}
        early_autonomy = str(early_cfg.get("autonomy") or project.get("autonomy") or "L0")
        sandbox_request, sandbox_label = await self._sandbox_request(          # refuses an L3 run the host cannot confine BEFORE anything is created
            autonomy=early_autonomy, project_id=project_id, agent_ref=pane_agent_ref, agent=agent, ssh_ref=state_ssh_ref,
        )
        handover_base = ""
        if str(base_session_id or "").strip():
            # "New run with handover": the new worktree is cut from the finished run's own result, not from the project folder.
            handover_base, preflight = await self._handover_base(
                owner_id=owner_id, project_id=project_id, base_session_id=str(base_session_id), ssh_ref=state_ssh_ref,
            )
        else:
            preflight = await self._project_state_preflight(
                ssh_ref=state_ssh_ref, project_path=project_path, choice=str(project_state_choice or ""),
            )
        inventory_reader = getattr(self.workspace, "worktree_inventory", None)
        cleanup = getattr(self.workspace, "cleanup_agent_worktrees", None)
        if callable(inventory_reader):
            inventory = await self._call(
                inventory_reader, ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), project_path=project_path,
                project_slug=branch_slug, recorded_worktrees=recorded_worktrees,
            )
            cutoff = time.time() - self.worktree_retention_days * 86400
            expired = tuple(
                str(item.get("path") or "")
                for item in list(inventory.get("rows") or ())
                if not bool(item.get("changed"))
                and bool(item.get("merged"))
                and float(item.get("mtime") or 0.0) < cutoff
                and str(item.get("path") or "")
            )
            if expired and callable(cleanup):
                await self._call(
                    cleanup, ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), project_path=project_path,
                    paths=expired,
                )
                inventory = await self._call(
                    inventory_reader, ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), project_path=project_path,
                    project_slug=branch_slug, recorded_worktrees=recorded_worktrees,
                )
            if int(inventory.get("free", 0) or 0) < 2 * 1024**3 and not low_disk_confirmed:
                raise ValueError("vibelab_agent_worktree_disk_low")
        base_ref = ""
        if preflight.get("choice") == "snapshot":
            # Created only now: the disk check above may still ask the owner, and nothing may be left behind then.
            snapshot = await self._call(
                self.workspace.snapshot_project_state, ssh_ref=state_ssh_ref, project_path=project_path, session_id=session_id,
            )
            base_ref = str(dict(snapshot).get("commit") or "")
            if not base_ref:
                raise ValueError("vibelab_agent_snapshot_failed")
            preflight["snapshot"] = base_ref[:12]
        if handover_base:
            base_ref = handover_base
        prepare_extra = {"base_ref": base_ref} if base_ref else {}
        prepared = await self._call(
            self.workspace.prepare_agent_worktree,
            ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), project_path=project_path,
            project_slug=branch_slug, session_id=session_id, **prepare_extra,
        )
        # Per-agent settings (owner wish alpha1102): a Connection can attach several
        # coding agents, each with its own autonomy/model/effort. Resolve from the
        # chosen agent's project_agents row; fall back to the Connection defaults.
        agent_cfg = self.store.get_project_agent(project_id, pane_agent_ref) or {}
        agent_autonomy = str(agent_cfg.get("autonomy") or project.get("autonomy") or "L0")
        if agent_cfg:
            # Empty model/effort on an attached agent = that agent's OWN default. Inheriting the
            # project's model would hand e.g. a Codex model id to a Claude agent (alpha1105).
            agent_model = str(agent_cfg.get("default_model") or "")
            agent_effort = str(agent_cfg.get("default_effort") or "")
        else:
            agent_model = str(project.get("default_model") or "")
            agent_effort = str(project.get("default_effort") or "")
        row = self.store.create_agent_session(
            session_id=session_id, owner_id=owner_id, project_id=project_id, pane_id=pane_id,
            agent_ref=str(agent["ref"]), agent_type=str(agent["agent_type"]),
            autonomy=agent_autonomy,
            branch=str(prepared.get("branch") or f"vibelab/{branch_slug}/{session_id}"),
            worktree=str(prepared.get("worktree") or ""), prompt=str(prompt)[:4000],
            base_commit=str(prepared.get("base_commit") or ""),
            model=str(model if self._model_known(str(agent["ref"]), model) else "") or str(agent_model if self._model_known(str(agent["ref"]), agent_model) else ""), effort=str(effort or agent_effort or ""),
        )
        self.store.add_agent_event(session_id, "user_prompt", {"text": str(prompt)[:4000], "images": [{"path": path} for path in image_paths[:4]]})
        if sandbox_label:
            self.store.update_agent_diagnostic(session_id, {"phase": "sandbox", "sandbox": sandbox_label})
        await self._note_project_settings(session_id, agent, ssh_ref=state_ssh_ref, worktree=str(row.get("worktree") or ""))
        if preflight:
            self.store.update_agent_diagnostic(session_id, {"phase": "preflight", "preflight": preflight})
            if preflight.get("status") == "unavailable":
                self.store.add_agent_event(session_id, "progress", {"message": "preflight_unavailable"})
            elif preflight.get("choice") == "snapshot":
                self.store.add_agent_event(session_id, "progress", {
                    "message": "preflight_snapshot", "tracked": preflight.get("tracked"), "untracked": preflight.get("untracked"),
                })
            elif preflight.get("choice") == "handover":
                self.store.add_agent_event(session_id, "progress", {"message": "handover_start"})
        agent = await self._with_effort_capability(agent, str(row.get("effort") or ""), ssh_ref=state_ssh_ref)
        try:
            adapter = self.adapter_factory(str(agent["agent_type"]), agent)
        except TypeError:
            adapter = self.adapter_factory(str(agent["agent_type"]))
        self._adapters[session_id] = adapter
        run_prompt = str(prompt)[:20_000]
        if str(row.get("autonomy") or "") == "L3":
            run_prompt = (run_prompt + "\n\n" + _sandbox_tmp_note())[:20_000]
        if handover_base:
            source_row = self.store.get_agent_session(owner_id, str(base_session_id)) or {}
            run_prompt = (run_prompt + "\n\n" + _handover_environment_note(
                new_worktree=str(row.get("worktree") or ""), old_worktree=str(source_row.get("worktree") or ""), project_path=project_path,
            ))[:20_000]
        request = {
            "session_id": session_id, "prompt": run_prompt,
            "cwd": row["worktree"], "images": list(image_paths[:8]),
            "permission_mode": "default", "dangerously_bypass_approvals": False,
            "autonomy": row["autonomy"],
            "thinking_mode": str(project.get("thinking_mode") or "concise"),
            "model": str(row.get("model") or "") or None,
            "effort": str(row.get("effort") or "") or None,
        }
        if sandbox_request is not None:
            request["sandbox"] = sandbox_request
        events = self._events_with_model_fallback(session_id, row, adapter.start, request)
        if background:
            self._tasks[session_id] = asyncio.create_task(
                self._consume(session_id, row, events)
            )
        else:
            await self._consume(session_id, row, events)
        return self.store.get_agent_session(owner_id, session_id) or row

    def _model_known(self, agent_ref: str, model: str) -> bool:
        """A model is sent only when the agent's own (cached) model list contains it. No list known = trust it; a refusal is handled by _events_with_model_fallback."""
        if not str(model or "").strip():
            return True
        cached = self.store.get_agent_models(agent_ref)
        if not cached:
            return True
        return str(model) in {str(item.get("id") or "") for item in cached} | {str(item.get("model") or "") for item in cached}

    async def _events_with_model_fallback(
        self, session_id: str, session: dict[str, Any], factory: Any, request: dict[str, Any],
    ) -> AsyncIterator[AgentEvent]:
        """Run the agent; when it refuses the requested model, repeat ONCE with the agent's own default and forget the refused model (run and window)."""
        async for event in factory(request):
            if event.kind == "error" and request.get("model") and model_was_rejected(event.payload):
                refused = str(request["model"])
                self.store.add_agent_event(session_id, "progress", {"message": "model_rejected_retry", "model": refused[:80]})
                self.store.clear_agent_session_model(session_id)
                pane_id = str(session.get("pane_id") or "")
                if pane_id:
                    try:
                        pane = self.store.get_pane(str(session["owner_id"]), pane_id) or {}
                        if str(pane.get("model") or "") == refused:
                            self.store.set_pane_model(str(session["owner_id"]), pane_id, model="", effort=str(pane.get("effort") or ""))
                    except Exception:  # pragma: no cover - the retry itself must not depend on the window row
                        pass
                async for retry_event in factory({**request, "model": None}):
                    yield retry_event
                return
            yield event

    async def _consume(
        self, session_id: str, session: dict[str, Any], events: AsyncIterator[AgentEvent],
    ) -> None:
        delivery_task = asyncio.create_task(self._approval_delivery_loop(session_id))
        self._delivery_tasks[session_id] = delivery_task
        try:
            async for event in events:
                # Keep the reply handoff durable even though the production
                # entrypoint is single-worker. It protects an approval from
                # a transient HTTP failure/restart without pretending that a
                # response was written before the transport confirms it.
                await self._deliver_queued_approvals(session_id)
                waiting = await self._handle_event(session, event)
                if waiting:
                    self.store.set_agent_session_status(session_id, "waiting_approval")
                elif event.kind not in {"completed", "error", "interrupted"}:
                    current = self.store.get_agent_session(
                        str(session["owner_id"]), session_id,
                    ) or {}
                    if current.get("status") not in {"waiting_approval", "done", "error", "interrupted"}:
                        self.store.set_agent_session_status(session_id, "running")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.store.add_agent_event(session_id, "error", {"error": str(exc)[:1000]})
            self.store.finish_agent_session(
                session_id, status="error", result=str(exc)[:1000], cost_usd=0.0,
            )
            await self._record_run_history(session, "error")
            await self._notify(
                session, event_key=f"error:{session_id}", status="failed",
            )
        finally:
            delivery_task.cancel()
            self._delivery_tasks.pop(session_id, None)
            self._tasks.pop(session_id, None)

    def _expire_pending_approvals(self, session: dict[str, Any], reason: str) -> None:
        """A finished run can no longer receive an answer: close its open approval cards."""
        owner, session_id = str(session["owner_id"]), str(session["session_id"])
        for approval in self.store.list_agent_approvals(owner, session_id):
            if str(approval.get("state") or "") == "pending":
                self.store.decide_agent_approval(owner, session_id, str(approval["token"]), "expired", reason)

    async def _approval_delivery_loop(self, session_id: str) -> None:
        """Drain cross-worker approval handoffs even while Codex emits no frames."""
        try:
            while session_id in self._adapters:
                await self._deliver_queued_approvals(session_id)
                await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            raise

    def _flush_stream_buffers(self, session_id: str, *, final: bool) -> None:
        for key, buffered in list(self._stream_buffers.items()):
            if key[0] != session_id:
                continue
            text = str(buffered.get("text") or "")
            if text:
                payload = {name: value for name, value in buffered.items() if name != "frames"}
                self.store.upsert_agent_stream_event(session_id, "assistant_delta", key[1], payload, append_text=True)
            if final:
                self._stream_buffers.pop(key, None)
            else:
                self._stream_buffers[key] = {**{n: v for n, v in buffered.items() if n not in {"text", "frames"}}, "text": "", "frames": 0}

    def _ensure_turn_answer(self, session: dict[str, Any], result: str, provider: dict[str, Any] | None = None) -> dict[str, Any]:
        """The provider's final ``result`` text must appear under the prompt it answers.

        The answer normally arrives as streamed text. When the stream carried none of it (or only earlier
        commentary), the run ended "Fertig" with steps but no answer while the text sat unused in the session
        result. Pure bookkeeping: compare stored text with the provider's own result, never interpret it.

        Returns a content-free summary for the run's technical details (lengths and counts only), so a missing
        answer can be traced to "provider sent no text" versus "text was not stored".
        """
        text = result.strip()
        events = self.store.list_agent_events(str(session["owner_id"]), str(session["session_id"]))
        last_prompt = max((i for i, row in enumerate(events) if row.get("event_type") == "user_prompt"), default=-1)
        answers = [
            str((row.get("payload") or {}).get("text") or "")
            for row in events[last_prompt + 1:]
            if row.get("event_type") == "assistant_delta"
        ]
        summary: dict[str, Any] = {
            "phase": "turn_result", "result_chars": len(text), "turn_answer_events": len(answers),
            "answer_source": "stream" if answers else "none",
        }
        # Numbers and the provider's own status word only: they tell "model produced no text" from "text was lost".
        provider = provider or {}
        usage = dict(provider.get("usage") or {})
        summary["provider_subtype"] = str(provider.get("subtype") or "")[:60]
        for name in ("output_tokens", "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            if isinstance(usage.get(name), (int, float)):
                summary[name] = int(usage[name])
        if not text or any(text in answer for answer in answers):
            return summary
        self.store.add_agent_event(str(session["session_id"]), "assistant_delta", {
            "text": text, "item_id": f"result-{int(time.time() * 1000)}", "phase": "final_answer", "complete": True,
        })
        summary.update(answer_source="result", turn_answer_events=len(answers) + 1)
        return summary


    def _reads_attached_image(self, session: dict[str, Any], payload: dict[str, Any]) -> bool:
        if str(payload.get("kind") or "") != "read" or str(payload.get("tool") or "").lower() != "read":
            return False
        path = str(payload.get("path") or "")
        if not path:
            return False
        try:
            rows = self.store.list_agent_events(str(session["owner_id"]), str(session["session_id"]))
        except Exception:
            return False
        for row in rows:
            if row.get("event_type") != "user_prompt":
                continue
            for image in list((row.get("payload") or {}).get("images") or ()):
                if isinstance(image, dict) and str(image.get("path") or "") == path:
                    return True
        return False

    async def _handle_event(self, session: dict[str, Any], event: AgentEvent) -> bool:
        session_id = str(session["session_id"])
        item_id = str(event.payload.get("item_id") or "")
        if event.kind == "assistant_delta" and item_id:
            key = (session_id, item_id)
            if event.payload.get("complete"):
                self._stream_buffers.pop(key, None)
                self.store.upsert_agent_stream_event(session_id, event.kind, item_id, event.payload)
                if event.payload.get("phase") == "final_answer":
                    self.store.set_agent_result(session_id, str(event.payload.get("text") or ""))
                return False
            buffered = self._stream_buffers.setdefault(key, {**event.payload, "text": "", "frames": 0})
            buffered.update({name: value for name, value in event.payload.items() if name != "text"})
            buffered["text"] = str(buffered.get("text") or "") + str(event.payload.get("text") or "")
            buffered["frames"] = int(buffered.get("frames") or 0) + 1
            if int(buffered["frames"]) >= 25:
                text = str(buffered.pop("text", "")); buffered.pop("frames", None)
                self.store.upsert_agent_stream_event(session_id, event.kind, item_id, {**buffered, "text": text}, append_text=True)
                self._stream_buffers[key] = {**event.payload, "text": "", "frames": 0}
        elif event.kind in {"reasoning_summary_delta", "reasoning_summary_part", "reasoning_summary"} and item_id:
            self.store.upsert_agent_stream_event(session_id, event.kind, item_id, event.payload)
        else:
            # Text the agent wrote before this event is stored first: the owner sees a sentence as soon as the
            # next tool call or heartbeat arrives (not only after 25 frames or at the very end) and the stored
            # order matches what happened.
            self._flush_stream_buffers(session_id, final=event.kind in {"completed", "error", "interrupted"})
            self.store.add_agent_event(session_id, event.kind, event.payload)
        if event.kind == "thread":
            self.store.set_agent_provider_thread(
                session["session_id"], str(
                    event.payload.get("thread_id") or event.payload.get("threadId") or ""
                ),
            )
            self.store.set_agent_model_truth(
                session["session_id"],
                requested_model=str(event.payload.get("requested_model") or session.get("model") or ""),
                requested_effort=str(event.payload.get("requested_effort") or session.get("effort") or ""),
                model_used=str(event.payload.get("model_used") or ""),
                effort_used=str(event.payload.get("effort_used") or ""),
            )
            self.store.update_agent_diagnostic(session["session_id"], {
                "requested_model": str(event.payload.get("requested_model") or session.get("model") or ""),
                "requested_effort": str(event.payload.get("requested_effort") or session.get("effort") or ""),
                "model_used": str(event.payload.get("model_used") or ""),
                "effort_used": str(event.payload.get("effort_used") or ""),
                "model_provider": str(event.payload.get("model_provider") or ""),
            })
        elif event.kind == "diagnostic":
            self.store.update_agent_diagnostic(session["session_id"], event.payload)
        elif event.kind == "quota_updated":
            self.store.save_quota_snapshot(str(session["agent_ref"]), event.payload)
        elif event.kind == "token_usage":
            usage_snapshot = dict(event.payload)
            total = dict(usage_snapshot.get("total") or {})
            self.store.set_agent_session_tokens(
                str(session["session_id"]),
                int(total.get("inputTokens") or 0) + int(total.get("outputTokens") or 0),
            )
            self.store.update_agent_diagnostic(session["session_id"], {
                "context_usage": {
                    "last": dict(usage_snapshot.get("last") or {}),
                    "model_context_window": int(
                        usage_snapshot.get("modelContextWindow")
                        or usage_snapshot.get("model_context_window") or 0
                    ),
                },
            })
            micros = usage_snapshot.get("estimatedUsageUsdMicros")
            if micros is None:
                micros = usage_snapshot.get("estimated_usage_usd_micros")
            if micros is not None:
                self.store.set_agent_session_cost(
                    str(session["session_id"]), max(0.0, float(micros) / 1_000_000.0),
                )
        elif event.kind == "progress" and event.payload.get("message") == "file_change_details":
            self.store.enrich_pending_file_approval(
                str(session["session_id"]), str(event.payload.get("item_id") or ""),
                {"changes": list(event.payload.get("changes") or ())},
            )
        elif event.kind == "approval_requested":
            decision = self.policy.decide(
                str(session["autonomy"]), {**event.payload, "cwd": str(session.get("worktree") or "")},
            )
            adapter = self._adapters.get(str(session["session_id"]))
            request_id = str(
                event.payload["request_id"] if "request_id" in event.payload else ""
            )
            fingerprint = self.store.approval_fingerprint(event.payload)
            if decision.decision == "confirm" and self._reads_attached_image(session, event.payload):
                # alpha1162: the owner attached this image to the prompt; reading exactly that file
                # (it lives outside the worktree) must not need a confirmation of its own.
                decision = PolicyDecision("allow", "attached_image")
            if decision.decision == "confirm" and self.store.has_agent_session_grant(
                str(session["session_id"]), fingerprint,
            ):
                decision = PolicyDecision("allow", "session_grant")
            if decision.decision in {"deny", "allow"}:
                if adapter is None:
                    raise RuntimeError("vibelab_agent_approval_channel_unavailable")
                try:
                    await adapter.respond_approval(session["session_id"], request_id, decision.decision)
                except Exception as exc:
                    self.store.add_agent_event(session["session_id"], "approval_send_failed", {
                        "request_id": request_id, "reason": str(exc)[:500],
                    })
                    raise RuntimeError(f"vibelab_agent_approval_send_failed:{exc}") from exc
                self.store.add_agent_approval(
                    session_id=session["session_id"], owner_id=session["owner_id"],
                    request_id=request_id, token="", action=event.payload,
                    state="denied" if decision.decision == "deny" else "approved",
                    reason=f"sent:{decision.reason}",
                )
                self.store.add_agent_event(session["session_id"], "approval_response", {
                    "request_id": request_id, "decision": decision.decision, "sent": True,
                })
                return False
            token = secrets.token_hex(12)
            frozen = {
                "kind": "vibelab_agent_approval", "session_id": session["session_id"],
                "request_id": request_id, "action": event.payload,
            }
            self.pending_store.put(
                user_id=session["owner_id"], token=token,
                tool_name="vibelab_agent_approval", frozen_arguments=frozen,
                preview=json.dumps(event.payload, ensure_ascii=False, sort_keys=True)[:1500],
                request_message="Vibe:Lab agent approval", now=time.time(),
            )
            self.store.add_agent_approval(
                session_id=session["session_id"], owner_id=session["owner_id"],
                request_id=request_id, token=token, action=event.payload,
                state="pending", reason=decision.reason,
            )
            await self._notify(
                session, event_key=f"approval:{token}", status="approval_required",
            )
            return True
        elif event.kind == "completed":
            usage = dict(event.payload.get("usage") or {})
            current = self.store.get_agent_session(
                str(session["owner_id"]), str(session["session_id"])
            ) or session
            violation = await self._post_turn_guardrail_violation(current)
            if violation:
                self.store.add_agent_event(session["session_id"], "guardrail_violation", violation)
                self.store.finish_agent_session(
                    session["session_id"], status="error",
                    result="", cost_usd=0.0,
                )
                await self._record_run_history(session, "error")
                return False
            try:
                await self._commit_session_changes(current)
            except Exception as exc:  # the agent's work is done; a failed housekeeping commit must not turn it into an error
                self.store.update_agent_diagnostic(str(session["session_id"]), {"phase": "commit_failed", "commit_error": str(exc)[:240]})
                self.store.add_agent_event(str(session["session_id"]), "progress", {"message": "commit_failed"})
            summary = self._ensure_turn_answer(session, str(event.payload.get("result") or ""), event.payload)
            self.store.update_agent_diagnostic(str(session["session_id"]), summary)
            stored = self.store.get_agent_session(str(session["owner_id"]), str(session["session_id"])) or {}
            if self._is_empty_turn(summary, event.payload):
                # alpha1182: the provider ended the turn with "success" but produced nothing (no tokens, no text): the prompt was not
                # processed. Its running cost figure is a stale copy of an older state, so it must not touch the stored sum.
                self.store.update_agent_diagnostic(str(session["session_id"]), {"phase": "empty_turn", "empty_turn": True})
                self.store.finish_agent_session(
                    session["session_id"], status="error",
                    result="Der Agent hat nicht geantwortet (leere Antwort). Der Prompt wurde nicht verarbeitet. Bitte erneut senden.",
                    cost_usd=0.0,
                )
                await self._record_run_history(session, "error")
                await self._notify(session, event_key=f"error:{session_id}", status="failed")
                return False
            self._record_turn_cost(session, stored, float(usage.get("cost_usd") or 0.0))
            self.store.finish_agent_session(
                session["session_id"], status="done",
                result=str(
                    event.payload.get("result") or event.payload.get("text")
                    or current.get("result") or ""
                )[:100_000],
                cost_usd=self._turn_cost_to_add(session, stored, usage),
            )
            await self._record_run_history(session, "done")
            await self._notify(
                session, event_key=f"done:{session_id}", status="done",
            )
        elif event.kind == "error":
            self._expire_pending_approvals(session, "run_failed")
            failed_stored = self.store.get_agent_session(str(session["owner_id"]), str(session["session_id"])) or {}
            self._record_turn_cost(session, failed_stored, float(event.payload.get("cost_usd") or 0.0))   # a failed Claude turn reports its spend too
            self.store.finish_agent_session(
                session["session_id"], status="error",
                result=str(event.payload.get("error") or event.payload)[:1000],
                cost_usd=0.0,
            )
            await self._record_run_history(session, "error")
            await self._notify(
                session, event_key=f"error:{session_id}", status="failed",
            )
        elif event.kind == "interrupted":
            self.store.finish_agent_session(
                session["session_id"], status="interrupted",
                result=str(event.payload.get("message") or "")[:1000], cost_usd=0.0,
            )
            await self._record_run_history(session, "interrupted")
        return False

    async def _with_effort_capability(self, agent: dict[str, Any], effort: str, *, ssh_ref: str) -> dict[str, Any]:
        """Agents probed before `--effort` was used by ARIA lack that capability. Probe ONCE (a single `claude --help`)
        when an effort is requested, remember the result, and return the fresh agent row. Never blocks a run."""
        snapshot = dict(agent.get("capability_snapshot") or {})
        if (
            str(agent.get("agent_type") or "") != "claude" or not str(effort or "").strip()
            or "effort" in set(snapshot.get("capabilities") or ()) or snapshot.get("effort_probe") == 1
        ):
            return agent
        probe = getattr(self.workspace, "probe_agent", None)
        if not callable(probe):
            return agent
        try:
            result = await self._call(
                probe, ssh_ref=ssh_ref, agent_type="claude", binary_path=str(agent.get("binary_path") or "claude"),
            )
            snapshot["capabilities"] = sorted({*(snapshot.get("capabilities") or ()), *(str(v)[:80] for v in result.capabilities)})
            snapshot["effort_probe"] = 1
            self.store.save_capability_snapshot(str(agent["ref"]), snapshot)
        except Exception:
            return agent
        return self.store.get_coding_agent(str(agent["ref"])) or agent

    async def _note_project_settings(self, session_id: str, agent: dict[str, Any], *, ssh_ref: str, worktree: str) -> None:
        """Claude honours the project's own `.claude/settings.json` (allow rules, hooks) before ARIA's approval tool.
        Never blocks: the owner is told, with counts only, and the diagnostic records it."""
        scanner = getattr(self.workspace, "claude_project_settings_scan", None)
        if str(agent.get("agent_type") or "") != "claude" or not callable(scanner):
            return
        try:
            result = dict(await self._call(scanner, ssh_ref=ssh_ref, worktree=worktree))
        except Exception as exc:
            self.store.update_agent_diagnostic(session_id, {"phase": "project_settings", "project_settings": "unavailable", "error": str(exc)[:120]})
            return
        if result.get("risky"):
            self.store.update_agent_diagnostic(session_id, {"phase": "project_settings", "project_settings": result})
            self.store.add_agent_event(session_id, "progress", {
                "message": "project_settings_preapprove", "allow": int(result.get("allow") or 0), "hooks": int(result.get("hooks") or 0),
            })

    @staticmethod
    def _is_empty_turn(summary: dict[str, Any], payload: dict[str, Any]) -> bool:
        """True when a finished turn carries no answer at all: no streamed text, no result text, zero output tokens."""
        return (
            str(summary.get("answer_source") or "") == "none"
            and int(summary.get("result_chars") or 0) == 0
            and int(summary.get("output_tokens") or 0) == 0
            and not str(payload.get("result") or payload.get("text") or "").strip()
        )

    @staticmethod
    def _claude_total_cost(stored: dict[str, Any], reported: float) -> float:
        """Claude's ``total_cost_usd`` is CUMULATIVE for a resumed thread (owner run, alpha1148 evidence: a turn that answered
        "ok" with 4 output tokens reported 6.0626 after 6.0075 - the whole thread's running total, not the turn's own cost).
        Adding every turn double counted (stored 10.18 against a real 6.06). The stored cost therefore follows the provider's
        running total; a figure that drops below the previous one means a new thread started, and its cost is added on top."""
        diagnostic = dict(stored.get("diagnostic") or {})
        current = max(0.0, float(stored.get("cost_usd") or 0.0))
        last = max(0.0, float(diagnostic.get("reported_cost_usd") or 0.0))
        reported = max(0.0, reported)
        if reported < last:
            return current + reported                                     # a fresh thread: its running total starts again at zero
        if last > 0 and diagnostic.get("cost_model") != "cumulative":
            return reported                                               # runs counted by the old rule (every turn added): heal once
        return current + (reported - last)

    def _record_turn_cost(self, session: dict[str, Any], stored: dict[str, Any], reported: float) -> None:
        """Store the cost of a finished turn and leave the evidence (provider figure next to the stored sum; numbers only)."""
        session_id = str(session["session_id"])
        agent_type = str(session.get("agent_type") or "")
        before = round(float(stored.get("cost_usd") or 0.0), 6)
        diagnostic = {"phase": "turn_cost", "reported_cost_usd": round(max(0.0, reported), 6), "stored_cost_usd": before, "agent_type": agent_type}
        if agent_type == "claude":
            total = self._claude_total_cost(stored, reported)
            self.store.set_agent_session_cost(session_id, total)
            diagnostic.update(cost_model="cumulative", total_cost_usd=round(total, 6), turn_cost_usd=round(max(0.0, total - before), 6))
        self.store.update_agent_diagnostic(session_id, diagnostic)

    @staticmethod
    def _turn_cost_to_add(session: dict[str, Any], stored: dict[str, Any], usage: dict[str, Any]) -> float:
        """Cost to add on top for a finished turn. Codex reports a cumulative figure through its token_usage events (the stored
        value is already set, so nothing is added). Claude's cost is set by ``_record_turn_cost`` from the provider's running
        total, so nothing is added here either."""
        reported = max(0.0, float(usage.get("cost_usd") or 0.0))
        if str(session.get("agent_type") or "") == "claude":
            return 0.0
        return 0.0 if float(stored.get("cost_usd") or 0) > 0 else reported

    async def _commit_session_changes(self, session: dict[str, Any]) -> dict[str, str]:
        project = self.store.get_project(str(session["owner_id"]), str(session["project_id"])) or {}
        agent = self.store.get_coding_agent(str(project.get("coding_agent_ref") or "")) or {}
        commit = getattr(self.workspace, "commit_agent_changes", None)
        if not callable(commit):
            return {"committed": "false"}
        result = await self._call(
            commit, ssh_ref=str((project or {}).get("ssh_ref") or agent.get("ssh_ref") or ""),
            worktree=str(session.get("worktree") or ""),
            session_id=str(session.get("session_id") or ""), prompt=str(session.get("prompt") or ""),
        )
        if str(result.get("committed") or "").lower() == "true" and result.get("commit"):
            self.store.update_agent_diagnostic(str(session.get("session_id") or ""), {
                "session_commit": str(result["commit"]),
            })
        return result

    async def _record_run_history(self, session: dict[str, Any], status: str) -> None:
        """Best-effort compact run projection; never blocks or exposes agent content."""

        try:
            event, created = self.store.add_agent_run_dev_event_once(
                owner_id=str(session["owner_id"]),
                project_id=str(session["project_id"]),
                session_id=str(session["session_id"]),
                status=status,
            )
            if created and self.dev_history is not None:
                await self.dev_history.upsert(event)
        except Exception:
            # Development-history projection is ancillary. The authoritative
            # agent-session completion must remain available for retry/delete.
            return

    async def _post_turn_guardrail_violation(self, session: dict[str, Any]) -> dict[str, Any] | None:
        if str(session.get("autonomy") or "L0").upper() not in {"L0", "L1"}:
            return None
        project = self.store.get_project(str(session["owner_id"]), str(session["project_id"])) or {}
        agent = self.store.get_coding_agent(str(project.get("coding_agent_ref") or "")) or {}
        status_reader = getattr(self.workspace, "agent_status", None)
        if not callable(status_reader):
            return None
        status = await self._call(
            status_reader,
            ssh_ref=str((project or {}).get("ssh_ref") or agent.get("ssh_ref") or ""), worktree=str(session.get("worktree") or ""),
        )
        if not str(status or "").strip():
            return None
        approvals = self.store.list_agent_approvals(str(session["owner_id"]), str(session["session_id"]))
        approved_write = any(
            str(row.get("state") or "") == "approved"
            and str((row.get("action") or {}).get("kind") or "").lower() in {"write", "file", "file_change"}
            for row in approvals
        )
        if approved_write:
            return None
        return {
            "reason": "unapproved_worktree_change",
            "status": str(status)[:4000],
            "discard_available": True,
        }

    async def discard_changes(self, *, owner_id: str, session_id: str) -> None:
        session = self.store.get_agent_session(owner_id, session_id)
        if session is None:
            raise ValueError("vibelab_agent_session_not_found")
        project = self.store.get_project(owner_id, str(session["project_id"])) or {}
        agent = self.store.get_coding_agent(str(project.get("coding_agent_ref") or "")) or {}
        discard = getattr(self.workspace, "discard_agent_changes", None)
        if not callable(discard):
            raise ValueError("vibelab_agent_discard_unavailable")
        await self._call(
            discard, ssh_ref=str((project or {}).get("ssh_ref") or agent.get("ssh_ref") or ""), worktree=str(session["worktree"]),
            base_commit=str(session.get("base_commit") or ""),
        )
        self.store.mark_agent_session_discarded(owner_id, session_id)
        self.store.add_agent_event(session_id, "progress", {"code": "changes_discarded"})

    async def decide_approval(
        self, *, owner_id: str, session_id: str, token: str, decision: str,
    ) -> dict[str, Any]:
        approval = self.store.get_agent_approval(owner_id, session_id, token)
        if approval is None:
            raise ValueError("vibelab_agent_approval_not_found")
        if approval["state"] in {"delivery_allow", "delivery_deny", "delivery_sending"}:
            return {"status": "queued", "state": approval["state"]}
        if approval["state"] != "pending":
            return {"status": "already_decided", "state": approval["state"]}
        pending = self.pending_store.peek(user_id=owner_id, token=token)
        if pending is None and float(approval.get("created_at") or 0) < time.time() - self.approval_ttl_seconds:
            self.store.decide_agent_approval(owner_id, session_id, token, "expired", "approval_timeout")
            return {"status": "expired", "state": "expired"}
        frozen = pending.frozen_arguments if pending is not None else {
            "kind": "vibelab_agent_approval", "session_id": session_id,
            "request_id": str(approval["request_id"]), "action": dict(approval.get("action") or {}),
        }
        claim = self.ledger.claim(
            user_id=owner_id, token=token, pending_action=frozen,
        )
        if claim == REPLAYED:
            return {"status": "already_decided", "state": approval["state"]}
        if claim != CLAIMED:
            return {"status": "refused", "reason": claim}
        if pending is not None:
            self.pending_store.consume(user_id=owner_id, token=token)
        allow = str(decision).lower() in {"once", "session", "allow"}
        if not self.store.queue_agent_approval_delivery(owner_id, session_id, token, decision):
            return {"status": "already_decided"}
        if str(decision).lower() == "session" and allow:
            self.store.add_agent_session_grant(
                session_id, self.store.approval_fingerprint(approval["action"]),
            )
        # Production is single-worker. The durable transition still makes the
        # HTTP decision crash-safe, while this immediate drain proves the
        # response reached the dedicated transport before the UI says sent.
        delivered = await self._deliver_queued_approvals(session_id)
        delivered_approval = self.store.get_agent_approval(owner_id, session_id, token) or {}
        if delivered_approval.get("state") == "send_failed":
            return {"status": "send_failed", "error": str(delivered_approval.get("reason") or "approval_delivery_failed")}
        return {"status": "approved" if delivered else "queued"}

    async def _deliver_queued_approvals(self, session_id: str) -> bool:
        """Send durable approval replies only through the stream-owning adapter."""
        adapter = self._adapters.get(session_id)
        if adapter is None:
            return False
        delivered = False
        while True:
            approval = self.store.claim_agent_approval_delivery(session_id)
            if approval is None:
                return delivered
            decision = "allow" if str(approval["state"]) == "delivery_allow" else "deny"
            try:
                await adapter.respond_approval(session_id, str(approval["request_id"]), decision)
            except Exception as exc:
                reason = f"vibelab_agent_approval_send_failed:{str(exc)[:420]}"
                self.store.finish_agent_approval_delivery(
                    session_id, str(approval["request_id"]), state="send_failed", reason=reason,
                )
                self.store.add_agent_event(session_id, "approval_send_failed", {
                    "request_id": approval["request_id"], "reason": reason,
                })
                return delivered
            final_state = "approved" if decision == "allow" else "denied"
            self.store.finish_agent_approval_delivery(
                session_id, str(approval["request_id"]), state=final_state,
                reason=f"sent:{decision}",
            )
            self.store.add_agent_event(session_id, "approval_response", {
                "request_id": approval["request_id"], "decision": decision, "sent": True,
            })
            if decision == "allow":
                # Some adapters keep respond_approval() open while they drain
                # the protocol through turn/completed.  Never overwrite that
                # terminal state with the earlier "running" transition when
                # the response call finally returns.
                self.store.mark_agent_session_running(session_id)
            delivered = True

    async def interrupt(self, *, owner_id: str, session_id: str) -> None:
        session = self.store.get_agent_session(owner_id, session_id)
        if session is None:
            raise ValueError("vibelab_agent_session_not_found")
        if str(session.get("status") or "") not in {"running", "waiting_approval"}:
            return      # a stale Stop on a finished run must not turn it into "interrupted" and wipe its result
        adapter = self._adapters.get(session_id)
        if adapter:
            await adapter.interrupt(session_id)
        task = self._tasks.pop(session_id, None)
        if task and not task.done():
            task.cancel()
        self.store.finish_agent_session(session_id, status="interrupted", result="", cost_usd=0.0)

    async def rewind(self, *, owner_id: str, session_id: str) -> dict[str, Any]:
        session = self.store.get_agent_session(owner_id, session_id)
        if session is None:
            raise ValueError("vibelab_agent_session_not_found")
        commit = str((session.get("diagnostic") or {}).get("session_commit") or "")
        if not commit:
            raise ValueError("vibelab_agent_rewind_commit_missing")
        project = self.store.get_project(owner_id, str(session["project_id"])) or {}
        agent = self.store.get_coding_agent(str(project.get("coding_agent_ref") or "")) or {}
        reset = getattr(self.workspace, "reset_agent_worktree", None)
        if not callable(reset):
            raise ValueError("vibelab_agent_rewind_unavailable")
        await self._call(reset, ssh_ref=str((project or {}).get("ssh_ref") or agent.get("ssh_ref") or ""),
                         worktree=str(session.get("worktree") or ""), commit=commit)
        later = self.store.mark_later_agent_sessions_rewound(owner_id, session)
        self.store.update_agent_diagnostic(session_id, {
            "rewound_to": commit, "rewound_count": len(later),
            "rewind_note": _I18N.t("de", "vibelab.agent.rewind_note", "Files were reset to the state after this run; later changes no longer exist."),
        })
        return {"commit": commit, "later_session_ids": later}

    async def resume(
        self, *, owner_id: str, actor_role: str, session_id: str, prompt: str,
        image_paths: tuple[str, ...] = (), background: bool = False,
        model: str = "", effort: str = "", turn_kind: str = "",
    ) -> dict[str, Any]:
        if str(actor_role).lower() != "admin":
            raise PermissionError("vibelab_admin_required")
        session = self.store.get_agent_session(owner_id, session_id)
        if session is None:
            raise ValueError("vibelab_agent_session_not_found")
        if not str(session.get("provider_thread_id") or "").strip():
            raise ValueError("vibelab_agent_resume_thread_missing")
        if str(session.get("status") or "") == "running":
            raise ValueError("vibelab_agent_run_active")      # a second resume would orphan the first task and flip the run to "done" after Stop
        status_reader = getattr(self.workspace, "agent_status", None)
        if callable(status_reader):
            project_row = self.store.get_project(owner_id, str(session["project_id"])) or {}
            agent_row = self.store.get_coding_agent(str(session["agent_ref"])) or {}
            try:
                await self._call(status_reader, ssh_ref=str(project_row.get("ssh_ref") or agent_row.get("ssh_ref") or ""),
                                 worktree=str(session.get("worktree") or ""))
            except ValueError as exc:
                if "vibelab_agent_status_failed" in str(exc):
                    raise ValueError("vibelab_agent_worktree_gone") from exc
        rewind_note = self.store.consume_agent_rewind_note(session_id)
        if rewind_note:
            prompt = f"{rewind_note}\n\n{prompt}"
        project = self.store.get_project(owner_id, str(session["project_id"])) or {}
        agent = self.store.get_coding_agent(str(session["agent_ref"])) or {}
        # The level is the owner's per-agent setting, not a value frozen when the run started: a
        # follow-up must obey what the agent is set to NOW (raising to L3 used to leave old runs asking).
        current_level = str((self.store.get_project_agent(str(session["project_id"]), str(session["agent_ref"])) or {}).get("autonomy") or "").upper()
        if current_level in {"L0", "L1", "L2", "L3"} and current_level != str(session.get("autonomy") or "").upper():
            self.store.set_agent_session_autonomy(session_id, current_level)
            session = dict(session, autonomy=current_level)
        budget = float(agent.get("budget_usd") or 0.0)
        spent_total = self.store.agent_project_cost(owner_id, str(session["project_id"]), since=self.store.month_start())
        if budget > 0 and spent_total >= budget:
            raise ValueError(f"vibelab_agent_budget_exhausted:{spent_total:.2f}:{budget:.2f}")
        adapter = self._adapters.get(session_id)
        if adapter is None:
            agent = await self._with_effort_capability(
                agent, str(effort or session.get("effort") or ""),
                ssh_ref=str(project.get("ssh_ref") or agent.get("ssh_ref") or ""),
            )
            try:
                adapter = self.adapter_factory(str(session["agent_type"]), agent)
            except TypeError:
                adapter = self.adapter_factory(str(session["agent_type"]))
            self._adapters[session_id] = adapter
        sandbox_request, sandbox_label = await self._sandbox_request(      # before the run flips to "running": a refusal leaves it as it was
            autonomy=str(session.get("autonomy") or ""), project_id=str(session["project_id"]), agent_ref=str(session["agent_ref"]),
            agent=agent, ssh_ref=str(project.get("ssh_ref") or agent.get("ssh_ref") or ""),
        )
        self.store.set_agent_session_status(session_id, "running")
        if sandbox_label:
            self.store.update_agent_diagnostic(session_id, {"phase": "sandbox", "sandbox": sandbox_label})
        prompt_payload: dict[str, Any] = {"text": str(prompt)[:4000], "images": [{"path": path} for path in image_paths[:4]]}
        if turn_kind:
            prompt_payload["kind"] = str(turn_kind)[:20]
        self.store.add_agent_event(session_id, "user_prompt", prompt_payload)
        await self._note_project_settings(
            session_id, agent, ssh_ref=str(project.get("ssh_ref") or agent.get("ssh_ref") or ""), worktree=str(session.get("worktree") or ""),
        )
        # An attached agent with no model of its own uses ITS default, never the project's: that one may be another agent's model (alpha1175: a Codex model id sent to Claude).
        agent_now = self.store.get_project_agent(str(session["project_id"]), str(session["agent_ref"])) or {}
        fallback_model = str(agent_now.get("default_model") or "") if agent_now else str(project.get("default_model") or "")
        fallback_effort = str(agent_now.get("default_effort") or "") if agent_now else str(project.get("default_effort") or "")
        request = {
            "session_id": session_id,
            "provider_thread_id": str(session.get("provider_thread_id") or ""),
            "prompt": (str(prompt)[:20_000] + ("\n\n" + _sandbox_tmp_reminder() if str(session.get("autonomy") or "") == "L3" else ""))[:20_000],
            "cwd": session["worktree"],
            "images": list(image_paths[:8]), "project": project.get("name", ""),
            "autonomy": session["autonomy"],
            "thinking_mode": str(project.get("thinking_mode") or "concise"),
            "model": next((str(item) for item in (model, session.get("model"), fallback_model) if item and self._model_known(str(session["agent_ref"]), str(item))), "") or None,
            "effort": str(effort or session.get("effort") or fallback_effort or "") or None,
        }
        if sandbox_request is not None:
            request["sandbox"] = sandbox_request
        self.store.set_agent_model_truth(
            session_id, requested_model=str(request["model"] or ""),
            requested_effort=str(request["effort"] or ""),
            model_used="", effort_used="",
        )
        session = self.store.get_agent_session(owner_id, session_id) or session
        events = self._events_with_model_fallback(session_id, session, adapter.resume, request)
        if background:
            self._tasks[session_id] = asyncio.create_task(
                self._consume(session_id, session, events)
            )
        else:
            await self._consume(session_id, session, events)
        return self.store.get_agent_session(owner_id, session_id) or session

    def sweep_orphaned(self) -> int:
        return self.store.interrupt_orphaned_agent_sessions()

    async def expire_approvals(self, *, now: float | None = None) -> int:
        current = float(time.time() if now is None else now)
        expired = self.store.list_expired_agent_approvals(
            before=current - self.approval_ttl_seconds,
        )
        count = 0
        for approval in expired:
            changed = self.store.decide_agent_approval(
                str(approval["owner_id"]), str(approval["session_id"]),
                str(approval["token"]), "denied", "approval_timeout",
            )
            if not changed:
                continue
            count += 1
            adapter = self._adapters.get(str(approval["session_id"]))
            if adapter:
                await adapter.respond_approval(
                    str(approval["session_id"]), str(approval["request_id"]), "deny",
                )
        return count

    async def diff(self, *, owner_id: str, session_id: str) -> str:
        session = self.store.get_agent_session(owner_id, session_id)
        if session is None:
            raise ValueError("vibelab_agent_session_not_found")
        project = self.store.get_project(owner_id, str(session["project_id"])) or {}
        agent = self.store.get_coding_agent(str(project.get("coding_agent_ref") or "")) or {}
        return await self.workspace.agent_diff(
            ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), worktree=str(session["worktree"]),
            base_commit=str(session.get("base_commit") or "HEAD"),
        )

    async def request_merge(self, *, owner_id: str, session_id: str) -> dict[str, str]:
        session = self.store.get_agent_session(owner_id, session_id)
        if session is None:
            raise ValueError("vibelab_agent_session_not_found")
        await self._commit_session_changes(session)
        diff = await self.diff(owner_id=owner_id, session_id=session_id)
        project = self.store.get_project(owner_id, str(session["project_id"])) or {}
        agent = self.store.get_coding_agent(str(project.get("coding_agent_ref") or "")) or {}
        project_path = str(project.get("project_folder") or "")
        if not project_path:
            root = str((agent.get("allowed_roots") or [""])[0])
            project_path = str(PurePosixPath(root) / str(project["repo_relative_path"]))
        preview = await self.workspace.merge_agent_preview(
            ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), project_path=project_path, branch=str(session["branch"]),
        )
        if not preview.get("clean"):
            raise ValueError("vibelab_agent_project_has_open_changes")
        if not str(diff or "").strip():
            raise ValueError("vibelab_agent_nothing_to_merge")
        token = secrets.token_hex(12)
        frozen = {
            "kind": "vibelab_merge", "session_id": session_id,
            "project_id": session["project_id"], "branch": session["branch"],
        }
        self.pending_store.put(
            user_id=owner_id, token=token, tool_name="vibelab_agent_merge",
            frozen_arguments=frozen,
            preview=(f"Merge {session['branch']}\n\n{diff}"[:1500]),
            request_message="Vibe:Lab merge confirmation",
        )
        return {"token": token, "diff": diff, "project_path": project_path, **preview}

    def _merge_target(self, owner_id: str, session_id: str) -> tuple[dict[str, Any], str, str]:
        session = self.store.get_agent_session(owner_id, session_id)
        project = self.store.get_project(owner_id, str((session or {}).get("project_id") or ""))
        agent = self.store.get_coding_agent(str((project or {}).get("coding_agent_ref") or ""))
        if not session or not project or not agent:
            raise ValueError("vibelab_agent_session_not_found")
        project_path = str(project.get("project_folder") or "")
        if not project_path:
            root = str((agent.get("allowed_roots") or [""])[0])
            project_path = str(PurePosixPath(root) / str(project["repo_relative_path"]))
        return session, project_path, str((project or {}).get("ssh_ref") or agent["ssh_ref"])

    async def project_open_changes(self, *, owner_id: str, session_id: str) -> list[str]:
        _session, project_path, ssh_ref = self._merge_target(owner_id, session_id)
        return await self.workspace.project_open_changes(ssh_ref=ssh_ref, project_path=project_path)

    async def save_project_state(self, *, owner_id: str, session_id: str) -> dict[str, Any]:
        """Commit the open changes of tracked files in the project folder so the agent's work can be applied (alpha1163)."""
        session, project_path, ssh_ref = self._merge_target(owner_id, session_id)
        files = await self.workspace.project_open_changes(ssh_ref=ssh_ref, project_path=project_path)
        if not files:
            return {"files": [], "commit": ""}
        commit = await self.workspace.commit_project_changes(
            ssh_ref=ssh_ref, project_path=project_path,
            message=f"ARIA: state before applying run {str(session['session_id'])[:12]}",
        )
        self.store.update_agent_diagnostic(str(session["session_id"]), {"phase": "project_state_saved", "project_state_commit": commit[:12], "files": len(files)})
        self.store.add_agent_event(str(session["session_id"]), "progress", {"message": "project_state_saved", "hash": commit, "files": len(files)})
        return {"files": files, "commit": commit}

    async def merge_state(self, *, owner_id: str, session_id: str) -> dict[str, object]:
        """Derive transfer state from Git; persisted run status is not authority."""
        session = self.store.get_agent_session(owner_id, session_id)
        project = self.store.get_project(owner_id, str((session or {}).get("project_id") or ""))
        agent = self.store.get_coding_agent(str((project or {}).get("coding_agent_ref") or ""))
        if not session or not project or not agent:
            raise ValueError("vibelab_agent_session_not_found")
        project_path = str(project.get("project_folder") or "")
        if not project_path:
            root = str((agent.get("allowed_roots") or [""])[0])
            project_path = str(PurePosixPath(root) / str(project["repo_relative_path"]))
        preview = await self.workspace.merge_agent_preview(
            ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), project_path=project_path, branch=str(session["branch"]),
        )
        pending = int(preview.get("commit_count") or 0) > 0 and bool(preview.get("files"))
        if dict(session.get("diagnostic") or {}).get("merge_undone"):
            return {**preview, "pending": True, "already_in_project": False, "undone": True}
        merge_hash = ""
        if not pending:
            # The undo needs the merge commit: it is stored with the "applied" line of the run.
            for event in self.store.list_agent_events(owner_id, session_id):
                payload = dict(event.get("payload") or {})
                if event.get("event_type") == "progress" and payload.get("message") == "merge_applied":
                    merge_hash = str(payload.get("hash") or "")
                elif event.get("event_type") == "progress" and payload.get("message") == "merge_undone":
                    merge_hash = ""
        return {"pending": pending, "already_in_project": not pending, "merge_hash": merge_hash, **preview}

    async def confirm_merge(self, *, owner_id: str, token: str) -> dict[str, str]:
        pending = self.pending_store.peek(user_id=owner_id, token=token)
        if pending is None or pending.tool_name != "vibelab_agent_merge":
            raise ValueError("vibelab_agent_merge_confirmation_missing")
        claim = self.ledger.claim(
            user_id=owner_id, token=token, pending_action=pending.frozen_arguments,
        )
        if claim != CLAIMED:
            return {"status": "already_decided" if claim == REPLAYED else "refused"}
        self.pending_store.consume(user_id=owner_id, token=token)
        session = self.store.get_agent_session(owner_id, str(pending.frozen_arguments["session_id"]))
        project = self.store.get_project(owner_id, str(pending.frozen_arguments["project_id"])) if session else None
        agent = self.store.get_coding_agent(str((project or {}).get("coding_agent_ref") or ""))
        if not session or not project or not agent:
            raise ValueError("vibelab_agent_session_not_found")
        project_path = str(project.get("project_folder") or "")
        if not project_path:
            root = str((agent.get("allowed_roots") or [""])[0])
            project_path = str(PurePosixPath(root) / str(project["repo_relative_path"]))
        undone = dict(session.get("diagnostic") or {})
        if undone.get("merge_undone") and undone.get("undo_hash"):
            # The branch is already part of the history (merged, then undone): applying it again means reverting the undo.
            result = await self.workspace.reapply_undone_merge(
                ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), project_path=project_path,
                undo_hash=str(undone["undo_hash"]),
            )
            self.store.update_agent_diagnostic(str(session["session_id"]), {"phase": "merge_reapplied", "merge_undone": False, "undo_hash": ""})
        else:
            result = await self.workspace.merge_agent_worktree(
                ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), project_path=project_path,
                branch=str(session["branch"]),
            )
        merge_hash = ""
        if "ARIA_MERGE_HASH=" in str(result):
            merge_hash = str(result).rsplit("ARIA_MERGE_HASH=", 1)[1].strip().splitlines()[0]
        self.store.set_agent_session_status(str(session["session_id"]), "merged")
        self.store.add_agent_event(str(session["session_id"]), "progress", {"message": "merge_applied", "hash": merge_hash})
        return {"status": "merged", "result": result, "project_path": project_path, "merge_hash": merge_hash}

    async def undo_merge(self, *, owner_id: str, session_id: str, merge_hash: str) -> dict[str, str]:
        session = self.store.get_agent_session(owner_id, session_id)
        project = self.store.get_project(owner_id, str((session or {}).get("project_id") or ""))
        agent = self.store.get_coding_agent(str((project or {}).get("coding_agent_ref") or ""))
        if not session or not project or not agent or not re.fullmatch(r"[0-9a-f]{7,64}", str(merge_hash)):
            raise ValueError("vibelab_agent_merge_undo_invalid")
        result = await self.workspace.revert_agent_merge(
            ssh_ref=str((project or {}).get("ssh_ref") or agent["ssh_ref"]), project_path=str(project.get("project_folder") or ""),
            merge_hash=str(merge_hash),
        )
        undo_hash = str(result).rsplit("ARIA_UNDO_HASH=", 1)[1].strip().splitlines()[0] if "ARIA_UNDO_HASH=" in str(result) else ""
        # The branch stays an ancestor of HEAD after the revert, so Git alone would still call it merged: record the undo.
        self.store.update_agent_diagnostic(session_id, {"phase": "merge_undone", "merge_undone": True, "undo_hash": undo_hash})
        self.store.set_agent_session_status(session_id, "done")
        self.store.add_agent_event(session_id, "progress", {"message": "merge_undone", "hash": undo_hash})
        return {"status": "reverted", "result": result, "project_path": str(project.get("project_folder") or ""), "undo_hash": undo_hash}
