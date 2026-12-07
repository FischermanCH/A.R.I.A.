from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PointIdsList,
    PointStruct,
    VectorParams,
)

from aria.modules.configuration_foundations.config import EmbeddingsConfig, MemoryConfig
from aria.modules.document_memory.meta_catalog import DOC_META_PREFIX, DocumentMetaCatalogStore, document_meta_collection_for_user
from aria.modules.document_memory.helpers import document_collection_user_slug
from aria.modules.document_memory.helpers import document_payload_id
from aria.modules.document_memory.helpers import document_payload_name
from aria.modules.document_memory.helpers import is_document_collection_name
from aria.modules.document_memory.helpers import is_document_guide_collection_name
from aria.modules.document_memory.helpers import is_document_meta_collection_name
from aria.modules.document_memory.helpers import is_explicit_document_payload
from aria.modules.document_memory.helpers import is_document_payload
from aria.modules.document_memory.helpers import payload_user_matches
from aria.modules.document_memory.helpers import slug_user_id
from aria.modules.document_ingest.ingest import PreparedDocument
from aria.modules.document_memory.service import DocumentMemoryService
from aria.modules.document_memory.lifecycle import DocumentLifecycleService
from aria.modules.model_gateway_clients.embedding import EmbeddingClient
from aria.modules.platform_primitives.i18n import I18NStore
from aria.modules.memory.admin_query import MemoryAdminQueryService
from aria.modules.memory.recall_sources import build_recall_source_entries
from aria.modules.memory.recall_sources import format_recall_source_detail
from aria.modules.memory.recall_sources import recall_source_priority
from aria.modules.qdrant_gateway.client import create_async_qdrant_client
from aria.modules.system_diagnostics.qdrant_collection_classifier import is_notes_qdrant_collection
from aria.modules.model_usage_observability.usage_meter import UsageMeter
from aria.modules.skill_contracts.contracts import BaseSkill, SkillResult

_MEMORY_SKILL_I18N = I18NStore(Path(__file__).resolve().parents[2] / "i18n")


def _memory_skill_text(key: str, default: str = "", **values: object) -> str:
    template = _MEMORY_SKILL_I18N.t("de", f"memory_skill.{key}", default or key)
    if not values:
        return template
    try:
        return template.format(**values)
    except Exception:
        return template


def _is_retired_learning_collection_name(collection_name: str) -> bool:
    name = str(collection_name or "").strip()
    return name.startswith("aria_learning_")


