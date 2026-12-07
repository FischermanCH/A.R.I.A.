"""VibeLab stage-one orchestration with fail-closed deterministic boundaries."""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
from pathlib import PurePosixPath
import re
import time
from typing import Any, Awaitable, Callable
from uuid import uuid4

from .contracts import (
    DevHistoryPort,
    RemoteDirectoryListing,
    RemoteWorkspaceInfo,
    RemoteWorkspacePort,
)
from aria.modules.platform_primitives.secret_redaction import redact_text

from .store import VibeLabStore


MAX_UPLOAD_BYTES = 10 * 1024 * 1024
DEFAULT_PROJECT_QUOTA_BYTES = 1024 * 1024 * 1024
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9_.-]+")
_TEXT_SUFFIXES = {
    ".txt", ".md", ".rst", ".log", ".json", ".jsonl", ".csv", ".tsv", ".yaml", ".yml",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".css", ".scss", ".go", ".rs", ".java",
    ".c", ".h", ".cpp", ".hpp", ".sh", ".fish", ".sql", ".toml", ".ini", ".conf",
    ".xml", ".html", ".jinja", ".j2",
}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_BLOCKED_SUFFIXES = {".exe", ".dll", ".so", ".dylib", ".bin", ".app", ".zip", ".tar", ".gz", ".7z", ".rar"}


JournalWriter = Callable[[dict[str, Any]], Awaitable[None] | None]
ChatHistoryUnlinker = Callable[[str, str], Awaitable[int] | int]


def _redact_compact(value: object, limit: int = 300) -> str:
    return redact_text(str(value or "").strip())[:limit]


