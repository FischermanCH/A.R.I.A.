"""Validation of the per-agent "additional writable paths" for the L3 sandbox (neutral: used by the store and the runtime)."""

from __future__ import annotations


def clean_extra_paths(value: object) -> list[str]:
    """Validate the per-agent "additional writable paths": absolute, no ``..``, never the file system root or a bare top-level directory."""
    paths: list[str] = []
    for raw in str(value or "").splitlines():
        path = raw.strip()
        if path and not path.strip("/"):
            raise ValueError("vibelab_sandbox_path_invalid")          # "/" itself would make the whole file system writable
        path = path.rstrip("/")
        if not path:
            continue
        parts = [part for part in path.split("/") if part]
        if not path.startswith("/") or ".." in parts or "\x00" in path or len(parts) < 2:
            raise ValueError("vibelab_sandbox_path_invalid")
        if path not in paths:
            paths.append(path[:500])
    if len(paths) > 20:
        raise ValueError("vibelab_sandbox_path_invalid")
    return paths