class MemorySkill(BaseSkill):
    name = "memory"
    description = "Stores and recalls user-specific facts."
    max_context_chars = 1500
    CONTEXT_MEM_PREFIX = "aria_context-mem"
    DOCUMENT_GUIDE_PREFIX = "aria_doc_guides"
    ROLLUP_LEVEL_WEEK = "week"
    ROLLUP_LEVEL_MONTH = "month"

    def __init__(
        self,
        memory: MemoryConfig,
        embeddings: EmbeddingsConfig,
        embedding_client: EmbeddingClient | None = None,
        usage_meter: UsageMeter | None = None,
    ):
        self.memory = memory
        self.embeddings = embeddings
        self.timeout_seconds = embeddings.timeout_seconds
        self.embedding_client = embedding_client or EmbeddingClient(embeddings, usage_meter=usage_meter)
        self.qdrant = create_async_qdrant_client(
            url=memory.qdrant_url,
            api_key=(memory.qdrant_api_key or None),
            timeout=self.timeout_seconds,
        )
        self._collection_ready = False
        self._collection_cache: dict[tuple[str, int], str] = {}
        self._project_root = Path(__file__).resolve().parents[3]
        self._document_inventory_fallback_cache: dict[
            tuple[str, str], tuple[dict[str, Any], ...]
        ] = {}
        self._document_lifecycle: DocumentLifecycleService | None = None
        self.last_cleanup_status: dict[str, Any] = {
            "scope": "",
            "user_id": "",
            "removed_count": 0,
            "removed_collections": [],
            "timestamp": "",
        }

    def _set_last_cleanup_status(self, scope: str, user_id: str, removed: list[str]) -> None:
        self.last_cleanup_status = {
            "scope": str(scope or "").strip(),
            "user_id": str(user_id or "").strip(),
            "removed_count": len(removed),
            "removed_collections": list(removed),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    def _resolve_embedding_model(self) -> str:
        model = self.embeddings.model.strip()
        if not model:
            return model
        # LiteLLM aembedding requires provider prefix for many gateways.
        # Keep ollama* models untouched, and auto-prefix bare names as openai/.
        if "/" not in model and not model.lower().startswith("ollama"):
            return f"openai/{model}"
        return model

    def _active_embedding_fingerprint(self) -> str:
        return str(self.embedding_client.fingerprint()).strip()

    def _memory_embedding_fingerprint(self) -> str:
        return str(getattr(self.memory, "embedding_fingerprint", "") or "").strip()

    def _payload_embedding_compatible(self, payload: dict[str, Any] | None) -> bool:
        data = payload or {}
        payload_fingerprint = str(data.get("embedding_fingerprint", "")).strip()
        active_fingerprint = self._active_embedding_fingerprint()
        if payload_fingerprint:
            return payload_fingerprint == active_fingerprint
        legacy_fingerprint = self._memory_embedding_fingerprint()
        if not legacy_fingerprint:
            return True
        return legacy_fingerprint == active_fingerprint

    @staticmethod
    def _extract_usage(response: Any) -> dict[str, int]:
        usage = getattr(response, "usage", None)
        if usage is None:
            return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        return {
            "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
            "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
            "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
        }

    @staticmethod
    def _clean_fact_text(text: str) -> str:
        return str(text or "").strip()

    @staticmethod
    def _slug_user_id(user_id: str) -> str:
        return slug_user_id(user_id)

    def _user_filter(self, user_id: str) -> Filter:
        normalized = str(user_id or "").strip() or "web"
        return Filter(must=[FieldCondition(key="user_id", match=MatchValue(value=normalized))])

    def _payload_user_matches(self, payload_user_id: Any, requested_user_id: str) -> bool:
        return payload_user_matches(payload_user_id, requested_user_id)

    def _document_payload_visible_to_user(
        self, payload: Mapping[str, Any], *, user_id: str, collection: str,
    ) -> bool:
        """Stored ownership wins; the collection slug is legacy-only authority."""

        stored_owner = str(payload.get("user_id", "") or "").strip()
        if stored_owner:
            return self._payload_user_matches(stored_owner, user_id)
        collection_owner = self._document_collection_user_slug(collection, "aria_docs")
        return bool(collection_owner and collection_owner == self._slug_user_id(user_id))

    def _invalidate_document_inventory_cache(self) -> None:
        self._document_inventory_fallback_cache.clear()

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None

    @staticmethod
    def _type_label(memory_type: str) -> str:
        mapping = {
            "fact": "FAKT",
            "preference": "PRAEFERENZ",
            "knowledge": "WISSEN",
            "reflection": "LERNEN",
            "learning_event": "LERN-EVENT",
            "learning_candidate": "LERN-KANDIDAT",
            "learning_active_hint": "AKTIVER LERN-HINWEIS",
            "learning_eval": "LERN-EVAL",
            "document": "DOKUMENT",
            "notes": "NOTIZEN",
            "session": "KONTEXT",
        }
        return mapping.get(memory_type, "MEMORY")

    @staticmethod
    def _document_payload_name(payload: dict[str, Any] | None) -> str:
        return document_payload_name(payload)

    @staticmethod
    def _document_payload_id(payload: dict[str, Any] | None) -> str:
        return document_payload_id(payload)

    @staticmethod
    def _document_collection_user_slug(collection: str, prefix: str) -> str:
        return document_collection_user_slug(collection, prefix)

    @staticmethod
    def _is_document_payload(payload: dict[str, Any] | None) -> bool:
        return is_document_payload(payload)

    @staticmethod
    def _is_document_collection_name(collection: str) -> bool:
        return is_document_collection_name(collection)

    @classmethod
    def _is_document_guide_collection_name(cls, collection: str) -> bool:
        return is_document_guide_collection_name(collection, cls.DOCUMENT_GUIDE_PREFIX)

    @staticmethod
    def _is_document_meta_collection_name(collection: str) -> bool:
        return is_document_meta_collection_name(collection)

    def _document_guide_collection_for_user(self, user_id: str) -> str:
        return f"{self.DOCUMENT_GUIDE_PREFIX}_{self._slug_user_id(user_id)}"

    def _context_collection_for_user(self, user_id: str) -> str:
        return f"{self.CONTEXT_MEM_PREFIX}_{self._slug_user_id(user_id)}"

    def _is_rollup_payload(self, payload: dict[str, Any] | None) -> bool:
        data = payload or {}
        return (
            str(data.get("source", "")).strip().lower() == "compression"
            and str(data.get("rollup_level", "")).strip().lower() in {self.ROLLUP_LEVEL_WEEK, self.ROLLUP_LEVEL_MONTH}
        )

    def _display_memory_type(self, collection: str, payload: dict[str, Any] | None) -> str:
        if self._is_document_payload(payload) or self._is_document_collection_name(collection):
            return "document"
        if is_notes_qdrant_collection(collection):
            return "notes"
        return self._normalize_memory_type(collection, (payload or {}).get("type"))

    def _combined_score(
        self,
        base_score: float,
        memory_type: str,
        payload: dict[str, Any],
    ) -> float:
        cfg = self.memory.collections
        type_cfg = {
            "fact": cfg.facts,
            "preference": cfg.preferences,
            "knowledge": cfg.knowledge,
            "reflection": cfg.knowledge,
            "document": cfg.knowledge,
            "session": cfg.sessions,
        }.get(memory_type, cfg.sessions)
        weight = float(type_cfg.weight)

        if memory_type == "session" and bool(type_cfg.time_decay):
            created = self._parse_timestamp(payload.get("created_at")) or self._parse_timestamp(payload.get("timestamp"))
            if created:
                age_days = max(0.0, (datetime.now(timezone.utc) - created.astimezone(timezone.utc)).total_seconds() / 86400.0)
                time_decay = max(0.3, 1.0 - (age_days / 30.0) * 0.7)
                weight *= time_decay

        return max(0.0, float(base_score)) * weight

    @staticmethod
    def _friendly_memory_error(exc: Exception) -> str:
        text = str(exc).lower()
        if any(token in text for token in ("connection refused", "failed to connect", "timeout", "temporarily unavailable")):
            return "memory_unavailable"
        if any(token in text for token in ("embedding", "invalid model", "api key", "authentication")):
            return "embedding_failed"
        return "memory_error"

    async def _list_collection_names(self) -> list[str]:
        try:
            resp = await self.qdrant.get_collections()
            names = [str(getattr(item, "name", "")).strip() for item in getattr(resp, "collections", [])]
            return sorted(set(name for name in names if name))
        except Exception:
            return []

    @staticmethod
    def _normalize_memory_type(collection: str, payload_type: str | None) -> str:
        raw = str(payload_type or "").strip().lower()
        if raw in {"fact", "preference", "knowledge", "session", "learning_event", "learning_candidate", "learning_active_hint", "learning_eval", "notes"}:
            return raw
        if raw in {"reflection", "learning"}:
            return "reflection"
        name = str(collection or "").lower()
        if "learning_evals" in name:
            return "learning_eval"
        if "learning_candidates" in name:
            return "learning_candidate"
        if "learning_active_hints" in name:
            return "learning_active_hint"
        if "learning_events" in name:
            return "learning_event"
        if "learning" in name:
            return "reflection"
        if "session" in name:
            return "session"
        if "preference" in name:
            return "preference"
        if "knowledge" in name:
            return "knowledge"
        if "context-mem" in name:
            return "knowledge"
        if "aria_notes" in name:
            return "notes"
        return "fact"

    @staticmethod
    def _personal_claim_is_runtime_active(payload: dict[str, Any]) -> bool:
        from aria.modules.memory.personal import personal_claim_payload_is_runtime_active

        return personal_claim_payload_is_runtime_active(payload)

    async def _build_recall_targets(
        self,
        user_id: str,
        base_collection: str | None = None,
        *,
        include_learning_audit: bool = False,
    ) -> list[dict[str, Any]]:
        slug = self._slug_user_id(user_id)
        cfg = self.memory.collections

        facts_collection = f"{cfg.facts.prefix}_{slug}"
        preference_collection = f"{cfg.preferences.prefix}_{slug}"
        knowledge_collection = f"{cfg.knowledge.prefix}_{slug}"
        context_mem_collection = f"{self.CONTEXT_MEM_PREFIX}_{slug}"
        session_prefix = f"{cfg.sessions.prefix}_{slug}_"
        legacy_collection = f"{self.memory.collection}_{slug}"

        known_names = await self._list_collection_names()
        session_collections = [name for name in known_names if name.startswith(session_prefix)]
        context_mem_collections = [context_mem_collection]
        context_dimension_prefix = f"{context_mem_collection}_dim_"
        context_mem_collections.extend(
            name
            for name in known_names
            if name.startswith(context_dimension_prefix)
        )

        targets: list[dict[str, Any]] = [
            {
                "type": "fact",
                "label": self._type_label("fact"),
                "collection": facts_collection,
                "top_k": int(cfg.facts.top_k),
            },
            {
                "type": "preference",
                "label": self._type_label("preference"),
                "collection": preference_collection,
                "top_k": int(cfg.preferences.top_k),
            },
            {
                "type": "knowledge",
                "label": self._type_label("knowledge"),
                "collection": knowledge_collection,
                "top_k": int(cfg.knowledge.top_k),
            },
            {
                "type": "fact",
                "label": self._type_label("fact"),
                "collection": legacy_collection,
                "top_k": int(cfg.facts.top_k),
            },
        ]
        for context_collection in context_mem_collections:
            targets.append(
                {
                    "type": "knowledge",
                    "label": self._type_label("knowledge"),
                    "collection": context_collection,
                    "top_k": int(cfg.knowledge.top_k),
                }
            )
        _ = include_learning_audit

        for session_collection in session_collections:
            targets.append(
                {
                    "type": "session",
                    "label": self._type_label("session"),
                    "collection": session_collection,
                    "top_k": int(cfg.sessions.top_k),
                }
            )

        if base_collection and not _is_retired_learning_collection_name(base_collection):
            targets.append(
                {
                    "type": "fact",
                    "label": self._type_label("fact"),
                    "collection": base_collection,
                    "top_k": int(cfg.facts.top_k),
                }
            )

        unique: dict[tuple[str, str], dict[str, Any]] = {}
        for target in targets:
            key = (target["type"], target["collection"])
            if key not in unique:
                unique[key] = target

        return list(unique.values())

    async def _build_document_targets(self, user_id: str) -> list[dict[str, Any]]:
        _ = user_id
        names = await self._list_collection_names()
        targets: list[dict[str, Any]] = []
        for collection in names:
            if not self._is_document_collection_name(collection):
                continue
            targets.append(
                {
                    "type": "document",
                    "label": self._type_label("document"),
                    "collection": collection,
                    "top_k": int(self.memory.collections.knowledge.top_k),
                }
            )
        return targets

    @staticmethod
    def _build_document_guide_text(document: PreparedDocument, *, target_collection: str) -> str:
        return DocumentMemoryService.build_document_guide_text(document, target_collection=target_collection)

    async def _build_document_guide_point(
        self,
        *,
        user_id: str,
        document: PreparedDocument,
        target_collection: str,
    ) -> tuple[str, PointStruct, dict[str, int]]:
        return await DocumentMemoryService(self).build_document_guide_point(
            user_id=user_id,
            document=document,
            target_collection=target_collection,
        )

    async def _delete_document_guide_entries(
        self,
        *,
        user_id: str,
        target_collection: str,
        document_id: str = "",
        document_name: str = "",
    ) -> int:
        return await DocumentMemoryService(self).delete_document_guide_entries(
            user_id=user_id,
            target_collection=target_collection,
            document_id=document_id,
            document_name=document_name,
        )

    async def _query_document_guides(
        self,
        *,
        vector: list[float],
        query: str,
        user_id: str,
        max_hits: int,
    ) -> list[dict[str, Any]]:
        return await DocumentMemoryService(self).query_document_guides(
            vector=vector,
            query=query,
            user_id=user_id,
            max_hits=max_hits,
        )

    def _build_document_targets_from_guides(self, guide_hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return DocumentMemoryService.build_document_targets_from_guides(
            guide_hits,
            label=self._type_label("document"),
            top_k=int(self.memory.collections.knowledge.top_k),
        )

    def _build_document_targets_from_explicit_scope(
        self,
        *,
        document_ids: list[str] | tuple[str, ...] | None,
        document_names: list[str] | tuple[str, ...] | None,
        target_collections: list[str] | tuple[str, ...] | None,
    ) -> list[dict[str, Any]]:
        ids = [str(item or "").strip() for item in list(document_ids or []) if str(item or "").strip()]
        names = [str(item or "").strip() for item in list(document_names or []) if str(item or "").strip()]
        collections = [
            str(item or "").strip()
            for item in list(target_collections or [])
            if str(item or "").strip()
        ]
        if len(collections) != 1 or not (ids or names):
            return []
        targets: list[dict[str, Any]] = []
        for index in range(max(len(ids), len(names))):
            targets.append(
                {
                    "type": "document",
                    "label": self._type_label("document"),
                    "collection": collections[0],
                    "top_k": int(self.memory.collections.knowledge.top_k),
                    "document_id": ids[index] if index < len(ids) else "",
                    "document_name": names[index] if index < len(names) else "",
                    "guide_score": 1.0,
                }
            )
        return targets

    async def _build_broad_document_targets(
        self,
        *,
        user_id: str,
        allowed_collections: set[str],
    ) -> list[dict[str, Any]]:
        guides = await self._document_guide_payloads(user_id=user_id)
        if allowed_collections:
            collections = sorted(allowed_collections)
        else:
            collections = [
                str(guide.get("target_collection", "") or "").strip()
                for guide in guides
                if str(guide.get("target_collection", "") or "").strip()
            ]
        owners_by_collection = {
            str(guide.get("target_collection", "") or "").strip():
            str(guide.get("user_id", "") or "").strip()
            for guide in guides
            if str(guide.get("target_collection", "") or "").strip()
        }
        return [
            {
                "type": "document",
                "label": self._type_label("document"),
                "collection": collection,
                "top_k": int(self.memory.collections.knowledge.top_k),
                "owner_user_id": owners_by_collection.get(collection, ""),
            }
            for collection in dict.fromkeys(collections)
        ]

    async def _document_guide_payloads(self, *, user_id: str) -> list[dict[str, Any]]:
        guide_collection = self._document_guide_collection_for_user(user_id)
        requested_slug = self._slug_user_id(user_id)
        active_targets: set[str] = set()
        try:
            lifecycle = self.document_lifecycle_service()
            active_targets = {
                str(collection)
                for row in lifecycle.store.list_documents(user_id)
                for collection in row.get("physical_collections") or []
                if str(collection).strip()
            }
        except Exception:
            active_targets = set()
        try:
            rows: list[dict[str, Any]] = []
            collection_names = [
                name for name in await self._list_collection_names()
                if name == guide_collection or name.startswith(f"{guide_collection}_dim_")
            ]
            for physical_guide_collection in collection_names:
                offset = None
                while True:
                    points, next_offset = await self.qdrant.scroll(
                        collection_name=physical_guide_collection,
                        scroll_filter=None,
                        limit=200,
                        offset=offset,
                        with_payload=True,
                        with_vectors=False,
                    )
                    for point in points or []:
                        payload = dict(getattr(point, "payload", {}) or {})
                        if str(payload.get("source", "")).strip() != "rag_document_guide":
                            continue
                        if _is_retired_learning_collection_name(
                            str(payload.get("target_collection", "") or "")
                        ):
                            continue
                        payload_user = str(payload.get("user_id", "") or "").strip()
                        if payload_user and not self._payload_user_matches(payload_user, requested_slug):
                            continue
                        if active_targets and str(payload.get("target_collection", "") or "").strip() not in active_targets:
                            continue
                        rows.append(payload)
                    if next_offset is None:
                        break
                    offset = next_offset
            return rows
        except Exception:
            return []

    async def _document_meta_payloads(self, *, user_id: str) -> list[dict[str, Any]]:
        """Read the active per-user document MetaCatalog without touching chunks."""

        base_collection = document_meta_collection_for_user(user_id)
        collection = base_collection
        try:
            dimensions = {
                int(row.get("embedding_dimension") or 0)
                for row in self.document_lifecycle_service().store.list_documents(user_id)
                if int(row.get("embedding_dimension") or 0) > 0
            }
            if len(dimensions) == 1:
                target_dimension = next(iter(dimensions))
                base_dimension = await self._get_collection_vector_size(base_collection)
                dimension_collection = f"{base_collection}_dim_{target_dimension}"
                names = await self._list_collection_names()
                if dimension_collection in names and base_dimension != target_dimension:
                    collection = dimension_collection
        except Exception:
            collection = base_collection
        try:
            if not await self.qdrant.collection_exists(collection_name=collection):
                return []
            points: list[Any] = []
            offset = None
            while len(points) < 401:
                batch, next_offset = await self.qdrant.scroll(
                    collection_name=collection, scroll_filter=None, limit=200,
                    offset=offset, with_payload=True, with_vectors=False,
                )
                points.extend(batch or [])
                if next_offset is None:
                    break
                offset = next_offset
            manifest = next((
                dict(getattr(point, "payload", {}) or {})
                for point in points
                if str(dict(getattr(point, "payload", {}) or {}).get("kind", "")) == "catalog_manifest"
            ), {})
            active_build_id = str(manifest.get("active_build_id", "") or "").strip()
            rows: list[dict[str, Any]] = []
            for point in points:
                payload = dict(getattr(point, "payload", {}) or {})
                if str(payload.get("kind", "") or "") != "document_meta":
                    continue
                if active_build_id and str(payload.get("catalog_build_id", "") or "") != active_build_id:
                    continue
                owner = str(payload.get("user_id", "") or "").strip()
                if owner and not self._payload_user_matches(owner, user_id):
                    continue
                rows.append({
                    **payload,
                    "source": "document_meta_catalog",
                    "guide_summary": str(payload.get("description", "") or ""),
                    "guide_keywords": list(payload.get("knows", ()) or ()),
                })
                if len(rows) >= 200:
                    break
            return rows
        except Exception:
            return []

    async def _document_chunk_catalog_payloads(
        self, *, user_id: str, collections: Sequence[str] | None = None,
        max_documents: int = 200, max_points: int = 4_000,
    ) -> list[dict[str, Any]]:
        clean_user = str(user_id or "").strip()
        names = list(collections) if collections is not None else await self._list_collection_names()
        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        inspected_points = 0
        for collection in names:
            if (
                self._is_document_guide_collection_name(collection)
                or self._is_document_meta_collection_name(collection)
                or _is_retired_learning_collection_name(collection)
            ):
                continue
            is_document_collection = self._is_document_collection_name(collection)
            try:
                exists = await self.qdrant.collection_exists(collection_name=collection)
                if not exists:
                    continue
                offset = None
                while True:
                    points, next_offset = await self.qdrant.scroll(
                        collection_name=collection,
                        scroll_filter=None if is_document_collection else self._user_filter(clean_user),
                        limit=200,
                        offset=offset,
                        with_payload=True,
                        with_vectors=False,
                    )
                    for point in points or []:
                        inspected_points += 1
                        if inspected_points > max_points:
                            break
                        payload = dict(getattr(point, "payload", {}) or {})
                        if str(payload.get("source", "")).strip() == "rag_document_guide":
                            continue
                        if not self._is_document_payload(payload):
                            continue
                        if not is_document_collection and not is_explicit_document_payload(payload):
                            continue
                        if not self._document_payload_visible_to_user(
                            payload, user_id=clean_user, collection=collection,
                        ):
                            continue
                        document_id = self._document_payload_id(payload)
                        document_name = self._document_payload_name(payload)
                        if not document_id and not document_name:
                            document_id = f"{collection}:legacy-document"
                            document_name = collection
                        key = (collection, document_id or document_name)
                        if key not in grouped and len(grouped) >= max_documents:
                            continue
                        row = grouped.setdefault(
                            key,
                            {
                                "source": "rag_document_chunk_catalog",
                                "user_id": str(payload.get("user_id", "") or "").strip(),
                                "document_id": document_id,
                                "document_name": document_name,
                                "target_collection": collection,
                                "mime_type": str(payload.get("mime_type", "") or "").strip(),
                                "source_type": str(payload.get("source_type", "") or "document").strip(),
                                "texts": [],
                            },
                        )
                        if document_id and not str(row.get("document_id", "")).strip():
                            row["document_id"] = document_id
                        if document_name and not str(row.get("document_name", "")).strip():
                            row["document_name"] = document_name
                        text = self._clean_fact_text(str(payload.get("text", "") or "").strip())
                        if text and len(row["texts"]) < 6:
                            row["texts"].append(text[:360])
                    if next_offset is None or inspected_points >= max_points or len(grouped) >= max_documents:
                        break
                    offset = next_offset
            except Exception:
                continue
            if inspected_points >= max_points or len(grouped) >= max_documents:
                break
        rows: list[dict[str, Any]] = []
        for row in grouped.values():
            snippets = [str(item).strip() for item in row.pop("texts", []) if str(item).strip()]
            name = str(row.get("document_name", "") or "").strip()
            row["guide_summary"] = " ".join(snippets)[:900]
            row["guide_keywords"] = []
            row["text"] = "\n".join(
                part
                for part in (
                    f"Document: {name}" if name else "",
                    f"Collection: {row.get('target_collection', '')}",
                    f"Excerpt: {row['guide_summary']}" if row["guide_summary"] else "",
                )
                if part
            )
            rows.append(row)
        return rows

    async def _document_catalog_payloads_with_source(
        self, *, user_id: str, include_meta: bool = True,
    ) -> tuple[list[dict[str, Any]], str]:
        guides = await self._document_guide_payloads(user_id=user_id)
        meta_rows = await self._document_meta_payloads(user_id=user_id) if include_meta else []
        guide_collections = {
            str(row.get("target_collection", "") or "").strip()
            for row in (*guides, *meta_rows)
            if str(row.get("target_collection", "") or "").strip()
        }
        names = await self._list_collection_names()
        uncovered = [
            name for name in names
            if self._is_document_collection_name(name)
            and not self._is_document_guide_collection_name(name)
            and not self._is_document_meta_collection_name(name)
            and name not in guide_collections
        ]
        chunks: list[dict[str, Any]] = []
        fallback_used = False
        user_slug = self._slug_user_id(user_id)
        if uncovered:
            cache_key = (user_slug, "__legacy_index__")
            cached = self._document_inventory_fallback_cache.get(cache_key)
            fallback_used = True
            if cached is None:
                scanned = await self._document_chunk_catalog_payloads(
                    user_id=user_id,
                    collections=uncovered,
                    max_documents=200,
                    max_points=4_000,
                )
                cached = tuple(dict(row) for row in scanned)
                self._document_inventory_fallback_cache[cache_key] = cached
            chunks.extend(dict(row) for row in cached)
        by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for row in chunks:
            key = (str(row.get("target_collection", "") or ""), str(row.get("document_id", "") or row.get("document_name", "") or ""))
            if key[0] and key[1]:
                by_key[key] = row
        for row in meta_rows:
            key = (str(row.get("target_collection", "") or ""), str(row.get("document_id", "") or row.get("document_name", "") or ""))
            if key[0] and key[1]:
                by_key[key] = row
        for row in guides:
            key = (str(row.get("target_collection", "") or ""), str(row.get("document_id", "") or row.get("document_name", "") or ""))
            if key[0] and key[1]:
                by_key[key] = row
        return list(by_key.values()), ("fallback" if fallback_used else "catalog")

    async def _document_catalog_payloads(self, *, user_id: str) -> list[dict[str, Any]]:
        rows, _source = await self._document_catalog_payloads_with_source(
            user_id=user_id, include_meta=False,
        )
        return rows

    async def _recall_document_inventory(
        self,
        *,
        user_id: str,
        document_ids: list[str] | tuple[str, ...] | None = None,
        document_names: list[str] | tuple[str, ...] | None = None,
        target_collections: list[str] | tuple[str, ...] | None = None,
        limit: int = 12,
    ) -> SkillResult:
        requested_ids = {str(item or "").strip() for item in list(document_ids or []) if str(item or "").strip()}
        requested_names = {str(item or "").strip().lower() for item in list(document_names or []) if str(item or "").strip()}
        requested_collections = {str(item or "").strip() for item in list(target_collections or []) if str(item or "").strip()}
        started_at = time.perf_counter()
        rows, inventory_source = await self._document_catalog_payloads_with_source(user_id=user_id)
        selected_rows: list[dict[str, Any]] = []
        for row in rows:
            document_id = str(row.get("document_id", "") or "").strip()
            document_name = str(row.get("document_name", "") or "").strip()
            collection = str(row.get("target_collection", "") or "").strip()
            if requested_ids and document_id not in requested_ids:
                continue
            if not requested_ids and requested_names and document_name.lower() not in requested_names:
                continue
            if not requested_ids and not requested_names and requested_collections and collection not in requested_collections:
                continue
            selected_rows.append(row)

        selected_rows.sort(
            key=lambda row: (
                str(row.get("target_collection", "") or ""),
                str(row.get("document_name", "") or "").lower(),
                str(row.get("document_id", "") or ""),
            )
        )
        selected_total = len(selected_rows)
        selected_rows = selected_rows[: min(200, max(1, int(limit or 12)))]
        inventory_ms = max(0, int((time.perf_counter() - started_at) * 1000))
        if not selected_rows:
            return SkillResult(
                skill_name=self.name,
                content="Keine passenden Dokumente gefunden.",
                success=True,
                metadata={
                    "document_inventory": True,
                    "sources": [],
                    "detail_lines": [
                        "Routing Debug: document_inventory "
                        f"selected=0 reason=no_matching_document_metadata ms={inventory_ms} "
                        f"source={inventory_source}"
                    ],
                },
            )

        lines: list[str] = []
        sources: list[dict[str, Any]] = []
        for row in selected_rows:
            document_id = str(row.get("document_id", "") or "").strip()
            document_name = str(row.get("document_name", "") or "").strip()
            collection = str(row.get("target_collection", "") or "").strip()
            source_type = str(row.get("source_type", "") or "document").strip()
            parts = [f"Collection: {collection}" if collection else "", f"Document-ID: {document_id}" if document_id else ""]
            lines.append(f"- [Dokument: {document_name or document_id or collection}] {' · '.join(part for part in parts if part)}")
            sources.append(
                {
                    "type": "document",
                    "source_type": source_type,
                    "document_id": document_id,
                    "document_name": document_name,
                    "collection": collection,
                    "detail": f"Quelle: {document_name or document_id or collection} · {collection}".strip(),
                }
            )

        content = "\n".join(lines)
        truncation_notice = (
            f"[truncated: showing {len(selected_rows)} of {selected_total} documents]"
            if selected_total > len(selected_rows) else ""
        )
        truncated, saved = self.truncate(content)
        if truncation_notice:
            truncated = f"{truncated}\n{truncation_notice}"
        collections = sorted({str(row.get("target_collection", "") or "") for row in selected_rows if str(row.get("target_collection", "") or "")})
        metadata: dict[str, Any] = {
            "document_inventory": True,
            "sources": sources,
            "detail_lines": [
                "Routing Debug: document_inventory "
                f"selected={len(selected_rows)} collections={','.join(collections[:8]) or '-'} "
                f"requested_ids={len(requested_ids)} ms={inventory_ms} source={inventory_source}",
                *[str(entry.get("detail", "")).strip() for entry in sources if str(entry.get("detail", "")).strip()],
            ],
        }
        return SkillResult(skill_name=self.name, content=truncated, success=True, tokens_saved=saved, metadata=metadata)

    async def rebuild_document_meta_catalog(
        self,
        *,
        user_id: str,
        embedding_client: Any | None = None,
        guides: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self._invalidate_document_inventory_cache()
        guide_rows = (
            [dict(row) for row in guides]
            if guides is not None
            else await self._document_catalog_payloads(user_id=user_id)
        )

        class _SkillEmbeddingAdapter:
            def __init__(self, skill: MemorySkill) -> None:
                self.skill = skill

            async def embed(self, inputs: list[str], **kwargs: Any) -> Any:
                usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
                vectors: list[list[float]] = []
                operation = str(kwargs.get("operation", "doc_meta_catalog") or "doc_meta_catalog")
                source = str(kwargs.get("source", "doc_meta_catalog") or "doc_meta_catalog")
                adapter_user_id = str(kwargs.get("user_id", "") or "")
                for text in inputs:
                    vector, usage = await self.skill._embed(
                        str(text or ""),
                        source=source,
                        operation=operation,
                        user_id=adapter_user_id,
                    )
                    vectors.append(vector)
                    for key in usage_total:
                        usage_total[key] += int(usage.get(key, 0) or 0)
                return type(
                    "EmbeddingResponse",
                    (),
                    {
                        "vectors": vectors,
                        "usage": usage_total,
                        "model": self.skill._resolve_embedding_model(),
                    },
                )()

        store = DocumentMetaCatalogStore(
            qdrant=self.qdrant,
            embedding_client=embedding_client or _SkillEmbeddingAdapter(self),
            collection_name=document_meta_collection_for_user(user_id),
        )
        return await store.rebuild_from_guides(user_id=user_id, guides=guide_rows)

    async def rebuild_document_meta_catalogs_for_known_users(self) -> dict[str, Any]:
        users = await self._discover_users_from_collections()
        rebuilt: list[dict[str, Any]] = []
        for user_id in users:
            guides = await self._document_catalog_payloads(user_id=user_id)
            if not guides:
                continue
            try:
                result = await self.rebuild_document_meta_catalog(user_id=user_id)
            except Exception as exc:
                result = {"user_id": user_id, "status": "error", "error": str(exc)}
            else:
                result = {"user_id": user_id, **dict(result)}
            rebuilt.append(result)
        return {
            "users": len(users),
            "rebuilt_users": len(rebuilt),
            "documents": sum(int(row.get("documents", 0) or 0) for row in rebuilt),
            "results": rebuilt,
        }

    @staticmethod
    def _format_recall_source_detail(row: dict[str, Any]) -> str:
        return format_recall_source_detail(row)

    @staticmethod
    def _recall_source_priority(entry: dict[str, Any]) -> tuple[int, int]:
        return recall_source_priority(entry)

    def _build_recall_source_entries(
        self,
        rows: list[dict[str, Any]],
        *,
        max_items: int = 4,
    ) -> list[dict[str, Any]]:
        return build_recall_source_entries(rows, max_items=max_items)

    async def _query_weighted_hits(
        self,
        vector: list[float],
        user_id: str,
        target: dict[str, Any],
    ) -> list[dict[str, Any]]:
        is_document_target = str(target.get("type", "") or "").strip().lower() == "document"
        target_owner = str(target.get("owner_user_id", "") or "").strip()
        if is_document_target and target_owner and not self._payload_user_matches(target_owner, user_id):
            return []
        must_conditions = [] if is_document_target else [
            FieldCondition(key="user_id", match=MatchValue(value=str(user_id or "").strip() or "web"))
        ]
        # Document owner matching is slug-normalized and therefore cannot be
        # expressed safely as an exact Qdrant MatchValue. Apply it below to
        # every returned payload instead.
        document_id = str(target.get("document_id", "")).strip()
        document_name = str(target.get("document_name", "")).strip()
        if document_id:
            must_conditions.append(FieldCondition(key="document_id", match=MatchValue(value=document_id)))
        elif document_name:
            must_conditions.append(FieldCondition(key="document_name", match=MatchValue(value=document_name)))
        try:
            exists = await self.qdrant.collection_exists(collection_name=target["collection"])
            if not exists:
                return []
            query_result = await self.qdrant.query_points(
                collection_name=target["collection"],
                query=vector,
                query_filter=Filter(must=must_conditions),
                limit=max(1, int(target["top_k"])) * 4,
            )
        except Exception:
            return []

        weighted: list[dict[str, Any]] = []
        for hit in self._extract_hits(query_result):
            payload = hit.payload or {}
            if is_document_target and not self._document_payload_visible_to_user(
                payload, user_id=user_id, collection=str(target.get("collection", "") or ""),
            ):
                continue
            if not self._payload_embedding_compatible(payload):
                continue
            if not self._personal_claim_is_runtime_active(payload):
                continue
            text = str(payload.get("text", "")).strip()
            if not text:
                continue
            score = self._combined_score(getattr(hit, "score", 0.0), target["type"], payload)
            if is_document_target:
                score += float(target.get("guide_score", 0.0) or 0.0) * 0.15
            weighted.append(
                {
                    "score": score,
                    "label": target["label"],
                    "type": target["type"],
                    "text": self._clean_fact_text(text),
                    "collection": str(target.get("collection", "")).strip(),
                    "document_id": str(payload.get("document_id", "")).strip(),
                    "document_name": str(payload.get("document_name", "")).strip(),
                    "chunk_index": int(payload.get("chunk_index", 0) or 0),
                    "chunk_total": int(payload.get("chunk_total", 0) or 0),
                    "source": str(payload.get("source", "")).strip() or "n/a",
                    "rollup_level": str(payload.get("rollup_level", "")).strip(),
                    "rollup_bucket": str(payload.get("rollup_bucket", "")).strip(),
                    "rollup_period_start": str(payload.get("rollup_period_start", "")).strip(),
                    "rollup_period_end": str(payload.get("rollup_period_end", "")).strip(),
                    "rollup_source_kind": str(payload.get("rollup_source_kind", "")).strip(),
                    "rollup_source_count": int(payload.get("rollup_source_count", 0) or 0),
                }
            )
        return weighted[:max(1, int(target["top_k"]))]

    @staticmethod
    def _document_hit_needs_previous_context(row: dict[str, Any]) -> bool:
        text = str(row.get("text", "") or "").strip()
        return bool(
            text
            and (
                len(text) <= 160
                or ("\n" not in text and text.endswith(("?", ":")))
            )
        )

    async def _document_neighbor_row(
        self,
        *,
        anchor: dict[str, Any],
        chunk_index: int,
        user_id: str,
    ) -> dict[str, Any] | None:
        collection = str(anchor.get("collection", "") or "").strip()
        document_id = str(anchor.get("document_id", "") or "").strip()
        document_name = str(anchor.get("document_name", "") or "").strip()
        if not collection or chunk_index < 1 or not (document_id or document_name):
            return None
        conditions = [
            FieldCondition(
                key="document_id" if document_id else "document_name",
                match=MatchValue(value=document_id or document_name),
            ),
            FieldCondition(key="chunk_index", match=MatchValue(value=chunk_index)),
        ]
        try:
            points, _next_offset = await self.qdrant.scroll(
                collection_name=collection,
                scroll_filter=Filter(must=conditions),
                limit=8,
                offset=None,
                with_payload=True,
                with_vectors=False,
            )
        except Exception:
            return None
        for point in points:
            payload = getattr(point, "payload", None) or {}
            if not self._document_payload_visible_to_user(
                payload, user_id=user_id, collection=collection,
            ):
                continue
            if document_id and str(payload.get("document_id", "") or "").strip() != document_id:
                continue
            if document_name and str(payload.get("document_name", "") or "").strip() != document_name:
                continue
            if int(payload.get("chunk_index", 0) or 0) != chunk_index:
                continue
            text = str(payload.get("text", "") or "").strip()
            if not text:
                continue
            return {
                "score": 0.0,
                "label": str(anchor.get("label", "") or ""),
                "type": "document",
                "text": text,
                "collection": collection,
                "document_id": str(payload.get("document_id", "") or "").strip(),
                "document_name": str(payload.get("document_name", "") or "").strip(),
                "chunk_index": chunk_index,
                "chunk_total": int(payload.get("chunk_total", 0) or 0),
                "source": str(payload.get("source", "") or "").strip() or "n/a",
                "neighbor": True,
                "neighbor_of_chunk_index": int(anchor.get("chunk_index", 0) or 0),
            }
        return None

    async def _expand_document_context_rows(
        self,
        rows: list[dict[str, Any]],
        *,
        user_id: str,
        max_primary_hits: int = 4,
    ) -> list[dict[str, Any]]:
        primary_documents = [
            row for row in rows
            if str(row.get("type", "") or "").strip().lower() == "document"
        ][:max(1, int(max_primary_hits))]
        if not primary_documents:
            return rows

        grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        group_order: list[tuple[str, str, str]] = []
        for anchor in primary_documents:
            identity = (
                str(anchor.get("collection", "") or "").strip(),
                str(anchor.get("document_id", "") or "").strip(),
                str(anchor.get("document_name", "") or "").strip(),
            )
            if identity not in grouped:
                grouped[identity] = []
                group_order.append(identity)
            grouped[identity].append(anchor)
            neighbor_indexes = [int(anchor.get("chunk_index", 0) or 0) + 1]
            if self._document_hit_needs_previous_context(anchor):
                neighbor_indexes.insert(0, int(anchor.get("chunk_index", 0) or 0) - 1)
            for neighbor_index in neighbor_indexes:
                neighbor = await self._document_neighbor_row(
                    anchor=anchor, chunk_index=neighbor_index, user_id=user_id,
                )
                if neighbor is not None:
                    grouped[identity].append(neighbor)

        expanded: list[dict[str, Any]] = []
        seen: set[tuple[str, str, int]] = set()
        for identity in group_order:
            for row in sorted(grouped[identity], key=lambda item: int(item.get("chunk_index", 0) or 0)):
                key = (
                    str(row.get("collection", "") or ""),
                    str(row.get("document_id", "") or row.get("document_name", "") or ""),
                    int(row.get("chunk_index", 0) or 0),
                )
                if key in seen:
                    continue
                seen.add(key)
                expanded.append(row)
        expanded.extend(
            row for row in rows
            if str(row.get("type", "") or "").strip().lower() != "document"
        )
        return expanded

    async def _query_forget_hits(
        self,
        vector: list[float],
        user_id: str,
        target: dict[str, Any],
        threshold: float,
    ) -> list[dict[str, Any]]:
        try:
            exists = await self.qdrant.collection_exists(collection_name=target["collection"])
            if not exists:
                return []
            query_result = await self.qdrant.query_points(
                collection_name=target["collection"],
                query=vector,
                query_filter=self._user_filter(user_id),
                limit=max(2, int(target["top_k"]) + 2),
            )
        except Exception:
            return []

        hits: list[dict[str, Any]] = []
        for hit in self._extract_hits(query_result):
            score = float(getattr(hit, "score", 0.0) or 0.0)
            if score < threshold:
                continue
            payload = hit.payload or {}
            if not self._payload_embedding_compatible(payload):
                continue
            text = self._clean_fact_text(str(payload.get("text", "")).strip())
            if not text:
                continue
            hit_id = getattr(hit, "id", None)
            if hit_id is None:
                continue
            hits.append(
                {
                    "collection": target["collection"],
                    "id": str(hit_id),
                    "type": target["type"],
                    "label": target["label"],
                    "text": text[:220],
                    "score": score,
                    "timestamp": (
                        str(payload.get("updated_at", "")).strip()
                        or str(payload.get("created_at", "")).strip()
                        or str(payload.get("timestamp", "")).strip()
                    ),
                    "source": str(payload.get("source", "")).strip() or "n/a",
                    "rollup_level": str(payload.get("rollup_level", "")).strip(),
                    "rollup_bucket": str(payload.get("rollup_bucket", "")).strip(),
                    "rollup_period_start": str(payload.get("rollup_period_start", "")).strip(),
                    "rollup_period_end": str(payload.get("rollup_period_end", "")).strip(),
                    "rollup_source_kind": str(payload.get("rollup_source_kind", "")).strip(),
                    "rollup_source_count": int(payload.get("rollup_source_count", 0) or 0),
                    "document_id": str(payload.get("document_id", "")).strip(),
                    "document_name": str(payload.get("document_name", "")).strip(),
                    "chunk_index": int(payload.get("chunk_index", 0) or 0),
                    "chunk_total": int(payload.get("chunk_total", 0) or 0),
                }
            )
        return hits

    async def _candidate_collections(self, base_collection: str) -> list[str]:
        base = (base_collection or self.memory.collection).strip() or self.memory.collection
        names: list[str] = [base]
        family_root = base.split("_session_", 1)[0]
        family_root = family_root.split("_dim_", 1)[0]

        for cached in self._collection_cache.values():
            if cached == base or cached.startswith(f"{base}_dim_") or cached == family_root or cached.startswith(f"{family_root}_"):
                if cached not in names:
                    names.append(cached)

        try:
            resp = await self.qdrant.get_collections()
            for item in getattr(resp, "collections", []):
                name = str(getattr(item, "name", "")).strip()
                if not name:
                    continue
                if (
                    name == base
                    or name.startswith(f"{base}_dim_")
                    or name == family_root
                    or name.startswith(f"{family_root}_")
                ):
                    if name not in names:
                        names.append(name)
        except Exception:
            pass

        return names

    async def _embed(
        self,
        text: str,
        *,
        source: str = "",
        operation: str = "",
        user_id: str = "",
    ) -> tuple[list[float], dict[str, int]]:
        response = await self.embedding_client.embed(
            [text],
            source=source,
            operation=operation,
            user_id=user_id,
        )
        embedding = response.vectors[0] if response.vectors else []
        return [float(v) for v in embedding], dict(response.usage)

    async def _ensure_collection(self, vector_size: int, base_collection: str | None = None) -> None:
        _ = await self._get_collection_for_vector(vector_size, base_collection=base_collection)

    async def _get_collection_vector_size(self, collection_name: str) -> int | None:
        try:
            info = await self.qdrant.get_collection(collection_name=collection_name)
            vectors = getattr(getattr(info, "config", None), "params", None)
            vectors = getattr(vectors, "vectors", None)
            if hasattr(vectors, "size"):
                return int(vectors.size)
            if isinstance(vectors, dict):
                first = next(iter(vectors.values()), None)
                if first is not None and hasattr(first, "size"):
                    return int(first.size)
        except Exception:
            return None
        return None

    async def _ensure_collection_exists(self, collection_name: str, vector_size: int) -> None:
        exists = await self.qdrant.collection_exists(collection_name=collection_name)
        if not exists:
            await self.qdrant.create_collection(
                collection_name=collection_name,
                vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE),
            )

    async def _get_collection_for_vector(self, vector_size: int, base_collection: str | None = None) -> str:
        base = (base_collection or self.memory.collection).strip()
        cache_key = (base, vector_size)
        if cache_key in self._collection_cache:
            return self._collection_cache[cache_key]

        await self._ensure_collection_exists(base, vector_size)
        base_size = await self._get_collection_vector_size(base)

        if base_size is None or base_size == vector_size:
            self._collection_cache[cache_key] = base
            return base

        alt = f"{base}_dim_{vector_size}"
        await self._ensure_collection_exists(alt, vector_size)
        self._collection_cache[cache_key] = alt
        return alt

    async def _store(
        self,
        text: str,
        user_id: str,
        base_collection: str | None = None,
        memory_type: str = "fact",
        source: str = "explicit",
        payload_metadata: dict[str, Any] | None = None,
    ) -> SkillResult:
        normalized_text = self._clean_fact_text(text).lower()
        normalized_user = user_id.strip()
        clean_memory_type = str(memory_type or "fact").strip().lower() or "fact"
        clean_source = str(source or "explicit").strip() or "explicit"
        extra_payload = dict(payload_metadata or {})
        incoming_claim_key = str(extra_payload.get("claim_key", "") or "").strip()

        # Backward-compatible dedupe: detect existing payload text even if old points used random UUIDs.
        candidate_collections = await self._candidate_collections(base_collection or self.memory.collection)
        for col in candidate_collections:
            try:
                exists = await self.qdrant.collection_exists(collection_name=col)
                if not exists:
                    continue
                offset = None
                while True:
                    points, next_offset = await self.qdrant.scroll(
                        collection_name=col,
                        scroll_filter=self._user_filter(user_id),
                        limit=100,
                        offset=offset,
                        with_payload=True,
                        with_vectors=False,
                    )
                    for p in points:
                        payload = p.payload or {}
                        existing_user = str(payload.get("user_id", "")).strip()
                        existing_text = self._clean_fact_text(str(payload.get("text", ""))).lower()
                        exact_duplicate = existing_text == normalized_text
                        existing_claim_key = str(payload.get("claim_key", "") or "").strip()
                        if (
                            exact_duplicate
                            and incoming_claim_key
                            and existing_claim_key
                            and existing_claim_key != incoming_claim_key
                        ):
                            exact_duplicate = False
                        if existing_user == normalized_user and exact_duplicate:
                            return SkillResult(
                                skill_name=self.name,
                                content="Bereits gespeichert.",
                                success=True,
                                metadata={
                                    "deduplicated": True,
                                    "point_id": str(getattr(p, "id", "") or ""),
                                    "collection": col,
                                    "existing_personal_claim_contract": str(
                                        payload.get("personal_claim_contract", "") or ""
                                    ),
                                },
                            )
                    if next_offset is None:
                        break
                    offset = next_offset
            except Exception:
                continue

        vector, usage = await self._embed(
            text,
            source=source or "memory_store",
            operation="store_memory",
            user_id=user_id,
        )
        base_name = (base_collection or self.memory.collection).strip() or self.memory.collection
        collection_name = await self._get_collection_for_vector(len(vector), base_collection=base_name)

        identity_suffix = f"|claim:{incoming_claim_key}" if incoming_claim_key else ""
        deterministic_id = str(
            uuid5(
                NAMESPACE_URL,
                f"{collection_name}|{user_id.strip()}|{text.strip().lower()}{identity_suffix}",
            )
        )

        reserved_payload_keys = {
            "text", "user_id", "timestamp", "type", "source", "embedding_model",
            "embedding_fingerprint", "created_at", "updated_at",
        }
        safe_extra_payload = {
            str(key): value
            for key, value in extra_payload.items()
            if str(key) not in reserved_payload_keys
        }
        now = datetime.now(timezone.utc).isoformat()
        point = PointStruct(
            id=deterministic_id,
            vector=vector,
            payload={
                "text": text,
                "user_id": user_id,
                "timestamp": now,
                "type": clean_memory_type,
                "source": clean_source,
                "embedding_model": self._resolve_embedding_model(),
                "embedding_fingerprint": self._active_embedding_fingerprint(),
                "created_at": now,
                "updated_at": now,
                **safe_extra_payload,
            },
        )

        await self.qdrant.upsert(collection_name=collection_name, points=[point])
        return SkillResult(
            skill_name=self.name,
            content="Speicheraktion erfolgreich.",
            success=True,
            metadata={
                "embedding_usage": usage,
                "embedding_model": self._resolve_embedding_model(),
                "memory_type": memory_type,
                "point_id": deterministic_id,
                "collection": collection_name,
            },
        )

    async def store_document(
        self,
        *,
        user_id: str,
        document: PreparedDocument,
        base_collection: str | None = None,
        source: str = "rag_upload",
        source_mode: str | None = None,
        original_bytes: bytes = b"",
    ) -> SkillResult:
        return await DocumentMemoryService(self).store_document(
            user_id=user_id,
            document=document,
            base_collection=base_collection,
            source=source,
            source_mode=source_mode,
            original_bytes=original_bytes,
        )

    def document_lifecycle_service(self) -> DocumentLifecycleService:
        service = self._document_lifecycle
        if service is None or service.project_root != self._project_root:
            service = DocumentLifecycleService(self, project_root=self._project_root)
            self._document_lifecycle = service
        return service

    async def _recall(
        self,
        query: str,
        user_id: str,
        top_k: int,
        base_collection: str | None = None,
        target_collections: list[str] | tuple[str, ...] | None = None,
        include_learning_audit: bool = False,
        include_documents: bool = True,
        docs_only: bool = False,
        document_inventory: bool = False,
        document_corpus_scan: bool = False,
        document_ids: list[str] | tuple[str, ...] | None = None,
        document_names: list[str] | tuple[str, ...] | None = None,
        document_target_collections: list[str] | tuple[str, ...] | None = None,
    ) -> SkillResult:
        allowed_targets = {
            str(item or "").strip()
            for item in list(target_collections or [])
            if str(item or "").strip()
        }
        document_scope_targets = {
            str(item or "").strip()
            for item in list(document_target_collections or [])
            if str(item or "").strip()
        }
        if document_scope_targets:
            allowed_targets.update(document_scope_targets)
        explicit_document_targets = self._build_document_targets_from_explicit_scope(
            document_ids=document_ids,
            document_names=document_names,
            target_collections=document_target_collections,
        )
        explicit_document_scope = bool(explicit_document_targets)
        exact_document_scope = explicit_document_scope and not document_corpus_scan
        if document_inventory:
            inventory_targets = list(document_scope_targets or allowed_targets)
            return await self._recall_document_inventory(
                user_id=user_id,
                document_ids=document_ids,
                document_names=document_names,
                target_collections=inventory_targets,
                limit=max(top_k, 12),
            )
        try:
            vector, usage = await self._embed(
                query,
                source="memory_recall",
                operation="recall_query",
                user_id=user_id,
            )
            recall_targets = []
            if not docs_only:
                recall_targets = await self._build_recall_targets(
                    user_id=user_id,
                    base_collection=base_collection,
                    include_learning_audit=include_learning_audit,
                )
                if allowed_targets:
                    recall_targets = [
                        target
                        for target in recall_targets
                        if str(target.get("collection", "") or "").strip() in allowed_targets
                    ]
            if include_documents:
                document_targets = explicit_document_targets
                if not document_targets and document_corpus_scan:
                    document_targets = await self._build_broad_document_targets(
                        user_id=user_id,
                        allowed_collections=allowed_targets,
                    )
                elif not document_targets:
                    guide_hits = await self._query_document_guides(
                        vector=vector,
                        query=query,
                        user_id=user_id,
                        max_hits=min(max(2, top_k), 4),
                    )
                    document_targets = self._build_document_targets_from_guides(guide_hits)
                if allowed_targets:
                    document_targets = [
                        target
                        for target in document_targets
                        if str(target.get("collection", "") or "").strip() in allowed_targets
                    ]
                recall_targets = recall_targets + document_targets
            target_collections = [str(t["collection"]) for t in recall_targets]
            if not recall_targets:
                metadata = {
                    "embedding_usage": usage,
                    "embedding_model": self._resolve_embedding_model(),
                    "detail_lines": ["Routing Debug: memory_recall_targets selected=0 reason=arbiter_restricted_context"],
                    "sources": [],
                }
                return SkillResult(
                    skill_name=self.name,
                    content="Keine passende Erinnerung gefunden.",
                    success=True,
                    metadata=metadata,
                )
            tasks = [
                self._query_weighted_hits(vector=vector, user_id=user_id, target=target)
                for target in recall_targets
            ]
            query_results = await asyncio.gather(*tasks, return_exceptions=True)
            weighted_hits: list[dict[str, Any]] = []
            for item in query_results:
                if isinstance(item, Exception):
                    continue
                weighted_hits.extend(item)
        except Exception:
            if exact_document_scope:
                return SkillResult(
                    skill_name=self.name,
                    content="Keine passende Erinnerung gefunden.",
                    success=True,
                    metadata={
                        "sources": [],
                        "detail_lines": [
                            "Routing Debug: memory_recall_targets selected=1 reason=explicit_document_scope_error"
                        ],
                    },
                )
            return SkillResult(
                skill_name=self.name,
                content="",
                success=False,
                error="Memory retrieval failed; no semantic fallback was applied.",
                metadata={
                    "error_code": "memory_semantic_retrieval_failed",
                    "detail_lines": [
                        "Routing Debug: memory_recall outcome=fail_closed reason=semantic_retrieval_error"
                    ],
                },
            )

        if not weighted_hits:
            if exact_document_scope:
                return SkillResult(
                    skill_name=self.name,
                    content="Keine passende Erinnerung gefunden.",
                    success=True,
                    metadata={
                        "embedding_usage": usage,
                        "embedding_model": self._resolve_embedding_model(),
                        "sources": [],
                        "detail_lines": [
                            "Routing Debug: memory_recall_targets selected=1 reason=explicit_document_scope_no_hits"
                        ],
                    },
                )
            return SkillResult(
                skill_name=self.name,
                content="Keine passende Erinnerung gefunden.",
                success=True,
                metadata={
                    "embedding_usage": usage,
                    "embedding_model": self._resolve_embedding_model(),
                    "sources": [],
                    "detail_lines": [
                        "Routing Debug: memory_recall outcome=no_match reason=no_semantic_hits"
                    ],
                },
            )

        weighted_hits.sort(key=lambda item: item["score"], reverse=True)
        if not weighted_hits:
            return SkillResult(skill_name=self.name, content="Keine passende Erinnerung gefunden.", success=True)

        output_count = max(top_k, 5)
        selected_rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in weighted_hits:
            cleaned = str(item["text"]).strip()
            key = cleaned.lower()
            if cleaned and key not in seen:
                seen.add(key)
                selected_rows.append(item)
            if len(selected_rows) >= output_count:
                break

        selected_rows = await self._expand_document_context_rows(
            selected_rows, user_id=user_id, max_primary_hits=4,
        )
        lines: list[str] = []
        for item in selected_rows:
            cleaned = str(item.get("text", "") or "").strip()
            if str(item.get("type", "")).strip().lower() == "document" and str(item.get("document_name", "")).strip():
                lines.append(f"- [{item['label']}: {item['document_name']}] {cleaned}")
            else:
                lines.append(f"- [{item['label']}] {cleaned}")

        content = "\n".join(lines) if lines else "Keine passende Erinnerung gefunden."
        truncated, saved = self.truncate(content)
        source_entries = self._build_recall_source_entries(
            selected_rows, max_items=12 if docs_only else 4,
        )
        metadata: dict[str, Any] = {
            "embedding_usage": usage,
            "embedding_model": self._resolve_embedding_model(),
        }
        if source_entries:
            metadata["sources"] = source_entries
            metadata["detail_lines"] = [
                str(entry.get("detail", "")).strip()
                for entry in source_entries
                if str(entry.get("detail", "")).strip()
            ]
        detail_lines = list(metadata.get("detail_lines") or [])
        detail_lines.insert(
            0,
            "Routing Debug: memory_recall_targets "
            f"selected={len(target_collections)} collections={','.join(target_collections[:8]) or '-'} "
            f"include_documents={str(include_documents).lower()} docs_only={str(docs_only).lower()}",
        )
        metadata["detail_lines"] = detail_lines
        return SkillResult(
            skill_name=self.name,
            content=truncated,
            success=True,
            tokens_saved=saved,
            metadata=metadata,
        )

    @staticmethod
    def _coerce_string_list(value: Any) -> list[str]:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        if isinstance(value, list | tuple | set):
            return [str(item or "").strip() for item in value if str(item or "").strip()]
        return []

    @staticmethod
    def _coerce_point_id(value: str) -> str | int:
        raw = str(value).strip()
        if raw.isdigit():
            try:
                return int(raw)
            except ValueError:
                return raw
        return raw

    async def _forget_preview(
        self,
        query: str,
        user_id: str,
        threshold: float = 0.75,
        max_hits: int = 5,
        personal_claim_ids: list[str] | None = None,
    ) -> SkillResult:
        from aria.modules.memory.personal import personal_claim_from_payload

        selected_ids = list(dict.fromkeys(self._coerce_string_list(personal_claim_ids)))[:12]
        personal_candidates: list[dict[str, Any]] = []
        candidate_source = ""
        try:
            personal_rows = await self.list_personal_claims(user_id=user_id, limit=500)
        except Exception:
            personal_rows = []
        active_rows = [
            row
            for row in personal_rows
            if self._personal_claim_is_runtime_active(row)
        ]
        if selected_ids:
            selected_set = set(selected_ids)
            matched_rows = [
                row
                for row in active_rows
                if str(row.get("claim_id") or "").strip() in selected_set
            ]
            candidate_source = "personal_claim_ids"
        else:
            matched_rows = []
        for row in matched_rows[:max_hits]:
            claim = personal_claim_from_payload(row)
            collection = str(row.get("collection") or claim.get("collection") or "").strip()
            point_id = str(row.get("id") or row.get("point_id") or claim.get("point_id") or "").strip()
            text = self._clean_fact_text(str(claim.get("value") or row.get("text") or "").strip())
            if not collection or not point_id or not text:
                continue
            claim_kind = str(claim.get("claim_kind") or row.get("type") or "fact").strip().lower()
            memory_type = "preference" if claim_kind == "preference" else "fact"
            personal_candidates.append(
                {
                    "collection": collection,
                    "id": point_id,
                    "claim_id": str(claim.get("claim_id") or row.get("claim_id") or "").strip(),
                    "type": memory_type,
                    "label": self._type_label(memory_type),
                    "text": text[:220],
                    "score": 1.0,
                    "timestamp": str(
                        row.get("claim_updated_at")
                        or row.get("updated_at")
                        or row.get("created_at")
                        or row.get("timestamp")
                        or ""
                    ).strip(),
                    "source": str(row.get("source") or "personal_claim").strip() or "personal_claim",
                }
            )

        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        if personal_candidates or selected_ids:
            candidates = personal_candidates[:max_hits]
        else:
            candidates = []
            candidate_source = "vector_fallback"
            try:
                vector, usage = await self._embed(
                    query,
                    source="memory_forget",
                    operation="forget_preview_query",
                    user_id=user_id,
                )
                targets = await self._build_recall_targets(user_id=user_id)
                tasks = [
                    self._query_forget_hits(
                        vector=vector,
                        user_id=user_id,
                        target=target,
                        threshold=threshold,
                    )
                    for target in targets
                ]
                query_results = await asyncio.gather(*tasks, return_exceptions=True)
                seen: set[tuple[str, str]] = set()
                for item in query_results:
                    if isinstance(item, Exception):
                        continue
                    for row in item:
                        key = (str(row["collection"]), str(row["id"]))
                        if key in seen:
                            continue
                        seen.add(key)
                        candidates.append(row)
                candidates.sort(key=lambda c: float(c.get("score", 0.0)), reverse=True)
                candidates = candidates[:max_hits]
            except Exception as exc:
                return SkillResult(
                    skill_name=self.name,
                    content="",
                    success=False,
                    error=f"memory_forget_preview_error: {exc}",
                )

        if not candidates:
            return SkillResult(
                skill_name=self.name,
                content="Ich habe nichts Passendes zum Vergessen gefunden.",
                success=True,
                metadata={
                    "embedding_usage": usage,
                    "embedding_model": self._resolve_embedding_model(),
                    "forget_candidates": [],
                    "forget_candidate_source": candidate_source,
                },
            )

        lines = [
            f"- [{str(c['label'])}] {str(c['text'])}"
            for c in candidates
        ]
        content = "Ich habe folgende Eintraege gefunden:\n" + "\n".join(lines)
        truncated, saved = self.truncate(content)
        return SkillResult(
            skill_name=self.name,
            content=truncated,
            success=True,
            tokens_saved=saved,
            metadata={
                "embedding_usage": usage,
                "embedding_model": self._resolve_embedding_model(),
                "forget_candidates": candidates,
                "forget_candidate_source": candidate_source,
            },
        )

    async def _forget_apply(
        self,
        user_id: str,
        candidates: list[dict[str, Any]],
    ) -> SkillResult:
        deleted = 0
        grouped: dict[str, list[str]] = {}
        for c in candidates:
            collection = str(c.get("collection", "")).strip()
            point_id = str(c.get("id", "")).strip()
            if not collection or not point_id:
                continue
            grouped.setdefault(collection, []).append(point_id)

        for collection, point_ids in grouped.items():
            try:
                exists = await self.qdrant.collection_exists(collection_name=collection)
                if not exists:
                    continue
                coerced_ids = [self._coerce_point_id(point_id) for point_id in point_ids]
                await self.qdrant.delete(
                    collection_name=collection,
                    points_selector=PointIdsList(points=coerced_ids),
                    wait=True,
                )
                deleted += len(point_ids)
            except Exception:
                continue

        if deleted <= 0:
            return SkillResult(
                skill_name=self.name,
                content=_memory_skill_text("delete_preview_expired", "Nothing deleted. Please start the preview again."),
                success=True,
                metadata={"deleted_count": 0},
            )
        if str(user_id or "").strip():
            await self.cleanup_empty_collections_for_user(user_id)
        return SkillResult(
            skill_name=self.name,
            content=_memory_skill_text("delete_confirmed", "Delete confirmed. {deleted} entries removed.", deleted=deleted),
            success=True,
            metadata={"deleted_count": deleted},
        )

    async def _list_rows_from_collection(
        self,
        collection: str,
        user_id: str,
        memory_type: str,
        label: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        try:
            exists = await self.qdrant.collection_exists(collection_name=collection)
            if not exists:
                return rows
            offset = None
            while True:
                points, next_offset = await self.qdrant.scroll(
                    collection_name=collection,
                    scroll_filter=self._user_filter(user_id),
                    limit=min(100, max(10, limit)),
                    offset=offset,
                    with_payload=True,
                    with_vectors=False,
                )
                for point in points:
                    payload = point.payload or {}
                    text = self._clean_fact_text(str(payload.get("text", "")).strip())
                    if not text:
                        continue
                    timestamp = (
                        str(payload.get("updated_at", "")).strip()
                        or str(payload.get("created_at", "")).strip()
                        or str(payload.get("timestamp", "")).strip()
                    )
                    rows.append(
                        {
                            "id": str(getattr(point, "id", "")),
                            "collection": collection,
                            "type": self._display_memory_type(collection, payload),
                            "label": self._type_label(self._display_memory_type(collection, payload)),
                            "text": text,
                            "timestamp": timestamp,
                            "source": str(payload.get("source", "")).strip() or "n/a",
                            "embedding_model": str(payload.get("embedding_model", "")).strip(),
                            "embedding_fingerprint": str(payload.get("embedding_fingerprint", "")).strip(),
                            "rollup_level": str(payload.get("rollup_level", "")).strip(),
                            "rollup_bucket": str(payload.get("rollup_bucket", "")).strip(),
                            "rollup_period_start": str(payload.get("rollup_period_start", "")).strip(),
                            "rollup_period_end": str(payload.get("rollup_period_end", "")).strip(),
                            "rollup_source_kind": str(payload.get("rollup_source_kind", "")).strip(),
                            "rollup_source_count": int(payload.get("rollup_source_count", 0) or 0),
                            "document_id": str(payload.get("document_id", "")).strip(),
                            "document_name": str(payload.get("document_name", "")).strip(),
                            "chunk_index": int(payload.get("chunk_index", 0) or 0),
                            "chunk_total": int(payload.get("chunk_total", 0) or 0),
                            "learning_purpose": str(payload.get("learning_purpose", "")).strip(),
                            "importance_score": float(payload.get("importance_score", 0.0) or 0.0),
                            "review_worthy": bool(payload.get("review_worthy") is True),
                            "synthesis_target": str(payload.get("synthesis_target", "")).strip(),
                        }
                    )
                    if len(rows) >= limit:
                        return rows
                if next_offset is None:
                    break
                offset = next_offset
        except Exception:
            return rows
        return rows

    async def list_memories(
        self,
        user_id: str,
        type_filter: str = "all",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        return await MemoryAdminQueryService(self).list_memories(
            user_id,
            type_filter=type_filter,
            limit=limit,
        )

    async def list_memories_global(
        self,
        user_id: str,
        type_filter: str = "all",
        limit: int = 200,
        collection_filter: str = "",
    ) -> list[dict[str, Any]]:
        return await MemoryAdminQueryService(self).list_memories_global(
            user_id,
            type_filter=type_filter,
            limit=limit,
            collection_filter=collection_filter,
        )

    async def list_personal_claims(
        self,
        *,
        user_id: str,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        from aria.modules.memory.personal import PERSONAL_CLAIM_CONTRACT

        slug = self._slug_user_id(user_id)
        base_collections = (
            f"{self.memory.collections.facts.prefix}_{slug}",
            f"{self.memory.collections.preferences.prefix}_{slug}",
        )
        collections: list[str] = []
        for base in base_collections:
            for collection in await self._candidate_collections(base):
                if collection not in collections:
                    collections.append(collection)
        rows: list[dict[str, Any]] = []
        for collection in collections:
            try:
                if not await self.qdrant.collection_exists(collection_name=collection):
                    continue
                offset = None
                while True:
                    points, next_offset = await self.qdrant.scroll(
                        collection_name=collection,
                        scroll_filter=Filter(
                            must=[
                                FieldCondition(
                                    key="user_id",
                                    match=MatchValue(value=str(user_id or "").strip()),
                                ),
                                FieldCondition(
                                    key="personal_claim_contract",
                                    match=MatchValue(value=PERSONAL_CLAIM_CONTRACT),
                                ),
                            ]
                        ),
                        limit=min(100, max(10, int(limit or 200))),
                        offset=offset,
                        with_payload=True,
                        with_vectors=False,
                    )
                    for point in points or []:
                        payload = dict(getattr(point, "payload", {}) or {})
                        if str(payload.get("personal_claim_contract") or "") != PERSONAL_CLAIM_CONTRACT:
                            continue
                        rows.append(
                            {
                                "id": str(getattr(point, "id", "") or ""),
                                "point_id": str(getattr(point, "id", "") or ""),
                                "collection": collection,
                                **payload,
                            }
                        )
                        if len(rows) >= max(1, int(limit or 200)):
                            return rows
                    if next_offset is None:
                        break
                    offset = next_offset
            except Exception:
                continue
        rows.sort(
            key=lambda row: str(
                row.get("claim_updated_at")
                or row.get("updated_at")
                or row.get("created_at")
                or row.get("timestamp")
                or ""
            ),
            reverse=True,
        )
        return rows

    async def personal_claim_semantic_match(
        self,
        *,
        user_id: str,
        embedding: list[float] | tuple[float, ...],
        top_k: int = 4,
        threshold: float = 0.82,
    ) -> bool:
        """Check a bounded semantic neighborhood without scanning personal claims."""
        from aria.modules.memory.personal import PERSONAL_CLAIM_CONTRACT

        clean_user = str(user_id or "").strip()
        vector = [float(value) for value in embedding]
        if not clean_user or not vector:
            return False
        slug = self._slug_user_id(clean_user)
        bases = (
            f"{self.memory.collections.facts.prefix}_{slug}",
            f"{self.memory.collections.preferences.prefix}_{slug}",
        )
        bounded_limit = min(8, max(1, int(top_k)))
        query_filter = Filter(must=[
            FieldCondition(key="user_id", match=MatchValue(value=clean_user)),
            FieldCondition(
                key="personal_claim_contract",
                match=MatchValue(value=PERSONAL_CLAIM_CONTRACT),
            ),
        ])
        query_failed = False
        for base in bases:
            for collection in await self._candidate_collections(base):
                try:
                    if not await self.qdrant.collection_exists(collection_name=collection):
                        continue
                    result = await self.qdrant.query_points(
                        collection_name=collection,
                        query=vector,
                        query_filter=query_filter,
                        limit=bounded_limit,
                        with_payload=True,
                    )
                except Exception:
                    query_failed = True
                    continue
                for hit in self._extract_hits(result):
                    payload = dict(getattr(hit, "payload", {}) or {})
                    if (
                        float(getattr(hit, "score", 0.0) or 0.0) >= float(threshold)
                        and self._payload_embedding_compatible(payload)
                        and self._personal_claim_is_runtime_active(payload)
                    ):
                        return True
        if query_failed:
            raise RuntimeError("personal_claim_semantic_check_failed")
        return False

    async def get_memory_point(self, user_id: str, collection: str, point_id: str) -> dict[str, Any] | None:
        clean_user = str(user_id or "").strip()
        clean_collection = str(collection or "").strip()
        clean_id = str(point_id or "").strip()
        if not clean_user or not clean_collection or not clean_id:
            return None
        try:
            if not await self.qdrant.collection_exists(collection_name=clean_collection):
                return None
            points = await self.qdrant.retrieve(
                collection_name=clean_collection,
                ids=[self._coerce_point_id(clean_id)],
                with_payload=True,
                with_vectors=False,
            )
            if not points:
                return None
            payload = dict(getattr(points[0], "payload", {}) or {})
            if str(payload.get("user_id", "") or "").strip() != clean_user:
                return None
            return {
                "id": str(getattr(points[0], "id", clean_id)),
                "collection": clean_collection,
                **payload,
            }
        except Exception:
            return None

    async def list_memory_graph_points(
        self,
        user_id: str,
        limit: int = 96,
        collection_limit: int = 16,
        preferred_collections: list[str] | tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        return await MemoryAdminQueryService(self).list_memory_graph_points(
            user_id,
            limit=limit,
            collection_limit=collection_limit,
            preferred_collections=preferred_collections,
        )

    async def get_user_collection_stats(self, user_id: str) -> list[dict[str, Any]]:
        return await MemoryAdminQueryService(self).get_user_collection_stats(user_id)

    async def cleanup_empty_collections_for_user(self, user_id: str) -> list[str]:
        slug = self._slug_user_id(user_id)
        names = await self._list_collection_names()
        removed: list[str] = []

        for collection in names:
            lowered = collection.lower()
            if slug not in lowered:
                continue
            if self._is_legacy_session_collection_name(collection):
                continue
            try:
                exists = await self.qdrant.collection_exists(collection_name=collection)
                if not exists:
                    continue
                points, _next_offset = await self.qdrant.scroll(
                    collection_name=collection,
                    limit=1,
                    with_payload=False,
                    with_vectors=False,
                )
                if points:
                    continue
                await self.qdrant.delete_collection(collection_name=collection)
                removed.append(collection)
            except Exception:
                continue
        self._set_last_cleanup_status(scope="user", user_id=user_id, removed=removed)
        return removed

    async def memories_with_turn_provenance(self, user_id: str, turn_ids: Sequence[str]) -> list[dict[str, str]]:
        """Return only points whose persisted provenance names an exact chat turn.

        Free text is deliberately never inspected: missing provenance cannot
        authorise forgetting.
        """
        wanted = {str(value).strip() for value in turn_ids if str(value).strip()}
        if not wanted:
            return []
        slug = self._slug_user_id(user_id)
        matches: list[dict[str, str]] = []
        for collection in await self._list_collection_names():
            if slug not in str(collection).lower():
                continue
            offset = None
            while True:
                points, offset = await self.qdrant.scroll(
                    collection_name=collection, limit=100, offset=offset,
                    with_payload=True, with_vectors=False,
                )
                for point in points or []:
                    payload = dict(getattr(point, "payload", {}) or {})
                    provenance = payload.get("provenance")
                    provenance = provenance if isinstance(provenance, Mapping) else {}
                    exact = str(provenance.get("turn_id") or payload.get("source_turn_id") or "").strip()
                    if exact in wanted and payload_user_matches(payload.get("user_id"), user_id):
                        matches.append({"collection": str(collection), "id": str(getattr(point, "id", "")), "turn_id": exact})
                if offset is None:
                    break
        return matches

    async def forget_memories_by_turn_provenance(self, user_id: str, turn_ids: Sequence[str]) -> int:
        rows = await self.memories_with_turn_provenance(user_id, turn_ids)
        grouped: dict[str, list[str | int]] = {}
        for row in rows:
            grouped.setdefault(row["collection"], []).append(self._coerce_point_id(row["id"]))
        for collection, point_ids in grouped.items():
            await self.qdrant.delete(
                collection_name=collection,
                points_selector=PointIdsList(points=point_ids),
                wait=True,
            )
        return len(rows)

    def _is_memory_collection_name(self, collection: str) -> bool:
        name = str(collection or "").strip().lower()
        if not name:
            return False

        prefixes = {
            str(self.memory.collection or "").strip().lower(),
            str(self.memory.collections.facts.prefix or "").strip().lower(),
            str(self.memory.collections.preferences.prefix or "").strip().lower(),
            str(self.memory.collections.knowledge.prefix or "").strip().lower(),
            "aria_memory",  # legacy default prefix
        }

        for prefix in prefixes:
            if not prefix:
                continue
            if name == prefix or name.startswith(f"{prefix}_"):
                return True
        return False

    def _is_legacy_session_collection_name(self, collection: str) -> bool:
        name = str(collection or "").strip().lower()
        session_prefix = str(self.memory.collections.sessions.prefix or "aria_sessions").strip().lower()
        return bool(
            (session_prefix and name.startswith(f"{session_prefix}_"))
            or (name.startswith("aria_memory_") and "_session_" in name)
        )

    async def cleanup_empty_collections_global(self) -> list[str]:
        names = await self._list_collection_names()
        removed: list[str] = []
        for collection in names:
            if self._is_legacy_session_collection_name(collection):
                continue
            if not self._is_memory_collection_name(collection):
                continue
            try:
                exists = await self.qdrant.collection_exists(collection_name=collection)
                if not exists:
                    continue
                points, _next_offset = await self.qdrant.scroll(
                    collection_name=collection,
                    limit=1,
                    with_payload=False,
                    with_vectors=False,
                )
                if points:
                    continue
                await self.qdrant.delete_collection(collection_name=collection)
                removed.append(collection)
            except Exception:
                continue
        self._set_last_cleanup_status(scope="global", user_id="*", removed=removed)
        return removed

    async def search_memories(
        self,
        user_id: str,
        query: str,
        type_filter: str = "all",
        top_k: int = 25,
    ) -> list[dict[str, Any]]:
        return await MemoryAdminQueryService(self).search_memories(
            user_id,
            query,
            type_filter=type_filter,
            top_k=top_k,
        )

    async def delete_memory_point(self, user_id: str, collection: str, point_id: str) -> bool:
        clean_user = str(user_id).strip()
        clean_collection = str(collection).strip()
        clean_id = str(point_id).strip()
        if not clean_collection or not clean_id:
            return False
        try:
            exists = await self.qdrant.collection_exists(collection_name=clean_collection)
            if not exists:
                return False
            points = await self.qdrant.retrieve(
                collection_name=clean_collection,
                ids=[self._coerce_point_id(clean_id)],
                with_payload=True,
                with_vectors=False,
            )
            if not points:
                return False
            first_point = points[0]
            payload = (
                first_point.get("payload", {})
                if isinstance(first_point, Mapping)
                else getattr(first_point, "payload", {})
            ) or {}
            if clean_user and str(payload.get("user_id", "")).strip() != clean_user:
                return False
            await self.qdrant.delete(
                collection_name=clean_collection,
                points_selector=PointIdsList(points=[self._coerce_point_id(clean_id)]),
                wait=True,
            )
        except Exception:
            return False
        if clean_user:
            try:
                await self.cleanup_empty_collections_for_user(clean_user)
            except Exception:
                # The selected point is already durably gone. Optional empty-
                # collection cleanup must not turn that success into a retry.
                pass
        return True

    async def delete_document(
        self,
        user_id: str,
        collection: str,
        *,
        document_id: str = "",
        document_name: str = "",
    ) -> int:
        result = await self.document_lifecycle_service().delete_document(
            owner=user_id,
            collection=collection,
            document_id=document_id,
            document_name=document_name,
        )
        return result.removed_chunks if result.ok else 0

    async def update_memory_point(self, user_id: str, collection: str, point_id: str, text: str) -> bool:
        clean_collection = str(collection).strip()
        clean_id = str(point_id).strip()
        clean_text = self._clean_fact_text(str(text).strip())
        if not clean_collection or not clean_id or not clean_text:
            return False
        if len(clean_text) > 4000:
            clean_text = clean_text[:4000]
        try:
            exists = await self.qdrant.collection_exists(collection_name=clean_collection)
            if not exists:
                return False
            points = await self.qdrant.retrieve(
                collection_name=clean_collection,
                ids=[self._coerce_point_id(clean_id)],
                with_payload=True,
                with_vectors=False,
            )
            if not points:
                return False
            payload = getattr(points[0], "payload", {}) or {}
            stored_user = str(payload.get("user_id", "")).strip()
            if stored_user != str(user_id).strip():
                return False
            await self.qdrant.set_payload(
                collection_name=clean_collection,
                payload={
                    "text": clean_text,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "source": "edited_ui",
                },
                points=[self._coerce_point_id(clean_id)],
                wait=True,
            )
            return True
        except Exception:
            return False

    async def update_memory_point_payload(
        self,
        user_id: str,
        collection: str,
        point_id: str,
        payload_updates: dict[str, Any],
    ) -> bool:
        clean_collection = str(collection).strip()
        clean_id = str(point_id).strip()
        if not clean_collection or not clean_id or not isinstance(payload_updates, dict):
            return False
        safe_updates: dict[str, Any] = {}
        for key, value in payload_updates.items():
            clean_key = str(key or "").strip()
            if not clean_key:
                continue
            if isinstance(value, (str, int, float, bool)) or value is None:
                safe_updates[clean_key] = value
            else:
                safe_updates[clean_key] = str(value)
        if not safe_updates:
            return False
        try:
            exists = await self.qdrant.collection_exists(collection_name=clean_collection)
            if not exists:
                return False
            points = await self.qdrant.retrieve(
                collection_name=clean_collection,
                ids=[self._coerce_point_id(clean_id)],
                with_payload=True,
                with_vectors=False,
            )
            if not points:
                return False
            payload = getattr(points[0], "payload", {}) or {}
            stored_user = str(payload.get("user_id", "")).strip()
            if stored_user != str(user_id).strip():
                return False
            safe_updates["updated_at"] = datetime.now(timezone.utc).isoformat()
            await self.qdrant.set_payload(
                collection_name=clean_collection,
                payload=safe_updates,
                points=[self._coerce_point_id(clean_id)],
                wait=True,
            )
            return True
        except Exception:
            return False

    async def _discover_users_from_collections(self) -> list[str]:
        names = await self._list_collection_names()
        users: set[str] = set()
        prefixes = (
            self.memory.collections.facts.prefix.strip(),
            self.memory.collections.preferences.prefix.strip(),
            self.memory.collections.knowledge.prefix.strip(),
            self.memory.collections.sessions.prefix.strip(),
        )
        for name in names:
            for prefix in ("aria_docs", self.DOCUMENT_GUIDE_PREFIX, DOC_META_PREFIX):
                collection_user = self._document_collection_user_slug(name, prefix)
                if collection_user:
                    users.add(collection_user)
            for prefix in prefixes:
                if not prefix:
                    continue
                marker = f"{prefix}_"
                if not name.startswith(marker):
                    continue
                rest = name[len(marker):]
                if prefix == self.memory.collections.sessions.prefix.strip():
                    if "_" in rest:
                        rest = rest.rsplit("_", 1)[0]
                slug = self._slug_user_id(rest)
                if slug:
                    users.add(slug)
            if not (
                self._is_document_collection_name(name)
                or self._is_document_guide_collection_name(name)
                or self._is_document_meta_collection_name(name)
            ):
                continue
            try:
                exists = await self.qdrant.collection_exists(collection_name=name)
                if not exists:
                    continue
                offset = None
                while True:
                    points, next_offset = await self.qdrant.scroll(
                        collection_name=name,
                        limit=100,
                        offset=offset,
                        with_payload=True,
                        with_vectors=False,
                    )
                    for point in points or []:
                        payload = dict(getattr(point, "payload", {}) or {})
                        raw_user_id = str(payload.get("user_id", "") or "").strip()
                        if raw_user_id:
                            users.add(self._slug_user_id(raw_user_id))
                    if next_offset is None:
                        break
                    offset = next_offset
            except Exception:
                continue
        return sorted(users)

    @staticmethod
    def _extract_hits(query_result: Any) -> list[Any]:
        if query_result is None:
            return []
        if isinstance(query_result, list):
            return query_result
        points = getattr(query_result, "points", None)
        if isinstance(points, list):
            return points
        result = getattr(query_result, "result", None)
        if isinstance(result, list):
            return result
        return []

    async def execute(self, query: str, params: dict) -> SkillResult:
        action = str(params.get("action", "")).strip()
        user_id = str(params.get("user_id", "web"))
        collection = str(params.get("collection", "")).strip() or self.memory.collection
        try:
            if action == "store":
                text = str(params.get("text", query)).strip()
                if not text:
                    return SkillResult(skill_name=self.name, content="", success=False, error="Leerer Speichertext")
                return await self._store(
                    text=text,
                    user_id=user_id,
                    base_collection=collection,
                    memory_type=str(params.get("memory_type", "fact")).strip() or "fact",
                    source=str(params.get("source", "explicit")).strip() or "explicit",
                    payload_metadata=params.get("payload_metadata") if isinstance(params.get("payload_metadata"), dict) else None,
                )

            if action == "recall":
                top_k = int(params.get("top_k", self.memory.top_k))
                raw_targets = params.get("target_collections")
                if isinstance(raw_targets, str):
                    target_collections = [item.strip() for item in raw_targets.split(",") if item.strip()]
                elif isinstance(raw_targets, list | tuple | set):
                    target_collections = [str(item or "").strip() for item in raw_targets if str(item or "").strip()]
                else:
                    target_collections = None
                return await self._recall(
                    query=query,
                    user_id=user_id,
                    top_k=top_k,
                    base_collection=collection,
                    target_collections=target_collections,
                    include_learning_audit=bool(params.get("include_learning_audit", False)),
                    include_documents=bool(params.get("include_documents", True)),
                    docs_only=bool(params.get("docs_only", False)),
                    document_inventory=bool(params.get("document_inventory", False)),
                    document_corpus_scan=bool(params.get("document_corpus_scan", False)),
                    document_ids=self._coerce_string_list(params.get("document_ids")),
                    document_names=self._coerce_string_list(params.get("document_names")),
                    document_target_collections=self._coerce_string_list(params.get("document_target_collections")),
                )

            if action == "forget_preview":
                threshold = float(params.get("threshold", 0.75))
                max_hits = int(params.get("max_hits", 5))
                return await self._forget_preview(
                    query=query,
                    user_id=user_id,
                    threshold=threshold,
                    max_hits=max_hits,
                    personal_claim_ids=self._coerce_string_list(
                        params.get("personal_claim_ids")
                    ),
                )

            if action == "forget_apply":
                candidates = params.get("candidates", [])
                if not isinstance(candidates, list):
                    candidates = []
                return await self._forget_apply(user_id=user_id, candidates=candidates)

            return SkillResult(
                skill_name=self.name,
                content="",
                success=False,
                error=_memory_skill_text("unknown_action", "Unknown action"),
            )
        except Exception as exc:  # noqa: BLE001
            category = self._friendly_memory_error(exc)
            return SkillResult(
                skill_name=self.name,
                content="",
                success=False,
                error=f"{category}: {exc}",
            )
