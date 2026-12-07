"""Navigation metadata and projections owned by the Navigation Shell module."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aria.modules import module_nav_node_id, module_route_path


@dataclass(frozen=True)
class NavNode:
    id: str
    href: str
    icon: str
    title_key: str
    title_fallback: str
    parent: str = ""
    visibility: str = "always"
    desc_key: str = ""
    desc_fallback: str = ""
    route_owner: str = ""
    route_path: str = ""
    route_query: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class NavGroup:
    id: str
    title_key: str
    title_fallback: str
    desc_key: str
    desc_fallback: str
    item_ids: tuple[str, ...]
    landing_item_id: str = ""


NAV_NODES: dict[str, NavNode] = {
    "vibelab.workspace": NavNode(
        "vibelab.workspace", "/vibelab", "llm", "vibelab.nav", "Vibe:Lab",
        desc_key="vibelab.nav_desc", desc_fallback="Projects with one to four focused LLM workspaces.",
        route_owner="vibelab", route_path="/vibelab",
    ),
    "vibelab.projects": NavNode(
        "vibelab.projects", "/vibelab/projects", "settings", "vibelab.projects.title", "Vibe:Lab projects",
        parent="vibelab.workspace", route_owner="vibelab", route_path="/vibelab/projects",
    ),
    "connections.coding_agent": NavNode(
        "connections.coding_agent", "/config/connections/coding-agent", "connections",
        "vibelab.agents.title", "Coding-Agent connections", parent="vibelab.workspace",
        visibility="advanced", desc_key="vibelab.agents.subtitle",
        desc_fallback="Connect installed coding agents through an existing SSH profile.",
        route_owner="vibelab", route_path="/config/connections/coding-agent",
    ),
    "settings.overview": NavNode("settings.overview", "/config", "settings", "config.overview_title", "Settings", route_owner="config_ui", route_path="/config"),
    "settings.persona": NavNode(
        "settings.persona",
        "/config/persona",
        "prompts",
        "config.persona_title",
        "Personality & style",
        parent="settings.overview",
        desc_key="config.domain_persona_desc",
        desc_fallback="Prompt style, theme, and language in one place.",
        route_owner="config_ui",
        route_path="/config/persona",
    ),
    "persona.prompts": NavNode(
        "persona.prompts",
        "/config/prompts?return_to=/config/persona",
        "prompts",
        "config.prompt_title",
        "Prompt Studio",
        parent="settings.persona",
        visibility="advanced",
        desc_key="config.prompt_desc",
        desc_fallback="Edit persona and recipe prompts directly in the browser.",
        route_owner="config_ui",
        route_path="/config/prompts",
        route_query=(("return_to", "/config/persona"),),
    ),
    "persona.appearance": NavNode(
        "persona.appearance",
        "/config/appearance?return_to=/config/persona",
        "appearance",
        "config.appearance_title",
        "Appearance & Theme",
        parent="settings.persona",
        desc_key="config.appearance_desc",
        desc_fallback="Choose the visual style, accent palette, and background atmosphere for your ARIA.",
        route_owner="config_ui",
        route_path="/config/appearance",
        route_query=(("return_to", "/config/persona"),),
    ),
    "persona.language": NavNode(
        "persona.language",
        "/config/language?return_to=/config/persona",
        "language",
        "config.language_title",
        "Language & Translation",
        parent="settings.persona",
        desc_key="config.language_desc",
        desc_fallback="Set default language and edit language files in Advanced mode.",
        route_owner="config_ui",
        route_path="/config/language",
        route_query=(("return_to", "/config/persona"),),
    ),
    "settings.updates": NavNode(
        "settings.updates",
        "/updates",
        "updates",
        "base.nav_updates",
        "Updates",
        parent="help.overview",
        desc_key="config.updates_desc",
        desc_fallback="Version, release notes, and controlled update paths in one place.",
        route_owner="release_update",
        route_path="/updates",
    ),
    "connections.overview": NavNode(
        "connections.overview",
        "/connections",
        "connections",
        "config.connections_title",
        "Connections",
        parent="settings.overview",
        desc_key="config.connections_settings_desc",
        desc_fallback="Manage external systems, sources, and access in a user-friendly way.",
        route_owner="connections_ui_readonly",
        route_path="/connections",
    ),
    "connections.status": NavNode(
        "connections.status",
        "/connections/status",
        "stats",
        "connections_overview.nav_status",
        "Live-Status",
        parent="connections.overview",
        desc_key="connections_overview.status_intro",
        desc_fallback="Review the current availability of configured connections.",
        route_owner="connections_ui_readonly",
        route_path="/connections/status",
    ),
    "connections.types": NavNode(
        "connections.types",
        "/connections/types",
        "settings",
        "connections_overview.section_types_title",
        "Connection types",
        parent="connections.overview",
        desc_key="connections_overview.types_intro",
        desc_fallback="Browse the supported connection types and their purpose.",
        route_owner="connections_ui_readonly",
        route_path="/connections/types",
    ),
    "connections.templates": NavNode(
        "connections.templates",
        "/connections/templates",
        "upload",
        "connections_overview.nav_templates",
        "Templates",
        parent="connections.overview",
        desc_key="connections_overview.templates_intro",
        desc_fallback="Start from prepared connection templates.",
        route_owner="connections_ui_readonly",
        route_path="/connections/templates",
    ),
    "recipes.overview": NavNode(
        "recipes.overview",
        "/recipes",
        "skills",
        "base.nav_skills",
        "Recipes",
        parent="settings.overview",
        desc_key="config.recipes_settings_desc",
        desc_fallback="Stored workflows, templates, and learned patterns in one place.",
        route_owner="recipes_ui",
        route_path="/recipes",
    ),
    "recipes.mine": NavNode(
        "recipes.mine",
        "/recipes/mine",
        "skills",
        "recipes.my_recipes_title",
        "My recipes",
        parent="recipes.overview",
        desc_key="recipes.mine_page_card_desc",
        desc_fallback="Only your own recipes, separate from core abilities and templates.",
        route_owner="recipes_ui",
        route_path="/recipes/mine",
    ),
    "recipes.start": NavNode(
        "recipes.start",
        "/recipes/start",
        "plus",
        "recipes.new_templates_title",
        "New / templates",
        parent="recipes.overview",
        desc_key="recipes.start_page_card_desc",
        desc_fallback="Wizard and JSON import at one starting point without overloading recipe lists.",
        route_owner="recipes_ui",
        route_path="/recipes/start",
    ),
    "admin.intelligence": NavNode(
        "admin.intelligence",
        "/config/intelligence",
        "llm",
        "config.h1",
        "Tune intelligence",
        parent="settings.overview",
        visibility="advanced",
        desc_key="config.domain_intelligence_desc",
        desc_fallback="LLM and embedding profiles for reasoning, answers, and semantic search.",
        route_owner="config_ui",
        route_path="/config/intelligence",
    ),
    "admin.llm_profiles": NavNode(
        "admin.llm_profiles", "/config/llm", "llm", "config.hub_llm_profiles_title", "LLM profiles",
        parent="admin.intelligence", visibility="advanced",
        desc_key="config.hub_llm_profiles_desc",
        desc_fallback="Configure chat models, providers, limits, and model profiles.",
        route_owner="config_ui", route_path="/config/llm",
    ),
    "admin.embeddings": NavNode(
        "admin.embeddings", "/config/embeddings", "search", "config.hub_embeddings_title", "Embeddings",
        parent="admin.intelligence", visibility="advanced",
        desc_key="config.hub_embeddings_desc",
        desc_fallback="Configure the embedding model used for semantic retrieval.",
        route_owner="config_ui", route_path="/config/embeddings",
    ),
    "admin.llm_costs": NavNode(
        "admin.llm_costs", "/config/llm/costs", "stats", "config.hub_costs_title", "Costs & limit",
        parent="admin.intelligence", visibility="advanced",
        desc_key="config.hub_costs_desc",
        desc_fallback="API spend of this month across all models and an optional monthly limit.",
        route_owner="config_ui", route_path="/config/llm/costs",
    ),
    "admin.access": NavNode(
        "admin.access",
        "/config/access",
        "security",
        "config.access_title",
        "Access & security",
        parent="admin.overview",
        visibility="advanced",
        desc_key="config.domain_access_desc",
        desc_fallback="Users, roles, and guardrails for safe operation.",
        route_owner="config_ui",
        route_path="/config/access",
    ),
    "admin.users": NavNode(
        "admin.users", "/config/users", "users", "config.hub_users_title", "Users & roles",
        parent="admin.access", visibility="advanced",
        desc_key="config.hub_users_desc",
        desc_fallback="Manage local users, roles, and account access.",
        route_owner="config_ui", route_path="/config/users",
    ),
    "admin.guardrails": NavNode(
        "admin.guardrails", "/config/security", "security", "config.hub_guardrails_title", "Guardrails",
        parent="admin.access", visibility="advanced",
        desc_key="config.hub_guardrails_desc",
        desc_fallback="Review access controls and command guardrail profiles.",
        route_owner="config_ui", route_path="/config/security",
    ),
    "admin.standard_guardrails": NavNode(
        "admin.standard_guardrails", "/config/security/standard-guardrails", "security",
        "config.standard_guardrails_title", "Default guardrails",
        parent="admin.access", visibility="advanced",
        desc_key="config.standard_guardrails_desc",
        desc_fallback="Review non-bypassable built-in safety rules and SSH exceptions.",
        route_owner="config_ui", route_path="/config/security/standard-guardrails",
    ),
    "admin.api_access": NavNode(
        "admin.api_access", "/config/security/api", "security",
        "config.api_access_title", "API access",
        parent="admin.access", visibility="advanced",
        desc_key="config.api_access_desc",
        desc_fallback="Token for programs and scripts that call ARIA over the API.",
        route_owner="config_ui", route_path="/config/security/api",
    ),
    "admin.modules": NavNode(
        "admin.modules",
        "/config/admin/modules",
        "settings",
        "config.modules_title",
        "Module Registry",
        parent="admin.overview",
        visibility="advanced",
        desc_key="config.modules_desc",
        desc_fallback="Read-only module ownership, status, risk, and acceptance overview.",
        route_owner="config_ui",
        route_path="/config/admin/modules",
    ),
    "admin.ui_audit": NavNode(
        "admin.ui_audit",
        "/config/admin/ui-audit",
        "search",
        "config_ui_audit.title",
        "UI route audit",
        parent="admin.overview",
        visibility="advanced",
        desc_key="config_ui_audit.subtitle",
        desc_fallback="Inventory and tag the registered user-facing UI routes.",
        route_owner="config_ui",
        route_path="/config/admin/ui-audit",
    ),
    "admin.mode": NavNode(
        "admin.mode",
        "/config/admin-mode",
        "security",
        "config.admin_mode_title",
        "Admin mode",
        visibility="advanced",
        desc_key="config.admin_mode_desc",
        desc_fallback="Control access to advanced administration surfaces.",
        route_owner="config_ui",
        route_path="/config/admin-mode",
    ),
    "admin.files": NavNode(
        "admin.files",
        "/config/files",
        "files",
        "config.files_title",
        "Files",
        visibility="advanced",
        desc_key="config.files_desc",
        desc_fallback="Inspect and edit supported local configuration files.",
        route_owner="config_ui",
        route_path="/config/files",
    ),
    "admin.error_interpreter": NavNode(
        "admin.error_interpreter",
        "/config/error-interpreter",
        "search",
        "config.error_interpreter_title",
        "Error interpreter",
        visibility="advanced",
        desc_key="config.error_interpreter_desc",
        desc_fallback="Inspect technical errors with bounded diagnostics.",
        route_owner="config_ui",
        route_path="/config/error-interpreter",
    ),
    "admin.llm_debug": NavNode(
        "admin.llm_debug",
        "/config/llm/debug",
        "llm",
        "config.llm_debug_title",
        "LLM diagnostics",
        visibility="advanced",
        desc_key="config.llm_debug_desc",
        desc_fallback="Inspect model gateway diagnostics and recent debug data.",
        route_owner="config_ui",
        route_path="/config/llm/debug",
    ),
    "admin.viewport_diagnostics": NavNode(
        "admin.viewport_diagnostics", "/diagnostics/viewport", "stats",
        "config.viewport_diagnostics_title", "Viewport diagnostics",
        visibility="advanced", desc_key="config.viewport_diagnostics_desc",
        desc_fallback="Inspect viewport dimensions and responsive layout signals.",
        route_owner="config_ui", route_path="/diagnostics/viewport",
    ),
    "help.overview": NavNode(
        "help.overview",
        "/help",
        "help",
        "base.nav_help",
        "Help",
        route_owner="static_help_docs",
        route_path="/help",
    ),
    "help.qdrant": NavNode(
        "help.qdrant",
        "/help?doc=qdrant",
        "memories",
        "help.doc_qdrant",
        "Qdrant",
        parent="help.overview",
        route_owner="static_help_docs",
        route_path="/help",
        route_query=(("doc", "qdrant"),),
    ),
    "help.licenses": NavNode(
        "help.licenses",
        "/licenses",
        "document",
        "base.nav_licenses",
        "License agreements",
        parent="help.overview",
        desc_key="config.licenses_desc",
        desc_fallback="Read ARIA and third-party license agreements.",
        route_owner="static_help_docs",
        route_path="/licenses",
    ),
    "help.product_info": NavNode(
        "help.product_info", "/product-info", "help", "base.nav_product_info", "Produkt-Info",
        parent="help.overview", route_owner="static_help_docs", route_path="/product-info",
    ),
    "admin.recipes.system": NavNode(
        "admin.recipes.system",
        "/recipes/system",
        "settings",
        "base.nav_recipes_system",
        "System recipes",
        parent="admin.overview",
        visibility="advanced",
        desc_key="recipes.system_page_card_desc",
        desc_fallback="ARIA's built-in core abilities bundled in one place.",
        route_owner="recipes_ui",
        route_path="/recipes/system",
    ),
    "memory.overview": NavNode(
        "memory.overview",
        "/memories",
        "memories",
        "memories.nav_memory",
        "Memory",
        route_owner="memory_admin_ui",
        route_path="/memories",
    ),
    "memory.import": NavNode(
        "memory.import",
        "/memories/import",
        "upload",
        "memories.nav_import",
        "Import",
        parent="memory.overview",
        route_owner="memory_admin_ui",
        route_path="/memories/import",
    ),
    "memory.create": NavNode(
        "memory.create",
        "/memories/create",
        "plus",
        "memories.create_title",
        "Create memory",
        parent="memory.overview",
        route_owner="memory_admin_ui",
        route_path="/memories/create",
    ),
    "memory.documents": NavNode(
        "memory.documents",
        "/memories/documents",
        "document",
        "document_management.title",
        "Manage documents",
        parent="memory.overview",
        desc_key="document_management.purpose",
        desc_fallback="Manage imported documents and their storage consistently.",
        route_owner="memory_admin_ui",
        route_path="/memories/documents",
    ),
    "memory.auto": NavNode(
        "memory.auto",
        "/memories/auto-memory",
        "memories",
        "config_memory.auto_kicker",
        "Personal model",
        parent="memory.overview",
        visibility="advanced",
        desc_key="config_memory.auto_learning_subtitle",
        desc_fallback="ARIA can remember durable facts and learn stable user conventions from chat feedback.",
        route_owner="memory_admin_ui",
        route_path="/memories/auto-memory",
    ),
    "memory.activity_journal": NavNode(
        "memory.activity_journal",
        "/memories/activity-journal",
        "activities",
        "activity_journal.title",
        "Activity journal",
        parent="memory.overview",
        desc_key="activity_journal.purpose",
        desc_fallback="A compact private record of completed ARIA activities.",
        route_owner="activity_journal",
        route_path="/memories/activity-journal",
    ),
    "admin.memory.maintenance": NavNode(
        "admin.memory.maintenance",
        "/memories/maintenance",
        "settings",
        "base.nav_memory_maintenance",
        "Memory maintenance",
        parent="memory.overview",
        visibility="advanced",
        desc_key="memories_maintenance.subtitle",
        desc_fallback="Technical memory tools live here so the memory browser stays focused.",
        route_owner="memory_admin_ui",
        route_path="/memories/maintenance",
    ),
    "admin.operations": NavNode(
        "admin.operations",
        "/config/operations",
        "updates",
        "config.operations_title",
        "Operations & transfer",
        parent="admin.overview",
        visibility="advanced",
        desc_key="config.domain_operations_desc",
        desc_fallback="Logs, backups, and service maintenance as one operations area.",
        route_owner="ops_config_backup",
        route_path="/config/operations",
    ),
    "admin.backup": NavNode(
        "admin.backup", "/config/backup", "download", "config.hub_backup_title", "Backup",
        parent="admin.access", visibility="advanced",
        desc_key="config.hub_backup_desc",
        desc_fallback="Export or restore ARIA configuration safely.",
        route_owner="config_backup", route_path="/config/backup",
    ),
    "admin.logs": NavNode(
        "admin.logs", "/config/logs", "document", "config.hub_logs_title", "Logs",
        parent="admin.operations", visibility="advanced",
        desc_key="config.hub_logs_desc",
        desc_fallback="Inspect retention and cleanup settings for runtime logs.",
        route_owner="ops_config_backup", route_path="/config/logs",
    ),
    "admin.activities": NavNode(
        "admin.activities",
        "/activities",
        "activities",
        "base.nav_activities",
        "Execution History",
        parent="admin.overview",
        visibility="advanced",
        desc_key="base.nav_activities_desc",
        desc_fallback="Review recipe, web, and system runs with status and duration.",
        route_owner="stats_ui",
        route_path="/activities",
    ),
}


# One canonical parent section per registered navigation page. A node may be
# linked from additional menus (for example the Settings hub), but those links
# are shortcuts and never change the section header rendered by the target.
CANONICAL_PARENT_SECTION_BY_NAV_ID: dict[str, str] = {
    "vibelab.workspace": "vibelab",
    "vibelab.projects": "vibelab",
    "connections.coding_agent": "vibelab",
    "settings.overview": "settings",
    "settings.persona": "settings",
    "persona.prompts": "settings",
    "persona.appearance": "settings",
    "persona.language": "settings",
    "settings.updates": "help",
    "connections.overview": "connections",
    "connections.status": "connections",
    "connections.types": "connections",
    "connections.templates": "connections",
    "recipes.overview": "recipes",
    "recipes.mine": "recipes",
    "recipes.start": "recipes",
    "admin.intelligence": "settings",
    "admin.llm_profiles": "settings",
    "admin.embeddings": "settings",
    "admin.llm_costs": "settings",
    "admin.access": "settings",
    "admin.users": "settings",
    "admin.guardrails": "settings",
    "admin.standard_guardrails": "settings",
    "admin.api_access": "settings",
    "admin.modules": "settings",
    "admin.ui_audit": "settings",
    "admin.mode": "settings",
    "admin.files": "settings",
    "admin.error_interpreter": "settings",
    "admin.llm_debug": "settings",
    "admin.viewport_diagnostics": "settings",
    "admin.recipes.system": "recipes",
    "admin.operations": "settings",
    "admin.backup": "settings",
    "admin.logs": "settings",
    "admin.activities": "settings",
    "memory.overview": "memory",
    "memory.import": "memory",
    "memory.create": "memory",
    "memory.documents": "memory",
    "memory.auto": "memory",
    "memory.activity_journal": "memory",
    "admin.memory.maintenance": "memory",
    "help.overview": "help",
    "help.qdrant": "help",
    "help.licenses": "help",
    "help.product_info": "help",
}

if set(CANONICAL_PARENT_SECTION_BY_NAV_ID) != set(NAV_NODES):
    raise RuntimeError("navigation_canonical_parent_registry_incomplete")


SECTION_ITEMS: dict[str, tuple[str, ...]] = {
    "vibelab": ("vibelab.workspace", "vibelab.projects", "connections.coding_agent"),
    "settings": (
        "settings.overview",
        "settings.persona",
        "connections.overview",
        "recipes.overview",
        "settings.updates",
    ),
    "memory": (
        "memory.overview",
        "memory.import",
        "memory.create",
        "memory.documents",
        "memory.auto",
        "memory.activity_journal",
        "admin.memory.maintenance",
    ),
    "recipes": ("settings.overview", "recipes.overview", "recipes.mine", "recipes.start"),
    "persona": ("settings.overview", "settings.persona", "persona.prompts", "persona.appearance", "persona.language"),
    "connections": (
        "settings.overview",
        "connections.overview",
        "connections.status",
        "connections.types",
        "connections.templates",
        "connections.coding_agent",
    ),
    "help": (),
}

ADMIN_SECTION_ITEMS: tuple[str, ...] = ("settings.overview",)


SECTION_NAV_LABELS: dict[str, tuple[str, str]] = {
    "vibelab": ("vibelab.nav_label", "Vibe:Lab navigation"),
    "settings": ("config.nav_label", "Settings navigation"),
    "memory": ("memories_overview.nav_label", "Memory Navigation"),
    "recipes": ("recipes.nav_label", "Recipes navigation"),
    "persona": ("config.persona_nav_label", "Persoenlichkeit & Stil Navigation"),
    "connections": ("connections_overview.nav_label", "Connections navigation"),
    "help": ("help.toc_label", "Help navigation"),
    "admin": ("config.nav_label", "Settings navigation"),
}

SECTION_ROOT_IDS: dict[str, str] = {
    "vibelab": "vibelab.workspace",
    "settings": "settings.overview",
    "memory": "memory.overview",
    "admin": "settings.overview",
    "help": "help.overview",
}


CONFIG_HUB_GROUPS: tuple[NavGroup, ...] = (
    NavGroup(
        "persona", "config.hub_group_persona", "Personality & style", "config.hub_group_persona_desc",
        "Language, appearance, and personal interaction style.",
        ("settings.persona", "persona.appearance", "persona.language", "persona.prompts"),
        landing_item_id="settings.persona",
    ),
    NavGroup(
        "connections", "config.hub_group_connections", "Connections", "config.hub_group_connections_desc",
        "External systems, profiles, templates, and live status.",
        ("connections.overview", "connections.status", "connections.types", "connections.templates"),
        landing_item_id="connections.overview",
    ),
    NavGroup(
        "recipes_learning", "config.hub_group_recipes", "Recipes & learning", "config.hub_group_recipes_desc",
        "Create, review, and maintain reusable workflows.",
        ("recipes.overview", "recipes.mine", "recipes.start", "admin.recipes.system"),
        landing_item_id="recipes.overview",
    ),
    NavGroup(
        "knowledge_memory", "config.hub_group_memory", "Knowledge & memory", "config.hub_group_memory_desc",
        "Browse, add, import, and maintain remembered knowledge.",
        ("memory.overview", "memory.create", "memory.import", "memory.documents", "memory.auto", "memory.activity_journal", "admin.memory.maintenance"),
        landing_item_id="memory.overview",
    ),
    NavGroup(
        "ai_models", "config.hub_group_ai", "AI & models", "config.hub_group_ai_desc",
        "Model assignments, profiles, embeddings, and intelligence settings.",
        ("admin.intelligence", "admin.llm_profiles", "admin.embeddings", "admin.llm_costs"),
        landing_item_id="admin.intelligence",
    ),
    NavGroup(
        "security_access", "config.hub_group_security", "Security & access", "config.hub_group_security_desc",
        "Users, roles, guardrails, backups, and administration access.",
        ("admin.access", "admin.users", "admin.guardrails", "admin.standard_guardrails", "admin.api_access", "admin.backup", "admin.mode"),
        landing_item_id="admin.access",
    ),
    NavGroup(
        "operations", "config.hub_group_operations", "Operations", "config.hub_group_operations_desc",
        "Logs, activities, updates, and service maintenance.",
        ("admin.operations", "admin.logs", "settings.updates", "admin.activities"),
        landing_item_id="admin.operations",
    ),
    NavGroup(
        "system_development", "config.hub_group_system", "System & development", "config.hub_group_system_desc",
        "Advanced diagnostics, files, modules, and developer tools.",
        ("admin.files", "admin.error_interpreter", "admin.llm_debug", "admin.modules", "admin.ui_audit"),
    ),
    NavGroup(
        "about", "config.hub_group_about", "About", "config.hub_group_about_desc",
        "Version information and legal information.", ("help.licenses",),
    ),
)

ADMIN_GROUPS: tuple[NavGroup, ...] = ()

PATH_NODE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("/config/connections/coding-agent", "connections.coding_agent"),
    ("/config/memory", "admin.memory.maintenance"),
    ("/vibelab/projects", "vibelab.projects"),
    ("/vibelab", "vibelab.workspace"),
    ("/config/connections", "connections.types"),
    ("/config/llm/debug", "admin.llm_debug"),
    ("/diagnostics/viewport", "admin.viewport_diagnostics"),
    ("/config/llm/costs", "admin.llm_costs"),
    ("/config/llm", "admin.llm_profiles"),
    ("/config/embeddings", "admin.embeddings"),
    ("/config/users", "admin.users"),
    ("/config/security", "admin.guardrails"),
    ("/config/security/standard-guardrails", "admin.standard_guardrails"),
    ("/config/security/api", "admin.api_access"),
    ("/config/files", "admin.files"),
    ("/config/error-interpreter", "admin.error_interpreter"),
    ("/config/backup", "admin.backup"),
    ("/config/logs", "admin.logs"),
    ("/config/operations", "admin.operations"),
    ("/config/intelligence", "admin.intelligence"),
    ("/config/access", "admin.access"),
    ("/config/admin/modules", "admin.modules"),
    ("/config/admin/ui-audit", "admin.ui_audit"),
    ("/config/appearance", "persona.appearance"),
    ("/config/language", "persona.language"),
    ("/config/prompts", "persona.prompts"),
    ("/config/persona", "settings.persona"),
    ("/config", "settings.overview"),
    ("/updates", "settings.updates"),
    ("/connections/status", "connections.status"),
    ("/connections/types", "connections.types"),
    ("/connections/templates", "connections.templates"),
    ("/connections", "connections.overview"),
    ("/recipes/start", "recipes.start"),
    ("/recipes/templates", "recipes.start"),
    ("/recipes/system", "admin.recipes.system"),
    ("/recipes/mine", "recipes.mine"),
    ("/recipes", "recipes.overview"),
    ("/memories/create", "memory.create"),
    ("/memories/import", "memory.import"),
    ("/memories/documents", "memory.documents"),
    ("/memories/activity-journal", "memory.activity_journal"),
    ("/memories/maintenance", "admin.memory.maintenance"),
    ("/memories/auto-memory", "memory.auto"),
    ("/memories/config", "admin.memory.maintenance"),
    ("/memories", "memory.overview"),
    ("/activities", "admin.activities"),
    ("/licenses", "help.licenses"),
    ("/product-info", "help.product_info"),
    ("/help", "help.overview"),
)


LEGACY_NAV_IDS = {
    "config": {
        "overview": "settings.overview",
        "persona": "settings.persona",
        "prompts": "persona.prompts",
        "appearance": "persona.appearance",
        "language": "persona.language",
        "updates": "settings.updates",
        "admin": "settings.overview",
        "intelligence": "admin.intelligence",
        "access": "admin.access",
        "operations": "admin.operations",
    },
    "memory": {
        "memory": "memory.overview",
        "overview": "memory.overview",
        "import": "memory.import",
        "create": "memory.create",
        "documents": "memory.documents",
        "activity_journal": "memory.activity_journal",
        "maintenance": "admin.memory.maintenance",
    },
    "recipes": {
        "overview": "recipes.overview",
        "mine": "recipes.mine",
        "start": "recipes.start",
        "system": "admin.recipes.system",
    },
    "connections": {
        "overview": "connections.overview",
        "status": "connections.status",
        "types": "connections.types",
        "templates": "connections.templates",
    },
}


def _request_path(request: Any) -> str:
    try:
        return str(request.url.path or "/")
    except Exception:
        return "/"


def _can_see_node(request: Any, node: NavNode) -> bool:
    if node.visibility != "advanced":
        return True
    state = getattr(request, "state", None)
    return bool(getattr(state, "can_access_advanced_config", False)) and str(
        getattr(state, "auth_role", "") or ""
    ).strip().lower() == "admin"


def _visible_nav_id_or_same_href_fallback(request: Any, node_id: str) -> str:
    node = NAV_NODES.get(node_id)
    if not node or _can_see_node(request, node):
        return node_id
    for candidate_id, candidate in NAV_NODES.items():
        if candidate_id == node_id:
            continue
        if candidate.href == node.href and _can_see_node(request, candidate):
            return candidate_id
    return node_id


def _node_dict(
    request: Any,
    node: NavNode,
    *,
    active: bool,
    parent_link: bool = False,
    title_key: str = "",
    title_fallback: str = "",
) -> dict[str, Any]:
    effective_title_key = title_key or node.title_key
    effective_title_fallback = title_fallback or node.title_fallback
    return {
        "id": node.id,
        "href": _node_href(node),
        "icon": node.icon,
        "title_key": effective_title_key,
        "title_fallback": effective_title_fallback,
        "desc_key": node.desc_key,
        "desc_fallback": node.desc_fallback,
        "active": bool(active),
        "visible": _can_see_node(request, node),
        "parent_link": bool(parent_link),
    }


def _node_href(node: NavNode) -> str:
    owner = str(node.route_owner or "").strip()
    route_path = str(node.route_path or "").strip()
    if not owner:
        return node.href
    resolved = module_route_path(owner, route_path)
    if resolved is None:
        raise RuntimeError(f"{owner} route is not registered: {route_path}")
    if not node.route_query:
        return resolved
    return f"{resolved}?{'&'.join(f'{key}={value}' for key, value in node.route_query)}"


def resolve_nav_id(request: Any, nav_id: str = "", legacy_section: str = "", legacy_value: str = "") -> str:
    clean_nav_id = str(nav_id or "").strip()
    owned_nav_id = module_nav_node_id("navigation_shell", clean_nav_id, available_node_ids=tuple(NAV_NODES))
    if not owned_nav_id:
        owned_nav_id = module_nav_node_id("vibelab", clean_nav_id, available_node_ids=tuple(NAV_NODES))
    if owned_nav_id:
        return owned_nav_id
    clean_section = str(legacy_section or "").strip()
    clean_value = str(legacy_value or "").strip()
    legacy = LEGACY_NAV_IDS.get(clean_section, {}).get(clean_value, "")
    if legacy:
        return legacy
    path = _request_path(request)
    if path == "/help":
        try:
            if str(request.query_params.get("doc") or "").strip() == "qdrant":
                return "help.qdrant"
        except Exception:
            pass
        return "help.overview"
    for prefix, node_id in PATH_NODE_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return node_id
    return ""


def canonical_parent_section(request: Any, nav_id: str = "") -> str:
    """Return the single canonical section for the current registered page."""

    # The configuration hub links to Memory setup as a shortcut. Both route
    # spellings render the same Memory page and therefore share one parent.
    if _request_path(request) in {"/config/memory", "/memories/config"}:
        return "memory"
    resolved = resolve_nav_id(request, nav_id)
    if resolved:
        return CANONICAL_PARENT_SECTION_BY_NAV_ID.get(resolved, "")
    path = _request_path(request)
    if path.startswith("/product-info"):
        return "help"
    if path == "/":
        return "chat"
    if path.startswith("/chats"):
        return "chat"
    if path.startswith("/notes"):
        return "notes"
    if path.startswith("/jobs"):
        return "jobs"
    if path.startswith("/stats"):
        return "stats"
    return ""


def canonical_parent_href(request: Any, nav_id: str = "") -> str:
    """Return the registered hierarchical parent URL for a rendered page."""

    resolved = resolve_nav_id(request, nav_id)
    node = NAV_NODES.get(resolved)
    parent = NAV_NODES.get(node.parent) if node and node.parent else None
    return _node_href(parent) if parent else ""


def _ancestor_ids(node_id: str) -> set[str]:
    ancestors: set[str] = set()
    current = NAV_NODES.get(node_id)
    while current and current.parent:
        ancestors.add(current.parent)
        current = NAV_NODES.get(current.parent)
    return ancestors


def _admin_section_item_ids(current_id: str) -> tuple[str, ...]:
    return ADMIN_SECTION_ITEMS


def _admin_group_nav_id_for_current(current_id: str) -> str:
    clean_current = str(current_id or "").strip()
    if clean_current.startswith("admin.group."):
        return clean_current
    for group in ADMIN_GROUPS:
        if clean_current in group.item_ids:
            return f"admin.group.{group.id}"
    return ""


def _context_section_for(current_id: str, legacy_section: str = "") -> str:
    if current_id == "admin.memory.maintenance":
        return "memory"
    if current_id.startswith("admin."):
        return "settings"
    if current_id == "settings.persona" or current_id.startswith("persona."):
        return "settings"
    if current_id.startswith("connections."):
        return "settings"
    if current_id.startswith("recipes."):
        return "settings"
    if current_id.startswith("settings."):
        return "settings"
    if current_id.startswith("memory."):
        return "memory"
    if current_id.startswith("help."):
        return "help"
    clean_legacy = str(legacy_section or "").strip()
    if clean_legacy in SECTION_ITEMS or clean_legacy == "admin":
        return clean_legacy
    return ""


def _manifest_navigation_rows(field: str) -> list[tuple[str, dict[str, Any]]]:
    """Return module-owned UI contributions without naming domain owners here."""
    from aria.modules.registry import MODULE_MANIFESTS

    rows: list[tuple[str, dict[str, Any]]] = []
    for owner, manifest in MODULE_MANIFESTS.items():
        for raw in manifest.get(field, ()):
            if isinstance(raw, dict):
                rows.append((owner, raw))
    return rows


def _settings_group_rows(request: Any) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for owner, contribution in _manifest_navigation_rows("settings_navigation"):
        group_id = str(contribution.get("group") or "").strip()
        if not group_id:
            continue
        group = groups.setdefault(group_id, {
            "id": group_id, "order": int(contribution.get("order", 999)),
            "title_key": "", "title_fallback": group_id, "icon": "settings",
            "desc_key": f"config.group.{group_id}_desc", "desc_fallback": "Open this settings group and choose a task.",
            "landing_nav_id": "", "admin_only": False, "item_ids": [], "item_order": {}, "links": [], "owner_modules": [],
        })
        for key in ("title_key", "icon", "landing_nav_id"):
            if contribution.get(key):
                group[key] = str(contribution[key])
        if contribution.get("title_default"):
            group["title_fallback"] = str(contribution["title_default"])
        if contribution.get("desc_key"):
            group["desc_key"] = str(contribution["desc_key"])
        if contribution.get("desc_default"):
            group["desc_fallback"] = str(contribution["desc_default"])
        group["admin_only"] = bool(group["admin_only"] or contribution.get("admin_only"))
        group["owner_modules"].append(owner)
        group["item_ids"].extend(str(item) for item in contribution.get("items", ()) if str(item) in NAV_NODES)
        group["item_order"].update({str(key): int(value) for key, value in contribution.get("item_order", {}).items()})
        for link in contribution.get("links", ()):
            if isinstance(link, dict) and str(link.get("href") or "").startswith("/"):
                group["links"].append(dict(link))
    visible: list[dict[str, Any]] = []
    for group in sorted(groups.values(), key=lambda row: (row["order"], row["id"])):
        is_admin = bool(getattr(request.state, "can_access_advanced_config", False)) and str(
            getattr(request.state, "auth_role", "") or ""
        ).lower() == "admin"
        if group["admin_only"] and not is_admin:
            continue
        group["item_ids"] = sorted(
            (item for item in dict.fromkeys(group["item_ids"]) if _can_see_node(request, NAV_NODES[item])),
            key=lambda item: (group["item_order"].get(item, 999), group["item_ids"].index(item)),
        )
        group["links"] = [
            link for link in group["links"]
            if str(link.get("visibility") or "always") != "advanced" or is_admin
        ]
        landing = NAV_NODES.get(group["landing_nav_id"])
        if not landing or not _can_see_node(request, landing):
            group["landing_nav_id"] = group["item_ids"][0] if group["item_ids"] else ""
        if not group["item_ids"] and not group["links"]:
            continue
        visible.append(group)
    return visible


def _settings_group_tabs(request: Any, current_id: str) -> list[dict[str, Any]]:
    tabs: list[dict[str, Any]] = []
    for group in _settings_group_rows(request):
        landing = NAV_NODES.get(group["landing_nav_id"])
        if not landing:
            continue
        tabs.append({
            "id": f"settings.group.{group['id']}", "href": _node_href(landing), "icon": group["icon"],
            "title_key": group["title_key"], "title_fallback": group["title_fallback"],
            "desc_key": "", "desc_fallback": "", "visible": True, "parent_link": False,
            "active": current_id in group["item_ids"] or current_id == group["landing_nav_id"],
        })
    return tabs


def _help_tabs(request: Any, current_id: str) -> list[dict[str, Any]]:
    rows = sorted(_manifest_navigation_rows("help_navigation"), key=lambda pair: int(pair[1].get("order", 999)))
    return [
        _node_dict(request, NAV_NODES[str(row["nav_id"])], active=str(row["nav_id"]) == current_id)
        for _owner, row in rows if str(row.get("nav_id")) in NAV_NODES
    ]


def context_nav_items(request: Any, current_nav_id: str = "", legacy_section: str = "", legacy_value: str = "") -> list[dict[str, Any]]:
    current_id = _visible_nav_id_or_same_href_fallback(
        request,
        resolve_nav_id(request, current_nav_id, legacy_section, legacy_value),
    )
    # The mandatory page header follows the one canonical parent registered
    # for the route.  Prefix-based legacy grouping made the Coding-Agent pages
    # look like Settings even though they belong to Vibe:Lab, and made the
    # /config/memory alias disagree with its Memory parent.
    section = canonical_parent_section(request, current_id) or _context_section_for(current_id, legacy_section)
    if not section:
        return []
    return nav_section_items(request, section, current_id, "")


def context_nav_context(request: Any, current_nav_id: str = "", legacy_section: str = "", legacy_value: str = "") -> dict[str, Any]:
    current_id = _visible_nav_id_or_same_href_fallback(
        request,
        resolve_nav_id(request, current_nav_id, legacy_section, legacy_value),
    )
    section = canonical_parent_section(request, current_id) or _context_section_for(current_id, legacy_section)
    label_key, label_fallback = SECTION_NAV_LABELS.get(section, ("", "Navigation"))
    active_group = next((group for group in _settings_group_rows(request) if current_id in group["item_ids"] or current_id == group["landing_nav_id"]), None) if section == "settings" else None
    if active_group:
        active_group = dict(active_group)
        # The group's landing page is the page that lists its tasks; linking
        # that item back to itself is a dead entry (alpha1110).  It stays in
        # the list on every sibling page so the landing page remains reachable.
        landing_id = str(active_group.get("landing_nav_id") or "")
        active_group["items"] = [
            _node_dict(request, NAV_NODES[item_id], active=item_id == current_id)
            for item_id in active_group["item_ids"]
            if not (item_id == landing_id and item_id == current_id)
        ]
        # alpha1155: the task list belongs on the group's landing page only; on a task page it would repeat the
        # navigation above the content (the tab bar already leads back to the landing page).
        active_group["show_cards"] = bool(landing_id) and landing_id == current_id
    return {
        "section": section,
        "current_id": current_id,
        "aria_key": label_key,
        "aria_fallback": label_fallback,
        "items": nav_section_items(request, section, current_id, "") if section else [],
        "active_group": active_group,
    }


def page_header_context(request: Any, current_nav_id: str = "") -> dict[str, Any]:
    """Return data for the mandatory page header without allowing page markup.

    R1 used to prove only that a page inherited a page-type shell, while R18
    proved only its canonical parent.  Neither contract constrained the header
    DOM or typography, so new pages could replace the complete ``page_header``
    block.  Page-type bases now own that markup and consume this data only.
    """

    resolved = _visible_nav_id_or_same_href_fallback(
        request, resolve_nav_id(request, current_nav_id),
    )
    node = NAV_NODES.get(resolved)
    parent = NAV_NODES.get(node.parent) if node and node.parent else None
    is_vibelab_root = resolved == "vibelab.workspace"
    return {
        "id": resolved,
        "icon": node.icon if node else "settings",
        "title_key": node.title_key if node else "",
        "title_fallback": node.title_fallback if node else "",
        "purpose_key": node.desc_key if node else "",
        "purpose_fallback": node.desc_fallback if node else "",
        "parent_href": _node_href(parent) if parent else ("/" if is_vibelab_root else ""),
        "parent_title_key": parent.title_key if parent else ("base.nav_chat" if is_vibelab_root else ""),
        "parent_title_fallback": parent.title_fallback if parent else ("ARIA" if is_vibelab_root else ""),
        "tabs": context_nav_context(request, resolved),
    }


def nav_section_items(request: Any, section_id: str, current_nav_id: str = "", legacy_value: str = "") -> list[dict[str, Any]]:
    section = str(section_id or "").strip()
    current_id = resolve_nav_id(request, current_nav_id, section, legacy_value)
    if section == "settings":
        return _settings_group_tabs(request, current_id)
    if section == "help":
        return _help_tabs(request, current_id)
    current_ancestors = _ancestor_ids(current_id)
    rows: list[dict[str, Any]] = []
    item_ids = _admin_section_item_ids(current_id) if section == "admin" else SECTION_ITEMS.get(section, ())
    for item_id in item_ids:
        node = NAV_NODES.get(item_id)
        if not node or not _can_see_node(request, node):
            continue
        if section == "settings" and item_id == "admin.overview" and _request_path(request) != "/config":
            continue
        parent_link = False
        if section == "admin":
            active = item_id == current_id or item_id == _admin_group_nav_id_for_current(current_id)
        else:
            active = item_id == current_id or (item_id in current_ancestors and item_id != SECTION_ROOT_IDS.get(section, ""))
        title_key = ""
        title_fallback = ""
        rows.append(
            _node_dict(
                request,
                node,
                active=active,
                parent_link=parent_link,
                title_key=title_key,
                title_fallback=title_fallback,
            )
        )
    return rows


def admin_nav_groups(request: Any, group_filter: str = "") -> list[dict[str, Any]]:
    current_id = resolve_nav_id(request)
    current_ancestors = _ancestor_ids(current_id)
    clean_filter = str(group_filter or "").strip()
    groups: list[dict[str, Any]] = []
    for group in ADMIN_GROUPS:
        if clean_filter and group.id != clean_filter:
            continue
        items: list[dict[str, Any]] = []
        for item_id in group.item_ids:
            node = NAV_NODES[item_id]
            if not _can_see_node(request, node):
                continue
            items.append(_node_dict(request, node, active=item_id == current_id or item_id in current_ancestors))
        groups.append(
            {
                "id": group.id,
                "title_key": group.title_key,
                "title_fallback": group.title_fallback,
                "desc_key": group.desc_key,
                "desc_fallback": group.desc_fallback,
                "items": items,
            }
        )
    return groups


def settings_nav_groups(request: Any) -> list[dict[str, Any]]:
    current_id = resolve_nav_id(request)
    if not current_id:
        current_id = "settings.overview"
    current_ancestors = _ancestor_ids(current_id)
    groups: list[dict[str, Any]] = []
    child_ids_by_parent: dict[str, list[str]] = {}
    for node_id, node in NAV_NODES.items():
        if node.parent:
            child_ids_by_parent.setdefault(node.parent, []).append(node_id)
    for item_id in SECTION_ITEMS["settings"]:
        if item_id == "settings.overview":
            continue
        node = NAV_NODES[item_id]
        if not _can_see_node(request, node):
            continue
        items: list[dict[str, Any]] = []
        if item_id == "admin.overview":
            child_ids = ADMIN_SECTION_ITEMS[1:]
        else:
            child_ids = tuple(child_ids_by_parent.get(item_id, ()))
        for child_id in child_ids:
            child = NAV_NODES[child_id]
            if not _can_see_node(request, child):
                continue
            active = child_id == current_id or child_id in current_ancestors
            if item_id == "admin.overview":
                active = active or child_id == _admin_group_nav_id_for_current(current_id)
            items.append(_node_dict(request, child, active=active))
        if not items:
            items.append(_node_dict(request, node, active=item_id == current_id or item_id in current_ancestors))
        groups.append(
            {
                "id": item_id,
                "title_key": node.title_key,
                "title_fallback": node.title_fallback,
                "desc_key": node.desc_key,
                "desc_fallback": node.desc_fallback,
                "items": items,
            }
        )
    return groups


def config_hub_groups(request: Any) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    for group in _settings_group_rows(request):
        landing_node = NAV_NODES.get(group["landing_nav_id"])
        items = [_node_dict(request, NAV_NODES[item_id], active=False) for item_id in group["item_ids"]]
        is_admin = bool(getattr(request.state, "can_access_advanced_config", False)) and str(getattr(request.state, "auth_role", "") or "").lower() == "admin"
        for link in group["links"]:
            if str(link.get("visibility") or "always") == "advanced" and not is_admin:
                continue
            items.append({
                "id": str(link.get("id") or ""), "href": str(link["href"]),
                "icon": str(link.get("icon") or "settings"),
                "title_key": str(link.get("title_key") or ""),
                "title_fallback": str(link.get("title_default") or link.get("id") or ""),
                "desc_key": str(link.get("desc_key") or ""),
                "desc_fallback": str(link.get("desc_default") or ""),
                "active": False, "visible": True, "parent_link": False,
            })
        groups.append(
            {
                "id": group["id"],
                "title_key": group["title_key"],
                "title_fallback": group["title_fallback"],
                "desc_key": group.get("desc_key", ""),
                "desc_fallback": group.get("desc_fallback", ""),
                "landing_href": _node_href(landing_node) if landing_node else "",
                "items": items,
                "owner_modules": tuple(group["owner_modules"]),
            }
        )
    return groups
