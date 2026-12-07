"""Module-owned SQLite chat store with lossless legacy JSON migration."""
from __future__ import annotations

import copy, hashlib, json, re, sqlite3, threading, uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

class TurnIndex(Protocol):
    def index_turn(self, **payload: object) -> None: ...
    def search(self, owner: str, query: str, limit: int = 50) -> list[str]: ...
    def delete_chat(self, owner: str, chat_id: str) -> None: ...
    def delete_turns(self, owner: str, chat_id: str, turn_ids: list[str]) -> None: ...

def _iso(value: datetime | None = None) -> str:
    return (value or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

class FileChatHistoryStore:
    """Compatibility facade over authoritative chats/turns SQLite tables."""
    def __init__(self, base_dir: Path, max_messages: int = 80, turn_index: TurnIndex | None = None,
                 migrated_title: str = "Bisheriger Verlauf", new_chat_title: str = "Neuer Chat") -> None:
        self.base_dir, self.max_messages, self.turn_index = Path(base_dir), max(2, int(max_messages)), turn_index
        self.migrated_title = str(migrated_title or "Bisheriger Verlauf")
        self.new_chat_title = str(new_chat_title or "Neuer Chat")
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.db_path, self._lock = self.base_dir / "chats.sqlite3", threading.RLock()
        with self._connect():
            pass  # _connect ensures the schema (self-healing), see _ensure_schema

    @staticmethod
    def _safe_user_id(user_id: str) -> str:
        raw = str(user_id or "").strip()
        return re.sub(r"[^A-Za-z0-9_.-]+", "_", raw) if raw else "anonymous"
    def _history_file(self, owner: str) -> Path: return self.base_dir / f"{self._safe_user_id(owner)}.json"
    def _connect(self) -> sqlite3.Connection:
        db=sqlite3.connect(self.db_path,timeout=20); db.row_factory=sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON"); db.execute("PRAGMA journal_mode=WAL")
        self._ensure_schema(db); return db
    def _ensure_schema(self, db: sqlite3.Connection) -> None:
        # Idempotent schema guard run on every connection so the store self-heals when the
        # database file was restored from a backup or seeded externally without the full schema -
        # otherwise GET / 500s on a missing table such as legacy_migrations.
        db.executescript("""
        CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY,owner TEXT NOT NULL,title TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,pinned INTEGER NOT NULL DEFAULT 0,archived_at TEXT,deleted INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS idx_chats_owner_updated ON chats(owner,deleted,updated_at DESC);
        CREATE TABLE IF NOT EXISTS turns(id TEXT PRIMARY KEY,chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,ordinal INTEGER NOT NULL,role TEXT NOT NULL,content TEXT NOT NULL,metadata_json TEXT NOT NULL,created_at TEXT NOT NULL,UNIQUE(chat_id,ordinal));
        CREATE TABLE IF NOT EXISTS active_chats(owner TEXT PRIMARY KEY,chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS legacy_migrations(owner TEXT PRIMARY KEY,source_path TEXT NOT NULL,migrated_at TEXT NOT NULL,turn_count INTEGER NOT NULL,chat_id TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS chat_prompt_queue(owner TEXT NOT NULL,chat_id TEXT NOT NULL,position INTEGER NOT NULL,prompt TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(owner,chat_id,position));
        """)
        columns={str(row[1]) for row in db.execute("PRAGMA table_info(legacy_migrations)")}
        if "source_hash" not in columns: db.execute("ALTER TABLE legacy_migrations ADD COLUMN source_hash TEXT NOT NULL DEFAULT ''")
        # alpha1117: chat folders (nested). ``chats.folder_id`` is NULL for chats outside any folder; no FK on purpose -
        # deleting a folder re-parents its contents (see delete_folder), it never deletes chats.
        db.executescript("""
        CREATE TABLE IF NOT EXISTS chat_folders(id TEXT PRIMARY KEY,owner TEXT NOT NULL,parent_id TEXT,name TEXT NOT NULL,position INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_chat_folders_owner_parent ON chat_folders(owner,parent_id);
        """)
        chat_columns={str(row[1]) for row in db.execute("PRAGMA table_info(chats)")}
        if "folder_id" not in chat_columns: db.execute("ALTER TABLE chats ADD COLUMN folder_id TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS idx_chats_owner_folder ON chats(owner,folder_id)")

    def get_queue(self, owner: str, chat_id: str) -> list[str]:
        owner = self._safe_user_id(owner)
        with self._connect() as db:
            rows = db.execute(
                "SELECT prompt FROM chat_prompt_queue WHERE owner=? AND chat_id=? ORDER BY position",
                (owner, chat_id),
            ).fetchall()
        return [str(row["prompt"]) for row in rows]

    def replace_queue(self, owner: str, chat_id: str, prompts: list[str]) -> None:
        owner = self._safe_user_id(owner)
        with self._lock, self._connect() as db:
            if not db.execute(
                "SELECT 1 FROM chats WHERE id=? AND owner=? AND deleted=0", (chat_id, owner)
            ).fetchone():
                raise KeyError("chat_not_found")
            db.execute("DELETE FROM chat_prompt_queue WHERE owner=? AND chat_id=?", (owner, chat_id))
            now = _iso()
            db.executemany(
                "INSERT INTO chat_prompt_queue(owner,chat_id,position,prompt,created_at) VALUES(?,?,?,?,?)",
                [(owner, chat_id, position, str(prompt), now) for position, prompt in enumerate(prompts)],
            )

    def clear_queue(self, owner: str, chat_id: str) -> None:
        self.replace_queue(owner, chat_id, [])
    def _index(self, owner: str, chat_id: str, turn_id: str, role: str, content: str, metadata: dict[str,Any]) -> None:
        if self.turn_index and content: self.turn_index.index_turn(owner=owner,chat_id=chat_id,turn_id=turn_id,role=role,content=content,metadata=copy.deepcopy(metadata))

    def _migrate_legacy(self, owner: str) -> None:
        owner,path=self._safe_user_id(owner),self._history_file(owner)
        with self._lock,self._connect() as db:
            migration=db.execute("SELECT chat_id,source_hash FROM legacy_migrations WHERE owner=?",(owner,)).fetchone()
            if not path.exists(): return
            try: payload=json.loads(path.read_text(encoding="utf-8"))
            except (OSError,json.JSONDecodeError): return
            source_hash=hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
            if migration and str(migration["source_hash"] or "")==source_hash: return
            rows=[copy.deepcopy(x) for x in payload if isinstance(x,dict)] if isinstance(payload,list) else []
            chat_id,now=(str(migration["chat_id"]) if migration else uuid.uuid4().hex),_iso()
            if migration: db.execute("DELETE FROM turns WHERE chat_id=?",(chat_id,))
            else: db.execute("INSERT INTO chats(id,owner,title,created_at,updated_at,pinned,archived_at,deleted) VALUES(?,?,?,?,?,?,?,0)",(chat_id,owner,self.migrated_title,now,now,0,None))
            for ordinal,row in enumerate(rows):
                role,content=str(row.get("role") or ""),str(row.get("text") or row.get("content") or "")
                metadata=copy.deepcopy(row); metadata.pop("role",None); metadata.pop("text",None); metadata.pop("content",None)
                turn_id=uuid.uuid4().hex
                db.execute("INSERT INTO turns VALUES(?,?,?,?,?,?,?)",(turn_id,chat_id,ordinal,role,content,json.dumps(metadata,ensure_ascii=False),str(row.get("timestamp") or now)))
                self._index(owner,chat_id,turn_id,role,content,metadata)
            db.execute("INSERT OR REPLACE INTO active_chats VALUES(?,?)",(owner,chat_id))
            db.execute("INSERT OR REPLACE INTO legacy_migrations(owner,source_path,migrated_at,turn_count,chat_id,source_hash) VALUES(?,?,?,?,?,?)",(owner,str(path),now,len(rows),chat_id,source_hash))

    def create_chat(self, owner: str, *, title: str="Neuer Chat", make_active: bool=True, folder_id: str|None=None) -> dict[str,Any]:
        owner,chat_id,now=self._safe_user_id(owner),uuid.uuid4().hex,_iso()
        with self._lock,self._connect() as db:
            folder=str(folder_id or "").strip() or None
            if folder and not db.execute("SELECT 1 FROM chat_folders WHERE id=? AND owner=?",(folder,owner)).fetchone(): raise KeyError("chat_folder_not_found")
            db.execute("INSERT INTO chats(id,owner,title,created_at,updated_at,pinned,archived_at,deleted,folder_id) VALUES(?,?,?,?,?,?,?,0,?)",(chat_id,owner,str(title or self.new_chat_title).strip(),now,now,0,None,folder))
            if make_active: db.execute("INSERT OR REPLACE INTO active_chats VALUES(?,?)",(owner,chat_id))
        return self.get_chat(owner,chat_id) or {}
    def _active_chat_id(self, owner: str, *, create: bool=True) -> str|None:
        owner=self._safe_user_id(owner); self._migrate_legacy(owner)
        with self._connect() as db:
            row=db.execute("SELECT chat_id FROM active_chats WHERE owner=?",(owner,)).fetchone()
            if row and db.execute("SELECT 1 FROM chats WHERE id=? AND owner=? AND deleted=0",(row[0],owner)).fetchone(): return str(row[0])
            row=db.execute("SELECT id FROM chats WHERE owner=? AND deleted=0 AND archived_at IS NULL ORDER BY updated_at DESC LIMIT 1",(owner,)).fetchone()
        if row: self.set_active_chat(owner,str(row[0])); return str(row[0])
        return str(self.create_chat(owner)["id"]) if create else None
    def set_active_chat(self, owner: str, chat_id: str) -> None:
        owner=self._safe_user_id(owner)
        with self._connect() as db:
            if not db.execute("SELECT 1 FROM chats WHERE id=? AND owner=? AND deleted=0",(chat_id,owner)).fetchone(): raise KeyError("chat_not_found")
            db.execute("INSERT OR REPLACE INTO active_chats VALUES(?,?)",(owner,chat_id))
    def get_chat(self, owner: str, chat_id: str) -> dict[str,Any]|None:
        with self._connect() as db: row=db.execute("SELECT * FROM chats WHERE id=? AND owner=? AND deleted=0",(chat_id,self._safe_user_id(owner))).fetchone()
        return dict(row) if row else None
    def list_chats(self, owner: str, *, include_archived: bool=False) -> list[dict[str,Any]]:
        owner=self._safe_user_id(owner); self._migrate_legacy(owner); clause="" if include_archived else " AND archived_at IS NULL"
        with self._connect() as db: rows=db.execute(f"SELECT * FROM chats WHERE owner=? AND deleted=0{clause} ORDER BY pinned DESC,updated_at DESC",(owner,)).fetchall()
        return [dict(x) for x in rows]
    def load_history(self, owner: str, *, include_turn_ids: bool = False) -> list[dict[str,Any]]:
        chat_id=self._active_chat_id(owner)
        with self._connect() as db: rows=db.execute("SELECT id,role,content,metadata_json,created_at FROM turns WHERE chat_id=? ORDER BY ordinal",(chat_id,)).fetchall()
        result=[]
        for row in rows:
            metadata=json.loads(row["metadata_json"] or "{}"); item={"role":row["role"],"text":row["content"],**metadata}
            if include_turn_ids: item["turn_id"] = row["id"]
            if "timestamp" not in item and row["created_at"]: item["timestamp"]=row["created_at"]
            result.append(item)
        return result[-self.max_messages:]

    def delete_round(self, owner: str, user_turn_id: str, *, through_end: bool = False) -> dict[str, Any]:
        """Delete an exact user round by durable IDs; never infer a round from text."""
        owner = self._safe_user_id(owner)
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT t.chat_id,t.ordinal FROM turns t JOIN chats c ON c.id=t.chat_id WHERE t.id=? AND t.role='user' AND c.owner=? AND c.deleted=0",
                (user_turn_id, owner),
            ).fetchone()
            if not row:
                raise KeyError("turn_not_found")
            chat_id, ordinal = str(row["chat_id"]), int(row["ordinal"])
            if through_end:
                rows = db.execute("SELECT * FROM turns WHERE chat_id=? AND ordinal>=? ORDER BY ordinal", (chat_id, ordinal)).fetchall()
            else:
                next_user = db.execute("SELECT ordinal FROM turns WHERE chat_id=? AND role='user' AND ordinal>? ORDER BY ordinal LIMIT 1", (chat_id, ordinal)).fetchone()
                stop = int(next_user[0]) if next_user else 1 << 60
                rows = db.execute("SELECT * FROM turns WHERE chat_id=? AND ordinal>=? AND ordinal<? ORDER BY ordinal", (chat_id, ordinal, stop)).fetchall()
            snapshot = {"owner": owner, "chat_id": chat_id, "turns": [dict(item) for item in rows]}
            turn_ids = [str(item["id"]) for item in rows]
            if turn_ids:
                db.executemany("DELETE FROM turns WHERE id=?", [(turn_id,) for turn_id in turn_ids])
                remaining = db.execute("SELECT id FROM turns WHERE chat_id=? ORDER BY ordinal", (chat_id,)).fetchall()
                db.executemany("UPDATE turns SET ordinal=? WHERE id=?", [(index, item["id"]) for index, item in enumerate(remaining)])
                db.execute("UPDATE chats SET updated_at=? WHERE id=?", (_iso(), chat_id))
        if turn_ids and self.turn_index:
            delete_turns = getattr(self.turn_index, "delete_turns", None)
            if callable(delete_turns):
                delete_turns(owner, chat_id, turn_ids)
            else:
                self.turn_index.delete_chat(owner, chat_id)
                for item in self.load_history(owner, include_turn_ids=True):
                    self._index(owner, chat_id, str(item["turn_id"]), str(item["role"]), str(item["text"]), {k: v for k, v in item.items() if k not in {"turn_id", "role", "text"}})
        return snapshot

    def preview_round_deletion(self, owner: str, user_turn_id: str, *, through_end: bool = False) -> dict[str, Any]:
        owner = self._safe_user_id(owner)
        with self._connect() as db:
            row = db.execute("SELECT t.chat_id,t.ordinal FROM turns t JOIN chats c ON c.id=t.chat_id WHERE t.id=? AND t.role='user' AND c.owner=? AND c.deleted=0", (user_turn_id, owner)).fetchone()
            if not row:
                raise KeyError("turn_not_found")
            if through_end:
                rows = db.execute("SELECT id,metadata_json FROM turns WHERE chat_id=? AND ordinal>=? ORDER BY ordinal", (row["chat_id"], row["ordinal"])).fetchall()
            else:
                next_user = db.execute("SELECT ordinal FROM turns WHERE chat_id=? AND role='user' AND ordinal>? ORDER BY ordinal LIMIT 1", (row["chat_id"], row["ordinal"])).fetchone()
                stop = int(next_user[0]) if next_user else 1 << 60
                rows = db.execute("SELECT id,metadata_json FROM turns WHERE chat_id=? AND ordinal>=? AND ordinal<? ORDER BY ordinal", (row["chat_id"], row["ordinal"], stop)).fetchall()
        jobs = []
        for item in rows:
            metadata = json.loads(item["metadata_json"] or "{}")
            job_id = str(metadata.get("agent_job_id") or "").strip()
            if job_id and job_id not in jobs:
                jobs.append(job_id)
        provenance_turn_ids = [str(item["id"]) for item in rows]
        for item in rows:
            metadata = json.loads(item["metadata_json"] or "{}")
            request_id = str(metadata.get("request_id") or "").strip()
            if request_id and request_id not in provenance_turn_ids:
                provenance_turn_ids.append(request_id)
        return {"turn_ids": [str(item["id"]) for item in rows], "provenance_turn_ids": provenance_turn_ids, "agent_job_ids": jobs}

    def restore_deleted_turns(self, owner: str, snapshot: dict[str, Any]) -> None:
        owner, chat_id = self._safe_user_id(owner), str(snapshot.get("chat_id") or "")
        if owner != snapshot.get("owner"):
            raise KeyError("turn_snapshot_owner_mismatch")
        rows = list(snapshot.get("turns") or [])
        with self._lock, self._connect() as db:
            existing = [dict(item) for item in db.execute("SELECT * FROM turns WHERE chat_id=? ORDER BY ordinal", (chat_id,)).fetchall()]
            start = min((int(item["ordinal"]) for item in rows), default=0)
            for item in existing:
                if int(item["ordinal"]) >= start:
                    item["ordinal"] = int(item["ordinal"]) + len(rows)
            combined = sorted(existing + rows, key=lambda item: int(item["ordinal"]))
            db.execute("DELETE FROM turns WHERE chat_id=?", (chat_id,))
            for ordinal, item in enumerate(combined):
                db.execute("INSERT INTO turns VALUES(?,?,?,?,?,?,?)", (item["id"], chat_id, ordinal, item["role"], item["content"], item["metadata_json"], item["created_at"]))
                self._index(owner, chat_id, str(item["id"]), str(item["role"]), str(item["content"]), json.loads(item["metadata_json"] or "{}"))
    def _append_rows(self, owner: str, rows: list[dict[str,Any]], *, notice_key: tuple[str,str]|None=None, collapse_job_id: str="", dedup_terminal_job_id: str="") -> list[dict[str,Any]]:
        owner,chat_id=self._safe_user_id(owner),self._active_chat_id(owner)
        removed_turn_ids: list[str] = []
        insert_ordinal: int | None = None
        with self._lock,self._connect() as db:
            # The Python lock only coordinates one store instance.  BEGIN
            # IMMEDIATE makes ordinal allocation and notice de-duplication one
            # cross-worker SQLite transaction.
            db.execute("BEGIN IMMEDIATE")
            if notice_key and db.execute(
                "SELECT 1 FROM turns WHERE chat_id=? AND json_extract(metadata_json,'$.agent_job_id')=? AND json_extract(metadata_json,'$.agent_job_event_key')=? LIMIT 1",
                (chat_id,notice_key[0],notice_key[1]),
            ).fetchone():
                return self.load_history(owner)
            terminal_notice = db.execute(
                "SELECT id,ordinal FROM turns WHERE chat_id=? AND role='assistant' AND json_extract(metadata_json,'$.agent_job_id')=? AND COALESCE(json_extract(metadata_json,'$.agent_job_notice'),0)=1 AND json_extract(metadata_json,'$.badge_intent') IN ('agent_job_done','agent_job_error','agent_job_cancelled') ORDER BY ordinal LIMIT 1",
                (chat_id, dedup_terminal_job_id),
            ).fetchone() if dedup_terminal_job_id else None
            if terminal_notice:
                rows = [
                    row for row in rows
                    if not (
                        str(row.get("role") or "") == "assistant"
                        and str(row.get("agent_job_id") or "") == dedup_terminal_job_id
                    )
                ]
                insert_ordinal = int(terminal_notice["ordinal"])
                shifted = db.execute(
                    "SELECT id,ordinal FROM turns WHERE chat_id=? AND ordinal>=? ORDER BY ordinal DESC",
                    (chat_id, insert_ordinal),
                ).fetchall()
                db.executemany(
                    "UPDATE turns SET ordinal=? WHERE id=?",
                    [(int(item["ordinal"]) + len(rows), item["id"]) for item in shifted],
                )
            if collapse_job_id and len(rows) == 1:
                existing = db.execute(
                    "SELECT id,ordinal FROM turns WHERE chat_id=? AND role='assistant' AND json_extract(metadata_json,'$.agent_job_id')=? AND COALESCE(json_extract(metadata_json,'$.agent_job_notice'),0)=0 ORDER BY ordinal",
                    (chat_id, collapse_job_id),
                ).fetchall()
                if existing:
                    row = rows[0]
                    role,content=str(row.get("role") or ""),str(row.get("text") or "")
                    metadata=copy.deepcopy(row); metadata.pop("role",None); metadata.pop("text",None)
                    keep_id = str(existing[0]["id"])
                    db.execute(
                        "UPDATE turns SET role=?,content=?,metadata_json=?,created_at=? WHERE id=?",
                        (role,content,json.dumps(metadata,ensure_ascii=False),str(metadata.get("timestamp") or _iso()),keep_id),
                    )
                    removed_turn_ids = [str(item["id"]) for item in existing[1:]]
                    if removed_turn_ids:
                        db.executemany("DELETE FROM turns WHERE id=?", [(turn_id,) for turn_id in removed_turn_ids])
                        remaining = db.execute("SELECT id FROM turns WHERE chat_id=? ORDER BY ordinal", (chat_id,)).fetchall()
                        db.executemany("UPDATE turns SET ordinal=? WHERE id=?", [(index,item["id"]) for index,item in enumerate(remaining)])
                    db.execute("UPDATE chats SET updated_at=? WHERE id=?",(_iso(),chat_id))
                    db.commit()
                    self._index(owner,str(chat_id),keep_id,role,content,metadata)
                    if removed_turn_ids and self.turn_index:
                        delete_turns = getattr(self.turn_index, "delete_turns", None)
                        if callable(delete_turns):
                            delete_turns(owner, str(chat_id), removed_turn_ids)
                    return self.load_history(owner)
            ordinal=insert_ordinal if insert_ordinal is not None else int(db.execute("SELECT COALESCE(MAX(ordinal),-1)+1 FROM turns WHERE chat_id=?",(chat_id,)).fetchone()[0])
            for row in rows:
                role,content=str(row.get("role") or ""),str(row.get("text") or ""); metadata=copy.deepcopy(row); metadata.pop("role",None); metadata.pop("text",None)
                turn_id=uuid.uuid4().hex
                db.execute("INSERT INTO turns VALUES(?,?,?,?,?,?,?)",(turn_id,chat_id,ordinal,role,content,json.dumps(metadata,ensure_ascii=False),str(metadata.get("timestamp") or _iso())))
                self._index(owner,str(chat_id),turn_id,role,content,metadata); ordinal+=1
            db.execute("UPDATE chats SET updated_at=? WHERE id=?",(_iso(),chat_id))
        return self.load_history(owner)
    def append_exchange(self, owner: str, *, user_message: str, assistant_message: str, badge_icon: str, badge_intent: str, badge_tokens: int, badge_cost_usd: str, badge_duration: str, badge_details: list[str]|None=None, request_id: str="", agent_job_id: str="", project_id: str="", pane_id: str="", source_surface: str="", user_images: list[dict[str,str]]|None=None) -> list[dict[str,Any]]:
        now=_iso(); result=self._append_rows(owner,[{"role":"user","text":str(user_message or "").strip(),"project_id":project_id,"pane_id":pane_id,"source_surface":source_surface,"images":copy.deepcopy(user_images or []),"timestamp":now},{"role":"assistant","text":str(assistant_message or "").strip(),"badge_icon":badge_icon,"badge_intent":badge_intent,"badge_tokens":int(badge_tokens or 0),"badge_cost_usd":str(badge_cost_usd or "n/a"),"badge_duration":str(badge_duration or "0.0"),"badge_details":list(badge_details or []),"request_id":request_id,"agent_job_id":agent_job_id,"agent_job_notice":False,"project_id":project_id,"pane_id":pane_id,"source_surface":source_surface,"timestamp":now}],dedup_terminal_job_id=str(agent_job_id or ""))
        chat_id=self._active_chat_id(owner,create=False); chat=self.get_chat(owner,str(chat_id or ""))
        if chat and str(chat.get("title") or "") == "Neuer Chat":
            words=str(user_message or "").strip().split(); self.rename_chat(owner,str(chat_id)," ".join(words[:7])[:72] or "Neuer Chat")
        return result
    def append_assistant_notice(self, owner: str, *, job_id: str, text: str, badge_icon: str, badge_intent: str, badge_tokens: int, badge_cost_usd: str, badge_duration: str, badge_details: list[str]|None=None, request_id: str="", event_key: str="", project_id: str="", pane_id: str="", source_surface: str="") -> list[dict[str,Any]]:
        if self.has_notice(owner,job_id=job_id,event_key=event_key): return self.load_history(owner)
        surface=next((row for row in reversed(self.load_history(owner)) if str(row.get("agent_job_id") or "")==str(job_id or "") and str(row.get("source_surface") or "")),{})
        project_id=str(project_id or surface.get("project_id") or ""); pane_id=str(pane_id or surface.get("pane_id") or ""); source_surface=str(source_surface or surface.get("source_surface") or "")
        terminal = str(badge_intent or "") in {"agent_job_done", "agent_job_error", "agent_job_cancelled"}
        return self._append_rows(owner,[{"role":"assistant","text":str(text or "").strip(),"badge_icon":badge_icon,"badge_intent":badge_intent,"badge_tokens":int(badge_tokens or 0),"badge_cost_usd":badge_cost_usd,"badge_duration":badge_duration,"badge_details":list(badge_details or []),"request_id":request_id,"agent_job_id":job_id,"agent_job_event_key":event_key,"agent_job_notice":True,"project_id":project_id,"pane_id":pane_id,"source_surface":source_surface,"timestamp":_iso()}],notice_key=(str(job_id or ""),str(event_key or "")),collapse_job_id=str(job_id or "") if terminal else "")
    def has_notice(self, owner: str, *, job_id: str, event_key: str) -> bool: return bool(job_id and event_key and any(str(x.get("agent_job_id") or "")==job_id and str(x.get("agent_job_event_key") or "")==event_key for x in self.load_history(owner)))
    # ---- alpha1117: nested chat folders -------------------------------------------------------------------------
    MAX_FOLDER_DEPTH=6
    MAX_FOLDER_NAME=80
    @staticmethod
    def _folder_name(name: str) -> str:
        clean=" ".join(str(name or "").split())[:FileChatHistoryStore.MAX_FOLDER_NAME].strip()
        if not clean: raise ValueError("chat_folder_name_required")
        return clean
    def _folders_by_id(self, db: sqlite3.Connection, owner: str) -> dict[str,dict[str,Any]]:
        return {str(row["id"]):dict(row) for row in db.execute("SELECT * FROM chat_folders WHERE owner=? ORDER BY position,lower(name),created_at",(owner,))}
    @staticmethod
    def _folder_depth(folders: dict[str,dict[str,Any]], folder_id: str|None) -> int:
        depth,seen=0,set()
        while folder_id and folder_id in folders and folder_id not in seen:
            seen.add(folder_id); depth+=1; folder_id=folders[folder_id].get("parent_id")
        return depth
    @staticmethod
    def _folder_height(folders: dict[str,dict[str,Any]], folder_id: str) -> int:
        children={}
        for row in folders.values(): children.setdefault(row.get("parent_id"),[]).append(str(row["id"]))
        def height(node: str, seen: frozenset) -> int:
            if node in seen: return 0
            return 1+max((height(child,seen|{node}) for child in children.get(node,[])),default=0)
        return height(folder_id,frozenset())
    @staticmethod
    def _folder_subtree(folders: dict[str,dict[str,Any]], folder_id: str) -> set[str]:
        found,stack={folder_id},[folder_id]
        while stack:
            node=stack.pop()
            for row in folders.values():
                if row.get("parent_id")==node and str(row["id"]) not in found: found.add(str(row["id"])); stack.append(str(row["id"]))
        return found
    @staticmethod
    def _unique_folder_name(folders: dict[str,dict[str,Any]], parent_id: str|None, name: str, *, exclude: str="") -> str:
        taken={str(row["name"]).casefold() for row in folders.values() if row.get("parent_id")==parent_id and str(row["id"])!=exclude}
        if name.casefold() not in taken: return name
        index=2
        while f"{name} ({index})".casefold() in taken: index+=1
        return f"{name} ({index})"
    def list_folders(self, owner: str) -> list[dict[str,Any]]:
        with self._connect() as db: return list(self._folders_by_id(db,self._safe_user_id(owner)).values())
    def get_folder(self, owner: str, folder_id: str) -> dict[str,Any]|None:
        with self._connect() as db: return self._folders_by_id(db,self._safe_user_id(owner)).get(str(folder_id or ""))
    def create_folder(self, owner: str, name: str, *, parent_id: str|None=None) -> dict[str,Any]:
        owner,clean,parent,now=self._safe_user_id(owner),self._folder_name(name),(str(parent_id or "").strip() or None),_iso()
        with self._lock,self._connect() as db:
            folders=self._folders_by_id(db,owner)
            if parent and parent not in folders: raise KeyError("chat_folder_not_found")
            if self._folder_depth(folders,parent)+1>self.MAX_FOLDER_DEPTH: raise ValueError("chat_folder_depth_exceeded")
            if any(row.get("parent_id")==parent and str(row["name"]).casefold()==clean.casefold() for row in folders.values()): raise ValueError("chat_folder_name_exists")
            folder_id=uuid.uuid4().hex
            position=1+max((int(row.get("position") or 0) for row in folders.values() if row.get("parent_id")==parent),default=0)
            db.execute("INSERT INTO chat_folders(id,owner,parent_id,name,position,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",(folder_id,owner,parent,clean,position,now,now))
        return self.get_folder(owner,folder_id) or {}
    def rename_folder(self, owner: str, folder_id: str, name: str) -> None:
        owner,clean=self._safe_user_id(owner),self._folder_name(name)
        with self._lock,self._connect() as db:
            folders=self._folders_by_id(db,owner); row=folders.get(str(folder_id or ""))
            if not row: raise KeyError("chat_folder_not_found")
            if any(other.get("parent_id")==row.get("parent_id") and str(other["id"])!=str(row["id"]) and str(other["name"]).casefold()==clean.casefold() for other in folders.values()): raise ValueError("chat_folder_name_exists")
            db.execute("UPDATE chat_folders SET name=?,updated_at=? WHERE id=? AND owner=?",(clean,_iso(),row["id"],owner))
    def move_folder(self, owner: str, folder_id: str, parent_id: str|None) -> None:
        owner,parent=self._safe_user_id(owner),(str(parent_id or "").strip() or None)
        with self._lock,self._connect() as db:
            folders=self._folders_by_id(db,owner); row=folders.get(str(folder_id or ""))
            if not row: raise KeyError("chat_folder_not_found")
            if parent and parent not in folders: raise KeyError("chat_folder_not_found")
            if parent and parent in self._folder_subtree(folders,str(row["id"])): raise ValueError("chat_folder_cycle")
            if self._folder_depth(folders,parent)+self._folder_height(folders,str(row["id"]))>self.MAX_FOLDER_DEPTH: raise ValueError("chat_folder_depth_exceeded")
            if row.get("parent_id")==parent: return
            name=str(row["name"])
            if any(other.get("parent_id")==parent and str(other["id"])!=str(row["id"]) and str(other["name"]).casefold()==name.casefold() for other in folders.values()): raise ValueError("chat_folder_name_exists")
            position=1+max((int(other.get("position") or 0) for other in folders.values() if other.get("parent_id")==parent),default=0)
            db.execute("UPDATE chat_folders SET parent_id=?,position=?,updated_at=? WHERE id=? AND owner=?",(parent,position,_iso(),row["id"],owner))
    def delete_folder(self, owner: str, folder_id: str) -> dict[str,int]:
        """Remove a folder. Its sub-folders and chats move up to its parent; no chat is ever deleted."""
        owner=self._safe_user_id(owner)
        with self._lock,self._connect() as db:
            folders=self._folders_by_id(db,owner); row=folders.get(str(folder_id or ""))
            if not row: raise KeyError("chat_folder_not_found")
            parent=row.get("parent_id"); moved_folders=0
            for child in [item for item in folders.values() if item.get("parent_id")==row["id"]]:
                name=self._unique_folder_name({key:value for key,value in folders.items() if key!=row["id"]},parent,str(child["name"]),exclude=str(child["id"]))
                db.execute("UPDATE chat_folders SET parent_id=?,name=?,updated_at=? WHERE id=? AND owner=?",(parent,name,_iso(),child["id"],owner))
                folders[str(child["id"])]={**child,"parent_id":parent,"name":name}; moved_folders+=1
            moved_chats=db.execute("UPDATE chats SET folder_id=? WHERE owner=? AND folder_id=?",(parent,owner,row["id"])).rowcount
            db.execute("DELETE FROM chat_folders WHERE id=? AND owner=?",(row["id"],owner))
        return {"folders":moved_folders,"chats":int(moved_chats or 0)}
    def set_chat_folder(self, owner: str, chat_id: str, folder_id: str|None) -> None:
        """Move one chat into a folder (``None`` = outside any folder). Does not change the chat's recency."""
        owner,folder=self._safe_user_id(owner),(str(folder_id or "").strip() or None)
        with self._lock,self._connect() as db:
            if folder and not db.execute("SELECT 1 FROM chat_folders WHERE id=? AND owner=?",(folder,owner)).fetchone(): raise KeyError("chat_folder_not_found")
            if not db.execute("UPDATE chats SET folder_id=? WHERE id=? AND owner=? AND deleted=0",(folder,chat_id,owner)).rowcount: raise KeyError("chat_not_found")
    def folder_path(self, owner: str, folder_id: str|None) -> list[str]:
        folders={row["id"]:row for row in self.list_folders(owner)}; names,seen=[],set()
        while folder_id and folder_id in folders and folder_id not in seen:
            seen.add(folder_id); names.append(str(folders[folder_id]["name"])); folder_id=folders[folder_id].get("parent_id")
        return list(reversed(names))
    def rename_chat(self, owner: str, chat_id: str, title: str) -> None:
        with self._connect() as db: db.execute("UPDATE chats SET title=?,updated_at=? WHERE id=? AND owner=? AND deleted=0",(str(title).strip() or "Neuer Chat",_iso(),chat_id,self._safe_user_id(owner)))
    def pin_chat(self, owner: str, chat_id: str, pinned: bool=True) -> None:
        with self._connect() as db: db.execute("UPDATE chats SET pinned=?,updated_at=? WHERE id=? AND owner=? AND deleted=0",(int(pinned),_iso(),chat_id,self._safe_user_id(owner)))
    def archive_chat(self, owner: str, chat_id: str, *, archived_at: datetime|None=None) -> None:
        with self._connect() as db: db.execute("UPDATE chats SET archived_at=?,updated_at=? WHERE id=? AND owner=? AND deleted=0",(_iso(archived_at),_iso(),chat_id,self._safe_user_id(owner)))
    def search_chats(self, owner: str, query: str, *, limit: int=50) -> list[dict[str,Any]]:
        owner,query=self._safe_user_id(owner),str(query or "").strip()
        with self._connect() as db: title_ids=[str(x[0]) for x in db.execute("SELECT id FROM chats WHERE owner=? AND deleted=0 AND title LIKE ? LIMIT ?",(owner,f"%{query}%",limit)).fetchall()]
        content_ids=self.turn_index.search(owner,query,limit) if self.turn_index and query else []
        return [chat for cid in list(dict.fromkeys(title_ids+[str(x) for x in content_ids]))[:limit] if (chat:=self.get_chat(owner,cid))]
    def delete_chat(self, owner: str, chat_id: str) -> bool:
        owner=self._safe_user_id(owner)
        with self._connect() as db:
            changed=db.execute("UPDATE chats SET deleted=1,updated_at=? WHERE id=? AND owner=? AND deleted=0",(_iso(),chat_id,owner)).rowcount; db.execute("DELETE FROM active_chats WHERE owner=? AND chat_id=?",(owner,chat_id))
        if changed and self.turn_index: self.turn_index.delete_chat(owner,chat_id)
        return bool(changed)
    def cleanup_archived(self, *, retention_days: int=90, now: datetime|None=None) -> int:
        cutoff=_iso((now or datetime.now(timezone.utc))-timedelta(days=max(1,int(retention_days))))
        with self._connect() as db: rows=db.execute("SELECT owner,id FROM chats WHERE deleted=0 AND archived_at IS NOT NULL AND archived_at<?",(cutoff,)).fetchall()
        for row in rows: self.delete_chat(str(row["owner"]),str(row["id"]))
        return len(rows)
    def archived_count(self) -> int:
        with self._connect() as db: return int(db.execute("SELECT COUNT(*) FROM chats WHERE deleted=0 AND archived_at IS NOT NULL").fetchone()[0])
    def clear_history(self, owner: str) -> None:
        chat_id=self._active_chat_id(owner,create=False)
        if not chat_id: return
        with self._connect() as db: db.execute("DELETE FROM turns WHERE chat_id=?",(chat_id,))
        if self.turn_index: self.turn_index.delete_chat(self._safe_user_id(owner),chat_id)
    def unlink_project(self, owner: str, project_id: str) -> int:
        owner=self._safe_user_id(owner); chat_id=self._active_chat_id(owner); changed=0
        with self._connect() as db:
            rows=db.execute("SELECT id,metadata_json FROM turns WHERE chat_id=?",(chat_id,)).fetchall()
            for row in rows:
                metadata=json.loads(row["metadata_json"] or "{}")
                if str(metadata.get("project_id") or "")!=str(project_id or ""): continue
                metadata.update(project_id="",pane_id="",source_surface=""); db.execute("UPDATE turns SET metadata_json=? WHERE id=?",(json.dumps(metadata,ensure_ascii=False),row["id"])); changed+=1
        return changed
