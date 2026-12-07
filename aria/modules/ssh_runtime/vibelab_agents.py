"""SSH transport for dedicated Claude and Codex structured agent processes.

Each Vibe:Lab turn owns one remote process and one SSH channel. Codex uses the
documented app-server JSON-RPC protocol over stdio; it never proxies to a daemon
or connects to a shared socket. Human-readable terminal prose is never used as
execution or approval authority.
"""

from __future__ import annotations

import asyncio
import json
import re
import shlex
import time
from typing import Any, AsyncIterator

import paramiko

from aria.modules.platform_primitives.secret_redaction import redact_text

from .vibelab_sandbox import sandbox_command
from .vibelab_workspace import SSHRemoteWorkspaceAdapter




def _redact(value: object, limit: int = 4000) -> str:
    return redact_text(str(value or "")[:limit])



def claude_prompt_text(request: dict[str, Any]) -> str:
    """alpha1161: Claude Code got only the text, so attached screenshots were stored on the
    host but never seen. Its Read tool displays images, so list the files in the prompt."""
    text = str(request.get("prompt") or "")
    paths = [str(path) for path in request.get("images", ()) if str(path)]
    if paths:
        text += "\n\nAttached image files (open each with your Read tool to look at it):\n" + "\n".join(f"- {path}" for path in paths)
    return text


