"""Turn-scoped, project-bound read tools for Vibe:Lab LLM panes."""

from __future__ import annotations

import json
from typing import Any

from aria.modules.sdk import NativeToolBinding, NativeToolContext, NativeToolContract, NativeToolResult

from .service import VibeLabService


def project_read_binding(
    service: VibeLabService, *, owner_id: str, project_id: str,
    language: str = "de",
) -> NativeToolBinding:
    async def handle(context: NativeToolContext, arguments: dict[str, Any]) -> NativeToolResult:
        if context.user_id != owner_id:
            raise PermissionError("vibelab_project_owner_mismatch")
        try:
            result = await service.read_project(
                owner_id=owner_id, project_id=project_id,
                operation=str(arguments.get("operation") or ""),
                path=str(arguments.get("path") or ""),
                query=str(arguments.get("query") or ""),
                limit=int(arguments.get("limit") or 80),
            )
        except Exception as exc:
            reason = str(exc or type(exc).__name__)[:160]
            path = str(arguments.get("path") or ".")[:300]
            if str(language).lower().startswith("de"):
                message = (
                    f"Das projektgebundene Lesewerkzeug hat den Pfad {path} verweigert "
                    f"oder konnte ihn nicht lesen ({reason})."
                )
            else:
                message = (
                    f"The project-scoped read tool refused or could not read {path} "
                    f"({reason})."
                )
            return NativeToolResult(
                content=json.dumps({
                    "status": "error", "reason": reason, "path": path,
                    "message": message,
                }, ensure_ascii=True),
                intent="vibelab_project_read", actionable_outcome="error",
                detail_lines=(
                    "Routing Debug: vibelab_project_read "
                    f"status=error reason={reason}",
                ),
            )
        return NativeToolResult(
            content=str(result.get("content") or "") or "(no matches)",
            intent="vibelab_project_read",
            detail_lines=(
                "Routing Debug: vibelab_project_read "
                f"operation={result.get('operation')} project={project_id[:24]}",
            ),
            activity={"kind": "read", "project_id": project_id, "arguments": json.dumps(arguments)[:500]},
        )

    return NativeToolBinding(
        contract=NativeToolContract(
            owner_module_id="vibelab", name="vibelab_project_read",
            description=(
                "Read the current Vibe:Lab project only. Operations: tree, read, search, "
                "git_status, git_log, git_diff. Use this for questions about project files; "
                "secret files and paths outside the project are refused."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "operation": {"type": "string", "enum": ["tree", "read", "search", "git_status", "git_log", "git_diff"]},
                    "path": {"type": "string", "maxLength": 500},
                    "query": {"type": "string", "maxLength": 200},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                },
                "required": ["operation"], "additionalProperties": False,
            },
            effect="read_only", confirmation_required=False,
            source_authority="vibelab_project", user_scoped=True,
            rollout_flag="vibelab_turn_scoped", order=92,
            required_connection_kinds=(),
        ),
        handler=handle,
    )
