"""Neutral records for bounded remote workspace inspection."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RemoteWorkspaceInfo:
    root: str
    resolved_path: str
    relative_path: str
    exists: bool
    is_git_repo: bool
    branch: str = ""


@dataclass(frozen=True, slots=True)
class RemoteDirectoryListing:
    root: str
    current_path: str
    relative_path: str
    parent_path: str
    home_path: str
    directories: tuple[str, ...]
    exists: bool
    is_git_repo: bool
    branch: str = ""
