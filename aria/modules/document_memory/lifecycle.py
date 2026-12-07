"""Transactional, user-scoped lifecycle authority for imported documents.

The SQLite manifest records deterministic lifecycle state only.  It is not a
routing catalog: Qdrant's document MetaCatalog remains the sole runtime routing
authority.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import base64
from contextlib import suppress
import gzip
import hashlib
import io
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4
import zipfile

from qdrant_client.models import PointIdsList, PointStruct

from .helpers import (
    document_payload_id,
    document_payload_name,
    is_document_collection_name,
    is_document_guide_collection_name,
    is_document_meta_collection_name,
    payload_user_matches,
    slug_user_id,
)


PHASES = ("planned", "staged", "catalogs_updated", "chunks_deleted", "source_deleted", "verified")
_DIMENSION_SUFFIX = re.compile(r"_dim_\d+$", re.IGNORECASE)
_GENERATION_SUFFIX = re.compile(r"__generation_[a-f0-9]{8}(?:_dim_\d+)?$", re.IGNORECASE)
SOURCE_MODES = frozenset({"off", "extracted_text", "original"})
DEFAULT_SOURCE_QUOTA_BYTES = 2 * 1024**3
SOURCE_EXTRACTION_VERSION = "document-ingest-v1"
DOCUMENT_BACKUP_FORMAT = "aria-document-backup-v1"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _payload_timestamp(value: object) -> str:
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    clean = str(value or "").strip()
    if not clean:
        return ""
    try:
        return datetime.fromtimestamp(float(clean), tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        pass
    try:
        parsed = datetime.fromisoformat(clean.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _logical_collection(name: str) -> str:
    clean = str(name or "").strip()
    return _DIMENSION_SUFFIX.sub("", _GENERATION_SUFFIX.sub("", clean))


def _stable_path_id(value: object, *, prefix: str) -> str:
    digest = hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()[:24]
    return f"{prefix}-{digest}"


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump())
    return str(value)


def _point_payload(point: Any) -> dict[str, Any]:
    if isinstance(point, Mapping):
        return dict(point.get("payload", {}) or {})
    return dict(getattr(point, "payload", {}) or {})


def _point_id(point: Any) -> str | int | None:
    value = point.get("id") if isinstance(point, Mapping) else getattr(point, "id", None)
    return value if isinstance(value, (str, int)) else (str(value) if value is not None else None)


def _point_vector(point: Any) -> Any:
    return point.get("vector") if isinstance(point, Mapping) else getattr(point, "vector", None)


def _path_sizes(path: Path) -> tuple[int, int]:
    """Return allocated and logical bytes without following symlinks."""
    allocated = logical = 0
    try:
        candidates = (path,) if path.is_file() else path.rglob("*")
        for candidate in candidates:
            if not candidate.is_file() or candidate.is_symlink():
                continue
            stat = candidate.stat()
            logical += int(stat.st_size)
            allocated += int(getattr(stat, "st_blocks", 0) or 0) * 512
    except OSError:
        pass
    return allocated, logical


def _disk_free_bytes(path: Path) -> int:
    usage = shutil.disk_usage(path)
    return int(getattr(usage, "free", usage[2]))


@dataclass(frozen=True)
class DocumentManifestRecord:
    owner: str
    document_id: str
    document_name: str
    logical_collection: str
    physical_collections: tuple[str, ...]
    chunk_count: int
    embedding_fingerprint: str = ""
    embedding_dimension: int = 0
    source_mode: str = "off"
    source_hash: str = ""
    source_size: int = 0
    source_path: str = ""
    source_mime: str = ""
    source_extraction_version: str = ""
    status: str = "active"
    discovered_by: str = "upload"
    active_generation: str = ""
    fallback_collections: tuple[str, ...] = ()
    created_at: str = ""


@dataclass(frozen=True)
class LifecycleResult:
    ok: bool
    operation_id: str
    status: str
    phase: str
    removed_chunks: int = 0
    removed_catalog_entries: int = 0
    error: str = ""
    remaining: tuple[str, ...] = ()


class DocumentManifestStore:
    """Small worker-shared manifest and operation journal."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.path.parent.chmod(0o700)
        except OSError:
            pass
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    owner TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    document_name TEXT NOT NULL DEFAULT '',
                    logical_collection TEXT NOT NULL,
                    physical_collections TEXT NOT NULL DEFAULT '[]',
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    embedding_fingerprint TEXT NOT NULL DEFAULT '',
                    embedding_dimension INTEGER NOT NULL DEFAULT 0,
                    source_mode TEXT NOT NULL DEFAULT 'off',
                    source_hash TEXT NOT NULL DEFAULT '',
                    source_size INTEGER NOT NULL DEFAULT 0,
                    source_path TEXT NOT NULL DEFAULT '',
                    source_mime TEXT NOT NULL DEFAULT '',
                    source_extraction_version TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    discovered_by TEXT NOT NULL DEFAULT 'upload',
                    active_generation TEXT NOT NULL DEFAULT '',
                    fallback_collections TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner, document_id, logical_collection)
                );
                CREATE INDEX IF NOT EXISTS idx_documents_owner_collection
                    ON documents(owner, logical_collection);
                CREATE TABLE IF NOT EXISTS operations (
                    operation_id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    operation_type TEXT NOT NULL,
                    target_collection TEXT NOT NULL DEFAULT '',
                    target_document_id TEXT NOT NULL DEFAULT '',
                    target_document_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    preview_json TEXT NOT NULL DEFAULT '{}',
                    checkpoint_json TEXT NOT NULL DEFAULT '{}',
                    rollback_bundle TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_operations_retry
                    ON operations(owner, operation_type, target_collection, target_document_id, status);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_operations_active_target
                    ON operations(owner, operation_type, target_collection, target_document_id, target_document_name)
                    WHERE status IN ('running','partial','failed');
                CREATE TABLE IF NOT EXISTS backfill_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL DEFAULT '',
                    report_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS collection_settings (
                    owner TEXT NOT NULL,
                    logical_collection TEXT NOT NULL,
                    source_mode TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner, logical_collection)
                );
                CREATE TABLE IF NOT EXISTS reindex_runs (
                    run_id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    logical_collection TEXT NOT NULL DEFAULT '',
                    target_model TEXT NOT NULL DEFAULT '',
                    target_fingerprint TEXT NOT NULL DEFAULT '',
                    target_dimension INTEGER NOT NULL DEFAULT 0,
                    shadow_collections TEXT NOT NULL DEFAULT '[]',
                    completed_documents TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'planned',
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            document_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(documents)").fetchall()
            }
            for definition in (
                "source_extraction_version TEXT NOT NULL DEFAULT ''",
                "active_generation TEXT NOT NULL DEFAULT ''",
                "fallback_collections TEXT NOT NULL DEFAULT '[]'",
            ):
                column = definition.split(" ", 1)[0]
                if column not in document_columns:
                    connection.execute(f"ALTER TABLE documents ADD COLUMN {definition}")
            collection_setting_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(collection_settings)").fetchall()
            }
            if "display_name" not in collection_setting_columns:
                connection.execute(
                    "ALTER TABLE collection_settings ADD COLUMN display_name TEXT NOT NULL DEFAULT ''"
                )
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def upsert_document(self, record: DocumentManifestRecord) -> None:
        now = _utc_now()
        created_at = str(record.created_at or now)
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO documents(
                    owner,document_id,document_name,logical_collection,physical_collections,
                    chunk_count,embedding_fingerprint,embedding_dimension,source_mode,source_hash,
                    source_size,source_path,source_mime,source_extraction_version,status,discovered_by,
                    active_generation,fallback_collections,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(owner,document_id,logical_collection) DO UPDATE SET
                    document_name=excluded.document_name,
                    physical_collections=excluded.physical_collections,
                    chunk_count=excluded.chunk_count,
                    embedding_fingerprint=excluded.embedding_fingerprint,
                    embedding_dimension=excluded.embedding_dimension,
                    status=excluded.status,
                    active_generation=CASE WHEN excluded.active_generation<>'' THEN excluded.active_generation ELSE documents.active_generation END,
                    fallback_collections=CASE WHEN excluded.fallback_collections<>'[]' THEN excluded.fallback_collections ELSE documents.fallback_collections END,
                    created_at=CASE WHEN excluded.discovered_by LIKE 'backfill%' THEN excluded.created_at ELSE documents.created_at END,
                    updated_at=excluded.updated_at,
                    discovered_by=CASE WHEN documents.discovered_by='upload' THEN documents.discovered_by ELSE excluded.discovered_by END
                """,
                (
                    record.owner, record.document_id, record.document_name,
                    record.logical_collection, _compact_json(record.physical_collections),
                    record.chunk_count, record.embedding_fingerprint, record.embedding_dimension,
                    record.source_mode, record.source_hash, record.source_size, record.source_path,
                    record.source_mime, record.source_extraction_version, record.status, record.discovered_by,
                    record.active_generation, _compact_json(record.fallback_collections), created_at, now,
                ),
            )

    @staticmethod
    def _document(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        try:
            result["physical_collections"] = json.loads(result.get("physical_collections") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            result["physical_collections"] = []
        try:
            result["fallback_collections"] = json.loads(result.get("fallback_collections") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            result["fallback_collections"] = []
        return result

    def update_document_source(
        self,
        *,
        owner: str,
        document_id: str,
        logical_collection: str,
        source_mode: str,
        source_hash: str,
        source_size: int,
        source_path: str,
        source_mime: str,
        extraction_version: str,
        status: str = "active",
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """UPDATE documents SET source_mode=?,source_hash=?,source_size=?,source_path=?,
                    source_mime=?,source_extraction_version=?,status=?,updated_at=?
                    WHERE owner=? AND document_id=? AND logical_collection=?""",
                (
                    source_mode, source_hash, max(0, int(source_size)), source_path,
                    source_mime, extraction_version, status, _utc_now(), str(owner),
                    str(document_id), _logical_collection(logical_collection),
                ),
            )

    def source_mode(self, owner: str, logical_collection: str) -> str | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT source_mode FROM collection_settings WHERE owner=? AND logical_collection=?",
                (str(owner), _logical_collection(logical_collection)),
            ).fetchone()
        if row is None:
            return None
        value = str(row["source_mode"] or "")
        return value if value in SOURCE_MODES else "off"

    def set_source_mode(self, owner: str, logical_collection: str, source_mode: str) -> None:
        mode = str(source_mode or "").strip().lower()
        if mode not in SOURCE_MODES:
            raise ValueError("document_source_mode_invalid")
        now = _utc_now()
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO collection_settings(owner,logical_collection,source_mode,created_at,updated_at)
                    VALUES(?,?,?,?,?) ON CONFLICT(owner,logical_collection) DO UPDATE SET
                    source_mode=excluded.source_mode,updated_at=excluded.updated_at""",
                (str(owner), _logical_collection(logical_collection), mode, now, now),
            )

    def collection_display_name(self, owner: str, logical_collection: str) -> str:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT display_name FROM collection_settings WHERE owner=? AND logical_collection=?",
                (str(owner), _logical_collection(logical_collection)),
            ).fetchone()
        return str(row["display_name"] or "").strip() if row is not None else ""

    def set_collection_display_name(self, owner: str, logical_collection: str, display_name: str) -> None:
        name = " ".join(str(display_name or "").split())[:120]
        if not name:
            raise ValueError("document_collection_display_name_required")
        now = _utc_now()
        logical = _logical_collection(logical_collection)
        with self._lock, self._connect() as connection:
            existing = connection.execute(
                "SELECT source_mode,created_at FROM collection_settings WHERE owner=? AND logical_collection=?",
                (str(owner), logical),
            ).fetchone()
            source_mode = str(existing["source_mode"] or "off") if existing else "off"
            created_at = str(existing["created_at"] or now) if existing else now
            connection.execute(
                "INSERT INTO collection_settings(owner,logical_collection,source_mode,created_at,updated_at,display_name) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(owner,logical_collection) DO UPDATE SET "
                "display_name=excluded.display_name,updated_at=excluded.updated_at",
                (str(owner), logical, source_mode, created_at, now, name),
            )

    def update_generation(
        self,
        *,
        owner: str,
        document_id: str,
        logical_collection: str,
        physical_collections: Iterable[str],
        fingerprint: str,
        dimension: int,
        generation: str,
        fallback_collections: Iterable[str],
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """UPDATE documents SET physical_collections=?,embedding_fingerprint=?,
                    embedding_dimension=?,active_generation=?,fallback_collections=?,status='active',updated_at=?
                    WHERE owner=? AND document_id=? AND logical_collection=?""",
                (
                    _compact_json(tuple(physical_collections)), str(fingerprint), int(dimension),
                    str(generation), _compact_json(tuple(fallback_collections)), _utc_now(),
                    str(owner), str(document_id), _logical_collection(logical_collection),
                ),
            )

    def save_reindex_run(self, payload: Mapping[str, Any]) -> None:
        now = _utc_now()
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO reindex_runs(run_id,owner,logical_collection,target_model,target_fingerprint,
                    target_dimension,shadow_collections,completed_documents,status,error,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET
                    target_dimension=excluded.target_dimension,shadow_collections=excluded.shadow_collections,
                    completed_documents=excluded.completed_documents,status=excluded.status,error=excluded.error,
                    updated_at=excluded.updated_at""",
                (
                    str(payload.get("run_id") or ""), str(payload.get("owner") or ""),
                    _logical_collection(str(payload.get("logical_collection") or "")),
                    str(payload.get("target_model") or ""), str(payload.get("target_fingerprint") or ""),
                    int(payload.get("target_dimension") or 0),
                    _compact_json(payload.get("shadow_collections") or []),
                    _compact_json(payload.get("completed_documents") or []),
                    str(payload.get("status") or "planned"), str(payload.get("error") or "")[:1000],
                    str(payload.get("created_at") or now), now,
                ),
            )

    def get_reindex_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM reindex_runs WHERE run_id=?", (str(run_id),)).fetchone()
        if row is None:
            return None
        result = dict(row)
        for key in ("shadow_collections", "completed_documents"):
            try:
                result[key] = json.loads(str(result.get(key) or "[]"))
            except (TypeError, ValueError, json.JSONDecodeError):
                result[key] = []
        return result

    def list_documents(self, owner: str, logical_collection: str = "") -> list[dict[str, Any]]:
        sql = "SELECT * FROM documents WHERE owner=?"
        args: list[Any] = [str(owner)]
        if logical_collection:
            sql += " AND logical_collection=?"
            args.append(_logical_collection(logical_collection))
        sql += " ORDER BY logical_collection, document_name, document_id"
        with self._lock, self._connect() as connection:
            return [self._document(row) for row in connection.execute(sql, args).fetchall()]

    def remove_document(self, owner: str, document_id: str, logical_collection: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "DELETE FROM documents WHERE owner=? AND document_id=? AND logical_collection=?",
                (str(owner), str(document_id), _logical_collection(logical_collection)),
            )

    def remove_collection(self, owner: str, logical_collection: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "DELETE FROM documents WHERE owner=? AND logical_collection=?",
                (str(owner), _logical_collection(logical_collection)),
            )

    def create_operation(self, *, owner: str, operation_type: str, collection: str,
                         document_id: str = "", document_name: str = "", preview: dict[str, Any]) -> dict[str, Any]:
        operation_id = str(uuid4())
        now = _utc_now()
        try:
            with self._lock, self._connect() as connection:
                connection.execute(
                    """INSERT INTO operations(operation_id,owner,operation_type,target_collection,
                        target_document_id,target_document_name,status,phase,preview_json,checkpoint_json,
                        rollback_bundle,error,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (operation_id, owner, operation_type, _logical_collection(collection), document_id,
                     document_name, "running", "planned", _compact_json(preview), "{}", "", "", now, now),
                )
        except sqlite3.IntegrityError:
            existing = self.pending_operation(
                owner=owner,
                operation_type=operation_type,
                collection=collection,
                document_id=document_id,
                document_name=document_name,
            )
            if existing is not None:
                return existing
            raise
        return self.get_operation(operation_id) or {}

    def pending_operation(self, *, owner: str, operation_type: str, collection: str,
                          document_id: str = "", document_name: str = "") -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """SELECT * FROM operations WHERE owner=? AND operation_type=? AND target_collection=?
                    AND target_document_id=? AND target_document_name=? AND status IN ('running','partial','failed')
                    ORDER BY created_at DESC LIMIT 1""",
                (owner, operation_type, _logical_collection(collection), document_id, document_name),
            ).fetchone()
        return self._operation(row) if row else None

    @staticmethod
    def _operation(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        for key in ("preview_json", "checkpoint_json"):
            try:
                result[key.removesuffix("_json")] = json.loads(result.get(key) or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                result[key.removesuffix("_json")] = {}
        return result

    def get_operation(self, operation_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
        return self._operation(row) if row else None

    def list_incomplete_operations(self, owner: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                """SELECT * FROM operations WHERE owner=? AND status IN ('running','partial','failed')
                    ORDER BY updated_at DESC""",
                (str(owner),),
            ).fetchall()
        return [self._operation(row) for row in rows]

    def update_operation(self, operation_id: str, *, phase: str | None = None, status: str | None = None,
                         checkpoint: dict[str, Any] | None = None, rollback_bundle: str | None = None,
                         error: str | None = None) -> None:
        values: dict[str, Any] = {"updated_at": _utc_now()}
        if phase is not None:
            if phase not in PHASES:
                raise ValueError("document_lifecycle_invalid_phase")
            values["phase"] = phase
        if status is not None:
            values["status"] = status
        if checkpoint is not None:
            values["checkpoint_json"] = _compact_json(checkpoint)
        if rollback_bundle is not None:
            values["rollback_bundle"] = rollback_bundle
        if error is not None:
            values["error"] = str(error)[:1000]
        assignments = ",".join(f"{key}=?" for key in values)
        with self._lock, self._connect() as connection:
            connection.execute(
                f"UPDATE operations SET {assignments} WHERE operation_id=?",  # noqa: S608 - static column names
                (*values.values(), operation_id),
            )

    def record_backfill(self, report: dict[str, Any]) -> None:
        run_id = str(report.get("run_id") or uuid4())
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO backfill_runs(run_id,started_at,finished_at,report_json) VALUES(?,?,?,?)",
                (run_id, str(report.get("started_at") or _utc_now()), str(report.get("finished_at") or _utc_now()), _compact_json(report)),
            )

    def completed_backfill(self, schema_version: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT report_json FROM backfill_runs ORDER BY started_at DESC LIMIT 20"
            ).fetchall()
        for row in rows:
            try:
                report = json.loads(str(row["report_json"] or "{}"))
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if (
                int(report.get("schema_version") or 0) == int(schema_version)
                and not str(report.get("error") or "").strip()
            ):
                return report
        return None


class DocumentLifecycleService:
    """Coordinates complete document mutations around the existing Qdrant stores."""

    def __init__(self, skill: Any, *, project_root: Path | None = None,
                 phase_hook: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self.skill = skill
        self.project_root = Path(project_root or getattr(skill, "_project_root", Path.cwd()))
        self.store = DocumentManifestStore(
            self.project_root / "data" / "modules" / "document_memory" / "documents.sqlite3"
        )
        self.rollback_root = self.project_root / "data" / "modules" / "document_memory" / "rollback"
        self.source_root = self.project_root / "data" / "modules" / "document_memory" / "sources"
        self.phase_hook = phase_hook

    @staticmethod
    def manifest_record(
        *, owner: str, document_id: str, document_name: str, collection: str,
        chunk_count: int, fingerprint: str = "", dimension: int = 0,
        source_mode: str = "off", source_hash: str = "", source_size: int = 0,
        source_path: str = "", source_mime: str = "", status: str = "active",
    ) -> DocumentManifestRecord:
        return DocumentManifestRecord(
            owner=str(owner), document_id=str(document_id), document_name=str(document_name),
            logical_collection=_logical_collection(collection), physical_collections=(str(collection),),
            chunk_count=max(0, int(chunk_count)), embedding_fingerprint=str(fingerprint),
            embedding_dimension=max(0, int(dimension)), source_mode=str(source_mode),
            source_hash=str(source_hash), source_size=max(0, int(source_size)),
            source_path=str(source_path), source_mime=str(source_mime), status=str(status),
        )

    def resolve_source_mode(
        self,
        *,
        owner: str,
        collection: str,
        existing: bool,
        default_mode: str = "extracted_text",
    ) -> str:
        configured = self.store.source_mode(owner, collection)
        if configured is not None:
            return configured
        mode = "off" if existing else str(default_mode or "extracted_text").strip().lower()
        if mode not in SOURCE_MODES:
            mode = "extracted_text"
        self.store.set_source_mode(owner, collection, mode)
        return mode

    async def collection_has_documents(self, *, owner: str, collection: str) -> bool:
        logical = _logical_collection(collection)
        if self.store.list_documents(owner, logical):
            return True
        return any(
            is_document_collection_name(name) and _logical_collection(name) == logical
            for name in await self._collection_names()
        )

    def set_source_mode(self, *, owner: str, collection: str, mode: str) -> None:
        self.store.set_source_mode(owner, collection, mode)

    def set_display_name(self, *, owner: str, collection: str, display_name: str) -> None:
        self.store.set_collection_display_name(owner, collection, display_name)

    def _source_owner_root(self, owner: str) -> Path:
        return self.source_root / _stable_path_id(owner, prefix="owner")

    def _source_document_dir(self, *, owner: str, collection: str, document_id: str) -> Path:
        return (
            self._source_owner_root(owner)
            / _stable_path_id(_logical_collection(collection), prefix="collection")
            / _stable_path_id(document_id, prefix="document")
        )

    def source_usage_bytes(self, owner: str) -> int:
        return sum(
            int(row.get("source_size") or 0)
            for row in self.store.list_documents(owner)
            if str(row.get("source_path") or "")
        )

    @staticmethod
    def _source_payload(document: Any, mode: str, original_bytes: bytes) -> tuple[bytes, str, str]:
        normalized = str(mode or "").strip().lower()
        if normalized == "off":
            return b"", "", ""
        if normalized == "extracted_text":
            return str(getattr(document, "text", "") or "").encode("utf-8"), "source.txt", "text/plain; charset=utf-8"
        if normalized == "original":
            return bytes(original_bytes or b""), "source.bin", str(getattr(document, "mime_type", "") or "application/octet-stream")
        raise ValueError("document_source_mode_invalid")

    def preflight_source_write(
        self,
        *,
        owner: str,
        document: Any,
        mode: str,
        original_bytes: bytes,
        quota_bytes: int = DEFAULT_SOURCE_QUOTA_BYTES,
    ) -> dict[str, Any]:
        payload, filename, mime = self._source_payload(document, mode, original_bytes)
        if not payload:
            return {"mode": "off", "payload": b"", "filename": "", "mime": "", "size": 0}
        quota = max(1, int(quota_bytes))
        current = self.source_usage_bytes(owner)
        if current + len(payload) > quota:
            raise ValueError("document_source_quota_exceeded")
        free = _disk_free_bytes(self.project_root)
        reserve = max(16 * 1024**2, len(payload) * 2)
        if free < len(payload) + reserve:
            raise ValueError("document_source_disk_space_insufficient")
        return {
            "mode": str(mode), "payload": payload, "filename": filename,
            "mime": mime, "size": len(payload),
        }

    def retain_source(
        self,
        *,
        owner: str,
        collection: str,
        document: Any,
        mode: str,
        original_bytes: bytes,
        quota_bytes: int = DEFAULT_SOURCE_QUOTA_BYTES,
    ) -> dict[str, Any]:
        plan = self.preflight_source_write(
            owner=owner, document=document, mode=mode,
            original_bytes=original_bytes, quota_bytes=quota_bytes,
        )
        if plan["mode"] == "off":
            return {
                "source_mode": "off", "source_hash": "", "source_size": 0,
                "source_path": "", "source_mime": "", "source_extraction_version": "",
            }
        directory = self._source_document_dir(
            owner=owner, collection=collection, document_id=str(document.document_id),
        )
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        cursor = directory
        while cursor != self.source_root.parent and cursor.is_relative_to(self.source_root):
            try:
                cursor.chmod(0o700)
            except OSError:
                pass
            if cursor == self.source_root:
                break
            cursor = cursor.parent
        path = directory / str(plan["filename"])
        temporary = directory / f".{path.name}.{uuid4().hex}.tmp"
        with temporary.open("wb") as handle:
            handle.write(bytes(plan["payload"]))
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(0o600)
        os.replace(temporary, path)
        path.chmod(0o600)
        digest = hashlib.sha256(bytes(plan["payload"])).hexdigest()
        return {
            "source_mode": str(plan["mode"]), "source_hash": digest,
            "source_size": int(plan["size"]), "source_path": str(path),
            "source_mime": str(plan["mime"]),
            "source_extraction_version": SOURCE_EXTRACTION_VERSION if plan["mode"] == "extracted_text" else "original-v1",
        }

    def register_source_manifest(
        self,
        *,
        owner: str,
        collection: str,
        document: Any,
        source: Mapping[str, Any],
        chunk_count: int,
        embedding_fingerprint: str,
        embedding_dimension: int,
        status: str = "active",
    ) -> None:
        logical = _logical_collection(collection)
        self.store.upsert_document(DocumentManifestRecord(
            owner=str(owner), document_id=str(document.document_id), document_name=str(document.filename),
            logical_collection=logical, physical_collections=(str(collection),),
            chunk_count=max(0, int(chunk_count)), embedding_fingerprint=str(embedding_fingerprint),
            embedding_dimension=max(0, int(embedding_dimension)), source_mode=str(source.get("source_mode") or "off"),
            source_hash=str(source.get("source_hash") or ""), source_size=int(source.get("source_size") or 0),
            source_path=str(source.get("source_path") or ""), source_mime=str(source.get("source_mime") or ""),
            source_extraction_version=str(source.get("source_extraction_version") or ""),
            status=str(status), discovered_by="upload",
        ))
        self.store.update_document_source(
            owner=owner, document_id=str(document.document_id), logical_collection=logical,
            source_mode=str(source.get("source_mode") or "off"),
            source_hash=str(source.get("source_hash") or ""),
            source_size=int(source.get("source_size") or 0),
            source_path=str(source.get("source_path") or ""),
            source_mime=str(source.get("source_mime") or ""),
            extraction_version=str(source.get("source_extraction_version") or ""),
            status=status,
        )

    def create_document_backup(self, *, owner: str) -> bytes:
        records = self.store.list_documents(owner)
        archive_manifest: dict[str, Any] = {
            "format": DOCUMENT_BACKUP_FORMAT,
            "owner": str(owner),
            "created_at": _utc_now(),
            "documents": [],
        }
        source_files: list[tuple[str, bytes]] = []
        for index, record in enumerate(records):
            row = {
                key: value for key, value in record.items()
                if key not in {"source_path", "created_at", "updated_at"}
            }
            row["physical_collections"] = list(record.get("physical_collections") or [])
            row["fallback_collections"] = list(record.get("fallback_collections") or [])
            source_path = Path(str(record.get("source_path") or ""))
            if source_path.is_file():
                archive_path = f"sources/{index:06d}.bin"
                payload = source_path.read_bytes()
                if hashlib.sha256(payload).hexdigest() != str(record.get("source_hash") or ""):
                    raise ValueError("document_backup_source_hash_mismatch")
                row["archive_source"] = archive_path
                source_files.append((archive_path, payload))
            else:
                row["archive_source"] = ""
            archive_manifest["documents"].append(row)
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.writestr("manifest.json", _compact_json(archive_manifest))
            for name, payload in source_files:
                archive.writestr(name, payload)
        return output.getvalue()

    def restore_document_backup(
        self,
        *,
        owner: str,
        archive: bytes,
        quota_bytes: int = DEFAULT_SOURCE_QUOTA_BYTES,
    ) -> dict[str, Any]:
        try:
            with zipfile.ZipFile(io.BytesIO(bytes(archive)), "r") as handle:
                infos = handle.infolist()
                if len(infos) > 100_000 or any(info.file_size > 10 * 1024**2 for info in infos if info.filename != "manifest.json"):
                    raise ValueError("document_backup_invalid_archive")
                if any(info.filename == "manifest.json" and info.file_size > 20 * 1024**2 for info in infos):
                    raise ValueError("document_backup_invalid_archive")
                if any(Path(info.filename).is_absolute() or ".." in Path(info.filename).parts for info in infos):
                    raise ValueError("document_backup_invalid_path")
                manifest = json.loads(handle.read("manifest.json").decode("utf-8"))
                payloads = {
                    str(row.get("archive_source") or ""): handle.read(str(row.get("archive_source")))
                    for row in manifest.get("documents", [])
                    if str(row.get("archive_source") or "")
                }
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("document_backup_invalid_archive") from exc
        if str(manifest.get("format") or "") != DOCUMENT_BACKUP_FORMAT:
            raise ValueError("document_backup_format_unsupported")
        if str(manifest.get("owner") or "") != str(owner):
            raise ValueError("document_backup_owner_mismatch")
        records = [row for row in manifest.get("documents", []) if isinstance(row, Mapping)]
        total_new = 0
        for row in records:
            archive_source = str(row.get("archive_source") or "")
            if not archive_source:
                continue
            payload = payloads.get(archive_source, b"")
            if hashlib.sha256(payload).hexdigest() != str(row.get("source_hash") or ""):
                raise ValueError("document_backup_hash_mismatch")
            total_new += len(payload)
        if self.source_usage_bytes(owner) + total_new > max(1, int(quota_bytes)):
            raise ValueError("document_source_quota_exceeded")
        if total_new and _disk_free_bytes(self.project_root) < total_new + max(16 * 1024**2, total_new * 2):
            raise ValueError("document_source_disk_space_insufficient")

        restored = reembed_ready = needs_reupload = 0
        for row in records:
            document_id = str(row.get("document_id") or "").strip()
            logical = _logical_collection(str(row.get("logical_collection") or ""))
            if not document_id or not logical:
                raise ValueError("document_backup_manifest_invalid")
            archive_source = str(row.get("archive_source") or "")
            source_path = ""
            status = "needs_reupload"
            if archive_source:
                payload = payloads[archive_source]
                directory = self._source_document_dir(owner=owner, collection=logical, document_id=document_id)
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                for parent in (self.source_root, self._source_owner_root(owner), directory.parent, directory):
                    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    parent.chmod(0o700)
                filename = "source.txt" if str(row.get("source_mode")) == "extracted_text" else "source.bin"
                path = directory / filename
                path.write_bytes(payload)
                path.chmod(0o600)
                source_path = str(path)
                status = "restored_pending_reindex"
                reembed_ready += 1
            else:
                needs_reupload += 1
            record = DocumentManifestRecord(
                owner=str(owner), document_id=document_id,
                document_name=str(row.get("document_name") or document_id), logical_collection=logical,
                physical_collections=(), chunk_count=int(row.get("chunk_count") or 0),
                embedding_fingerprint=str(row.get("embedding_fingerprint") or ""),
                embedding_dimension=int(row.get("embedding_dimension") or 0),
                source_mode=str(row.get("source_mode") or "off") if archive_source else "off",
                source_hash=str(row.get("source_hash") or "") if archive_source else "",
                source_size=len(payloads.get(archive_source, b"")), source_path=source_path,
                source_mime=str(row.get("source_mime") or ""),
                source_extraction_version=str(row.get("source_extraction_version") or ""),
                status=status, discovered_by="restore",
            )
            self.store.upsert_document(record)
            self.store.update_document_source(
                owner=owner, document_id=document_id, logical_collection=logical,
                source_mode=record.source_mode, source_hash=record.source_hash,
                source_size=record.source_size, source_path=record.source_path,
                source_mime=record.source_mime, extraction_version=record.source_extraction_version,
                status=status,
            )
            restored += 1
        return {"restored": restored, "reembed_ready": reembed_ready, "needs_reupload": needs_reupload}

    def reindex_preview(
        self,
        *,
        owner: str,
        collection: str = "",
        target_model: str,
        target_dimension: int,
        price_per_million_tokens: float | None = None,
    ) -> dict[str, Any]:
        documents = self.store.list_documents(owner, collection)
        ready = [row for row in documents if str(row.get("source_path") or "") and Path(str(row.get("source_path"))).is_file()]
        missing = [str(row.get("document_name") or row.get("document_id") or "") for row in documents if row not in ready]
        source_bytes = sum(int(row.get("source_size") or 0) for row in ready)
        estimated_tokens = max(0, source_bytes // 4)
        cost = None
        if price_per_million_tokens is not None:
            cost = estimated_tokens * max(0.0, float(price_per_million_tokens)) / 1_000_000
        return {
            "owner": owner,
            "collection": _logical_collection(collection) if collection else "",
            "document_count": len(documents),
            "source_documents": len(ready),
            "missing_source_documents": missing,
            "chunk_count": sum(int(row.get("chunk_count") or 0) for row in ready),
            "estimated_tokens": estimated_tokens,
            "target_model": str(target_model),
            "target_dimension": max(0, int(target_dimension)),
            "free_bytes": _disk_free_bytes(self.project_root),
            "cost": cost,
            "cost_label": "unknown" if cost is None else f"{cost:.6f}",
        }

    async def _remove_shadow_collections(self, names: Iterable[str]) -> None:
        for name in dict.fromkeys(str(value) for value in names if str(value).strip()):
            try:
                if await self.skill.qdrant.collection_exists(collection_name=name):
                    await self.skill.qdrant.delete_collection(collection_name=name)
            except Exception:
                continue

    async def run_reindex_job(
        self,
        *,
        owner: str,
        job_id: str,
        job_store: Any,
        embedding_client: Any,
        target_model: str,
        target_fingerprint: str,
        collection: str = "",
        run_id: str = "",
        target_api_base: str = "",
        target_timeout_seconds: int = 60,
        price_per_million_tokens: float | None = None,
        activation_callback: Any = None,
    ) -> dict[str, Any]:
        """Re-embed retained sources into a shadow generation.

        Cancellation and pause are observed only between documents.  The
        manifest switch occurs only after every shadow point and guide has
        been validated; the previous physical collections remain recorded as
        fallbacks.
        """

        from aria.modules.document_ingest.ingest import prepare_uploaded_document

        clean_collection = _logical_collection(collection) if collection else ""
        current = self.store.get_reindex_run(run_id) if run_id else None
        run_identifier = str((current or {}).get("run_id") or run_id or uuid4())
        generation = run_identifier.replace("-", "")[:8]
        completed = set(str(value) for value in (current or {}).get("completed_documents", []))
        shadow_names = set(str(value) for value in (current or {}).get("shadow_collections", []))
        documents = self.store.list_documents(owner, clean_collection)
        ready = [row for row in documents if str(row.get("source_path") or "") and Path(str(row.get("source_path"))).is_file()]
        if not ready:
            raise ValueError("document_reindex_no_retained_sources")
        target_dimension = int((current or {}).get("target_dimension") or 0)
        usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        started_at = datetime.now(timezone.utc).timestamp()
        self.store.save_reindex_run({
            "run_id": run_identifier, "owner": owner, "logical_collection": clean_collection,
            "target_model": target_model, "target_fingerprint": target_fingerprint,
            "target_dimension": target_dimension, "shadow_collections": sorted(shadow_names),
            "completed_documents": sorted(completed), "status": "running",
            "created_at": str((current or {}).get("created_at") or _utc_now()),
        })
        try:
            for index, row in enumerate(ready, start=1):
                document_id = str(row.get("document_id") or "")
                logical = _logical_collection(str(row.get("logical_collection") or ""))
                completion_key = f"{logical}|{document_id}"
                if completion_key in completed:
                    continue
                if job_store.is_cancel_requested(job_id, user_id=owner):
                    await self._remove_shadow_collections(shadow_names)
                    self.store.save_reindex_run({
                        "run_id": run_identifier, "owner": owner, "logical_collection": clean_collection,
                        "target_model": target_model, "target_fingerprint": target_fingerprint,
                        "target_dimension": target_dimension, "shadow_collections": [],
                        "completed_documents": sorted(completed), "status": "cancelled",
                    })
                    job_store.set_terminal(job_id, status="cancelled", result="cancelled_by_user")
                    return {"status": "cancelled", "run_id": run_identifier}
                if job_store.is_pause_requested(job_id, user_id=owner):
                    state = {
                        "job_kind": "document_reindex", "run_id": run_identifier,
                        "collection": clean_collection, "target_model": target_model,
                        "target_fingerprint": target_fingerprint,
                        "target_api_base": str(target_api_base),
                        "target_timeout_seconds": int(target_timeout_seconds),
                        "price_per_million_tokens": price_per_million_tokens,
                        "language": "de",
                    }
                    if not job_store.set_paused(job_id, state, reason="user_requested"):
                        raise RuntimeError("document_reindex_pause_failed")
                    self.store.save_reindex_run({
                        "run_id": run_identifier, "owner": owner, "logical_collection": clean_collection,
                        "target_model": target_model, "target_fingerprint": target_fingerprint,
                        "target_dimension": target_dimension, "shadow_collections": sorted(shadow_names),
                        "completed_documents": sorted(completed), "status": "paused",
                    })
                    return {"status": "paused", "run_id": run_identifier}

                source_path = Path(str(row["source_path"]))
                payload = source_path.read_bytes()
                if hashlib.sha256(payload).hexdigest() != str(row.get("source_hash") or ""):
                    raise ValueError(f"document_source_hash_mismatch:{document_id}")
                original_mode = str(row.get("source_mode") or "off") == "original"
                filename = str(row.get("document_name") or "document.txt") if original_mode else f"{Path(str(row.get('document_name') or 'document')).stem}.txt"
                prepared = prepare_uploaded_document(
                    filename=filename, data=payload,
                    content_type=str(row.get("source_mime") or "text/plain"),
                )
                response = await embedding_client.embed(
                    [chunk.text for chunk in prepared.chunks],
                    source="document_reindex", operation="document_shadow_generation", user_id=owner,
                )
                vectors = [list(vector) for vector in getattr(response, "vectors", [])]
                if len(vectors) != len(prepared.chunks) or not vectors:
                    raise RuntimeError(f"document_reindex_embedding_count_mismatch:{document_id}")
                dimension = len(vectors[0])
                if dimension <= 0 or any(len(vector) != dimension for vector in vectors):
                    raise RuntimeError("document_reindex_embedding_dimension_invalid")
                if target_dimension and target_dimension != dimension:
                    raise RuntimeError("document_reindex_target_dimension_changed")
                target_dimension = dimension
                shadow = f"{logical}__generation_{generation}_dim_{dimension}"
                shadow_names.add(shadow)
                await self.skill._ensure_collection_exists(shadow, dimension)
                now = _utc_now()
                points = [
                    PointStruct(
                        id=hashlib.sha256(f"{shadow}|{owner}|{document_id}|{chunk.index}".encode("utf-8")).hexdigest()[:32],
                        vector=vector,
                        payload={
                            "text": chunk.text, "user_id": owner, "timestamp": now,
                            "type": "knowledge", "source": "rag_upload",
                            "document_id": document_id, "document_name": str(row.get("document_name") or ""),
                            "chunk_index": int(chunk.index), "chunk_total": int(chunk.total),
                            "mime_type": str(row.get("source_mime") or ""),
                            "source_type": str(getattr(prepared, "source_type", "") or ""),
                            "embedding_model": target_model, "embedding_fingerprint": target_fingerprint,
                            "created_at": now, "updated_at": now,
                        },
                    )
                    for chunk, vector in zip(prepared.chunks, vectors, strict=True)
                ]
                await self.skill.qdrant.upsert(collection_name=shadow, points=points, wait=True)
                usage = dict(getattr(response, "usage", {}) or {})
                for key in usage_total:
                    usage_total[key] += int(usage.get(key, 0) or 0)
                completed.add(completion_key)
                self.store.save_reindex_run({
                    "run_id": run_identifier, "owner": owner, "logical_collection": clean_collection,
                    "target_model": target_model, "target_fingerprint": target_fingerprint,
                    "target_dimension": target_dimension, "shadow_collections": sorted(shadow_names),
                    "completed_documents": sorted(completed), "status": "running",
                })
                elapsed = max(0.001, datetime.now(timezone.utc).timestamp() - started_at)
                remaining = max(0, len(ready) - len(completed))
                eta = int((elapsed / max(1, len(completed))) * remaining)
                priced_tokens = int(usage_total.get("prompt_tokens") or usage_total.get("total_tokens") or 0)
                cost_label = (
                    "unknown" if price_per_million_tokens is None
                    else f"{priced_tokens * max(0.0, float(price_per_million_tokens)) / 1_000_000:.6f} USD"
                )
                job_store.append_step(
                    job_id, step_index=index, tool_names=("document_reindex",),
                    outcome_summary=f"{len(completed)}/{len(ready)} documents · ETA {eta}s · cost {cost_label}",
                )
                job_store.set_usage(job_id, {
                    "input_tokens": int(usage_total.get("prompt_tokens") or usage_total.get("total_tokens") or 0),
                    "output_tokens": 0,
                })

            # Validate owner, IDs, dimensions and coverage before publishing.
            shadow_ids: set[str] = set()
            for shadow in shadow_names:
                for point in await self._scroll(shadow, vectors=True):
                    payload = _point_payload(point)
                    if not self._belongs(payload, owner):
                        raise RuntimeError("document_reindex_owner_validation_failed")
                    if len(_point_vector(point) or []) not in {0, target_dimension}:
                        raise RuntimeError("document_reindex_dimension_validation_failed")
                    shadow_ids.add(f"{_logical_collection(shadow)}|{document_payload_id(payload)}")
            if not completed.issubset(shadow_ids):
                raise RuntimeError("document_reindex_coverage_validation_failed")

            # Publish guides only after the complete shadow generation validates.
            guide_base_collection = self.skill._document_guide_collection_for_user(owner)
            guide_collection = await self.skill._get_collection_for_vector(
                target_dimension, base_collection=guide_base_collection,
            )
            old_guides = [
                point for point in await self._scroll(guide_collection, vectors=True)
                if (
                    f"{_logical_collection(str(_point_payload(point).get('target_collection') or ''))}"
                    f"|{document_payload_id(_point_payload(point))}"
                ) in completed
            ] if await self.skill.qdrant.collection_exists(collection_name=guide_collection) else []
            guide_points: list[PointStruct] = []
            existing_guide_payloads: list[dict[str, Any]] = []
            if hasattr(self.skill, "_document_guide_payloads"):
                existing_guide_payloads = [
                    dict(row)
                    for row in await self.skill._document_guide_payloads(user_id=owner)
                ]
            previous_rows = {
                (
                    _logical_collection(str(row.get("logical_collection") or "")),
                    str(row.get("document_id") or ""),
                ): dict(row)
                for row in ready
            }
            for row in ready:
                document_id = str(row.get("document_id") or "")
                logical = _logical_collection(str(row.get("logical_collection") or ""))
                if f"{logical}|{document_id}" not in completed:
                    continue
                target = next(name for name in sorted(shadow_names) if _logical_collection(name) == logical)
                source_path = Path(str(row["source_path"]))
                payload = source_path.read_bytes()
                filename = str(row.get("document_name") or "document.txt") if str(row.get("source_mode")) == "original" else f"{Path(str(row.get('document_name') or 'document')).stem}.txt"
                prepared = prepare_uploaded_document(filename=filename, data=payload, content_type=str(row.get("source_mime") or "text/plain"))
                guide_text = self.skill._build_document_guide_text(prepared, target_collection=target)
                response = await embedding_client.embed([guide_text], source="document_reindex", operation="document_guide", user_id=owner)
                vector = list(getattr(response, "vectors", [[]])[0])
                if len(vector) != target_dimension:
                    raise RuntimeError("document_reindex_guide_dimension_mismatch")
                await self.skill._ensure_collection_exists(guide_collection, target_dimension)
                guide_points.append(PointStruct(
                    id=hashlib.sha256(f"{guide_collection}|{target}|{owner}|{document_id}".encode("utf-8")).hexdigest()[:32],
                    vector=vector,
                    payload={
                        "text": guide_text, "user_id": owner, "timestamp": _utc_now(),
                        "type": "knowledge", "source": "rag_document_guide",
                        "document_id": document_id, "document_name": str(row.get("document_name") or ""),
                        "guide_summary": prepared.summary, "guide_keywords": list(prepared.keywords),
                        "target_collection": target, "mime_type": str(row.get("source_mime") or ""),
                        "source_type": prepared.source_type, "embedding_model": target_model,
                        "embedding_fingerprint": target_fingerprint, "created_at": _utc_now(), "updated_at": _utc_now(),
                    },
                ))
            old_ids = [_point_id(point) for point in old_guides if _point_id(point) is not None]
            if old_ids:
                await self.skill.qdrant.delete(
                    collection_name=guide_collection,
                    points_selector=PointIdsList(points=[self.skill._coerce_point_id(str(value)) for value in old_ids]),
                    wait=True,
                )
            try:
                if guide_points:
                    await self.skill.qdrant.upsert(collection_name=guide_collection, points=guide_points, wait=True)
                completed_keys = set(completed)
                desired_guides = [
                    row for row in existing_guide_payloads
                    if (
                        f"{_logical_collection(str(row.get('target_collection') or ''))}"
                        f"|{document_payload_id(row)}"
                    ) not in completed_keys
                ]
                desired_guides.extend(dict(point.payload or {}) for point in guide_points)
                meta = await self.skill.rebuild_document_meta_catalog(
                    user_id=owner,
                    embedding_client=embedding_client,
                    guides=desired_guides,
                )
                if (
                    str(meta.get("status") or "").lower() != "active"
                    or int(meta.get("documents") or 0) < len(desired_guides)
                ):
                    raise RuntimeError(str(meta.get("error") or "document_meta_rebuild_failed"))
            except Exception:
                if guide_points:
                    await self.skill.qdrant.delete(
                        collection_name=guide_collection,
                        points_selector=PointIdsList(points=[self.skill._coerce_point_id(str(point.id)) for point in guide_points]),
                        wait=True,
                    )
                if old_guides:
                    await self.skill.qdrant.upsert(
                        collection_name=guide_collection,
                        points=[PointStruct(id=_point_id(point), vector=_point_vector(point), payload=_point_payload(point)) for point in old_guides],
                        wait=True,
                    )
                raise

            for row in ready:
                document_id = str(row.get("document_id") or "")
                logical = _logical_collection(str(row.get("logical_collection") or ""))
                if f"{logical}|{document_id}" not in completed:
                    continue
                shadow = next(name for name in sorted(shadow_names) if _logical_collection(name) == logical)
                old = tuple(str(value) for value in row.get("physical_collections") or [])
                self.store.update_generation(
                    owner=owner, document_id=document_id, logical_collection=logical,
                    physical_collections=(shadow,), fingerprint=target_fingerprint,
                    dimension=target_dimension, generation=generation,
                    fallback_collections=tuple(dict.fromkeys((*old, *(row.get("fallback_collections") or [])))),
                )
            try:
                if not clean_collection and callable(activation_callback):
                    activated = activation_callback()
                    if inspect.isawaitable(activated):
                        await activated
            except Exception:
                for (logical, document_id), row in previous_rows.items():
                    self.store.update_generation(
                        owner=owner, document_id=document_id, logical_collection=logical,
                        physical_collections=tuple(row.get("physical_collections") or (logical,)),
                        fingerprint=str(row.get("embedding_fingerprint") or ""),
                        dimension=int(row.get("embedding_dimension") or 0),
                        generation=str(row.get("active_generation") or ""),
                        fallback_collections=tuple(row.get("fallback_collections") or ()),
                    )
                if guide_points:
                    await self.skill.qdrant.delete(
                        collection_name=guide_collection,
                        points_selector=PointIdsList(points=[self.skill._coerce_point_id(str(point.id)) for point in guide_points]),
                        wait=True,
                    )
                if old_guides:
                    await self.skill.qdrant.upsert(
                        collection_name=guide_collection,
                        points=[PointStruct(id=_point_id(point), vector=_point_vector(point), payload=_point_payload(point)) for point in old_guides],
                        wait=True,
                    )
                await self.skill.rebuild_document_meta_catalog(user_id=owner)
                raise
            self.skill._invalidate_document_inventory_cache()
            self.store.save_reindex_run({
                "run_id": run_identifier, "owner": owner, "logical_collection": clean_collection,
                "target_model": target_model, "target_fingerprint": target_fingerprint,
                "target_dimension": target_dimension, "shadow_collections": sorted(shadow_names),
                "completed_documents": sorted(completed), "status": "done",
            })
            result = f"{len(completed)} documents re-embedded · old generation retained"
            job_store.set_terminal(job_id, status="done", result=result)
            return {"status": "done", "run_id": run_identifier, "documents": len(completed), "result": result}
        except Exception as exc:
            self.store.save_reindex_run({
                "run_id": run_identifier, "owner": owner, "logical_collection": clean_collection,
                "target_model": target_model, "target_fingerprint": target_fingerprint,
                "target_dimension": target_dimension, "shadow_collections": sorted(shadow_names),
                "completed_documents": sorted(completed), "status": "error", "error": f"{type(exc).__name__}: {exc}",
            })
            job_store.set_terminal(job_id, status="error", result=f"document_reindex_failed: {type(exc).__name__}")
            raise

    def _hook(self, phase: str, operation: dict[str, Any]) -> None:
        if self.phase_hook is not None:
            self.phase_hook(phase, operation)

    async def _collection_names(self) -> list[str]:
        response = await self.skill.qdrant.get_collections()
        return sorted(
            str(getattr(item, "name", item.get("name", "") if isinstance(item, Mapping) else "") or "").strip()
            for item in getattr(response, "collections", response.get("collections", []) if isinstance(response, Mapping) else [])
            if str(getattr(item, "name", item.get("name", "") if isinstance(item, Mapping) else "") or "").strip()
        )

    async def _scroll(self, collection: str, *, vectors: bool = False) -> list[Any]:
        rows: list[Any] = []
        offset = None
        while True:
            batch, next_offset = await self.skill.qdrant.scroll(
                collection_name=collection, limit=200, offset=offset,
                with_payload=True, with_vectors=vectors,
            )
            rows.extend(batch or [])
            if next_offset is None:
                return rows
            offset = next_offset

    @staticmethod
    def _belongs(payload: dict[str, Any], owner: str) -> bool:
        return payload_user_matches(payload.get("user_id"), owner)

    @staticmethod
    def _matches_document(payload: dict[str, Any], document_id: str, document_name: str) -> bool:
        return bool(
            (document_id and document_payload_id(payload) == document_id)
            or (document_name and document_payload_name(payload) == document_name)
        )

    async def register_upload(
        self,
        *,
        owner: str,
        document: Any,
        metadata: Mapping[str, Any],
        source_mode: str = "off",
        original_bytes: bytes = b"",
        source_quota_bytes: int = DEFAULT_SOURCE_QUOTA_BYTES,
    ) -> None:
        physical = str(metadata.get("collection") or "").strip()
        if not physical:
            return
        dimension = await self.skill._get_collection_vector_size(physical) or 0
        source = self.retain_source(
            owner=owner, collection=physical, document=document, mode=source_mode,
            original_bytes=original_bytes, quota_bytes=source_quota_bytes,
        )
        self.register_source_manifest(
            owner=owner, collection=physical, document=document, source=source,
            chunk_count=int(metadata.get("chunk_count") or len(getattr(document, "chunks", ()) or ())),
            embedding_fingerprint=str(metadata.get("embedding_fingerprint") or self.skill._active_embedding_fingerprint()),
            embedding_dimension=int(dimension),
        )

    async def backfill_manifest(self, *, force: bool = False) -> dict[str, Any]:
        """Read Qdrant and populate SQLite only; never mutate Qdrant."""
        schema_version = 2
        completed = self.store.completed_backfill(schema_version)
        if completed is not None and not force:
            return {
                **completed,
                "backfill_skipped": True,
                "skip_reason": "schema_already_backfilled",
                "qdrant_mutations": 0,
            }
        started = _utc_now()
        report: dict[str, Any] = {
            "schema_version": schema_version,
            "run_id": str(uuid4()), "started_at": started, "registered": 0, "skipped": [], "collections": 0,
            "qdrant_mutations": 0,
        }
        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        try:
            names = await self._collection_names()
            document_names = [name for name in names if is_document_collection_name(name)]
            report["collections"] = len(document_names)
            for collection in document_names:
                dimension = await self.skill._get_collection_vector_size(collection) or 0
                for point in await self._scroll(collection):
                    payload = _point_payload(point)
                    owner = str(payload.get("user_id") or "").strip()
                    document_id = document_payload_id(payload)
                    if not owner or not document_id:
                        report["skipped"].append({"collection": collection, "point_id": str(_point_id(point) or ""), "reason": "owner_or_document_id_missing"})
                        continue
                    logical = _logical_collection(collection)
                    key = (owner, document_id, logical)
                    row = grouped.setdefault(key, {
                        "owner": owner, "document_id": document_id,
                        "document_name": document_payload_name(payload), "logical_collection": logical,
                        "physical_collections": set(), "chunk_count": 0,
                        "embedding_fingerprint": str(payload.get("embedding_fingerprint") or ""),
                        "embedding_dimension": dimension, "source_mime": str(payload.get("mime_type") or ""),
                        "created_at": _payload_timestamp(
                            payload.get("uploaded_at") or payload.get("created_at") or payload.get("timestamp")
                        ),
                    })
                    row["physical_collections"].add(collection)
                    row["chunk_count"] += 1
            for row in grouped.values():
                self.store.upsert_document(DocumentManifestRecord(
                    **{
                        **row,
                        "physical_collections": tuple(sorted(row["physical_collections"])),
                        "discovered_by": "backfill" if row.get("created_at") else "backfill_unknown_time",
                    }
                ))
                report["registered"] += 1
        except Exception as exc:  # report, never mutate or block startup
            report["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        report["finished_at"] = _utc_now()
        report["skipped_count"] = len(report["skipped"])
        self.store.record_backfill(report)
        report_path = self.project_root / "data" / "modules" / "document_memory" / "backfill-report.json"
        try:
            report_path.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
        except OSError:
            pass
        return report

    async def _matching_points(self, *, owner: str, logical_collection: str,
                               document_id: str = "", document_name: str = "",
                               vectors: bool = False) -> dict[str, list[Any]]:
        logical = _logical_collection(logical_collection)
        result: dict[str, list[Any]] = {}
        for collection in await self._collection_names():
            document_family = is_document_collection_name(collection) and _logical_collection(collection) == logical
            catalog_family = is_document_guide_collection_name(collection, "aria_doc_guides") or is_document_meta_collection_name(collection)
            if not document_family and not catalog_family:
                continue
            matches: list[Any] = []
            for point in await self._scroll(collection, vectors=vectors):
                payload = _point_payload(point)
                if not self._belongs(payload, owner):
                    continue
                target = _logical_collection(str(payload.get("target_collection") or collection))
                if target != logical:
                    continue
                if document_id or document_name:
                    if not self._matches_document(payload, document_id, document_name):
                        continue
                elif not document_family and not str(payload.get("document_id") or payload.get("document_name") or "").strip():
                    continue
                matches.append(point)
            if matches:
                result[collection] = matches
        return result

    async def preview_delete(self, *, owner: str, collection: str, document_id: str = "",
                             document_name: str = "", collection_wide: bool = False) -> dict[str, Any]:
        grouped = await self._matching_points(
            owner=owner, logical_collection=collection,
            document_id="" if collection_wide else document_id,
            document_name="" if collection_wide else document_name,
        )
        chunk_points = sum(len(rows) for name, rows in grouped.items() if is_document_collection_name(name))
        catalog_points = sum(len(rows) for name, rows in grouped.items() if not is_document_collection_name(name))
        snapshots: list[dict[str, Any]] = []
        if hasattr(self.skill.qdrant, "list_snapshots"):
            for physical in sorted(grouped):
                try:
                    for snapshot in await self.skill.qdrant.list_snapshots(collection_name=physical) or []:
                        snapshots.append({
                            "collection": physical,
                            "name": str(getattr(snapshot, "name", "") or ""),
                            "size": int(getattr(snapshot, "size", 0) or 0),
                        })
                except Exception:
                    continue
        return {
            "owner": owner, "logical_collection": _logical_collection(collection),
            "document_id": document_id, "document_name": document_name,
            "collection_wide": bool(collection_wide),
            "physical_collections": sorted(grouped), "chunk_points": chunk_points,
            "catalog_points": catalog_points,
            "point_ids": {name: [str(_point_id(point)) for point in rows] for name, rows in grouped.items()},
            "managed_snapshots": snapshots,
            "external_backups_remain": True,
        }

    def _manifest_sources_for_target(
        self, *, owner: str, collection: str, document_id: str, document_name: str, collection_wide: bool,
    ) -> list[dict[str, Any]]:
        rows = self.store.list_documents(owner, collection)
        if collection_wide:
            return rows
        return [
            row for row in rows
            if (document_id and str(row.get("document_id") or "") == document_id)
            or (document_name and str(row.get("document_name") or "") == document_name)
        ]

    def _bundle_path(self, operation_id: str, owner: str) -> Path:
        directory = self.rollback_root / slug_user_id(owner)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            directory.chmod(0o700)
        except OSError:
            pass
        return directory / f"{operation_id}.json.gz"

    async def _stage_bundle(self, operation: dict[str, Any]) -> tuple[Path, dict[str, list[Any]]]:
        preview = dict(operation.get("preview") or {})
        grouped = await self._matching_points(
            owner=str(operation["owner"]), logical_collection=str(operation["target_collection"]),
            document_id="" if preview.get("collection_wide") else str(operation.get("target_document_id") or ""),
            document_name="" if preview.get("collection_wide") else str(operation.get("target_document_name") or ""),
            vectors=True,
        )
        payload = {
            "operation_id": operation["operation_id"], "created_at": _utc_now(),
            "points": {
                collection: [
                    {"id": _point_id(point), "payload": _json_safe(_point_payload(point)), "vector": _json_safe(_point_vector(point))}
                    for point in rows
                ] for collection, rows in grouped.items()
            },
            "sources": [],
        }
        for row in self._manifest_sources_for_target(
            owner=str(operation["owner"]), collection=str(operation["target_collection"]),
            document_id="" if preview.get("collection_wide") else str(operation.get("target_document_id") or ""),
            document_name="" if preview.get("collection_wide") else str(operation.get("target_document_name") or ""),
            collection_wide=bool(preview.get("collection_wide")),
        ):
            source_path = Path(str(row.get("source_path") or ""))
            if source_path.is_file():
                payload["sources"].append({
                    "document_id": str(row.get("document_id") or ""),
                    "logical_collection": str(row.get("logical_collection") or ""),
                    "filename": source_path.name,
                    "payload_b64": base64.b64encode(source_path.read_bytes()).decode("ascii"),
                })
        path = self._bundle_path(str(operation["operation_id"]), str(operation["owner"]))
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        with gzip.open(temporary, "wt", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, separators=(",", ":"))
        os.replace(temporary, path)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return path, grouped

    async def _delete_group(self, grouped: dict[str, list[Any]], *, documents: bool) -> int:
        removed = 0
        for collection, rows in grouped.items():
            if is_document_collection_name(collection) != documents:
                continue
            ids = [_point_id(point) for point in rows if _point_id(point) is not None]
            if ids:
                await self.skill.qdrant.delete(
                    collection_name=collection,
                    points_selector=PointIdsList(points=[self.skill._coerce_point_id(str(item)) for item in ids]),
                    wait=True,
                )
                removed += len(ids)
        return removed

    async def _drop_empty_after_delete(
        self, *, logical: str, collection_wide: bool, allow_snapshot_delete: bool = False,
    ) -> list[str]:
        removed: list[str] = []
        for collection in await self._collection_names():
            is_target_document = is_document_collection_name(collection) and _logical_collection(collection) == logical
            is_catalog = is_document_guide_collection_name(collection, "aria_doc_guides") or is_document_meta_collection_name(collection)
            if not is_catalog and not (is_target_document and collection_wide):
                continue
            if await self._scroll(collection):
                continue
            snapshots = []
            if hasattr(self.skill.qdrant, "list_snapshots"):
                try:
                    snapshots = list(await self.skill.qdrant.list_snapshots(collection_name=collection) or [])
                except Exception:
                    snapshots = []
            if snapshots and not allow_snapshot_delete:
                continue
            if snapshots and allow_snapshot_delete and hasattr(self.skill.qdrant, "delete_snapshot"):
                for snapshot in snapshots:
                    name = str(getattr(snapshot, "name", "") or "")
                    if name:
                        await self.skill.qdrant.delete_snapshot(collection_name=collection, snapshot_name=name)
            await self.skill.qdrant.delete_collection(collection_name=collection)
            removed.append(collection)
        return removed

    async def delete_document(self, *, owner: str, collection: str, document_id: str = "",
                              document_name: str = "", collection_wide: bool = False,
                              delete_snapshots: bool = False,
                              snapshot_confirmation: str = "") -> LifecycleResult:
        logical = _logical_collection(collection)
        operation_type = "delete_collection" if collection_wide else "delete_document"
        operation = self.store.pending_operation(
            owner=owner, operation_type=operation_type, collection=logical,
            document_id="" if collection_wide else document_id,
            document_name="" if collection_wide else document_name,
        )
        if not operation:
            preview = await self.preview_delete(
                owner=owner, collection=logical, document_id=document_id,
                document_name=document_name, collection_wide=collection_wide,
            )
            operation = self.store.create_operation(
                owner=owner, operation_type=operation_type, collection=logical,
                document_id="" if collection_wide else document_id,
                document_name="" if collection_wide else document_name,
                preview=preview,
            )
        operation_id = str(operation["operation_id"])
        checkpoint = dict(operation.get("checkpoint") or {})
        try:
            phase = str(operation.get("phase") or "planned")
            if phase == "planned":
                self._hook("planned", operation)
                bundle_path, grouped = await self._stage_bundle(operation)
                checkpoint.update(staged_collections=sorted(grouped), staged_at=_utc_now())
                self.store.update_operation(operation_id, phase="staged", status="running", checkpoint=checkpoint, rollback_bundle=str(bundle_path), error="")
                phase = "staged"
            if phase == "staged":
                self._hook("staged", operation)
                grouped = await self._matching_points(
                    owner=owner, logical_collection=logical,
                    document_id="" if collection_wide else document_id,
                    document_name="" if collection_wide else document_name,
                )
                checkpoint["removed_catalog_entries"] = int(checkpoint.get("removed_catalog_entries") or 0) + await self._delete_group(grouped, documents=False)
                self.store.update_operation(operation_id, phase="catalogs_updated", checkpoint=checkpoint, error="")
                phase = "catalogs_updated"
            if phase == "catalogs_updated":
                self._hook("catalogs_updated", operation)
                grouped = await self._matching_points(
                    owner=owner, logical_collection=logical,
                    document_id="" if collection_wide else document_id,
                    document_name="" if collection_wide else document_name,
                )
                checkpoint["removed_chunks"] = int(checkpoint.get("removed_chunks") or 0) + await self._delete_group(grouped, documents=True)
                self.skill._invalidate_document_inventory_cache()
                checkpoint["removed_collections"] = sorted(set(
                    list(checkpoint.get("removed_collections") or [])
                    + await self._drop_empty_after_delete(
                        logical=logical,
                        collection_wide=collection_wide,
                        allow_snapshot_delete=bool(delete_snapshots and snapshot_confirmation == "DELETE DOCUMENT SNAPSHOTS"),
                    )
                ))
                self.store.update_operation(operation_id, phase="chunks_deleted", checkpoint=checkpoint, error="")
                phase = "chunks_deleted"
            if phase == "chunks_deleted":
                self._hook("chunks_deleted", operation)
                source_rows = self._manifest_sources_for_target(
                    owner=owner, collection=logical,
                    document_id="" if collection_wide else document_id,
                    document_name="" if collection_wide else document_name,
                    collection_wide=collection_wide,
                )
                removed_source_bytes = 0
                for row in source_rows:
                    source_path = Path(str(row.get("source_path") or ""))
                    if not source_path.is_file():
                        continue
                    removed_source_bytes += int(source_path.stat().st_size)
                    source_path.unlink()
                    with suppress(OSError):
                        source_path.parent.rmdir()
                checkpoint["removed_source_bytes"] = removed_source_bytes
                self.store.update_operation(operation_id, phase="source_deleted", checkpoint=checkpoint, error="")
                phase = "source_deleted"
            if phase == "source_deleted":
                remaining_group = await self._matching_points(
                    owner=owner, logical_collection=logical,
                    document_id="" if collection_wide else document_id,
                    document_name="" if collection_wide else document_name,
                )
                remaining = tuple(f"{name}:{len(rows)}" for name, rows in sorted(remaining_group.items()))
                if remaining:
                    raise RuntimeError("document_lifecycle_zero_hit_verification_failed: " + ", ".join(remaining))
                self._hook("verified", operation)
                exact_preview = dict(operation.get("preview") or {})
                checkpoint["removed_chunks"] = int(exact_preview.get("chunk_points") or 0)
                checkpoint["removed_catalog_entries"] = int(exact_preview.get("catalog_points") or 0)
                if collection_wide:
                    self.store.remove_collection(owner, logical)
                else:
                    manifest_id = document_id
                    if not manifest_id:
                        for row in self.store.list_documents(owner, logical):
                            if str(row.get("document_name") or "") == document_name:
                                manifest_id = str(row.get("document_id") or "")
                                break
                    if manifest_id:
                        self.store.remove_document(owner, manifest_id, logical)
                persisted = self.store.get_operation(operation_id) or {}
                bundle = Path(str(operation.get("rollback_bundle") or persisted.get("rollback_bundle") or ""))
                try:
                    if bundle.is_file():
                        bundle.unlink()
                except FileNotFoundError:
                    pass
                self.store.update_operation(operation_id, phase="verified", status="done", checkpoint=checkpoint, rollback_bundle="", error="")
            return LifecycleResult(
                True, operation_id, "done", "verified",
                removed_chunks=int(checkpoint.get("removed_chunks") or 0),
                removed_catalog_entries=int(checkpoint.get("removed_catalog_entries") or 0),
            )
        except Exception as exc:
            current = self.store.get_operation(operation_id) or operation
            self.store.update_operation(operation_id, status="partial", error=f"{type(exc).__name__}: {exc}")
            return LifecycleResult(
                False, operation_id, "partial", str(current.get("phase") or "planned"),
                removed_chunks=int(checkpoint.get("removed_chunks") or 0),
                removed_catalog_entries=int(checkpoint.get("removed_catalog_entries") or 0),
                error=f"{type(exc).__name__}: {str(exc)[:500]}",
            )

    async def rollback(self, operation_id: str) -> LifecycleResult:
        operation = self.store.get_operation(operation_id)
        if not operation:
            return LifecycleResult(False, operation_id, "missing", "planned", error="operation_not_found")
        path = Path(str(operation.get("rollback_bundle") or ""))
        if not path.is_file():
            return LifecycleResult(False, operation_id, "partial", str(operation.get("phase") or "planned"), error="rollback_bundle_missing")
        try:
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                bundle = json.load(handle)
            for collection, rows in dict(bundle.get("points") or {}).items():
                points = [PointStruct(id=row["id"], vector=row["vector"], payload=dict(row.get("payload") or {})) for row in rows]
                if points:
                    exists = await self.skill.qdrant.collection_exists(collection_name=collection)
                    if not exists:
                        first_vector = points[0].vector
                        vector_size = len(first_vector) if isinstance(first_vector, list) else 0
                        if vector_size <= 0:
                            raise RuntimeError(f"rollback_vector_dimension_missing:{collection}")
                        await self.skill._ensure_collection_exists(collection, vector_size)
                    await self.skill.qdrant.upsert(collection_name=collection, points=points, wait=True)
            for source in bundle.get("sources", []) or []:
                if not isinstance(source, Mapping):
                    continue
                document_id = str(source.get("document_id") or "")
                logical = str(source.get("logical_collection") or "")
                filename = Path(str(source.get("filename") or "source.bin")).name
                payload = base64.b64decode(str(source.get("payload_b64") or ""), validate=True)
                directory = self._source_document_dir(owner=str(operation["owner"]), collection=logical, document_id=document_id)
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                restored_path = directory / filename
                restored_path.write_bytes(payload)
                restored_path.chmod(0o600)
            self.skill._invalidate_document_inventory_cache()
            self.store.update_operation(operation_id, status="rolled_back", error="")
            return LifecycleResult(True, operation_id, "rolled_back", str(operation.get("phase") or "planned"))
        except Exception as exc:
            self.store.update_operation(operation_id, status="partial", error=f"rollback_failed: {exc}")
            return LifecycleResult(False, operation_id, "partial", str(operation.get("phase") or "planned"), error=f"rollback_failed: {exc}")

    async def point_is_document(self, *, owner: str, collection: str, point_id: str) -> bool:
        try:
            rows = await self.skill.qdrant.retrieve(
                collection_name=collection, ids=[self.skill._coerce_point_id(point_id)],
                with_payload=True, with_vectors=False,
            )
        except Exception as exc:
            raise RuntimeError("document_lifecycle_point_check_failed") from exc
        if not rows:
            return False
        payload = _point_payload(rows[0])
        return self._belongs(payload, owner) and bool(document_payload_id(payload) or document_payload_name(payload))

    async def inventory(self, owner: str) -> dict[str, Any]:
        await self.backfill_manifest()
        names = await self._collection_names()
        storage_root = self._qdrant_storage_root()
        documents = self.store.list_documents(owner)
        collections: dict[str, dict[str, Any]] = {}
        for row in documents:
            logical = str(row["logical_collection"])
            group = collections.setdefault(logical, {
                "name": logical, "display_name": "", "documents": [], "chunks": 0,
                "allocated_bytes": 0, "logical_bytes": 0,
                "fingerprints": set(), "physical_collections": set(), "consistent": True,
                "source_modes": set(), "source_bytes": 0,
            })
            group["documents"].append(row)
            group["chunks"] += int(row.get("chunk_count") or 0)
            group["source_modes"].add(str(row.get("source_mode") or "off"))
            group["source_bytes"] += int(row.get("source_size") or 0)
            if row.get("embedding_fingerprint"):
                group["fingerprints"].add(str(row["embedding_fingerprint"]))
            for physical in row.get("physical_collections") or []:
                group["physical_collections"].add(str(physical))
        guide_meta = [name for name in names if is_document_guide_collection_name(name, "aria_doc_guides") or is_document_meta_collection_name(name)]
        management_allocated = management_logical = 0
        for name in guide_meta:
            allocated, logical_bytes = _path_sizes(storage_root / "collections" / name)
            management_allocated += allocated
            management_logical += logical_bytes
        for group in collections.values():
            for physical in sorted(group["physical_collections"]):
                allocated, logical_bytes = _path_sizes(storage_root / "collections" / physical)
                group["allocated_bytes"] += allocated
                group["logical_bytes"] += logical_bytes
            group["fingerprints"] = sorted(group["fingerprints"])
            group["physical_collections"] = sorted(group["physical_collections"])
            group["source_modes"] = sorted(group["source_modes"])
            configured_mode = self.store.source_mode(owner, str(group["name"]))
            group["source_mode"] = configured_mode or (group["source_modes"][0] if len(group["source_modes"]) == 1 else "mixed")
            owner_prefix = f"aria_docs_{slug_user_id(owner)}"
            prefix = owner_prefix + "_"
            raw_suffix = (
                str(owner).replace("_", " ")
                if str(group["name"]) == owner_prefix
                else str(group["name"])[len(prefix):]
                if str(group["name"]).startswith(prefix)
                else str(group["name"])
            )
            display = re.sub(r"[_-]+", " ", raw_suffix).strip()
            group["display_name"] = (
                self.store.collection_display_name(owner, str(group["name"]))
                or (display.title() if display else "Dokumente")
            )
            group["consistent"] = bool(group["documents"]) and all(int(row.get("chunk_count") or 0) > 0 for row in group["documents"])
        return {
            "owner": owner,
            "collections": list(collections.values()),
            "document_count": len(documents),
            "source_bytes": sum(int(row.get("source_size") or 0) for row in documents),
            "shared_management": {
                "allocated_bytes": management_allocated,
                "logical_bytes": management_logical,
                "collections": sorted(guide_meta),
            },
            "checked_at": _utc_now(),
            "incomplete_operations": self.store.list_incomplete_operations(owner),
        }

    def _qdrant_storage_root(self) -> Path:
        configured = os.getenv("ARIA_QDRANT_STORAGE_PATH", "").strip()
        if configured:
            return Path(configured)
        if Path("/qdrant/storage").exists():
            return Path("/qdrant/storage")
        return self.project_root / "data" / "qdrant"

    async def scan_orphans(
        self,
        *,
        owner: str = "",
        known_users: Iterable[str] = (),
        include_unknown_owners: bool = False,
    ) -> dict[str, Any]:
        """Read-only six-way consistency scan. It never writes Qdrant."""
        names = await self._collection_names()
        chunks: dict[tuple[str, str, str], dict[str, Any]] = {}
        guides: dict[tuple[str, str, str], dict[str, Any]] = {}
        meta: dict[tuple[str, str, str], dict[str, Any]] = {}
        empty: list[dict[str, Any]] = []
        dimensions: list[dict[str, Any]] = []
        known = {slug_user_id(value) for value in known_users if str(value).strip()}
        foreign: list[dict[str, Any]] = []
        snapshots: list[dict[str, Any]] = []
        storage_root = self._qdrant_storage_root()
        size_cache: dict[str, tuple[int, int]] = {}
        owner_slug_filter = slug_user_id(owner) if str(owner).strip() else ""
        manifest_rows = self.store.list_documents(owner) if str(owner).strip() else []
        active_physical = {
            str(name) for row in manifest_rows for name in row.get("physical_collections") or []
        }
        fallback_physical = {
            str(name) for row in manifest_rows for name in row.get("fallback_collections") or []
        }
        for collection in names:
            if not (is_document_collection_name(collection) or is_document_guide_collection_name(collection, "aria_doc_guides") or is_document_meta_collection_name(collection)):
                continue
            points = await self._scroll(collection)
            scoped_points = [
                point for point in points
                if not owner_slug_filter
                or payload_user_matches(_point_payload(point).get("user_id"), owner)
                or (
                    include_unknown_owners
                    and known
                    and slug_user_id(str(_point_payload(point).get("user_id") or "")) not in known
                )
            ]
            collection_is_scoped = bool(scoped_points) or (
                not points
                and (
                    not owner_slug_filter
                    or owner_slug_filter in collection.casefold()
                    or include_unknown_owners
                )
            )
            if not collection_is_scoped:
                continue
            if not points:
                allocated, logical = _path_sizes(storage_root / "collections" / collection)
                empty.append({
                    "collection": collection,
                    "allocated_bytes": allocated,
                    "logical_bytes": logical,
                })
            elif (collection in fallback_physical or _DIMENSION_SUFFIX.search(collection)) and collection not in active_physical:
                allocated, logical = _path_sizes(storage_root / "collections" / collection)
                dimensions.append({
                    "collection": collection, "points": len(points),
                    "allocated_bytes": allocated, "logical_bytes": logical,
                    "generation_role": "fallback" if collection in fallback_physical else "orphan",
                })
            for point in scoped_points:
                payload = _point_payload(point)
                if str(payload.get("kind") or "") == "catalog_manifest":
                    continue
                owner = str(payload.get("user_id") or "").strip()
                owner_slug = slug_user_id(owner)
                document_id = document_payload_id(payload)
                target = _logical_collection(str(payload.get("target_collection") or collection))
                if not owner or not document_id:
                    continue
                key = (owner_slug, target, document_id)
                if collection not in size_cache:
                    size_cache[collection] = _path_sizes(storage_root / "collections" / collection)
                allocated_bytes, logical_bytes = size_cache[collection]
                row = {
                    "owner": owner,
                    "collection": target,
                    "document_id": document_id,
                    "document_name": document_payload_name(payload),
                    "allocated_bytes": allocated_bytes,
                    "logical_bytes": logical_bytes,
                }
                if is_document_collection_name(collection):
                    chunks[key] = {**row, "physical_collection": collection}
                elif is_document_guide_collection_name(collection, "aria_doc_guides"):
                    guides[key] = {**row, "physical_collection": collection}
                else:
                    meta[key] = {**row, "physical_collection": collection}
                if include_unknown_owners and known and owner_slug not in known:
                    foreign.append({**row, "physical_collection": collection, "reason": "owner_not_in_security_store"})
            if hasattr(self.skill.qdrant, "list_snapshots"):
                try:
                    response = await self.skill.qdrant.list_snapshots(collection_name=collection)
                    for snapshot in response or []:
                        snapshots.append({
                            "collection": collection,
                            "name": str(getattr(snapshot, "name", "") or ""),
                            "size": int(getattr(snapshot, "size", 0) or 0),
                        })
                except Exception:
                    pass
        def diff(left: dict[Any, Any], right: dict[Any, Any]) -> list[dict[str, Any]]:
            return [left[key] for key in sorted(set(left) - set(right))]
        groups = {
            "chunks_without_guide": diff(chunks, guides),
            "chunks_without_active_meta": diff(chunks, meta),
            "guides_without_chunks": diff(guides, chunks),
            "active_meta_without_chunks": diff(meta, chunks),
            "empty_collections": empty,
            "dimension_candidates": dimensions,
            "unknown_owners": foreign,
            "snapshots": snapshots,
        }
        return {
            "scanned_at": _utc_now(), "read_only": True,
            "groups": groups, "finding_count": sum(len(rows) for rows in groups.values()),
            "recommended_actions": {
                "chunks_without_guide": "reconstruct_guide",
                "chunks_without_active_meta": "rebuild_meta",
                "empty_collections": "delete_empty_collection",
                "guides_without_chunks": "typed_confirmation_required",
                "active_meta_without_chunks": "typed_confirmation_required",
                "dimension_candidates": "typed_confirmation_required",
                "unknown_owners": "typed_confirmation_required",
                "snapshots": "typed_confirmation_required",
            },
        }

    @staticmethod
    def orphan_preview_token(scan: Mapping[str, Any]) -> str:
        def without_volatile_sizes(value: Any) -> Any:
            if isinstance(value, Mapping):
                return {
                    str(key): without_volatile_sizes(item)
                    for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
                    if str(key) not in {"allocated_bytes", "logical_bytes"}
                    and not str(key).endswith("_label")
                }
            if isinstance(value, list):
                normalized = [without_volatile_sizes(item) for item in value]
                return sorted(normalized, key=_compact_json)
            return value

        stable = {
            "groups": without_volatile_sizes(scan.get("groups", {})),
            "read_only": bool(scan.get("read_only")),
        }
        return hashlib.sha256(_compact_json(stable).encode("utf-8")).hexdigest()

    async def repair_orphans(
        self,
        *,
        owner: str,
        expected_preview_token: str,
        known_users: Iterable[str] = (),
        actions: Iterable[str] = (),
        typed_confirmations: Mapping[str, str] | None = None,
        include_unknown_owners: bool = False,
    ) -> dict[str, Any]:
        """Apply only explicitly selected repairs after a fresh second preview."""
        selected = {str(value).strip() for value in actions if str(value).strip()}
        scan = await self.scan_orphans(
            owner=owner,
            known_users=known_users,
            include_unknown_owners=include_unknown_owners,
        )
        actual_token = self.orphan_preview_token(scan)
        if not expected_preview_token or expected_preview_token != actual_token:
            return {"ok": False, "error": "orphan_preview_changed", "preview": scan, "preview_token": actual_token}
        confirmations = {str(key): str(value) for key, value in dict(typed_confirmations or {}).items()}
        result: dict[str, Any] = {"ok": True, "actions": [], "errors": [], "preview_token": actual_token}

        if "delete_empty" in selected:
            for row in scan["groups"]["empty_collections"]:
                name = str(row.get("collection") or "")
                try:
                    points = await self._scroll(name)
                    if points:
                        raise RuntimeError("collection_no_longer_empty")
                    await self.skill.qdrant.delete_collection(collection_name=name)
                    result["actions"].append({"action": "delete_empty", "collection": name})
                except Exception as exc:
                    result["ok"] = False
                    result["errors"].append(f"{name}: {type(exc).__name__}: {exc}")

        if "reconstruct_guides" in selected:
            for row in scan["groups"]["chunks_without_guide"]:
                if not payload_user_matches(row.get("owner"), owner):
                    continue
                collection = str(row.get("physical_collection") or row.get("collection") or "")
                document_id = str(row.get("document_id") or "")
                try:
                    candidates = [
                        point for point in await self._scroll(collection, vectors=True)
                        if self._belongs(_point_payload(point), owner)
                        and document_payload_id(_point_payload(point)) == document_id
                    ]
                    if not candidates:
                        raise RuntimeError("complete_chunks_unavailable")
                    indexes = {
                        int(_point_payload(point).get("chunk_index"))
                        for point in candidates
                        if str(_point_payload(point).get("chunk_index", "")).lstrip("-").isdigit()
                    }
                    totals = {
                        int(_point_payload(point).get("chunk_total"))
                        for point in candidates
                        if str(_point_payload(point).get("chunk_total", "")).isdigit()
                    }
                    if len(totals) != 1 or next(iter(totals), 0) <= 0:
                        raise RuntimeError("complete_chunks_unproven")
                    expected_total = next(iter(totals))
                    if indexes != set(range(expected_total)):
                        raise RuntimeError("complete_chunks_unavailable")
                    first = candidates[0]
                    payload = _point_payload(first)
                    vector = _point_vector(first)
                    if not isinstance(vector, list) or not vector:
                        raise RuntimeError("chunk_vector_unavailable")
                    guide_collection = await self.skill._get_collection_for_vector(
                        len(vector), base_collection=self.skill._document_guide_collection_for_user(owner)
                    )
                    guide_id = str(uuid4())
                    guide_payload = {
                        "text": f"Reconstructed document guide: {document_payload_name(payload) or document_id}",
                        "user_id": owner, "timestamp": _utc_now(), "type": "knowledge",
                        "source": "rag_document_guide_reconstructed", "document_id": document_id,
                        "document_name": document_payload_name(payload), "target_collection": collection,
                        "mime_type": str(payload.get("mime_type") or ""),
                        "source_type": str(payload.get("source_type") or ""),
                        "embedding_model": str(payload.get("embedding_model") or ""),
                        "embedding_fingerprint": str(payload.get("embedding_fingerprint") or ""),
                        "reconstructed": True, "reconstructed_at": _utc_now(),
                    }
                    await self.skill.qdrant.upsert(
                        collection_name=guide_collection,
                        points=[PointStruct(id=guide_id, vector=vector, payload=guide_payload)], wait=True,
                    )
                    result["actions"].append({"action": "reconstruct_guide", "document_id": document_id})
                except Exception as exc:
                    result["ok"] = False
                    result["errors"].append(f"{document_id}: {type(exc).__name__}: {exc}")

        if "rebuild_meta" in selected:
            try:
                meta = await self.skill.rebuild_document_meta_catalog(user_id=owner)
                result["actions"].append({"action": "rebuild_meta", "documents": int(meta.get("documents", 0) or 0)})
            except Exception as exc:
                result["ok"] = False
                result["errors"].append(f"rebuild_meta: {type(exc).__name__}: {exc}")

        risky = {
            "delete_dimension_candidates": ("dimension_candidates", "DELETE DIMENSION CANDIDATES"),
            "delete_foreign_owners": ("unknown_owners", "DELETE FOREIGN OWNERS"),
            "delete_chunkless_guides": ("guides_without_chunks", "DELETE CHUNKLESS GUIDES"),
            "delete_snapshots": ("snapshots", "DELETE DOCUMENT SNAPSHOTS"),
        }
        for action, (group, phrase) in risky.items():
            if action not in selected:
                continue
            if confirmations.get(action, "") != phrase:
                result["ok"] = False
                result["errors"].append(f"{action}: confirmation_required")
                continue
            try:
                rows = list(scan["groups"].get(group, []) or [])
                if action == "delete_dimension_candidates":
                    for row in rows:
                        collection = str(row.get("collection") or "")
                        owned = [
                            point for point in await self._scroll(collection)
                            if self._belongs(_point_payload(point), owner)
                        ]
                        ids = [_point_id(point) for point in owned if _point_id(point) is not None]
                        if ids:
                            await self.skill.qdrant.delete(
                                collection_name=collection,
                                points_selector=PointIdsList(points=[self.skill._coerce_point_id(str(item)) for item in ids]),
                                wait=True,
                            )
                        if not await self._scroll(collection):
                            await self.skill.qdrant.delete_collection(collection_name=collection)
                        for manifest_row in self.store.list_documents(owner):
                            fallbacks = tuple(
                                value for value in manifest_row.get("fallback_collections") or []
                                if str(value) != collection
                            )
                            if len(fallbacks) == len(manifest_row.get("fallback_collections") or []):
                                continue
                            self.store.update_generation(
                                owner=owner,
                                document_id=str(manifest_row.get("document_id") or ""),
                                logical_collection=str(manifest_row.get("logical_collection") or ""),
                                physical_collections=tuple(manifest_row.get("physical_collections") or ()),
                                fingerprint=str(manifest_row.get("embedding_fingerprint") or ""),
                                dimension=int(manifest_row.get("embedding_dimension") or 0),
                                generation=str(manifest_row.get("active_generation") or ""),
                                fallback_collections=fallbacks,
                            )
                        result["actions"].append({"action": action, "collection": collection, "removed": len(ids)})
                elif action == "delete_foreign_owners":
                    by_collection: dict[str, list[str | int]] = {}
                    for row in rows:
                        collection = str(row.get("physical_collection") or "")
                        owner_value = str(row.get("owner") or "")
                        document_id = str(row.get("document_id") or "")
                        for point in await self._scroll(collection):
                            payload = _point_payload(point)
                            if str(payload.get("user_id") or "") == owner_value and document_payload_id(payload) == document_id:
                                point_id = _point_id(point)
                                if point_id is not None:
                                    by_collection.setdefault(collection, []).append(point_id)
                    for collection, ids in by_collection.items():
                        await self.skill.qdrant.delete(
                            collection_name=collection,
                            points_selector=PointIdsList(points=[self.skill._coerce_point_id(str(item)) for item in ids]),
                            wait=True,
                        )
                        result["actions"].append({"action": action, "collection": collection, "removed": len(ids)})
                elif action == "delete_chunkless_guides":
                    for row in rows:
                        collection = str(row.get("physical_collection") or "")
                        document_id = str(row.get("document_id") or "")
                        ids = [
                            _point_id(point) for point in await self._scroll(collection)
                            if document_payload_id(_point_payload(point)) == document_id
                            and str(_point_payload(point).get("user_id") or "") == str(row.get("owner") or "")
                            and _point_id(point) is not None
                        ]
                        if ids:
                            await self.skill.qdrant.delete(
                                collection_name=collection,
                                points_selector=PointIdsList(points=[self.skill._coerce_point_id(str(item)) for item in ids]),
                                wait=True,
                            )
                        result["actions"].append({"action": action, "collection": collection, "removed": len(ids)})
                else:
                    if not hasattr(self.skill.qdrant, "delete_snapshot"):
                        raise RuntimeError("snapshot_delete_unavailable")
                    for row in rows:
                        collection = str(row.get("collection") or "")
                        name = str(row.get("name") or "")
                        await self.skill.qdrant.delete_snapshot(collection_name=collection, snapshot_name=name)
                        result["actions"].append({"action": action, "collection": collection, "snapshot": name})
            except Exception as exc:
                result["ok"] = False
                result["errors"].append(f"{action}: {type(exc).__name__}: {exc}")
        return result