class SSHStructuredAgentTransport:
    """One isolated remote structured-process transport per Vibe:Lab turn."""

    _model_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def __init__(
        self,
        remote: SSHRemoteWorkspaceAdapter,
        agent: dict[str, Any],
        *,
        heartbeat_seconds: float = 1.0,
        inactivity_timeout_seconds: float | None = None,
        total_timeout_seconds: float | None = None,
        turn_timeout_seconds: float | None = None,
    ) -> None:
        self.remote = remote
        self.agent = dict(agent)
        self.heartbeat_seconds = max(0.01, float(heartbeat_seconds))
        self._legacy_timeout = turn_timeout_seconds is not None
        if turn_timeout_seconds is not None:
            inactivity_timeout_seconds = turn_timeout_seconds
            total_timeout_seconds = turn_timeout_seconds
        self.inactivity_timeout_seconds = max(
            self.heartbeat_seconds,
            float(inactivity_timeout_seconds or agent.get("inactivity_timeout_seconds") or 10 * 60),
        )
        self.total_timeout_seconds = max(
            self.inactivity_timeout_seconds,
            float(total_timeout_seconds or agent.get("total_timeout_seconds") or 60 * 60),
        )
        self._channels: dict[str, tuple[paramiko.SSHClient, paramiko.Channel, str]] = {}
        self._ids = 0
        self._thread_ids: dict[str, str] = {}
        self._turn_ids: dict[str, str] = {}
        self._pids: dict[str, int] = {}
        # The server, not ARIA, creates these request ids.  Retain their exact
        # JSON-RPC type and method until an approval response is written to the
        # same dedicated stdio process.
        self._server_requests: dict[str, dict[str, dict[str, Any]]] = {}
        self._pending_diagnostics: dict[str, list[dict[str, Any]]] = {}
        # Once ARIA has answered a server request, retain a rolling trace of
        # everything that follows through turn/completed.  This is deliberately
        # not capped at an arbitrary first-20 boundary; the persistent store
        # applies the bounded rolling retention.
        self._approval_followups: set[str] = set()
        self._awaiting: dict[str, dict[str, str]] = {}

    def _command(self, request: dict[str, Any]) -> str:
        cwd = shlex.quote(str(request["cwd"]))
        binary = shlex.quote(str(self.agent.get("binary_path") or self.agent["agent_type"]))
        pid_marker = "printf 'ARIA_VIBELAB_PID=%s\\n' \"$$\" >&2"
        if self.agent["agent_type"] == "codex":
            # `--stdio` is the documented 0.157.0 spelling. Never use
            # Never attach to an unrelated owner daemon; every session owns its
            # stdio server and process lifetime.
            executable = f"exec {binary} app-server --stdio"
        else:
            model = str(request.get("model") or "").strip()
            resume = str(request.get("provider_thread_id") or "").strip()
            optional = ""
            if model and model.lower() != "default":
                optional += f" --model {shlex.quote(model)}"
            if resume:
                optional += f" --resume {shlex.quote(resume)}"
            # ARIA's effort scale -> Claude's `--effort` levels ("minimal" has no Claude equivalent and maps to the lowest).
            level = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}.get(
                str(request.get("effort") or "").strip().lower(), "",
            )
            capabilities = set(dict(self.agent.get("capability_snapshot") or {}).get("capabilities") or ())
            if level and "effort" in capabilities:
                optional += f" --effort {level}"
            executable = (
                f"exec {binary} -p --input-format stream-json --output-format stream-json "
                "--include-partial-messages --permission-prompt-tool stdio "
                "--permission-mode manual --setting-sources project,local "
                f"--verbose{optional}"
            )
        sandbox = request.get("sandbox")
        if isinstance(sandbox, dict):
            # Autonomy L3 only: the same program line, started inside bubblewrap (see vibelab_sandbox).
            inner = executable[len("exec "):] if executable.startswith("exec ") else executable
            executable = sandbox_command(worktree=str(request["cwd"]), inner=inner, extra_rw=list(sandbox.get("extra_rw") or ()))
        return f"cd -- {cwd} && {pid_marker}; {executable}"

    def _open(
        self, request: dict[str, Any]
    ) -> tuple[paramiko.SSHClient, paramiko.Channel, str]:
        profile = self.remote._profile(str(self.agent["ssh_ref"]))
        client = self.remote._connect(profile)
        channel = client.get_transport().open_session()  # type: ignore[union-attr]
        command = self._command(request)
        channel.exec_command(command)
        channel.settimeout(0.0)
        return client, channel, command

    async def discover_models(self) -> list[dict[str, Any]]:
        """Open a short Codex app-server solely for model/list discovery."""
        if str(self.agent.get("agent_type") or "") == "claude":
            return [
                {"id": "", "model": "", "displayName": "Default", "isDefault": True},
                {"id": "sonnet", "model": "sonnet", "displayName": "Sonnet"},
                {"id": "opus", "model": "opus", "displayName": "Opus"},
                {"id": "haiku", "model": "haiku", "displayName": "Haiku"},
            ]
        client, channel, _command = await asyncio.to_thread(self._open, {"cwd": "."})
        init_id = self._request(channel, "initialize", {
            "clientInfo": {"name": "aria-vibelab", "title": "ARIA Vibe:Lab", "version": "1.0"},
            "capabilities": {},
        })
        request_id = ""
        pages = 0
        models: list[dict[str, Any]] = []
        buffer = b""
        deadline = time.monotonic() + 20
        try:
            while time.monotonic() < deadline:
                if channel.recv_ready():
                    buffer += await asyncio.to_thread(channel.recv, 65_536)
                    while b"\n" in buffer:
                        raw, buffer = buffer.split(b"\n", 1)
                        try:
                            frame = json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            continue
                        if frame.get("id") == init_id:
                            if frame.get("error"):
                                raise RuntimeError("Codex initialization failed")
                            self._send(channel, {"jsonrpc": "2.0", "method": "initialized"})
                            pages = 1
                            request_id = self._request(channel, "model/list", {"limit": 50, "includeHidden": False})
                        elif request_id and frame.get("id") == request_id:
                            if frame.get("error"):
                                raise RuntimeError("model list unavailable")
                            result = frame.get("result") if isinstance(frame.get("result"), dict) else {}
                            models.extend(dict(row) for row in list(result.get("data") or ()) if isinstance(row, dict) and not row.get("hidden"))
                            cursor = str(result.get("nextCursor") or "")
                            if cursor and pages < 3:
                                pages += 1
                                request_id = self._request(channel, "model/list", {"cursor": cursor, "limit": 50, "includeHidden": False})
                            else:
                                return models
                elif channel.exit_status_ready():
                    break
                else:
                    await asyncio.sleep(.02)
            raise RuntimeError("model discovery timed out")
        finally:
            channel.close()
            client.close()

    @staticmethod
    def _send(channel: paramiko.Channel, payload: dict[str, Any]) -> None:
        channel.sendall(
            (json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")
        )

    def _request(self, channel: paramiko.Channel, method: str, params: dict[str, Any]) -> str:
        self._ids += 1
        request_id = f"aria-{self._ids}"
        self._send(channel, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        return request_id

    @staticmethod
    def _approval_result(method: str, decision: str, params: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Return the schema-shaped result or JSON-RPC error for one request.

        `item/*/requestApproval` does not share one universal response schema.
        In particular, permission requests deliberately receive an empty grant:
        ARIA's hard floor never extends a remote process' permissions.
        """
        normalized = str(decision or "deny").lower()
        if method in {
            "item/commandExecution/requestApproval", "item/fileChange/requestApproval",
            "execCommandApproval", "applyPatchApproval",
        }:
            mapped = {"once": "accept", "allow": "accept", "session": "acceptForSession", "deny": "decline"}.get(normalized, "decline")
            return {"decision": mapped}, None
        if method == "item/permissions/requestApproval":
            # The generated 0.157 schema requires `permissions`.  An empty
            # profile is the conservative, explicit refusal of an extension.
            return {"permissions": {}}, None
        if method == "item/tool/requestUserInput":
            # ARIA has no free-text authority for a tool question.  The schema
            # requires each question id to map to an answers array.
            answers = {
                str(question.get("id") or index): {"answers": []}
                for index, question in enumerate(params.get("questions") or ())
                if isinstance(question, dict)
            }
            return {"answers": answers}, None
        if method == "mcpServer/elicitation/request":
            return {"action": "decline", "content": None}, None
        return None, {
            "code": -32601,
            "message": "ARIA declined unsupported Codex server request",
        }

    @staticmethod
    def _track_open_tools(frame: dict[str, Any], open_tools: dict[str, str]) -> None:
        """Remember tool calls that were started but have no result yet (Claude stream-json and Codex items).

        While one is open the agent is working inside a long command and sends nothing: that is not silence."""
        kind = str(frame.get("type") or "")
        message = frame.get("message") if isinstance(frame.get("message"), dict) else {}
        blocks = message.get("content") if isinstance(message.get("content"), list) else []
        if kind == "assistant":
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id"):
                    tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                    label = str(tool_input.get("command") or tool_input.get("file_path") or tool_input.get("path") or block.get("name") or "")
                    open_tools[str(block["id"])] = _redact(" ".join(label.split()), 160)
        elif kind == "user":
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    open_tools.pop(str(block.get("tool_use_id") or ""), None)
        method = str(frame.get("method") or "")
        params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        item = params.get("item") if isinstance(params.get("item"), dict) else {}
        if method in {"item/started", "item/completed"} and item.get("id") and item.get("type") in {"commandExecution", "fileChange", "mcpToolCall"}:
            if method == "item/started":
                open_tools[str(item["id"])] = _redact(" ".join(str(item.get("command") or item.get("tool") or item.get("type")).split()), 160)
            else:
                open_tools.pop(str(item["id"]), None)

    @staticmethod
    def _protocol_summary(frame: dict[str, Any]) -> dict[str, Any]:
        params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        result = frame.get("result") if isinstance(frame.get("result"), dict) else {}
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        raw_id = frame["id"] if "id" in frame else ""
        summary = {
            "id": str(raw_id)[:80],
            "method": str(frame.get("method") or "")[:120],
            "result_keys": sorted(str(key)[:80] for key in result)[:20],
            "status": str(turn.get("status") or "")[:80],
            "error": _redact(frame.get("error") or "", 500),
        }
        # Claude Code stream-json frames carry ``type``/``subtype`` instead of a JSON-RPC
        # ``method``; without these the diagnostics of a Claude run were rows of empty strings.
        if frame.get("type"):
            request = frame.get("request") if isinstance(frame.get("request"), dict) else {}
            summary["type"] = str(frame.get("type"))[:80]
            summary["subtype"] = str(frame.get("subtype") or request.get("subtype") or "")[:80]
            if "is_error" in frame:
                summary["is_error"] = bool(frame.get("is_error"))
            if request.get("tool_name"):
                summary["tool"] = str(request.get("tool_name"))[:80]
        return summary

    @staticmethod
    def _drain_stderr(channel: paramiko.Channel) -> str:
        chunks: list[bytes] = []
        total = 0
        while channel.recv_stderr_ready() and total < 16_384:
            chunk = channel.recv_stderr(16_384)
            chunks.append(chunk)
            total += len(chunk)
        return _redact(b"".join(chunks).decode("utf-8", "replace"), 16_384)

    async def _frames(self, request: dict[str, Any], *, resume: bool) -> AsyncIterator[dict[str, Any]]:
        session_id = str(request["session_id"])
        if resume and not str(request.get("provider_thread_id") or "").strip():
            yield {
                "method": "aria/error",
                "params": {"reason": "vibelab_agent_resume_thread_missing"},
            }
            return
        client, channel, command = await asyncio.to_thread(self._open, request)
        self._channels[session_id] = (client, channel, command)
        self._server_requests[session_id] = {}
        self._pending_diagnostics[session_id] = []
        started = time.monotonic()
        wait_tick = started                # alpha1174: time spent waiting for the owner does not count towards the total limit
        last_protocol = started
        last_heartbeat = started
        stderr_tail = ""
        protocol_count = 0
        completed = False
        terminal_error_sent = False
        recent_frames: list[dict[str, Any]] = []
        open_tools: dict[str, str] = {}
        last_tool = [""]
        init_id = quota_request_id = model_request_id = thread_request_id = turn_request_id = ""
        model_pages = 0
        discovered_models: list[dict[str, Any]] = []
        thread_id = str(request.get("provider_thread_id") or "")
        def begin_thread() -> str:
            sandbox, approval = codex_policy_for_autonomy(str(request.get("autonomy") or "L0"))
            config = {}
            if request.get("effort"):
                config["model_reasoning_effort"] = request["effort"]
            if resume:
                return self._request(channel, "thread/resume", {"threadId": thread_id, "cwd": request["cwd"], "sandbox": sandbox, "approvalPolicy": approval, "model": request.get("model"), "config": config})
            return self._request(channel, "thread/start", {"cwd": request["cwd"], "sandbox": sandbox, "approvalPolicy": approval, "ephemeral": False, "model": request.get("model"), "config": config})
        try:
            yield {
                "method": "aria/diagnostic",
                "params": {
                    "phase": "process_started", "command": _redact(command, 1200),
                    "cwd": str(request.get("cwd") or "")[:800], "app_server_started": True,
                },
            }
            if self.agent["agent_type"] == "codex":
                init_id = self._request(channel, "initialize", {
                    "clientInfo": {"name": "aria-vibelab", "title": "ARIA Vibe:Lab", "version": "1.0"},
                    "capabilities": {},
                })
            else:
                prompt_text = claude_prompt_text(request)
                self._send(channel, {
                    "type": "user", "session_id": session_id,
                    "message": {"role": "user", "content": [{"type": "text", "text": prompt_text}]},
                    "parent_tool_use_id": None,
                })
            buffer = b""
            while not channel.closed:
                while self._pending_diagnostics.get(session_id):
                    yield {
                        "method": "aria/diagnostic",
                        "params": self._pending_diagnostics[session_id].pop(0),
                    }
                stderr_chunk = await asyncio.to_thread(self._drain_stderr, channel)
                if stderr_chunk:
                    stderr_tail = (stderr_tail + stderr_chunk)[-16_384:]
                    pid_match = re.search(r"ARIA_VIBELAB_PID=(\d+)", stderr_chunk)
                    if pid_match:
                        self._pids[session_id] = int(pid_match.group(1))
                    yield {"method": "aria/diagnostic", "params": {
                        "phase": "stderr", "pid": int(pid_match.group(1)) if pid_match else None,
                        "stderr": stderr_tail,
                    }}
                if channel.recv_ready():
                    buffer += await asyncio.to_thread(channel.recv, 65_536)
                    while b"\n" in buffer:
                        raw, buffer = buffer.split(b"\n", 1)
                        try:
                            frame = json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            continue
                        if not isinstance(frame, dict):
                            continue
                        last_protocol = time.monotonic()
                        protocol_count += 1
                        self._track_open_tools(frame, open_tools)
                        if open_tools:
                            last_tool[0] = list(open_tools.values())[-1]
                        recent_frames = (recent_frames + [self._protocol_summary(frame)])[-12:]
                        if protocol_count <= 30:
                            yield {"method": "aria/diagnostic", "params": {
                                "phase": "protocol", "message": self._protocol_summary(frame),
                            }}
                        frame_id = frame.get("id")
                        method = str(frame.get("method") or "")
                        is_response = (
                            not method
                            and frame_id is not None
                            and ("result" in frame or "error" in frame)
                        )
                        if self.agent["agent_type"] == "codex" and frame_id is not None and method:
                            request_id = str(frame_id)
                            self._server_requests.setdefault(session_id, {})[request_id] = {
                                "id": frame_id, "method": method,
                                "params": dict(frame.get("params") or {}),
                            }
                            self._awaiting[session_id] = {
                                "request_id": request_id, "method": method,
                                "summary": _redact(str((frame.get("params") or {}).get("command") or (frame.get("params") or {}).get("reason") or method), 300),
                            }
                        elif self.agent["agent_type"] == "claude" and frame.get("type") == "control_request":
                            raw_request_id = frame.get("request_id")
                            request_id = str(raw_request_id or "")
                            control = frame.get("request") if isinstance(frame.get("request"), dict) else {}
                            if request_id:
                                self._server_requests.setdefault(session_id, {})[request_id] = {
                                    "id": raw_request_id, "method": str(control.get("subtype") or ""),
                                    "params": dict(control),
                                }
                                self._awaiting[session_id] = {
                                    "request_id": request_id,
                                    "method": str(control.get("subtype") or "control_request"),
                                    "summary": _redact(str(control.get("tool_name") or control.get("subtype") or ""), 300),
                                }
                        if session_id in self._approval_followups:
                            yield {"method": "aria/diagnostic", "params": {
                                "phase": "approval_followup",
                                "message": self._protocol_summary(frame),
                            }}
                        if self.agent["agent_type"] == "codex":
                            if is_response and frame_id == init_id:
                                if frame.get("error"):
                                    yield {"method": "aria/error", "params": {"reason": "initialize_failed", "detail": _redact(frame["error"], 1000)}}
                                    return
                                self._send(channel, {"jsonrpc": "2.0", "method": "initialized"})
                                # Codex 0.157 generated method: GetAccountRateLimits.
                                # The wire method is account/rateLimits/read.
                                # Keep provider turn ids stable; this auxiliary
                                # request uses its own namespaced JSON-RPC id.
                                quota_request_id = "aria-rate-limits"
                                self._send(channel, {"jsonrpc": "2.0", "id": quota_request_id, "method": "account/rateLimits/read", "params": {}})
                                # `untrusted` makes Codex ask even for a harmless `cat`
                                # in the worktree.  L1–L3 instead use Codex's documented
                                # on-request policy: reads and ordinary local commands can
                                # proceed, while requests the agent explicitly raises still
                                # pass through ARIA's hard floor and confirmation ledger.
                                # Never use `never`: ARIA must retain the non-bypassable
                                # deny path for publish, destructive, host and secret work.
                                cache_key = str(self.agent.get("ref") or self.agent.get("ssh_ref") or "codex")
                                cached = self._model_cache.get(cache_key)
                                if cached and cached[0] > time.time() - 3600 and not request.get("refresh_models"):
                                    discovered_models = list(cached[1])
                                    yield {"method": "aria/models", "params": {"models": discovered_models, "cached": True}}
                                    thread_request_id = begin_thread()
                                else:
                                    model_pages = 1
                                    model_request_id = self._request(channel, "model/list", {"limit": 50, "includeHidden": False})
                                continue
                            if is_response and frame_id == model_request_id:
                                if frame.get("error"):
                                    yield {"method": "aria/models", "params": {"models": [], "unavailable": True, "message": "Modellwahl braucht eine neuere Codex-Version"}}
                                    thread_request_id = begin_thread()
                                    continue
                                result = frame.get("result") if isinstance(frame.get("result"), dict) else {}
                                discovered_models.extend(row for row in list(result.get("data") or ()) if isinstance(row, dict) and not row.get("hidden"))
                                cursor = str(result.get("nextCursor") or "")
                                if cursor and model_pages < 3:
                                    model_pages += 1
                                    model_request_id = self._request(channel, "model/list", {"cursor": cursor, "limit": 50, "includeHidden": False})
                                    continue
                                cache_key = str(self.agent.get("ref") or self.agent.get("ssh_ref") or "codex")
                                self._model_cache[cache_key] = (time.time(), list(discovered_models))
                                yield {"method": "aria/models", "params": {"models": discovered_models, "cached": False}}
                                thread_request_id = begin_thread()
                                continue
                            if is_response and frame_id == quota_request_id:
                                result = frame.get("result") if isinstance(frame.get("result"), dict) else {}
                                snapshot = result.get("rateLimits") if isinstance(result.get("rateLimits"), dict) else {}
                                if snapshot:
                                    yield {"method": "account/rateLimits/updated", "params": {"rateLimits": snapshot}}
                                continue
                            if is_response and frame_id == thread_request_id:
                                if frame.get("error"):
                                    yield {"method": "aria/error", "params": {"reason": "thread_start_failed", "detail": _redact(frame["error"], 1000)}}
                                    return
                                result = frame.get("result") if isinstance(frame.get("result"), dict) else {}
                                thread = result.get("thread") if isinstance(result.get("thread"), dict) else {}
                                # 0.157 may acknowledge thread/resume without
                                # returning the thread object again. The stored
                                # identifier remains authoritative in that case.
                                thread_id = str(thread.get("id") or (thread_id if resume else ""))
                                if not thread_id:
                                    yield {"method": "aria/error", "params": {"reason": "thread_id_missing"}}
                                    return
                                self._thread_ids[session_id] = thread_id
                                model_used = str(result.get("model") or thread.get("model") or "")
                                effort_used = str(result.get("reasoningEffort") or thread.get("reasoningEffort") or "")
                                yield {"method": "aria/thread", "params": {
                                    "threadId": thread_id, "modelUsed": model_used,
                                    "effortUsed": effort_used,
                                    "requestedModel": str(request.get("model") or ""),
                                    "requestedEffort": str(request.get("effort") or ""),
                                    "modelProvider": str(result.get("modelProvider") or thread.get("modelProvider") or ""),
                                }}
                                content: list[dict[str, Any]] = [{"type": "text", "text": str(request.get("prompt") or "")}]
                                content.extend(
                                    {"type": "localImage", "path": str(path)}
                                    for path in request.get("images", ()) if str(path)
                                )
                                turn_params = {
                                    "threadId": thread_id, "input": content, "cwd": request["cwd"],
                                    "model": request.get("model"), "effort": request.get("effort"),
                                }
                                summary_mode = str(request.get("thinking_mode") or "concise")
                                if summary_mode != "off":
                                    # Supported by the deployed 0.157 protocol and
                                    # retained by 0.160. This is a provider-authored
                                    # summary, never raw chain-of-thought.
                                    turn_params["summary"] = summary_mode
                                turn_request_id = self._request(channel, "turn/start", turn_params)
                                continue
                            if is_response and frame_id == turn_request_id:
                                result = frame.get("result") if isinstance(frame.get("result"), dict) else {}
                                turn = result.get("turn") if isinstance(result.get("turn"), dict) else {}
                                turn_id = str(turn.get("id") or "")
                                if turn_id:
                                    self._turn_ids[session_id] = turn_id
                                yield {"method": "aria/progress", "params": {"message": "agent_started", "turnId": turn_id}}
                                continue
                        yield frame
                        # A server-initiated request suspends this generator
                        # while AgentSessionService sends the owner's reply.
                        # Codex may buffer its complete follow-up before the
                        # generator resumes, so persist the queued response
                        # diagnostic here instead of waiting for another outer
                        # receive iteration that may never happen after
                        # turn/completed.
                        while self._pending_diagnostics.get(session_id):
                            yield {
                                "method": "aria/diagnostic",
                                "params": self._pending_diagnostics[session_id].pop(0),
                            }
                        if method in {"turn/completed", "turn/failed"} or frame.get("type") in {"result", "completed"}:
                            completed = True
                            break
                    if completed:
                        break
                else:
                    now = time.monotonic()
                    if channel.exit_status_ready():
                        exit_code = await asyncio.to_thread(channel.recv_exit_status)
                        if not completed:
                            terminal_error_sent = True
                            yield {"method": "aria/error", "params": {"reason": "app_server_exited", "exit_code": exit_code, "stderr": stderr_tail}}
                        break
                    awaiting = self._awaiting.get(session_id, {})
                    waiting_for_owner = bool(awaiting) and awaiting.get("method") != "post_approval_progress"
                    idle_step, wait_tick = now - wait_tick, now
                    if waiting_for_owner and 0 <= idle_step < 5:
                        last_protocol += idle_step   # the silence clock stops too: the agent was not silent, the owner was still deciding
                        started += idle_step         # push the start forward: an approval left open on another device must not burn the run's time
                    if not waiting_for_owner and now - started >= self.total_timeout_seconds:
                        terminal_error_sent = True
                        yield {"method": "aria/error", "params": {
                            "reason": "app_server_timeout" if self._legacy_timeout else "app_server_total_timeout", "seconds": int(now - started), "stderr": stderr_tail,
                            "last_command": last_tool[0],
                            "awaiting_method": awaiting.get("method", ""),
                            "awaiting_summary": awaiting.get("summary", ""),
                        }}
                        break
                    # An open tool call (a long npm install, a browser test) is work, not silence: only the
                    # total limit ends it. The message names the last command either way.
                    if not waiting_for_owner and not open_tools and now - last_protocol >= self.inactivity_timeout_seconds:
                        terminal_error_sent = True
                        yield {"method": "aria/error", "params": {
                            "reason": "app_server_inactivity_timeout",
                            "seconds": int(now - last_protocol), "stderr": stderr_tail,
                            "last_command": last_tool[0],
                        }}
                        break
                    if now - last_heartbeat >= self.heartbeat_seconds:
                        yield {"method": "aria/heartbeat", "params": {"silent_seconds": max(0, int(now - last_protocol))}}
                        last_heartbeat = now
                    await asyncio.sleep(min(0.05, self.heartbeat_seconds))
            exit_code = channel.recv_exit_status() if channel.exit_status_ready() else None
            yield {"method": "aria/diagnostic", "params": {
                "phase": "process_finished", "exit_code": exit_code, "stderr": stderr_tail,
                "completed": completed, "channel_closed": bool(channel.closed),
                "last_frames": recent_frames,
            }}
            if not completed and not terminal_error_sent:
                # The channel went away without a result frame (dropped SSH connection, remote close).
                # Never end silently: the run would stay on "waiting for approval" with a card whose
                # answer can no longer be delivered.
                yield {"method": "aria/error", "params": {
                    "reason": "agent_channel_closed", "exit_code": exit_code, "stderr": stderr_tail,
                    "last_frames": recent_frames,
                }}
        finally:
            self._channels.pop(session_id, None)
            self._pids.pop(session_id, None)
            self._server_requests.pop(session_id, None)
            self._pending_diagnostics.pop(session_id, None)
            self._approval_followups.discard(session_id)
            self._awaiting.pop(session_id, None)
            channel.close()
            client.close()

    async def stream(self, request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        async for frame in self._frames(request, resume=False):
            yield frame

    async def resume(self, request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        async for frame in self._frames(request, resume=True):
            yield frame

    async def respond(self, session_id: str, request_id: str, decision: str) -> None:
        pair = self._channels.get(session_id)
        if pair is None or pair[1].closed:
            raise ValueError("vibelab_agent_session_disconnected")
        if self.agent["agent_type"] == "codex":
            request = self._server_requests.get(session_id, {}).get(str(request_id))
            if request is None:
                raise ValueError("vibelab_agent_request_missing")
            result, error = self._approval_result(
                str(request["method"]), str(decision), dict(request.get("params") or {}),
            )
            payload: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
            if error is not None:
                payload["error"] = error
            else:
                payload["result"] = result
            self._pending_diagnostics.setdefault(session_id, []).append({
                "phase": "approval_response", "request_id": str(request_id),
                "method": str(request["method"]), "decision": str(decision),
                "payload": self._protocol_summary(payload),
            })
            self._approval_followups.add(session_id)
            # Sending the response is not equivalent to receiving the next
            # server event.  Preserve that distinction for an honest timeout.
            self._awaiting[session_id] = {
                "request_id": str(request_id),
                "method": "post_approval_progress",
                "summary": _redact(
                    f"after approval for {request['method']}", 300,
                ),
            }
        else:
            request = self._server_requests.get(session_id, {}).get(str(request_id))
            if request is None or request.get("method") != "can_use_tool":
                raise ValueError("vibelab_agent_request_missing")
            params = dict(request.get("params") or {})
            normalized = str(decision or "deny").lower()
            if normalized in {"allow", "once", "session"}:
                answer = {"behavior": "allow", "updatedInput": dict(params.get("input") or {})}
            else:
                answer = {"behavior": "deny", "message": "Von ARIA abgelehnt", "interrupt": False}
            payload = {
                "type": "control_response",
                "response": {"subtype": "success", "request_id": request["id"], "response": answer},
            }
            self._awaiting[session_id] = {
                "request_id": str(request_id), "method": "post_approval_progress",
                "summary": _redact(f"after Claude approval for {params.get('tool_name') or 'tool'}", 300),
            }
        await asyncio.to_thread(self._send, pair[1], payload)

    async def interrupt(self, session_id: str) -> None:
        pair = self._channels.get(session_id)
        if pair is None:
            return
        channel = pair[1]
        if self.agent["agent_type"] == "codex" and not channel.closed:
            thread_id = self._thread_ids.get(session_id, "")
            turn_id = self._turn_ids.get(session_id, "")
            if thread_id and turn_id:
                self._request(channel, "turn/interrupt", {"threadId": thread_id, "turnId": turn_id})
                # Give the real app-server one bounded grace period to emit
                # turn/completed. The stream consumer closes the channel when
                # it observes that terminal frame.
                await asyncio.sleep(5)
                if channel.closed:
                    return
        elif self.agent["agent_type"] == "claude" and not channel.closed:
            self._ids += 1
            self._send(channel, {
                "type": "control_request", "request_id": f"aria-interrupt-{self._ids}",
                "request": {"subtype": "interrupt"},
            })
            await asyncio.sleep(1)
            if channel.closed:
                return
        self._channels.pop(session_id, None)
        pid = self._pids.pop(session_id, None)
        if pid:
            try:
                await self.remote._run(
                    str(self.agent["ssh_ref"]),
                    f"kill -TERM -- {int(pid)} 2>/dev/null || true",
                    timeout=3.0,
                )
            except Exception:
                pass
        channel.close()
        pair[0].close()
def codex_policy_for_autonomy(autonomy: str) -> tuple[str, str]:
    """Map ARIA autonomy to the Codex 0.157/0.160 App Server enums.

    L1 deliberately keeps the sandbox read-only. Otherwise Codex can apply a
    patch inside the worktree without emitting ``fileChange/requestApproval``.
    """

    level = str(autonomy or "L0").upper()
    if level == "L0":
        return "read-only", "untrusted"
    if level == "L1":
        return "read-only", "on-request"
    return "workspace-write", "on-request"