class VibeLabService:
    def __init__(
        self, *, store: VibeLabStore, remote: RemoteWorkspacePort,
        dev_history: DevHistoryPort | None, journal_write: JournalWriter | None,
        chat_history_unlink: ChatHistoryUnlinker | None = None,
        max_upload_bytes: int = MAX_UPLOAD_BYTES,
    ) -> None:
        self.store = store
        self.remote = remote
        self.dev_history = dev_history
        self.journal_write = journal_write
        self.chat_history_unlink = chat_history_unlink
        self.max_upload_bytes = max(1, min(int(max_upload_bytes), MAX_UPLOAD_BYTES))
        self._metrics_cache: dict[str, tuple[float, dict[str, object]]] = {}
        self._metrics_tasks: dict[str, asyncio.Task[dict[str, object]]] = {}
        self._metrics_lock = asyncio.Lock()

    @staticmethod
    def _safe_filename(filename: str) -> str:
        clean = _SAFE_FILENAME.sub("_", str(filename or "").strip()).strip("._")[:180]
        if not clean or clean in {".", ".."}:
            raise ValueError("vibelab_upload_filename_invalid")
        suffix = PurePosixPath(clean).suffix.lower()
        if suffix in _BLOCKED_SUFFIXES or suffix not in _TEXT_SUFFIXES | _IMAGE_SUFFIXES:
            raise ValueError("vibelab_upload_type_not_allowed")
        return clean

    @staticmethod
    def _detected_mime(filename: str, content: bytes) -> str:
        suffix = PurePosixPath(filename).suffix.lower()
        signatures = {
            b"\x89PNG\r\n\x1a\n": "image/png",
            b"\xff\xd8\xff": "image/jpeg",
            b"GIF87a": "image/gif",
            b"GIF89a": "image/gif",
            b"RIFF": "image/webp",
        }
        for marker, detected in signatures.items():
            if content.startswith(marker):
                if detected != "image/webp" or content[8:12] == b"WEBP":
                    return detected
        if suffix in _IMAGE_SUFFIXES:
            raise ValueError("vibelab_upload_mime_mismatch")
        try:
            content[:8192].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("vibelab_upload_type_not_allowed") from exc
        return str(mimetypes.guess_type(filename)[0] or "text/plain")

    async def _journal(self, *, owner_id: str, project_id: str, goal: str, outcome: str, tools: dict[str, int]) -> None:
        if self.journal_write is None:
            return
        entry = {
            "id": "vibelab-" + uuid4().hex,
            "user_id": owner_id,
            "started_at": time.time(),
            "finished_at": time.time(),
            "kind": "turn",
            "goal": goal[:300],
            "tools": tools,
            "connection_kinds": ["vibelab"],
            "connection_refs": [project_id],
            "outcome_status": "ok",
            "outcome_phrase": outcome[:300],
        }
        try:
            result = self.journal_write(entry)
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            return

    async def record_run_management(
        self, *, owner_id: str, project_id: str, action: str, outcome: str,
    ) -> None:
        await self._journal(
            owner_id=owner_id, project_id=project_id,
            goal=f"Agent run {action}"[:300], outcome=str(outcome)[:300],
            tools={"vibelab_run_management": 1},
        )

    async def test_coding_agent(self, *, actor_role: str, ref: str) -> dict[str, Any]:
        if str(actor_role or "").strip().lower() != "admin":
            raise PermissionError("vibelab_admin_required")
        row = self.store.get_coding_agent(ref)
        if row is None:
            raise ValueError("vibelab_coding_agent_not_found")
        try:
            result = await self.remote.probe_agent(
                ssh_ref=str(row["ssh_ref"]), agent_type=str(row["agent_type"]),
                binary_path=str(row["binary_path"]),
            )
        except Exception as exc:
            snapshot = {
                "available": False,
                "version": "",
                "login_status": "unavailable",
                "capabilities": [],
                "error": str(exc or type(exc).__name__)[:240],
                "checked_at": time.time(),
            }
            self.store.save_capability_snapshot(ref, snapshot)
            return snapshot
        sandbox_state = str(getattr(result, "sandbox", "") or "")
        capabilities = sorted({str(value)[:80] for value in result.capabilities} | ({"sandbox"} if sandbox_state == "ok" else set()))
        required = {"app-server"} if row["agent_type"] == "codex" else {
            "stream-json", "partial-messages", "permission-prompt-tool",
            "verbose", "model", "resume",
        }
        snapshot = {
            "available": bool(result.available), "version": str(result.version)[:120],
            "binary_path": str(getattr(result, "binary_path", ""))[:300],
            "login_status": str(result.login_status)[:80],
            "capabilities": capabilities, "sandbox": sandbox_state,
            "compatible": bool(result.available) and required.issubset(set(capabilities)),
            "error": str(result.error)[:240], "checked_at": time.time(),
        }
        self.store.save_capability_snapshot(ref, snapshot)
        return snapshot

    async def record_terminal_session(
        self, *, owner_id: str, project_id: str, state: str,
    ) -> None:
        await self._journal(
            owner_id=owner_id, project_id=project_id,
            goal=f"Vibe:Lab direct terminal {state}", outcome=state,
            tools={"vibelab_terminal": 1},
        )

    async def workspace_path(self, *, owner_id: str, project_id: str) -> tuple[dict[str, Any], dict[str, Any], str]:
        project = self.store.get_project(owner_id, project_id)
        if project is None:
            raise ValueError("vibelab_project_not_found")
        agent_ref = str(project.get("coding_agent_ref") or "")
        if not agent_ref:
            raise ValueError("vibelab_coding_agent_required")
        agent = self.store.get_coding_agent(agent_ref)
        if agent is None:
            raise ValueError("vibelab_coding_agent_not_found")
        folder = str(project.get("project_folder") or "").strip()
        if not folder:
            roots = list(agent.get("allowed_roots") or [])
            if not roots:
                raise ValueError("vibelab_project_folder_required")
            # Compatibility for a project created by an already-running
            # pre-alpha1023 process.  The durable migration runs when the
            # store opens; this branch keeps an in-memory legacy row usable
            # until that restart without teaching the new UI about roots.
            info = await self._inspect_workspace(
                ssh_ref=str(agent["ssh_ref"]),
                root=str(roots[0]),
                path=str(project["repo_relative_path"] or "."),
            )
            return project, agent, str(info.resolved_path)
        resolved, info = await self.normalize_project_workspace(
            coding_agent_ref=agent_ref,
            repo_path=folder,
        )
        return project, agent, resolved

    async def _inspect_workspace(
        self, *, ssh_ref: str, root: str, path: str
    ) -> RemoteWorkspaceInfo:
        inspector = getattr(self.remote, "inspect_workspace", None)
        if callable(inspector):
            return await inspector(ssh_ref=ssh_ref, root=root, path=path)
        resolved = await self.remote.validate_workspace(
            ssh_ref=ssh_ref, root=root, relative_path=path,
        )
        root_clean = str(root).rstrip("/")
        relative = str(resolved).removeprefix(root_clean + "/")
        return RemoteWorkspaceInfo(
            root=root_clean,
            resolved_path=str(resolved),
            relative_path=relative,
            exists=True,
            is_git_repo=False,
            branch="",
        )

    async def normalize_project_workspace(
        self, *, coding_agent_ref: str, repo_path: str,
    ) -> tuple[str, RemoteWorkspaceInfo]:
        agent = self.store.get_coding_agent(coding_agent_ref)
        if agent is None:
            raise ValueError("vibelab_coding_agent_not_found")
        clean_path = str(repo_path or "").strip()
        if not clean_path:
            raise ValueError("vibelab_project_folder_required")
        if not PurePosixPath(clean_path).is_absolute():
            # Compatibility for alpha1010–1022 callers. New forms always send
            # one absolute project folder.
            roots = list(agent.get("allowed_roots") or [])
            if not roots:
                raise ValueError("vibelab_project_folder_absolute_required")
            clean_path = str(PurePosixPath(str(roots[0])) / clean_path)
        if ".." in PurePosixPath(clean_path).parts:
            raise ValueError("vibelab_workspace_path_invalid")
        if clean_path in {"/", "/etc", "/usr", "/var", "/home", "/root"}:
            raise ValueError("vibelab_project_folder_too_broad")
        try:
            inspector = getattr(self.remote, "inspect_project_folder", None)
            info = (
                await inspector(ssh_ref=str(agent["ssh_ref"]), path=clean_path)
                if callable(inspector)
                else await self._inspect_workspace(
                    ssh_ref=str(agent["ssh_ref"]), root=clean_path, path=clean_path,
                )
            )
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("vibelab_ssh_unreachable") from exc
        if not info.exists:
            raise ValueError("vibelab_workspace_not_found")
        resolved = str(info.resolved_path or "").rstrip("/")
        if not resolved or not PurePosixPath(resolved).is_absolute():
            raise ValueError("vibelab_workspace_path_invalid")
        return resolved, info

    async def validate_project_workspace(
        self, *, coding_agent_ref: str, repo_relative_path: str,
    ) -> str:
        _resolved, info = await self.normalize_project_workspace(
            coding_agent_ref=coding_agent_ref, repo_path=repo_relative_path,
        )
        return info.resolved_path

    async def create_project_workspace(
        self, *, coding_agent_ref: str, repo_path: str, git_init: bool = False,
    ) -> tuple[str, RemoteWorkspaceInfo]:
        agent = self.store.get_coding_agent(coding_agent_ref)
        if agent is None:
            raise ValueError("vibelab_coding_agent_not_found")
        clean_path = str(repo_path or "").strip()
        if not clean_path or not PurePosixPath(clean_path).is_absolute() or ".." in PurePosixPath(clean_path).parts:
            raise ValueError("vibelab_workspace_path_invalid")
        root, candidate = str(PurePosixPath(clean_path).parent), clean_path
        creator = getattr(self.remote, "create_workspace", None)
        if not callable(creator):
            raise RuntimeError("vibelab_workspace_create_unavailable")
        info = await creator(
            ssh_ref=str(agent["ssh_ref"]), root=root, path=candidate,
            git_init=bool(git_init),
        )
        if not info.exists:
            raise ValueError("vibelab_workspace_not_found")
        return str(info.resolved_path), info

    async def read_project(
        self, *, owner_id: str, project_id: str, operation: str,
        path: str = "", query: str = "", limit: int = 80,
    ) -> dict[str, Any]:
        project, agent, workspace = await self.workspace_path(
            owner_id=owner_id, project_id=project_id,
        )
        reader = getattr(self.remote, "project_read", None)
        if not callable(reader):
            raise RuntimeError("vibelab_project_read_unavailable")
        clean_operation = str(operation or "").strip().lower()
        if clean_operation not in {"tree", "read", "search", "git_status", "git_log", "git_diff"}:
            raise ValueError("vibelab_project_read_operation_invalid")
        result = dict(await reader(
            ssh_ref=str(agent["ssh_ref"]), project_path=workspace,
            operation=clean_operation, path=str(path or "")[:500],
            query=str(query or "")[:200], limit=max(1, min(200, int(limit or 80))),
        ))
        content = _redact_compact(result.get("content"), 24_000)
        result["content"] = content
        result["project"] = str(project.get("name") or "")[:160]
        await self._journal(
            owner_id=owner_id, project_id=project_id,
            goal=f"Read-only project {clean_operation}", outcome=f"{clean_operation} completed",
            tools={"vibelab_project_read": 1},
        )
        return result

    async def browse_project_directories(
        self, *, coding_agent_ref: str, path: str = "",
    ) -> list[RemoteDirectoryListing]:
        agent = self.store.get_coding_agent(coding_agent_ref)
        if agent is None:
            raise ValueError("vibelab_coding_agent_not_found")
        browser = getattr(self.remote, "browse_directories", None)
        if not callable(browser):
            raise RuntimeError("vibelab_folder_browser_unavailable")
        try:
            return [await browser(
                ssh_ref=str(agent["ssh_ref"]), root="", path=str(path or "").strip(),
            )]
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("vibelab_ssh_unreachable") from exc

    async def validate_allowed_roots(
        self, *, ssh_ref: str, roots: list[str]
    ) -> list[RemoteDirectoryListing]:
        """Resolve every configured root read-only before it becomes authority."""

        browser = getattr(self.remote, "browse_directories", None)
        if not callable(browser):
            raise RuntimeError("vibelab_folder_browser_unavailable")
        rows: list[RemoteDirectoryListing] = []
        for root in roots:
            try:
                row = await browser(ssh_ref=ssh_ref, root=root, path=root)
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError("vibelab_ssh_unreachable") from exc
            if not row.exists:
                raise ValueError("vibelab_allowed_root_not_found")
            rows.append(row)
        return rows

    async def validate_agent_repository(
        self, *, coding_agent_ref: str, repo_relative_path: str,
    ) -> dict[str, str]:
        agent = self.store.get_coding_agent(coding_agent_ref)
        if agent is None:
            raise ValueError("vibelab_coding_agent_not_found")
        project_path = str(repo_relative_path)
        validator = getattr(self.remote, "validate_agent_repository", None)
        if not callable(validator):
            raise RuntimeError("vibelab_agent_repository_validation_unavailable")
        return dict(await validator(ssh_ref=str(agent["ssh_ref"]), project_path=project_path))

    async def git_setup_preview(
        self, *, coding_agent_ref: str, project_folder: str,
    ) -> dict[str, Any]:
        agent = self.store.get_coding_agent(coding_agent_ref)
        if agent is None:
            raise ValueError("vibelab_coding_agent_not_found")
        folder, _info = await self.normalize_project_workspace(
            coding_agent_ref=coding_agent_ref, repo_path=project_folder,
        )
        scanner = getattr(self.remote, "git_setup_scan", None)
        if not callable(scanner):
            raise RuntimeError("vibelab_git_setup_unavailable")
        return dict(await scanner(ssh_ref=str(agent["ssh_ref"]), project_path=folder))

    async def git_setup_apply(
        self, *, coding_agent_ref: str, project_folder: str,
        ignores: tuple[str, ...], confirmation: str,
    ) -> dict[str, Any]:
        if confirmation != "git_setup":
            raise ValueError("vibelab_git_setup_confirmation_required")
        preview = await self.git_setup_preview(
            coding_agent_ref=coding_agent_ref, project_folder=project_folder,
        )
        if preview.get("is_git_repo"):
            raise ValueError("vibelab_git_already_initialized")
        agent = self.store.get_coding_agent(coding_agent_ref) or {}
        apply_setup = getattr(self.remote, "git_setup_apply", None)
        if not callable(apply_setup):
            raise RuntimeError("vibelab_git_setup_unavailable")
        result = dict(await apply_setup(
            ssh_ref=str(agent["ssh_ref"]), project_path=str(preview["project_path"]),
            ignores=tuple(ignores),
        ))
        if result.get("remote"):
            raise RuntimeError("vibelab_git_remote_created")
        return result

    async def upload_bytes(
        self, *, owner_id: str, project_id: str, filename: str,
        content: bytes, mime_type: str,
    ) -> dict[str, Any]:
        data = bytes(content)
        if not data:
            raise ValueError("vibelab_upload_empty")
        if len(data) > self.max_upload_bytes:
            raise ValueError("vibelab_upload_too_large")
        clean_name = self._safe_filename(filename)
        detected_mime = self._detected_mime(clean_name, data)
        declared_mime = str(mime_type or "").strip().lower()
        if declared_mime.startswith("image/") and declared_mime != detected_mime:
            raise ValueError("vibelab_upload_mime_mismatch")
        project, agent, workspace = await self.workspace_path(owner_id=owner_id, project_id=project_id)
        usage = self.store.upload_usage(owner_id, project_id)
        quota = int(project.get("quota_bytes") or DEFAULT_PROJECT_QUOTA_BYTES)
        if usage + len(data) > quota:
            raise ValueError("vibelab_upload_quota_exceeded")
        digest = hashlib.sha256(data).hexdigest()
        owner_scope = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()[:12]
        day = time.strftime("%Y-%m-%d", time.gmtime())
        remote_path = str(
            PurePosixPath(workspace).parent / ".aria-vibelab" / "uploads" / owner_scope
            / str(project["project_id"]) / day / f"{digest[:16]}-{clean_name}"
        )
        uploaded = await self.remote.upload(
            ssh_ref=str(agent["ssh_ref"]), remote_path=remote_path, content=data,
        )
        try:
            row = self.store.add_upload(
                owner_id=owner_id, project_id=project_id, filename=clean_name,
                size_bytes=len(data), mime_type=detected_mime, sha256=digest,
                remote_path=uploaded.path,
            )
        except Exception:
            if not bool(getattr(uploaded, "reused", False)):
                try:
                    await self.remote.delete(ssh_ref=str(agent["ssh_ref"]), remote_path=remote_path)
                finally:
                    raise
            raise
        event = self.store.add_dev_event(
            owner_id=owner_id, project_id=project_id, event_type="upload",
            summary=f"Uploaded {clean_name} ({len(data)} bytes)", artifact_ref=row["upload_id"],
            outcome="stored", embedding_fingerprint="stage1:no-content",
        )
        if self.dev_history is not None:
            try:
                await self.dev_history.upsert(event)
            except Exception:
                pass
        await self._journal(
            owner_id=owner_id, project_id=project_id, goal=f"Vibe:Lab upload {clean_name}",
            outcome="Upload stored", tools={"vibelab_upload": 1},
        )
        return dict(row, destination_host=str(agent.get("ssh_ref") or ""), inside_repo=False, git_ignored=False)

    async def migrate_project_uploads(self, *, owner_id: str, project_id: str) -> int:
        """Move legacy ARIA uploads out of the owner's repository, idempotently."""
        project, agent, workspace = await self.workspace_path(owner_id=owner_id, project_id=project_id)
        legacy_root = str(PurePosixPath(workspace) / ".aria-vibelab") + "/"
        owner_scope = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()[:12]
        moved = 0
        for row in self.store.list_uploads(owner_id, project_id):
            source = str(row.get("remote_path") or "")
            if not source.startswith(legacy_root):
                continue
            suffix = PurePosixPath(source).name
            day = time.strftime("%Y-%m-%d", time.gmtime(float(row.get("created_at") or time.time())))
            target = str(PurePosixPath(workspace).parent / ".aria-vibelab" / "uploads" / owner_scope / str(project["project_id"]) / day / suffix)
            payload = await self.remote.read(
                ssh_ref=str(agent["ssh_ref"]), remote_path=source,
                max_bytes=max(1, min(int(row.get("size_bytes") or self.max_upload_bytes), self.max_upload_bytes)),
            )
            uploaded = await self.remote.upload(ssh_ref=str(agent["ssh_ref"]), remote_path=target, content=payload)
            if hashlib.sha256(payload).hexdigest() != str(row.get("sha256") or ""):
                await self.remote.delete(ssh_ref=str(agent["ssh_ref"]), remote_path=uploaded.path)
                raise ValueError("vibelab_upload_hash_mismatch")
            self.store.update_upload_path(owner_id, str(row["upload_id"]), uploaded.path)
            await self.remote.delete(ssh_ref=str(agent["ssh_ref"]), remote_path=source)
            moved += 1
        return moved

    async def record_llm_turn(
        self, *, owner_id: str, project_id: str, goal: str, outcome: str
    ) -> dict[str, Any]:
        clean_goal = _redact_compact(goal)
        clean_outcome = _redact_compact(outcome)
        event = self.store.add_dev_event(
            owner_id=owner_id,
            project_id=project_id,
            event_type="turn_summary",
            summary=clean_goal,
            outcome=clean_outcome,
            embedding_fingerprint="stage1:compact-no-raw",
        )
        if self.dev_history is not None:
            try:
                await self.dev_history.upsert(event)
            except Exception:
                pass
        await self._journal(
            owner_id=owner_id,
            project_id=project_id,
            goal=clean_goal,
            outcome=clean_outcome,
            tools={"vibelab_llm": 1},
        )
        return event

    async def project_context(
        self, *, owner_id: str, project_id: str, limit: int = 20
    ) -> list[dict[str, object]]:
        if self.store.get_project(owner_id, project_id) is None:
            raise ValueError("vibelab_project_not_found")
        if self.dev_history is None:
            return []
        return await self.dev_history.list_project(
            owner_id=owner_id, project_id=project_id, limit=limit,
        )

    async def delete_upload(self, *, owner_id: str, project_id: str, upload_id: str) -> bool:
        row = self.store.get_upload(owner_id, project_id, upload_id)
        if row is None:
            return False
        _project, agent, _workspace = await self.workspace_path(owner_id=owner_id, project_id=project_id)
        removed = self.store.delete_upload_record(owner_id, project_id, upload_id)
        still_referenced = any(
            str(item.get("remote_path") or "") == str(row["remote_path"])
            for item in self.store.list_uploads(owner_id, project_id)
        )
        if removed and not still_referenced:
            await self.remote.delete(ssh_ref=str(agent["ssh_ref"]), remote_path=str(row["remote_path"]))
        if removed:
            await self._journal(
                owner_id=owner_id, project_id=project_id, goal="Vibe:Lab upload delete",
                outcome="Upload deleted", tools={"vibelab_upload_delete": 1},
            )
        return removed

    async def image_attachment(
        self, *, owner_id: str, project_id: str, upload_id: str,
    ) -> tuple[dict[str, Any], bytes]:
        row = self.store.get_upload(owner_id, project_id, upload_id)
        if row is None:
            raise ValueError("vibelab_upload_not_found")
        if not str(row.get("mime_type") or "").startswith("image/"):
            raise ValueError("vibelab_upload_not_image")
        _project, agent, _workspace = await self.workspace_path(
            owner_id=owner_id, project_id=project_id,
        )
        payload = await self.remote.read(
            ssh_ref=str(agent["ssh_ref"]),
            remote_path=str(row["remote_path"]),
            max_bytes=self.max_upload_bytes,
        )
        if hashlib.sha256(payload).hexdigest() != str(row["sha256"]):
            raise ValueError("vibelab_upload_hash_mismatch")
        return row, payload

    async def preview_dev_delete(self, *, owner_id: str, project_id: str, **filters: Any) -> dict[str, Any]:
        return self.store.preview_dev_delete(owner_id, project_id, **filters)

    async def delete_dev_preview(self, *, owner_id: str, project_id: str, preview_token: str) -> int:
        deleted_ids = self.store.dev_preview_event_ids(owner_id, project_id, preview_token)
        removed = self.store.delete_dev_preview(owner_id, project_id, preview_token)
        if self.dev_history is not None and deleted_ids:
            await self.dev_history.delete_ids(
                owner_id=owner_id, project_id=project_id, event_ids=deleted_ids,
            )
        if removed:
            await self._journal(
                owner_id=owner_id,
                project_id=project_id,
                goal="Vibe:Lab development history delete",
                outcome=f"{removed} development history entries deleted",
                tools={"vibelab_history_delete": 1},
            )
        return removed

    async def delete_project(
        self, *, owner_id: str, project_id: str, confirmation_name: str,
        normal_chat_action: str = "keep",
    ) -> bool:
        preview = self.store.preview_project_delete(owner_id, project_id)
        project = dict(preview["project"])
        if str(confirmation_name or "").strip() != str(project["name"]):
            raise ValueError("vibelab_project_confirmation_mismatch")
        operation = self.store.project_delete_operation(owner_id, project_id)
        operation_id = str(operation["operation_id"])
        checkpoint = dict(operation.get("checkpoint") or {})
        chat_action = str(normal_chat_action or "").strip().lower()
        if chat_action not in {"keep", "unlink"}:
            raise ValueError("vibelab_chat_history_action_required")
        previous_chat_action = str(checkpoint.get("chat_history_action") or "")
        if previous_chat_action and previous_chat_action != chat_action:
            raise ValueError("vibelab_chat_history_action_conflict")
        try:
            agent_ref = str(project.get("coding_agent_ref") or "")
            agent = self.store.get_coding_agent(agent_ref) if agent_ref else None
            deleted = set(str(value) for value in checkpoint.get("remote_deleted", []))
            if agent is not None:
                for upload in preview["uploads"]:
                    upload_id = str(upload["upload_id"])
                    if upload_id in deleted:
                        continue
                    await self.remote.delete(
                        ssh_ref=str(agent["ssh_ref"]), remote_path=str(upload["remote_path"]),
                    )
                    deleted.add(upload_id)
                    checkpoint["remote_deleted"] = sorted(deleted)
                    self.store.update_project_delete_operation(
                        operation_id, phase="remote_uploads", checkpoint=checkpoint,
                    )
            if self.dev_history is not None and not checkpoint.get("qdrant_deleted"):
                await self.dev_history.delete_project(owner_id=owner_id, project_id=project_id)
                checkpoint["qdrant_deleted"] = True
                self.store.update_project_delete_operation(
                    operation_id, phase="dev_history", checkpoint=checkpoint,
                )
            if not checkpoint.get("chat_history_processed"):
                if chat_action == "unlink":
                    if self.chat_history_unlink is None:
                        raise RuntimeError("vibelab_chat_history_unlink_unavailable")
                    result = self.chat_history_unlink(owner_id, project_id)
                    if asyncio.iscoroutine(result):
                        await result
                checkpoint["chat_history_action"] = chat_action
                checkpoint["chat_history_processed"] = True
                self.store.update_project_delete_operation(
                    operation_id, phase="chat_history", checkpoint=checkpoint,
                )
            removed = self.store.delete_project_local(owner_id, project_id)
            checkpoint["local_deleted"] = True
            self.store.update_project_delete_operation(
                operation_id, phase="verified", checkpoint=checkpoint, status="done",
            )
        except Exception as exc:
            self.store.update_project_delete_operation(
                operation_id, phase="retryable_error", checkpoint=checkpoint,
                status="error", error=f"{type(exc).__name__}: {str(exc)[:300]}",
            )
            raise
        if removed:
            chat_outcome = "kept" if chat_action == "keep" else "unlinked"
            await self._journal(
                owner_id=owner_id, project_id=project_id, goal="Vibe:Lab project delete",
                outcome=f"Vibe:Lab project traces deleted; normal chats {chat_outcome}",
                tools={"vibelab_project_delete": 1},
            )
        return removed

    async def host_metrics(self, *, ssh_ref: str, project_path: str) -> dict[str, object]:
        key = str(ssh_ref or "").strip()
        now = time.monotonic()
        cached = self._metrics_cache.get(key)
        if cached and now - cached[0] < 15.0:
            return dict(cached[1])
        async with self._metrics_lock:
            cached = self._metrics_cache.get(key)
            if cached and time.monotonic() - cached[0] < 15.0:
                return dict(cached[1])
            task = self._metrics_tasks.get(key)
            if task is None or task.done():
                task = asyncio.create_task(self.remote.metrics(ssh_ref=key, project_path=project_path))
                self._metrics_tasks[key] = task
        try:
            result = await asyncio.wait_for(asyncio.shield(task), timeout=3.0)
        except Exception as exc:
            return {"available": False, "error": type(exc).__name__}
        finally:
            if task.done():
                async with self._metrics_lock:
                    if self._metrics_tasks.get(key) is task:
                        self._metrics_tasks.pop(key, None)
        bounded = dict(result)
        bounded["available"] = True
        self._metrics_cache[key] = (time.monotonic(), bounded)
        return dict(bounded)
