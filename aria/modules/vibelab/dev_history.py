"""Compact Qdrant projection for VibeLab project history."""

from __future__ import annotations

import hashlib
import re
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


def _slug(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")[:80] or "anonymous"


class QdrantDevHistory:
    """One user collection with explicit owner/project filters.

    Stage one stores a compact deterministic projection and never raw chat,
    prompt, upload content or Tool output. Semantic vectors can be replaced by
    the document-lifecycle re-embed contract in a later stage; the fingerprint
    makes that state explicit.
    """

    def __init__(self, client: Any) -> None:
        self.client = client

    @staticmethod
    def collection_name(owner_id: str) -> str:
        owner_hash = hashlib.sha256(str(owner_id or "").encode("utf-8")).hexdigest()[:20]
        return f"aria_vibelab_dev_{owner_hash}"

    async def _ensure(self, collection: str) -> None:
        try:
            exists = await self.client.collection_exists(collection)
        except AttributeError:
            names = {item.name for item in (await self.client.get_collections()).collections}
            exists = collection in names
        if not exists:
            await self.client.create_collection(
                collection_name=collection,
                vectors_config=VectorParams(size=1, distance=Distance.COSINE),
            )

    async def upsert(self, event: dict[str, object]) -> None:
        owner = str(event.get("owner_id") or "").strip()
        project = str(event.get("project_id") or "").strip()
        event_id = str(event.get("event_id") or "").strip()
        if not owner or not project or not event_id:
            raise ValueError("vibelab_dev_identity_required")
        collection = self.collection_name(owner)
        await self._ensure(collection)
        payload = {
            "module": "vibelab", "owner_id": owner, "project_id": project,
            "event_id": event_id,
            "event_type": str(event.get("event_type") or "")[:80],
            "turn_summary": str(event.get("summary") or "")[:500],
            "decision": str(event.get("decision") or "")[:500],
            "change_set": str(event.get("change_set") or "")[:500],
            "outcome": str(event.get("outcome") or "")[:500],
            "artifact_ref": str(event.get("artifact_ref") or "")[:500],
            "embedding_fingerprint": str(event.get("embedding_fingerprint") or "none")[:200],
            "generation": str(event.get("generation") or "stage1")[:80],
            "created_at": float(event.get("created_at") or 0.0),
        }
        await self.client.upsert(
            collection_name=collection,
            points=[PointStruct(id=str(uuid5(NAMESPACE_URL, f"vibelab:{owner}:{event_id}")), vector=[0.0], payload=payload)],
            wait=True,
        )

    async def _ids(self, *, owner_id: str, project_id: str) -> list[Any]:
        collection = self.collection_name(owner_id)
        try:
            if not await self.client.collection_exists(collection):
                return []
        except AttributeError:
            pass
        selector = Filter(must=[
            FieldCondition(key="owner_id", match=MatchValue(value=owner_id)),
            FieldCondition(key="project_id", match=MatchValue(value=project_id)),
        ])
        ids: list[Any] = []
        offset = None
        while True:
            rows, offset = await self.client.scroll(
                collection_name=collection, scroll_filter=selector,
                limit=256, offset=offset, with_payload=True, with_vectors=False,
            )
            ids.extend(row.id for row in rows)
            if offset is None:
                break
        return ids

    async def list_project(
        self, *, owner_id: str, project_id: str, limit: int = 20
    ) -> list[dict[str, object]]:
        """Return only compact payloads for the exact owner/project pair."""

        collection = self.collection_name(owner_id)
        try:
            if not await self.client.collection_exists(collection):
                return []
        except AttributeError:
            pass
        selector = Filter(must=[
            FieldCondition(key="owner_id", match=MatchValue(value=owner_id)),
            FieldCondition(key="project_id", match=MatchValue(value=project_id)),
        ])
        rows, _offset = await self.client.scroll(
            collection_name=collection,
            scroll_filter=selector,
            limit=max(1, min(int(limit), 100)),
            with_payload=True,
            with_vectors=False,
        )
        payloads = [dict(row.payload or {}) for row in rows]
        payloads.sort(key=lambda row: float(row.get("created_at") or 0.0), reverse=True)
        return payloads[: max(1, min(int(limit), 100))]

    async def delete_ids(self, *, owner_id: str, project_id: str, event_ids: tuple[str, ...]) -> int:
        wanted = set(event_ids)
        if not wanted:
            return 0
        collection = self.collection_name(owner_id)
        selector = Filter(must=[
            FieldCondition(key="owner_id", match=MatchValue(value=owner_id)),
            FieldCondition(key="project_id", match=MatchValue(value=project_id)),
        ])
        rows, offset = await self.client.scroll(
            collection_name=collection, scroll_filter=selector, limit=256,
            with_payload=True, with_vectors=False,
        )
        matches = [row.id for row in rows if str((row.payload or {}).get("event_id") or "") in wanted]
        while offset is not None:
            more, offset = await self.client.scroll(
                collection_name=collection, scroll_filter=selector, limit=256,
                offset=offset, with_payload=True, with_vectors=False,
            )
            matches.extend(row.id for row in more if str((row.payload or {}).get("event_id") or "") in wanted)
        if matches:
            await self.client.delete(
                collection_name=collection, points_selector=PointIdsList(points=matches), wait=True,
            )
        return len(matches)

    async def delete_project(self, *, owner_id: str, project_id: str) -> int:
        ids = await self._ids(owner_id=owner_id, project_id=project_id)
        if ids:
            await self.client.delete(
                collection_name=self.collection_name(owner_id),
                points_selector=PointIdsList(points=ids), wait=True,
            )
        return len(ids)
