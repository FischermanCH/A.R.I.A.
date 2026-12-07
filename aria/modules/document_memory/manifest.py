"""Declarative metadata for document-memory persistence boundaries."""

from __future__ import annotations

from typing import Any


MODULE_MANIFEST: dict[str, Any] = {
    "id": "document_memory",
    "name": "Document Memory",
    "parent": "documents",
    "status": "import_boundary_active",
    "lifecycle": "bootstrap_static",
    "risk": "high",
    "description": "Owns document ingestion, meta-catalog projection and the transactional, user-scoped document lifecycle manifest and deletion authority.",
    "python": [
        "aria/modules/document_memory/meta_catalog.py",
        "aria/modules/document_memory/helpers.py",
        "aria/modules/document_memory/service.py",
        "aria/modules/document_memory/lifecycle.py",
        "aria/modules/document_memory/native_tools.py",
    ],
    "tests": [
        "tests/test_document_ingest.py",
        "tests/test_memory.py",
        "tests/test_document_ingest_memory_import_boundary.py",
        "tests/test_alpha1008_document_lifecycle.py",
        "tests/test_alpha1009_document_sources_backup_reindex.py",
        "tests/test_module_registry.py",
    ],
    "depends_on": [
        "document_ingest",
        "memory",
        "skill_contracts",
    ],
    "external_boundaries": [],
    "integration_points": ["aria/modules/document_memory/native_tools.py::native_tool_contributions"],
    "explicitly_excluded": [
        "memory_recall_behavior",
        "provider_calls_outside_explicit_document_ingest",
        "runtime_routing_authority",
    ],
    "acceptance": ".codex/aria_acceptance/documents-page-sources-backup-reindex-alpha1009-review-build.json",
    "build_allowed": False,
    "runtime_access_allowed": False,
    "notes": [
        "Implementations are canonical in this module; aria.core paths are identity-preserving aliases.",
        "The SQLite manifest is lifecycle inventory only; Qdrant MetaCatalog remains the sole runtime routing authority.",
    ],
}
