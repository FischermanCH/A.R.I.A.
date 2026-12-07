"""Declarative ownership for the Vibe:Lab module."""

from __future__ import annotations

from typing import Any


MODULE_MANIFEST: dict[str, Any] = {
    "id": "vibelab",
    "settings_navigation": [{"group": "connections", "order": 35, "items": ["connections.coding_agent"], "item_order": {"connections.coding_agent": 50}}],
    "name": "Vibe:Lab",
    "status": "import_boundary_active",
    "lifecycle": "bootstrap_static",
    "risk": "high",
    "description": "Owns user-scoped development projects, split LLM/coding-agent/terminal workspaces, approvals, uploads, compact dev history and host metrics.",
    "routes_prefixes": ["/vibelab", "/config/connections/coding-agent"],
    "routes": [
        "/vibelab", "/vibelab/projects", "/vibelab/projects/new",
        "/vibelab/projects/{project_id}", "/vibelab/projects/save", "/vibelab/projects/create-folder",
        "/vibelab/projects/{project_id}/worktrees/cleanup",
        "/vibelab/attention",
        "/vibelab/layout/save", "/vibelab/panes/{pane_id}/message",
        "/vibelab/panes/{pane_id}/queue",
        "/vibelab/panes/{pane_id}/use-llm", "/vibelab/panes/{pane_id}/type",
        "/vibelab/panes/{pane_id}/jobs/{job_id}/notice", "/vibelab/folders",
        "/vibelab/panes/{pane_id}/files", "/vibelab/panes/{pane_id}/state", "/vibelab/panes/{pane_id}/archive-all",
        "/vibelab/panes/{pane_id}/agent", "/vibelab/agent/{session_id}/approval/{token}",
        "/vibelab/agent/{session_id}/status", "/vibelab/agent/{session_id}/resume",
        "/vibelab/agent/{session_id}/interrupt", "/vibelab/agent/{session_id}/diff",
        "/vibelab/agent/{session_id}/rewind",
        "/vibelab/agent/{session_id}/discard",
        "/vibelab/agent/{session_id}/delete-preview", "/vibelab/agent/delete-preview-batch",
        "/vibelab/agent/delete",
        "/vibelab/agent/{session_id}/merge-preview",
        "/vibelab/agent/merge/{token}",
        "/vibelab/terminal/{pane_id}",
        "/vibelab/uploads/add", "/vibelab/uploads/delete",
        "/vibelab/history/context", "/vibelab/history/preview", "/vibelab/history/delete",
        "/vibelab/projects/delete", "/vibelab/metrics",
        "/config/connections/coding-agent", "/config/connections/coding-agent/new",
        "/config/connections/coding-agent/{ref}",
        "/config/connections/coding-agent/save", "/config/connections/coding-agent/test",
    ],
    "templates": [
        "vibelab_workspace.html", "vibelab_empty.html", "vibelab_projects.html", "vibelab_project_form.html", "_vibelab_tabs.html",
        "config_connections_coding_agent.html", "config_connections_coding_agent_form.html",
    ],
    "static": [
        "vibelab.css", "vibelab.js", "vibelab-attention.js", "vendor/xterm/xterm.js",
        "vendor/xterm/xterm.css", "vendor/xterm/addon-fit.js",
        "vendor/xterm/LICENSE", "vendor/xterm/LICENSE-addon-fit",
    ],
    "python": [
        "aria/modules/vibelab/contracts.py", "aria/modules/vibelab/store.py",
        "aria/modules/vibelab/service.py", "aria/modules/vibelab/dev_history.py",
        "aria/modules/vibelab/routes.py", "aria/modules/vibelab/native_tools.py",
        "aria/modules/vibelab/agent_runtime.py",
        "aria/modules/vibelab/terminal_sessions.py",
        "aria/modules/vibelab/manifest.py",
    ],
    "tests": ["tests/test_alpha1010_vibelab_stage1.py", "tests/test_alpha1011_vibelab_stage1_fixes.py", "tests/test_alpha1012_unified_header_vibelab.py", "tests/test_alpha1013_vibelab_stage2.py", "tests/test_alpha1014_vibelab_review_fixes.py", "tests/e2e/scenarios.py"],
    "depends_on": [
        "activity_journal", "auth_policy", "chat_history_storage",
        "configuration_foundations", "navigation_shell", "pipeline_orchestrator",
        "platform_primitives", "qdrant_gateway",
    ],
    "external_boundaries": [
        {"id": "sqlite3", "category": "data_boundary", "disposition": "durable"},
        {"id": "qdrant", "category": "data_boundary", "disposition": "durable"},
    ],
    "integration_points": [
        "aria/modules/vibelab/routes.py::register_vibelab_routes",
        "aria/modules/vibelab/contracts.py::RemoteWorkspacePort",
    ],
    "shell_slots": [
        {"slot": "head_attention", "script": "vibelab-attention.js", "endpoint": "/vibelab/attention"},
    ],
    "nav_node_ids": ["vibelab.workspace", "vibelab.projects", "connections.coding_agent"],
    "explicitly_excluded": [
        "agent_credentials", "automatic_cross_pane_handoff",
        "raw_terminal_storage", "automatic_history_deletion", "automatic_agent_install",
    ],
    "acceptance": ".codex/aria_acceptance/vibelab-review-fixes-alpha1014-review-build.json",
    "build_allowed": False,
    "runtime_access_allowed": False,
}
