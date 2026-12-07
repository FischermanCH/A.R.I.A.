"""Neutral ports and bounded records used by VibeLab.

The module never imports a concrete connection runtime. Bootstrap code injects
an implementation of these ports, preserving the connection module boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from aria.modules.platform_primitives.remote_workspace import (
    RemoteDirectoryListing,
    RemoteWorkspaceInfo,
)


@dataclass(frozen=True, slots=True)
class RemoteFile:
    path: str
    size: int


@dataclass(frozen=True, slots=True)
class RemoteProbeResult:
    available: bool
    version: str = ""
    login_status: str = "unknown"
    capabilities: tuple[str, ...] = ()
    error: str = ""


@runtime_checkable
class RemoteWorkspacePort(Protocol):
    async def inspect_workspace(
        self, *, ssh_ref: str, root: str, path: str
    ) -> RemoteWorkspaceInfo: ...

    async def browse_directories(
        self, *, ssh_ref: str, root: str, path: str
    ) -> RemoteDirectoryListing: ...

    async def validate_workspace(self, *, ssh_ref: str, root: str, relative_path: str) -> str: ...

    async def upload(self, *, ssh_ref: str, remote_path: str, content: bytes) -> RemoteFile: ...

    async def read(self, *, ssh_ref: str, remote_path: str, max_bytes: int) -> bytes: ...

    async def delete(self, *, ssh_ref: str, remote_path: str) -> None: ...

    async def probe_agent(self, *, ssh_ref: str, agent_type: str, binary_path: str) -> RemoteProbeResult: ...

    async def metrics(self, *, ssh_ref: str, project_path: str) -> dict[str, object]: ...

    async def project_read(
        self, *, ssh_ref: str, project_path: str, operation: str,
        path: str = "", query: str = "", limit: int = 80,
    ) -> dict[str, object]: ...

    async def create_workspace(
        self, *, ssh_ref: str, root: str, path: str, git_init: bool = False,
    ) -> RemoteWorkspaceInfo: ...

    async def open_pty(
        self, *, ssh_ref: str, cwd: str, columns: int = 100, rows: int = 30,
    ) -> Any: ...

    async def prepare_agent_worktree(
        self, *, ssh_ref: str, project_path: str, project_slug: str, session_id: str,
    ) -> dict[str, str]: ...

    async def agent_diff(self, *, ssh_ref: str, worktree: str) -> str: ...

    async def agent_status(self, *, ssh_ref: str, worktree: str) -> str: ...

    async def discard_agent_changes(
        self, *, ssh_ref: str, worktree: str, base_commit: str
    ) -> None: ...

    async def merge_agent_worktree(
        self, *, ssh_ref: str, project_path: str, branch: str,
    ) -> str: ...

    async def worktree_inventory(
        self, *, ssh_ref: str, project_path: str, project_slug: str,
        recorded_worktrees: tuple[str, ...] = (),
    ) -> dict[str, object]: ...

    async def cleanup_agent_worktrees(
        self, *, ssh_ref: str, project_path: str, paths: tuple[str, ...],
    ) -> dict[str, object]: ...

    async def preview_agent_run_cleanup(
        self, *, ssh_ref: str, project_path: str, worktree: str,
        branch: str, provider_thread_id: str,
    ) -> dict[str, object]: ...

    async def delete_agent_run_artifacts(
        self, *, ssh_ref: str, project_path: str, worktree: str, branch: str,
        provider_thread_id: str, session_files: tuple[str, ...],
    ) -> dict[str, object]: ...


@runtime_checkable
class DevHistoryPort(Protocol):
    async def upsert(self, event: dict[str, object]) -> None: ...

    async def list_project(
        self, *, owner_id: str, project_id: str, limit: int = 20
    ) -> list[dict[str, object]]: ...

    async def delete_ids(self, *, owner_id: str, project_id: str, event_ids: tuple[str, ...]) -> int: ...

    async def delete_project(self, *, owner_id: str, project_id: str) -> int: ...
