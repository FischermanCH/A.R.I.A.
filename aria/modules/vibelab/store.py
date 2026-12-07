"""Worker-shared, user-scoped VibeLab state and operation journal."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sqlite3
from threading import RLock
import time
from typing import Any, Iterable
from uuid import uuid4

from aria.modules.platform_primitives.secret_redaction import redact_structure
from aria.modules.platform_primitives.sandbox_paths import clean_extra_paths


_IDENTIFIER_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _bounded(value: object, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _identifier(value: object, limit: int = 120) -> str:
    return _IDENTIFIER_RE.sub("-", _bounded(value, limit)).strip("-._")[:limit]


def _project_slug(value: object) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", str(value or "").lower()).strip("-")[:120] or "project"


def _recorded_worktree_slug(worktree: object, session_id: object) -> str:
    path = Path(str(worktree or ""))
    name = path.name
    session = _project_slug(session_id)
    prefix, suffix = "vibelab-", f"-{session}"
    if path.parent.name != ".aria-vibelab-worktrees" or not name.startswith(prefix) or not name.endswith(suffix):
        return ""
    return _project_slug(name[len(prefix):-len(suffix)])


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _dict(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    try:
        row = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(row) if isinstance(row, dict) else {}


def _list(value: object) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    try:
        row = json.loads(str(value or "[]"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return list(row) if isinstance(row, list) else []


class VibeLabStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects(
                    project_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, name TEXT NOT NULL,
                    project_slug TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    coding_agent_ref TEXT NOT NULL DEFAULT '', repo_relative_path TEXT NOT NULL,
                    default_pane_type TEXT NOT NULL DEFAULT 'llm', autonomy TEXT NOT NULL DEFAULT 'L0',
                    llm_profile TEXT NOT NULL DEFAULT '', quota_bytes INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active', auto_archive_days INTEGER NOT NULL DEFAULT 7,
                    project_folder TEXT NOT NULL DEFAULT '',
                    thinking_mode TEXT NOT NULL DEFAULT 'concise',
                    default_model TEXT NOT NULL DEFAULT '',
                    default_effort TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_model_cache(
                    agent_ref TEXT PRIMARY KEY, models TEXT NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vibelab_projects_owner ON projects(owner_id, updated_at DESC);
                CREATE TABLE IF NOT EXISTS workspaces(
                    workspace_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, name TEXT NOT NULL,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vibelab_workspaces_owner
                ON workspaces(owner_id, updated_at DESC);
                CREATE TABLE IF NOT EXISTS layouts(
                    owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL, pane_count INTEGER NOT NULL,
                    ratios TEXT NOT NULL, active_pane INTEGER NOT NULL, revision INTEGER NOT NULL,
                    variant TEXT NOT NULL DEFAULT 'single',
                    updated_at REAL NOT NULL, PRIMARY KEY(owner_id, workspace_id),
                    FOREIGN KEY(workspace_id) REFERENCES workspaces(workspace_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS panes(
                    pane_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    bound_project_id TEXT NOT NULL DEFAULT '', pane_index INTEGER NOT NULL, pane_type TEXT NOT NULL, profile TEXT NOT NULL DEFAULT '',
                    conversation_ref TEXT NOT NULL DEFAULT '', metrics_visible INTEGER NOT NULL DEFAULT 0,
                    model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    UNIQUE(owner_id, workspace_id, pane_index),
                    FOREIGN KEY(workspace_id) REFERENCES workspaces(workspace_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS uploads(
                    upload_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, project_id TEXT NOT NULL,
                    filename TEXT NOT NULL, size_bytes INTEGER NOT NULL, mime_type TEXT NOT NULL,
                    sha256 TEXT NOT NULL, remote_path TEXT NOT NULL, status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_vibelab_uploads_owner_project ON uploads(owner_id, project_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS coding_agents(
                    ref TEXT PRIMARY KEY, ssh_ref TEXT NOT NULL, agent_type TEXT NOT NULL,
                    binary_path TEXT NOT NULL, allowed_roots TEXT NOT NULL, default_autonomy TEXT NOT NULL,
                    budget_usd REAL NOT NULL, capability_snapshot TEXT NOT NULL DEFAULT '{}',
                    quota_snapshot TEXT NOT NULL DEFAULT '{}',
                    inactivity_timeout_seconds INTEGER NOT NULL DEFAULT 600,
                    total_timeout_seconds INTEGER NOT NULL DEFAULT 3600,
                    handover_hint_usd REAL NOT NULL DEFAULT 1.0,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dev_events(
                    event_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, project_id TEXT NOT NULL,
                    event_type TEXT NOT NULL, summary TEXT NOT NULL, decision TEXT NOT NULL,
                    change_set TEXT NOT NULL, outcome TEXT NOT NULL, artifact_ref TEXT NOT NULL,
                    embedding_fingerprint TEXT NOT NULL,
                    generation TEXT NOT NULL DEFAULT 'stage1', created_at REAL NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_vibelab_dev_owner_project ON dev_events(owner_id, project_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS operations(
                    operation_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, project_id TEXT NOT NULL,
                    operation_type TEXT NOT NULL, status TEXT NOT NULL, phase TEXT NOT NULL,
                    checkpoint TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_sessions(
                    session_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, project_id TEXT NOT NULL,
                    pane_id TEXT NOT NULL, agent_ref TEXT NOT NULL, agent_type TEXT NOT NULL,
                    autonomy TEXT NOT NULL, branch TEXT NOT NULL, worktree TEXT NOT NULL,
                    prompt TEXT NOT NULL, status TEXT NOT NULL, result TEXT NOT NULL DEFAULT '',
                    cost_usd REAL NOT NULL DEFAULT 0, provider_thread_id TEXT NOT NULL DEFAULT '',
                    base_commit TEXT NOT NULL DEFAULT '', diagnostic TEXT NOT NULL DEFAULT '{}',
                    last_event_at REAL NOT NULL DEFAULT 0, archived_at REAL,
                    archive_reason TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '',
                    model_used TEXT NOT NULL DEFAULT '', effort_used TEXT NOT NULL DEFAULT '',
                    token_count INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vibelab_agent_sessions
                ON agent_sessions(owner_id,project_id,updated_at DESC);
                CREATE TABLE IF NOT EXISTS agent_events(
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                    event_type TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_approvals(
                    approval_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL, owner_id TEXT NOT NULL, request_id TEXT NOT NULL,
                    token TEXT NOT NULL, action TEXT NOT NULL, state TEXT NOT NULL,
                    reason TEXT NOT NULL, created_at REAL NOT NULL, decided_at REAL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_vibelab_agent_approval_token
                ON agent_approvals(owner_id,token) WHERE token<>'';
                CREATE TABLE IF NOT EXISTS agent_session_grants(
                    session_id TEXT NOT NULL, action_fingerprint TEXT NOT NULL,
                    created_at REAL NOT NULL, PRIMARY KEY(session_id,action_fingerprint)
                );
                CREATE TABLE IF NOT EXISTS pane_prompt_queue(
                    owner TEXT NOT NULL, project_id TEXT NOT NULL, pane_id TEXT NOT NULL,
                    position INTEGER NOT NULL, prompt TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(owner,project_id,pane_id,position)
                );
                """
            )
            layout_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(layouts)").fetchall()
            }
            if "workspace_id" not in layout_columns:
                # alpha1094: every former project-owned layout becomes a
                # same-named workspace. Pane project bindings are preserved;
                # only their grouping authority moves to workspace_id.
                now = time.time()
                legacy_layouts = connection.execute(
                    "SELECT l.*,p.name FROM layouts l JOIN projects p "
                    "ON p.owner_id=l.owner_id AND p.project_id=l.project_id"
                ).fetchall()
                connection.executemany(
                    "INSERT OR IGNORE INTO workspaces(workspace_id,owner_id,name,created_at,updated_at) "
                    "VALUES(?,?,?,?,?)",
                    [
                        (str(row["project_id"]), str(row["owner_id"]), str(row["name"]), now, now)
                        for row in legacy_layouts
                    ],
                )
                connection.commit()
                connection.execute("PRAGMA foreign_keys=OFF")
                connection.executescript(
                    """
                    ALTER TABLE layouts RENAME TO layouts_alpha1093;
                    ALTER TABLE panes RENAME TO panes_alpha1093;
                    CREATE TABLE layouts(
                        owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                        pane_count INTEGER NOT NULL, ratios TEXT NOT NULL,
                        active_pane INTEGER NOT NULL, revision INTEGER NOT NULL,
                        variant TEXT NOT NULL DEFAULT 'single', updated_at REAL NOT NULL,
                        PRIMARY KEY(owner_id,workspace_id),
                        FOREIGN KEY(workspace_id) REFERENCES workspaces(workspace_id) ON DELETE CASCADE
                    );
                    CREATE TABLE panes(
                        pane_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                        workspace_id TEXT NOT NULL, bound_project_id TEXT NOT NULL DEFAULT '',
                        pane_index INTEGER NOT NULL, pane_type TEXT NOT NULL,
                        profile TEXT NOT NULL DEFAULT '', conversation_ref TEXT NOT NULL DEFAULT '',
                        metrics_visible INTEGER NOT NULL DEFAULT 0,
                        model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL, updated_at REAL NOT NULL,
                        UNIQUE(owner_id,workspace_id,pane_index),
                        FOREIGN KEY(workspace_id) REFERENCES workspaces(workspace_id) ON DELETE CASCADE
                    );
                    INSERT INTO layouts(owner_id,workspace_id,pane_count,ratios,active_pane,revision,variant,updated_at)
                    SELECT owner_id,project_id,pane_count,ratios,active_pane,revision,variant,updated_at
                    FROM layouts_alpha1093;
                    INSERT INTO panes(pane_id,owner_id,workspace_id,bound_project_id,pane_index,pane_type,profile,conversation_ref,metrics_visible,model,effort,created_at,updated_at)
                    SELECT pane_id,owner_id,project_id,bound_project_id,pane_index,pane_type,profile,conversation_ref,metrics_visible,model,effort,created_at,updated_at
                    FROM panes_alpha1093;
                    DROP TABLE panes_alpha1093;
                    DROP TABLE layouts_alpha1093;
                    """
                )
                connection.execute("PRAGMA foreign_keys=ON")
            self._migrate_shadow_workspaces(connection)
            columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(dev_events)").fetchall()
            }
            if "generation" not in columns:
                connection.execute(
                    "ALTER TABLE dev_events ADD COLUMN generation TEXT NOT NULL DEFAULT 'stage1'"
                )

            approval_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(agent_approvals)").fetchall()
            }
            if "approval_id" not in approval_columns:
                # Codex JSON-RPC request ids are scoped to one app-server
                # process and may restart at 0 when the same ARIA run is
                # resumed. Preserve every approval round-trip instead of
                # treating (session_id, request_id) as globally unique.
                connection.executescript(
                    """
                    ALTER TABLE agent_approvals RENAME TO agent_approvals_legacy;
                    CREATE TABLE agent_approvals(
                        approval_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL, owner_id TEXT NOT NULL,
                        request_id TEXT NOT NULL, token TEXT NOT NULL,
                        action TEXT NOT NULL, state TEXT NOT NULL,
                        reason TEXT NOT NULL, created_at REAL NOT NULL,
                        decided_at REAL
                    );
                    INSERT INTO agent_approvals(
                        session_id,owner_id,request_id,token,action,state,
                        reason,created_at,decided_at
                    ) SELECT session_id,owner_id,request_id,token,action,state,
                        reason,created_at,decided_at
                    FROM agent_approvals_legacy ORDER BY created_at;
                    DROP TABLE agent_approvals_legacy;
                    CREATE UNIQUE INDEX idx_vibelab_agent_approval_token
                    ON agent_approvals(owner_id,token) WHERE token<>'';
                    """
                )
            project_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(projects)").fetchall()
            }
            if "description" not in project_columns:
                connection.execute(
                    "ALTER TABLE projects ADD COLUMN description TEXT NOT NULL DEFAULT ''"
                )
            if "project_slug" not in project_columns:
                connection.execute(
                    "ALTER TABLE projects ADD COLUMN project_slug TEXT NOT NULL DEFAULT ''"
                )
                projects = connection.execute(
                    "SELECT project_id,name FROM projects"
                ).fetchall()
                for project in projects:
                    session = connection.execute(
                        "SELECT session_id,worktree FROM agent_sessions WHERE project_id=? "
                        "ORDER BY created_at DESC,session_id DESC LIMIT 1",
                        (project["project_id"],),
                    ).fetchone()
                    slug = (
                        _recorded_worktree_slug(session["worktree"], session["session_id"])
                        if session else ""
                    ) or _project_slug(project["name"])
                    connection.execute(
                        "UPDATE projects SET project_slug=? WHERE project_id=?",
                        (slug, project["project_id"]),
                    )
            if "auto_archive_days" not in project_columns:
                connection.execute(
                    "ALTER TABLE projects ADD COLUMN auto_archive_days INTEGER NOT NULL DEFAULT 7"
                )
            if "project_folder" not in project_columns:
                connection.execute(
                    "ALTER TABLE projects ADD COLUMN project_folder TEXT NOT NULL DEFAULT ''"
                )
            if "thinking_mode" not in project_columns:
                connection.execute(
                    "ALTER TABLE projects ADD COLUMN thinking_mode TEXT NOT NULL DEFAULT 'concise'"
                )
            for name in ("default_model", "default_effort"):
                if name not in project_columns:
                    connection.execute(f"ALTER TABLE projects ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
            # alpha1023 replaces the confusing root + relative-path pair with
            # one absolute project folder.  Keep the legacy columns readable
            # for rollback, but backfill the new authority exactly once.
            legacy_projects = connection.execute(
                "SELECT project_id,coding_agent_ref,repo_relative_path FROM projects "
                "WHERE project_folder=''"
            ).fetchall()
            for legacy in legacy_projects:
                relative = str(legacy["repo_relative_path"] or "").strip()
                agent = connection.execute(
                    "SELECT allowed_roots FROM coding_agents WHERE ref=?",
                    (str(legacy["coding_agent_ref"] or ""),),
                ).fetchone()
                roots = _list(agent["allowed_roots"]) if agent else []
                root = str(roots[0] if roots else "").strip().rstrip("/")
                folder = (
                    str(Path(root) / relative) if root and relative not in {"", "."}
                    else root or relative
                )
                if folder:
                    connection.execute(
                        "UPDATE projects SET project_folder=? WHERE project_id=?",
                        (folder, legacy["project_id"]),
                    )
            layout_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(layouts)").fetchall()
            }
            if "variant" not in layout_columns:
                connection.execute(
                    "ALTER TABLE layouts ADD COLUMN variant TEXT NOT NULL DEFAULT 'single'"
                )
            pane_columns = {
                str(row["name"]) for row in connection.execute("PRAGMA table_info(panes)").fetchall()
            }
            if "bound_project_id" not in pane_columns:
                connection.execute("ALTER TABLE panes ADD COLUMN bound_project_id TEXT NOT NULL DEFAULT ''")
            for name in ("model", "effort"):
                if name not in pane_columns:
                    connection.execute(
                        f"ALTER TABLE panes ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
                    )
            connection.execute(
                "UPDATE panes SET bound_project_id='' WHERE bound_project_id IS NULL"
            )
            # The compatibility column remains readable for old databases, but
            # projects are now the sole autonomy authority.
            connection.execute("UPDATE coding_agents SET default_autonomy='L0'")
            agent_session_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(agent_sessions)").fetchall()
            }
            for name, declaration in {
                "provider_thread_id": "TEXT NOT NULL DEFAULT ''",
                "base_commit": "TEXT NOT NULL DEFAULT ''",
                "diagnostic": "TEXT NOT NULL DEFAULT '{}'",
                "last_event_at": "REAL NOT NULL DEFAULT 0",
                "archived_at": "REAL",
                "archive_reason": "TEXT NOT NULL DEFAULT ''",
                "model": "TEXT NOT NULL DEFAULT ''",
                "effort": "TEXT NOT NULL DEFAULT ''",
                "model_used": "TEXT NOT NULL DEFAULT ''",
                "effort_used": "TEXT NOT NULL DEFAULT ''",
                "token_count": "INTEGER NOT NULL DEFAULT 0",
            }.items():
                if name not in agent_session_columns:
                    connection.execute(
                        f"ALTER TABLE agent_sessions ADD COLUMN {name} {declaration}"
                    )
            coding_agent_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(coding_agents)").fetchall()
            }
            if "quota_snapshot" not in coding_agent_columns:
                connection.execute(
                    "ALTER TABLE coding_agents ADD COLUMN quota_snapshot TEXT NOT NULL DEFAULT '{}'"
                )
            if "inactivity_timeout_seconds" not in coding_agent_columns:
                connection.execute("ALTER TABLE coding_agents ADD COLUMN inactivity_timeout_seconds INTEGER NOT NULL DEFAULT 600")
            if "total_timeout_seconds" not in coding_agent_columns:
                connection.execute("ALTER TABLE coding_agents ADD COLUMN total_timeout_seconds INTEGER NOT NULL DEFAULT 3600")
            if "handover_hint_usd" not in coding_agent_columns:
                connection.execute("ALTER TABLE coding_agents ADD COLUMN handover_hint_usd REAL NOT NULL DEFAULT 1.0")
            # alpha1100: Connection model. A project row is a Connection (name +
            # project_folder + ssh_ref/host + quota); coding agents attach via the
            # project_agents join (1-to-n). Same folder+host duplicates are merged
            # into one Connection with all their agents attached, so e.g. a Codex
            # and a Claude project on the same folder become one Connection.
            project_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(projects)").fetchall()
            }
            if "ssh_ref" not in project_columns:
                connection.execute("ALTER TABLE projects ADD COLUMN ssh_ref TEXT NOT NULL DEFAULT ''")
            pane_cols_agent = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(panes)").fetchall()
            }
            if "bound_agent_ref" not in pane_cols_agent:
                connection.execute("ALTER TABLE panes ADD COLUMN bound_agent_ref TEXT NOT NULL DEFAULT ''")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS project_agents("
                "project_id TEXT NOT NULL, coding_agent_ref TEXT NOT NULL,"
                "autonomy TEXT NOT NULL DEFAULT 'L0', default_model TEXT NOT NULL DEFAULT '',"
                "default_effort TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,"
                "sandbox TEXT NOT NULL DEFAULT 'auto', sandbox_extra_rw TEXT NOT NULL DEFAULT '',"
                "PRIMARY KEY(project_id, coding_agent_ref),"
                "FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE)"
            )
            project_agent_columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(project_agents)").fetchall()}
            if "sandbox" not in project_agent_columns:
                connection.execute("ALTER TABLE project_agents ADD COLUMN sandbox TEXT NOT NULL DEFAULT 'auto'")
            if "sandbox_extra_rw" not in project_agent_columns:
                connection.execute("ALTER TABLE project_agents ADD COLUMN sandbox_extra_rw TEXT NOT NULL DEFAULT ''")
            _conn_now = time.time()
            for prow in connection.execute(
                "SELECT project_id, coding_agent_ref, autonomy, default_model, default_effort, created_at, ssh_ref FROM projects"
            ).fetchall():
                aref = str(prow["coding_agent_ref"] or "")
                if aref and not str(prow["ssh_ref"] or ""):
                    host_row = connection.execute("SELECT ssh_ref FROM coding_agents WHERE ref=?", (aref,)).fetchone()
                    if host_row:
                        connection.execute("UPDATE projects SET ssh_ref=? WHERE project_id=? AND ssh_ref=''", (str(host_row["ssh_ref"] or ""), prow["project_id"]))
                if aref:
                    connection.execute(
                        "INSERT OR IGNORE INTO project_agents(project_id,coding_agent_ref,autonomy,default_model,default_effort,created_at) VALUES(?,?,?,?,?,?)",
                        (prow["project_id"], aref, str(prow["autonomy"] or "L0"), str(prow["default_model"] or ""), str(prow["default_effort"] or ""), float(prow["created_at"] or _conn_now)),
                    )
            for group in connection.execute(
                "SELECT owner_id, project_folder, ssh_ref, COUNT(*) AS c FROM projects "
                "WHERE project_folder!='' GROUP BY owner_id, project_folder, ssh_ref HAVING c>1"
            ).fetchall():
                members = [
                    str(r["project_id"]) for r in connection.execute(
                        "SELECT project_id FROM projects WHERE owner_id=? AND project_folder=? AND ssh_ref=? ORDER BY created_at ASC, project_id ASC",
                        (group["owner_id"], group["project_folder"], group["ssh_ref"]),
                    ).fetchall()
                ]
                if len(members) < 2:
                    continue
                canonical, others = members[0], members[1:]
                for other in others:
                    for arow in connection.execute(
                        "SELECT coding_agent_ref,autonomy,default_model,default_effort,created_at FROM project_agents WHERE project_id=?",
                        (other,),
                    ).fetchall():
                        connection.execute(
                            "INSERT OR IGNORE INTO project_agents(project_id,coding_agent_ref,autonomy,default_model,default_effort,created_at) VALUES(?,?,?,?,?,?)",
                            (canonical, arow["coding_agent_ref"], arow["autonomy"], arow["default_model"], arow["default_effort"], arow["created_at"]),
                        )
                    other_agent_row = connection.execute("SELECT coding_agent_ref FROM projects WHERE project_id=?", (other,)).fetchone()
                    other_agent = str((other_agent_row["coding_agent_ref"] if other_agent_row else "") or "")
                    for tbl in ("uploads", "dev_events", "operations", "agent_sessions"):
                        try:
                            connection.execute(f"UPDATE {tbl} SET project_id=? WHERE project_id=?", (canonical, other))
                        except sqlite3.OperationalError:
                            pass
                    try:
                        connection.execute("UPDATE pane_prompt_queue SET project_id=? WHERE project_id=?", (canonical, other))
                    except sqlite3.OperationalError:
                        pass
                    connection.execute(
                        "UPDATE panes SET bound_project_id=?, bound_agent_ref=CASE WHEN bound_agent_ref='' THEN ? ELSE bound_agent_ref END WHERE bound_project_id=?",
                        (canonical, other_agent, other),
                    )
                    connection.execute("DELETE FROM project_agents WHERE project_id=?", (other,))
                    connection.execute("DELETE FROM projects WHERE project_id=?", (other,))
            connection.execute(
                "UPDATE panes SET bound_agent_ref=COALESCE((SELECT coding_agent_ref FROM projects WHERE project_id=panes.bound_project_id),'') "
                "WHERE bound_agent_ref='' AND bound_project_id!='' AND pane_type='agent'"
            )
            # alpha1021 journaled the real Codex `threadId` event while the
            # session updater looked for `thread_id`. Recover only missing ids.
            empty_sessions = connection.execute(
                "SELECT session_id FROM agent_sessions WHERE provider_thread_id=''"
            ).fetchall()
            for session_row in empty_sessions:
                events = connection.execute(
                    "SELECT payload FROM agent_events WHERE session_id=? AND event_type='thread' "
                    "ORDER BY event_id DESC",
                    (session_row["session_id"],),
                ).fetchall()
                for event_row in events:
                    payload = _dict(event_row["payload"])
                    thread_id = _bounded(
                        payload.get("thread_id") or payload.get("threadId"), 180
                    )
                    if thread_id and re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", thread_id) and ".." not in thread_id:
                        connection.execute(
                            "UPDATE agent_sessions SET provider_thread_id=? "
                            "WHERE session_id=? AND provider_thread_id=''",
                            (thread_id, session_row["session_id"]),
                        )
                        break
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _ensure_prompt_queue_schema(self, connection: sqlite3.Connection) -> None:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS pane_prompt_queue(
            owner TEXT NOT NULL, project_id TEXT NOT NULL, pane_id TEXT NOT NULL,
            position INTEGER NOT NULL, prompt TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(owner,project_id,pane_id,position))"""
        )

    def get_pane_queue(self, owner: str, pane_id: str) -> list[str]:
        pane = self.get_pane(owner, pane_id)
        if pane is None:
            raise KeyError("vibelab_pane_not_found")
        with self._lock, self._connect() as connection:
            self._ensure_prompt_queue_schema(connection)
            rows = connection.execute(
                "SELECT prompt FROM pane_prompt_queue WHERE owner=? AND project_id=? AND pane_id=? ORDER BY position",
                (owner, pane["workspace_id"], pane_id),
            ).fetchall()
        return [str(row["prompt"]) for row in rows]

    def replace_pane_queue(self, owner: str, pane_id: str, prompts: list[str]) -> None:
        pane = self.get_pane(owner, pane_id)
        if pane is None:
            raise KeyError("vibelab_pane_not_found")
        workspace_id = str(pane["workspace_id"])
        with self._lock, self._connect() as connection:
            self._ensure_prompt_queue_schema(connection)
            connection.execute(
                "DELETE FROM pane_prompt_queue WHERE owner=? AND project_id=? AND pane_id=?",
                (owner, workspace_id, pane_id),
            )
            now = str(time.time())
            connection.executemany(
                "INSERT INTO pane_prompt_queue(owner,project_id,pane_id,position,prompt,created_at) VALUES(?,?,?,?,?,?)",
                [(owner, workspace_id, pane_id, position, str(prompt), now) for position, prompt in enumerate(prompts)],
            )

    def clear_pane_queue(self, owner: str, pane_id: str) -> None:
        self.replace_pane_queue(owner, pane_id, [])

    @staticmethod
    def _migrate_shadow_workspaces(connection: sqlite3.Connection) -> None:
        """Replace legacy project-keyed workspaces without changing agent keys."""
        legacy = connection.execute(
            """SELECT w.* FROM workspaces w
               LEFT JOIN projects p ON p.project_id=w.workspace_id
               WHERE w.workspace_id LIKE 'vp-%' OR p.project_id IS NOT NULL
               ORDER BY w.created_at,w.workspace_id"""
        ).fetchall()
        for row in legacy:
            old_id = str(row["workspace_id"])
            new_id = "vw-" + uuid4().hex[:20]
            connection.execute(
                "INSERT INTO workspaces(workspace_id,owner_id,name,created_at,updated_at) VALUES(?,?,?,?,?)",
                (new_id, row["owner_id"], row["name"], row["created_at"], row["updated_at"]),
            )
            connection.execute("UPDATE layouts SET workspace_id=? WHERE workspace_id=?", (new_id, old_id))
            connection.execute("UPDATE panes SET workspace_id=? WHERE workspace_id=?", (new_id, old_id))
            connection.execute("DELETE FROM workspaces WHERE workspace_id=?", (old_id,))
        connection.execute("DELETE FROM panes WHERE NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.workspace_id=panes.workspace_id)")
        connection.execute("DELETE FROM layouts WHERE NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.workspace_id=layouts.workspace_id)")

    @staticmethod
    def _project(row: sqlite3.Row) -> dict[str, Any]:
        return {key: row[key] for key in row.keys()}

    def create_workspace(self, owner_id: str, name: str, *, bound_project_id: str = "", pane_type: str = "llm") -> dict[str, Any]:
        owner, clean_name = _bounded(owner_id, 180), _bounded(name, 160)
        if not owner or not clean_name:
            raise ValueError("vibelab_workspace_fields_required")
        bound = _identifier(bound_project_id)
        clean_type = _bounded(pane_type, 20).lower()
        if clean_type not in {"llm", "agent", "terminal"}:
            raise ValueError("vibelab_pane_type_invalid")
        if bound and self.get_project(owner, bound) is None:
            raise ValueError("vibelab_project_not_found")
        workspace_id, now = "vw-" + uuid4().hex[:20], time.time()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO workspaces(workspace_id,owner_id,name,created_at,updated_at) VALUES(?,?,?,?,?)",
                (workspace_id, owner, clean_name, now, now),
            )
            connection.execute(
                "INSERT INTO layouts(owner_id,workspace_id,pane_count,ratios,active_pane,revision,variant,updated_at) "
                "VALUES(?,?,1,'[1.0]',0,0,'single',?)",
                (owner, workspace_id, now),
            )
            connection.execute(
                "INSERT INTO panes(pane_id,owner_id,workspace_id,bound_project_id,pane_index,pane_type,created_at,updated_at) "
                "VALUES(?,?,?,?,0,?,?,?)",
                ("pane-" + uuid4().hex[:16], owner, workspace_id, bound, clean_type, now, now),
            )
        return self.get_workspace(owner, workspace_id) or {}

    def list_workspaces(self, owner_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM workspaces WHERE owner_id=? ORDER BY updated_at DESC,name",
                (_bounded(owner_id, 180),),
            ).fetchall()
        return [self._project(row) for row in rows]

    def get_workspace(self, owner_id: str, workspace_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM workspaces WHERE owner_id=? AND workspace_id=?",
                (_bounded(owner_id, 180), _identifier(workspace_id)),
            ).fetchone()
        return self._project(row) if row else None

    def rename_workspace(self, owner_id: str, workspace_id: str, name: str) -> dict[str, Any]:
        clean_name = _bounded(name, 160)
        if not clean_name:
            raise ValueError("vibelab_workspace_fields_required")
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE workspaces SET name=?,updated_at=? WHERE owner_id=? AND workspace_id=?",
                (clean_name, time.time(), _bounded(owner_id, 180), _identifier(workspace_id)),
            )
        if not cursor.rowcount:
            raise ValueError("vibelab_workspace_not_found")
        return self.get_workspace(owner_id, workspace_id) or {}

    def delete_workspace(self, owner_id: str, workspace_id: str) -> bool:
        owner, workspace = _bounded(owner_id, 180), _identifier(workspace_id)
        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM panes WHERE owner_id=? AND workspace_id=?", (owner, workspace))
            connection.execute("DELETE FROM layouts WHERE owner_id=? AND workspace_id=?", (owner, workspace))
            cursor = connection.execute(
                "DELETE FROM workspaces WHERE owner_id=? AND workspace_id=?",
                (owner, workspace),
            )
        return bool(cursor.rowcount)

    def create_project(
        self, *, owner_id: str, name: str, repo_relative_path: str,
        quota_bytes: int, default_pane_type: str, autonomy: str,
        coding_agent_ref: str, llm_profile: str = "", actor_role: str = "admin",
        description: str = "", project_folder: str = "", thinking_mode: str = "concise",
        default_model: str = "", default_effort: str = "",
    ) -> dict[str, Any]:
        owner = _bounded(owner_id, 180)
        clean_name = _bounded(name, 160)
        raw_repo_path = _bounded(repo_relative_path, 500)
        folder = _bounded(project_folder, 800)
        if folder and not Path(folder).is_absolute():
            raise ValueError("vibelab_project_folder_absolute_required")
        repo_path = raw_repo_path.strip("/")
        pane_type = _bounded(default_pane_type, 20).lower()
        autonomy_level = _bounded(autonomy, 2).upper()
        agent_ref = _identifier(coding_agent_ref)
        summary_mode = _identifier(thinking_mode, 16) or "concise"
        if not owner or not clean_name or not (folder or repo_path):
            raise ValueError("vibelab_project_fields_required")
        if ".." in Path(repo_path).parts:
            raise ValueError("vibelab_workspace_path_invalid")
        if pane_type not in {"llm", "agent"}:
            raise ValueError("vibelab_pane_type_invalid")
        if autonomy_level not in {"L0", "L1", "L2", "L3"}:
            raise ValueError("vibelab_autonomy_invalid")
        if summary_mode not in {"off", "concise", "detailed"}:
            raise ValueError("vibelab_thinking_mode_invalid")
        if pane_type == "agent" or autonomy_level in {"L2", "L3"} or agent_ref:
            if str(actor_role or "").lower() != "admin":
                raise PermissionError("vibelab_admin_required")
        project_id = "vp-" + uuid4().hex[:20]
        now = time.time()
        quota = max(1, min(int(quota_bytes), 100 * 1024**3))
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO projects(project_id,owner_id,name,project_slug,description,coding_agent_ref,repo_relative_path,project_folder,default_pane_type,autonomy,llm_profile,quota_bytes,thinking_mode,default_model,default_effort,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'active',?,?)",
                (project_id, owner, clean_name, _project_slug(clean_name), _bounded(description, 500), agent_ref, repo_path, folder, pane_type, autonomy_level, _bounded(llm_profile, 160), quota, summary_mode, _bounded(default_model, 160), _bounded(default_effort, 40), now, now),
            )
            if agent_ref:
                host_row = connection.execute("SELECT ssh_ref FROM coding_agents WHERE ref=?", (agent_ref,)).fetchone()
                agent_host = str((host_row["ssh_ref"] if host_row else "") or "")
                if agent_host:
                    connection.execute("UPDATE projects SET ssh_ref=? WHERE project_id=?", (agent_host, project_id))
                connection.execute(
                    "INSERT OR IGNORE INTO project_agents(project_id,coding_agent_ref,autonomy,default_model,default_effort,created_at) VALUES(?,?,?,?,?,?)",
                    (project_id, agent_ref, autonomy_level, _bounded(default_model, 160), _bounded(default_effort, 40), now),
                )
        return self.get_project(owner, project_id) or {}

    def list_projects(self, owner_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM projects WHERE owner_id=? ORDER BY updated_at DESC, name",
                (_bounded(owner_id, 180),),
            ).fetchall()
        return [dict(self._project(row), agents=self.list_project_agents(str(row["project_id"]))) for row in rows]

    def get_project(self, owner_id: str, project_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM projects WHERE owner_id=? AND project_id=?",
                (_bounded(owner_id, 180), _identifier(project_id)),
            ).fetchone()
        if row is None:
            return None
        project = self._project(row)
        project["agents"] = self.list_project_agents(str(project.get("project_id") or ""))
        return project

    def list_project_agents(self, project_id: str) -> list[dict[str, Any]]:
        """Coding agents attached to a Connection (project), newest first."""
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT pa.coding_agent_ref, pa.autonomy, pa.default_model, pa.default_effort, pa.created_at, "
                "pa.sandbox, pa.sandbox_extra_rw, ca.agent_type, ca.ssh_ref, ca.binary_path FROM project_agents pa "
                "LEFT JOIN coding_agents ca ON ca.ref=pa.coding_agent_ref "
                "WHERE pa.project_id=? ORDER BY pa.created_at ASC, pa.coding_agent_ref ASC",
                (_identifier(project_id),),
            ).fetchall()
        return [{key: row[key] for key in row.keys()} for row in rows]

    def add_project_agent(self, *, owner_id: str, project_id: str, coding_agent_ref: str,
                          autonomy: str = "L0", default_model: str = "", default_effort: str = "") -> dict[str, Any]:
        owner, pid, aref = _bounded(owner_id, 180), _identifier(project_id), _identifier(coding_agent_ref)
        project = self.get_project(owner, pid)
        if project is None:
            raise ValueError("vibelab_project_not_found")
        agent = self.get_coding_agent(aref) if aref else None
        if agent is None:
            raise ValueError("vibelab_coding_agent_not_found")
        # A Connection (project) owns ONE SSH host; every attached agent must share it.
        proj_host = str(project.get("ssh_ref") or "")
        agent_host = str(agent.get("ssh_ref") or "")
        if proj_host and agent_host and proj_host != agent_host:
            raise ValueError("vibelab_agent_host_mismatch")
        level = _bounded(autonomy, 2).upper() or "L0"
        if level not in {"L0", "L1", "L2", "L3"}:
            raise ValueError("vibelab_autonomy_invalid")
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO project_agents(project_id,coding_agent_ref,autonomy,default_model,default_effort,created_at) "
                "VALUES(?,?,?,?,?,COALESCE((SELECT created_at FROM project_agents WHERE project_id=? AND coding_agent_ref=?),?))",
                (pid, aref, level, _bounded(default_model, 160), _bounded(default_effort, 40), pid, aref, time.time()),
            )
        return {"project_id": pid, "coding_agent_ref": aref}

    def remove_project_agent(self, *, owner_id: str, project_id: str, coding_agent_ref: str) -> bool:
        owner, pid, aref = _bounded(owner_id, 180), _identifier(project_id), _identifier(coding_agent_ref)
        if self.get_project(owner, pid) is None:
            raise ValueError("vibelab_project_not_found")
        with self._lock, self._connect() as connection:
            cur = connection.execute("DELETE FROM project_agents WHERE project_id=? AND coding_agent_ref=?", (pid, aref))
            connection.execute("UPDATE panes SET bound_agent_ref='' WHERE bound_project_id=? AND bound_agent_ref=?", (pid, aref))
        return cur.rowcount > 0

    def get_project_agent(self, project_id: str, coding_agent_ref: str) -> dict[str, Any] | None:
        """Per-agent settings row (autonomy/model/effort) for one attached agent."""
        pid, aref = _identifier(project_id), _identifier(coding_agent_ref)
        if not aref:
            return None
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT coding_agent_ref, autonomy, default_model, default_effort, created_at, sandbox, sandbox_extra_rw "
                "FROM project_agents WHERE project_id=? AND coding_agent_ref=?",
                (pid, aref),
            ).fetchone()
        return {key: row[key] for key in row.keys()} if row is not None else None

    def update_project_agent(
        self, *, owner_id: str, project_id: str, coding_agent_ref: str,
        autonomy: str = "L0", default_model: str = "", default_effort: str = "",
        sandbox: str | None = None, sandbox_extra_rw: str | None = None, confirm_sandbox_off: bool = False,
    ) -> dict[str, Any]:
        """Update autonomy/model/effort (and the L3 sandbox choice) of an already-attached coding agent.

        ``sandbox`` is ``auto`` (sandboxed whenever the host can) or ``off`` (L3 without the sandbox); turning it ``off`` for an
        agent that runs at L3 needs ``confirm_sandbox_off``. ``None`` keeps the stored value."""
        owner, pid, aref = _bounded(owner_id, 180), _identifier(project_id), _identifier(coding_agent_ref)
        if self.get_project(owner, pid) is None:
            raise ValueError("vibelab_project_not_found")
        level = _bounded(autonomy, 2).upper() or "L0"
        if level not in {"L0", "L1", "L2", "L3"}:
            raise ValueError("vibelab_autonomy_invalid")
        effort = _bounded(default_effort, 40)
        if effort and effort not in {"minimal", "low", "medium", "high", "xhigh"}:
            raise ValueError("vibelab_effort_invalid")
        current = self.get_project_agent(pid, aref) or {}
        sandbox_mode = str(current.get("sandbox") or "auto") if sandbox is None else _bounded(sandbox, 10).lower()
        if sandbox_mode not in {"auto", "off"}:
            raise ValueError("vibelab_sandbox_invalid")
        if sandbox_extra_rw is None:
            extra_text = str(current.get("sandbox_extra_rw") or "")
        else:
            extra_text = "\n".join(clean_extra_paths(sandbox_extra_rw))
        if sandbox_mode == "off" and level == "L3" and str(current.get("sandbox") or "auto") != "off" and not confirm_sandbox_off:
            raise ValueError("vibelab_sandbox_off_needs_confirmation")
        with self._lock, self._connect() as connection:
            cur = connection.execute(
                "UPDATE project_agents SET autonomy=?,default_model=?,default_effort=?,sandbox=?,sandbox_extra_rw=? "
                "WHERE project_id=? AND coding_agent_ref=?",
                (level, _bounded(default_model, 160), effort, sandbox_mode, extra_text, pid, aref),
            )
        if cur.rowcount == 0:
            raise ValueError("vibelab_coding_agent_not_found")
        return {"project_id": pid, "coding_agent_ref": aref, "autonomy": level,
                "default_model": _bounded(default_model, 160), "default_effort": effort,
                "sandbox": sandbox_mode, "sandbox_extra_rw": extra_text}

    def update_project(
        self, *, owner_id: str, project_id: str, name: str,
        repo_relative_path: str,
        quota_bytes: int, default_pane_type: str,
        autonomy: str, coding_agent_ref: str, llm_profile: str = "",
        actor_role: str = "admin", description: str = "", project_folder: str = "",
        thinking_mode: str = "concise",
        default_model: str = "", default_effort: str = "",
    ) -> dict[str, Any]:
        current = self.get_project(owner_id, project_id)
        if current is None:
            raise ValueError("vibelab_project_not_found")
        pane_type = _bounded(default_pane_type, 20).lower()
        autonomy_level = _bounded(autonomy, 2).upper()
        agent_ref = _identifier(coding_agent_ref)
        summary_mode = _identifier(thinking_mode, 16) or "concise"
        raw_repo_path = _bounded(repo_relative_path, 500)
        folder = _bounded(project_folder, 800)
        if folder and not Path(folder).is_absolute():
            raise ValueError("vibelab_project_folder_absolute_required")
        repo_path = raw_repo_path.strip("/")
        if not _bounded(name, 160) or not (folder or repo_path) or ".." in Path(repo_path).parts:
            raise ValueError("vibelab_project_fields_required")
        if pane_type not in {"llm", "agent"} or autonomy_level not in {"L0", "L1", "L2", "L3"} or summary_mode not in {"off", "concise", "detailed"}:
            raise ValueError("vibelab_project_fields_invalid")
        if pane_type == "agent" or autonomy_level in {"L2", "L3"} or agent_ref:
            if str(actor_role or "").lower() != "admin":
                raise PermissionError("vibelab_admin_required")
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE projects SET name=?,description=?,coding_agent_ref=?,repo_relative_path=?,project_folder=?,default_pane_type=?,autonomy=?,llm_profile=?,quota_bytes=?,thinking_mode=?,default_model=?,default_effort=?,updated_at=? WHERE owner_id=? AND project_id=?",
                (_bounded(name, 160), _bounded(description, 500), agent_ref, repo_path, folder, pane_type, autonomy_level,
                 _bounded(llm_profile, 160), max(1, min(int(quota_bytes), 100 * 1024**3)),
                 summary_mode, _bounded(default_model, 160), _bounded(default_effort, 40), time.time(), _bounded(owner_id, 180), _identifier(project_id)),
            )
            if pane_type != str(current.get("default_pane_type") or "llm"):
                connection.execute(
                    """UPDATE panes SET pane_type=?,updated_at=?
                       WHERE owner_id=? AND bound_project_id=? AND conversation_ref=''
                       AND NOT EXISTS (
                           SELECT 1 FROM agent_sessions
                           WHERE agent_sessions.owner_id=panes.owner_id
                             AND agent_sessions.pane_id=panes.pane_id
                       )""",
                    (pane_type, time.time(), _bounded(owner_id, 180), _identifier(project_id)),
                )
            # Keep the primary coding agent attached as a Connection agent and
            # mirror its host onto the Connection, so editing never drops the
            # default agent or loses the host used for terminal/upload panes.
            if agent_ref:
                host_row = connection.execute("SELECT ssh_ref FROM coding_agents WHERE ref=?", (agent_ref,)).fetchone()
                agent_host = str((host_row["ssh_ref"] if host_row else "") or "")
                if agent_host:
                    connection.execute("UPDATE projects SET ssh_ref=? WHERE project_id=?", (agent_host, _identifier(project_id)))
                connection.execute(
                    "INSERT OR IGNORE INTO project_agents(project_id,coding_agent_ref,autonomy,default_model,default_effort,created_at) VALUES(?,?,?,?,?,?)",
                    (_identifier(project_id), agent_ref, autonomy_level, _bounded(default_model, 160), _bounded(default_effort, 40), time.time()),
                )
        return self.get_project(owner_id, project_id) or {}

    def set_project_auto_archive_days(
        self, owner_id: str, project_id: str, days: int,
    ) -> None:
        value = max(0, min(int(days), 3650))
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE projects SET auto_archive_days=?,updated_at=? WHERE owner_id=? AND project_id=?",
                (value, time.time(), _bounded(owner_id, 180), _identifier(project_id)),
            )
        if not cursor.rowcount:
            raise ValueError("vibelab_project_not_found")

    def save_layout(
        self, owner_id: str, workspace_id: str, *, pane_count: int,
        ratios: Iterable[float], active_pane: int, expected_revision: int,
        variant: str = "", pane_order: Iterable[str] = (),
    ) -> dict[str, Any]:
        count = int(pane_count)
        if count not in {1, 2, 3, 4}:
            raise ValueError("vibelab_pane_count_invalid")
        clean_ratios = [max(0.1, min(float(value), 10.0)) for value in ratios][:count]
        if len(clean_ratios) != count:
            clean_ratios = [1.0] * count
        allowed_variants = {
            1: {"single"},
            2: {"columns", "rows"},
            3: {"focus", "columns"},
            4: {"grid"},
        }
        default_variant = {1: "single", 2: "columns", 3: "focus", 4: "grid"}[count]
        clean_variant = _bounded(variant, 20).lower() or default_variant
        if clean_variant not in allowed_variants[count]:
            raise ValueError("vibelab_layout_variant_invalid")
        requested_order = [_identifier(value) for value in pane_order if str(value).strip()]
        if len(requested_order) != len(set(requested_order)):
            raise ValueError("vibelab_layout_order_invalid")
        owner = _bounded(owner_id, 180)
        workspace = _identifier(workspace_id)
        now = time.time()
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT revision FROM layouts WHERE owner_id=? AND workspace_id=?", (owner, workspace),
            ).fetchone()
            if row is None:
                raise ValueError("vibelab_workspace_not_found")
            if int(row["revision"]) != int(expected_revision):
                raise ValueError("vibelab_layout_revision_conflict")
            revision = int(row["revision"]) + 1
            connection.execute(
                "UPDATE layouts SET pane_count=?,ratios=?,active_pane=?,variant=?,revision=?,updated_at=? WHERE owner_id=? AND workspace_id=?",
                (count, _json(clean_ratios), max(0, min(int(active_pane), count - 1)), clean_variant, revision, now, owner, workspace),
            )
            if requested_order:
                rows = connection.execute(
                    "SELECT pane_id FROM panes WHERE owner_id=? AND workspace_id=? ORDER BY pane_index",
                    (owner, workspace),
                ).fetchall()
                current_ids = [str(item["pane_id"]) for item in rows]
                if len(requested_order) != count or not set(requested_order).issubset(current_ids):
                    raise ValueError("vibelab_layout_order_invalid")
                placeholders = ",".join("?" for _ in requested_order)
                connection.execute(
                    f"DELETE FROM panes WHERE owner_id=? AND workspace_id=? AND pane_id NOT IN ({placeholders})",
                    (owner, workspace, *requested_order),
                )
                connection.execute(
                    "UPDATE panes SET pane_index=pane_index+100 WHERE owner_id=? AND workspace_id=?",
                    (owner, workspace),
                )
                for index, pane_id in enumerate(requested_order):
                    connection.execute(
                        "UPDATE panes SET pane_index=?,updated_at=? WHERE owner_id=? AND workspace_id=? AND pane_id=?",
                        (index, now, owner, workspace, pane_id),
                    )
            else:
                existing = connection.execute(
                    "SELECT pane_index FROM panes WHERE owner_id=? AND workspace_id=?", (owner, workspace),
                ).fetchall()
                existing_indexes = {int(item["pane_index"]) for item in existing}
                for index in range(count):
                    if index not in existing_indexes:
                        connection.execute(
                            "INSERT INTO panes(pane_id,owner_id,workspace_id,bound_project_id,pane_index,pane_type,created_at,updated_at) VALUES(?,?,?,'',?,?,?,?)",
                            ("pane-" + uuid4().hex[:16], owner, workspace, index, "llm", now, now),
                        )
                connection.execute(
                    "DELETE FROM panes WHERE owner_id=? AND workspace_id=? AND pane_index>=?", (owner, workspace, count),
                )
        self.adopt_orphan_agent_sessions(owner, workspace)
        return self.get_layout(owner, workspace)

    def reassign_agent_session_pane(self, owner_id: str, session_id: str, pane_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET pane_id=?,updated_at=? WHERE owner_id=? AND session_id=?",
                (_identifier(pane_id), time.time(), _bounded(owner_id, 180), _identifier(session_id)),
            )

    def adopt_orphan_agent_sessions(self, owner_id: str, workspace_id: str) -> int:
        """Runs whose window no longer exists (layout shrank, window re-created) move to a window of this
        workspace that is bound to the same project, so no run and no conversation drops out of view."""

        owner, workspace = _bounded(owner_id, 180), _identifier(workspace_id)
        moved = 0
        with self._lock, self._connect() as connection:
            targets = connection.execute(
                "SELECT pane_id,bound_project_id,bound_agent_ref FROM panes WHERE owner_id=? AND workspace_id=? "
                "AND pane_type='agent' AND bound_project_id!='' ORDER BY pane_index",
                (owner, workspace),
            ).fetchall()
            if not targets:
                return 0
            orphans = connection.execute(
                "SELECT session_id,project_id,agent_ref FROM agent_sessions WHERE owner_id=? "
                "AND pane_id NOT IN (SELECT pane_id FROM panes WHERE owner_id=?)",
                (owner, owner),
            ).fetchall()
            for orphan in orphans:
                same = [row for row in targets if str(row["bound_project_id"]) == str(orphan["project_id"])]
                if not same:
                    continue
                best = next((row for row in same if str(row["bound_agent_ref"] or "") == str(orphan["agent_ref"] or "")), same[0])
                connection.execute(
                    "UPDATE agent_sessions SET pane_id=? WHERE owner_id=? AND session_id=?",
                    (best["pane_id"], owner, orphan["session_id"]),
                )
                moved += 1
        return moved

    def ensure_layout_panes(self, owner_id: str, workspace_id: str) -> dict[str, Any]:
        """Repair legacy/partial layouts without changing an existing pane choice."""

        owner, workspace = _bounded(owner_id, 180), _identifier(workspace_id)
        now = time.time()
        with self._lock, self._connect() as connection:
            layout = connection.execute(
                "SELECT pane_count FROM layouts WHERE owner_id=? AND workspace_id=?",
                (owner, workspace),
            ).fetchone()
            if layout is None:
                raise ValueError("vibelab_workspace_not_found")
            legacy_default = connection.execute(
                "SELECT default_pane_type FROM projects WHERE owner_id=? AND project_id=?",
                (owner, workspace),
            ).fetchone()
            count = max(1, min(4, int(layout["pane_count"] or 1)))
            existing = {
                int(row["pane_index"])
                for row in connection.execute(
                    "SELECT pane_index FROM panes WHERE owner_id=? AND workspace_id=?",
                    (owner, workspace),
                ).fetchall()
            }
            for index in range(count):
                if index in existing:
                    continue
                pane_type = str(legacy_default["default_pane_type"] if legacy_default else "llm")
                if pane_type not in {"llm", "agent", "terminal"}:
                    pane_type = "llm"
                connection.execute(
                    "INSERT INTO panes(pane_id,owner_id,workspace_id,bound_project_id,pane_index,pane_type,created_at,updated_at) VALUES(?,?,?,'',?,?,?,?)",
                    ("pane-" + uuid4().hex[:16], owner, workspace, index, pane_type, now, now),
                )
        self.adopt_orphan_agent_sessions(owner, workspace)
        return self.get_layout(owner, workspace)

    def set_pane_type(
        self, owner_id: str, workspace_id: str, pane_id: str, pane_type: str
    ) -> dict[str, Any]:
        clean_type = _bounded(pane_type, 20).lower()
        if clean_type not in {"llm", "agent", "terminal"}:
            raise ValueError("vibelab_pane_type_invalid")
        with self._lock, self._connect() as connection:
            result = connection.execute(
                "UPDATE panes SET pane_type=?,updated_at=? WHERE owner_id=? AND workspace_id=? AND pane_id=?",
                (clean_type, time.time(), _bounded(owner_id, 180), _identifier(workspace_id), _identifier(pane_id)),
            )
            if int(result.rowcount or 0) != 1:
                raise ValueError("vibelab_pane_not_found")
        return self.get_layout(owner_id, workspace_id)

    def set_pane_project(
        self, owner_id: str, workspace_id: str, pane_id: str, bound_project_id: str,
    ) -> dict[str, Any]:
        owner = _bounded(owner_id, 180)
        workspace = _identifier(workspace_id)
        bound = _identifier(bound_project_id)
        project = self.get_project(owner, bound)
        if project is None:
            raise ValueError("vibelab_project_not_found")
        # Default the pane to the Connection's primary coding agent so an agent
        # pane is runnable immediately; a pane picker can switch it afterwards.
        primary_agent = _identifier(str(project.get("coding_agent_ref") or ""))
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE panes SET bound_project_id=?,bound_agent_ref=?,updated_at=? WHERE owner_id=? AND workspace_id=? AND pane_id=?",
                (bound, primary_agent, time.time(), owner, workspace, _identifier(pane_id)),
            )
        if not cursor.rowcount:
            raise ValueError("vibelab_pane_not_found")
        return self.get_layout(owner, workspace)

    def set_pane_agent(
        self, owner_id: str, workspace_id: str, pane_id: str, coding_agent_ref: str,
    ) -> dict[str, Any]:
        """Point an agent pane at one of its Connection's attached agents."""
        owner, workspace = _bounded(owner_id, 180), _identifier(workspace_id)
        pane, aref = _identifier(pane_id), _identifier(coding_agent_ref)
        current = self.get_pane(owner, pane)
        if current is None or str(current.get("workspace_id") or "") != workspace:
            raise ValueError("vibelab_pane_not_found")
        if aref:
            attached = {
                str(row.get("coding_agent_ref") or "")
                for row in self.list_project_agents(str(current.get("bound_project_id") or ""))
            }
            if aref not in attached:
                raise ValueError("vibelab_coding_agent_not_attached")
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE panes SET model=CASE WHEN bound_agent_ref!=? THEN '' ELSE model END, effort=CASE WHEN bound_agent_ref!=? THEN '' ELSE effort END, "
                "bound_agent_ref=?,updated_at=? WHERE owner_id=? AND workspace_id=? AND pane_id=?",             # model/effort belong to the OLD agent (a Claude model sent to Codex fails)
                (aref, aref, aref, time.time(), owner, workspace, pane),
            )
        if not cursor.rowcount:
            raise ValueError("vibelab_pane_not_found")
        return self.get_layout(owner, workspace)

    def set_pane_model(
        self, owner_id: str, pane_id: str, *, model: str = "", effort: str = "",
    ) -> dict[str, Any]:
        owner, pane = _bounded(owner_id, 180), _identifier(pane_id)
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE panes SET model=?,effort=?,updated_at=? WHERE owner_id=? AND pane_id=?",
                (_bounded(model, 160), _bounded(effort, 40), time.time(), owner, pane),
            )
        if not cursor.rowcount:
            raise ValueError("vibelab_pane_not_found")
        result = self.get_pane(owner, pane)
        if result is None:  # pragma: no cover - guarded by the updated row
            raise ValueError("vibelab_pane_not_found")
        return result

    def get_pane(self, owner_id: str, pane_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM panes WHERE owner_id=? AND pane_id=?", (_bounded(owner_id, 180), _identifier(pane_id)),
            ).fetchone()
        return self._project(row) if row else None

    def get_layout(self, owner_id: str, workspace_id: str) -> dict[str, Any]:
        owner, workspace = _bounded(owner_id, 180), _identifier(workspace_id)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM layouts WHERE owner_id=? AND workspace_id=?", (owner, workspace),
            ).fetchone()
            panes = connection.execute(
                "SELECT * FROM panes WHERE owner_id=? AND workspace_id=? ORDER BY pane_index", (owner, workspace),
            ).fetchall()
        if row is None:
            raise ValueError("vibelab_workspace_not_found")
        result = self._project(row)
        result["ratios"] = [float(value) for value in _list(result["ratios"])]
        count = max(1, min(4, int(result.get("pane_count") or 1)))
        defaults = {1: "single", 2: "columns", 3: "focus", 4: "grid"}
        allowed = {1: {"single"}, 2: {"columns", "rows"}, 3: {"focus", "columns"}, 4: {"grid"}}
        variant = _bounded(result.get("variant"), 20).lower()
        result["variant"] = variant if variant in allowed[count] else defaults[count]
        ratios = result["ratios"]
        if count > 1 and len(ratios) == count and (
            all(abs(value - 1.0) < 0.0001 for value in ratios) or any(value > 1.0 for value in ratios)
        ):
            if count == 2:
                total = max(0.001, ratios[0] + ratios[1])
                ratios = [ratios[0] / total, ratios[1] / total]
            elif count == 3 and result["variant"] == "columns":
                total = max(0.001, sum(ratios))
                ratios = [value / total for value in ratios]
            elif count == 3:
                horizontal = max(0.001, ratios[0] + ratios[1])
                vertical = max(0.001, ratios[1] + ratios[2])
                ratios = [ratios[0] / horizontal, ratios[1] / vertical, ratios[2] / vertical]
            else:
                horizontal = max(0.001, ratios[0] + ratios[1])
                vertical = max(0.001, ratios[2] + ratios[3])
                ratios = [
                    ratios[0] / horizontal, ratios[1] / horizontal,
                    ratios[2] / vertical, ratios[3] / vertical,
                ]
            result["ratios"] = ratios
        result["panes"] = [self._project(item) for item in panes]
        return result

    def save_coding_agent(
        self, *, actor_role: str, ref: str, ssh_ref: str, agent_type: str,
        binary_path: str, allowed_roots: Iterable[str], budget_usd: float,
        default_autonomy: str = "L0",
        inactivity_timeout_seconds: int = 600, total_timeout_seconds: int = 3600,
        handover_hint_usd: float | None = None,
    ) -> dict[str, Any]:
        if str(actor_role or "").strip().lower() != "admin":
            raise PermissionError("vibelab_admin_required")
        clean_ref, clean_ssh = _identifier(ref), _identifier(ssh_ref)
        clean_type = _bounded(agent_type, 20).lower()
        clean_binary = _bounded(binary_path, 300)
        roots = sorted({_bounded(root, 500).rstrip("/") for root in allowed_roots if str(root).strip()})
        if not clean_ref or not clean_ssh or clean_type not in {"claude", "codex"}:
            raise ValueError("vibelab_coding_agent_invalid")
        if any(not Path(root).is_absolute() or ".." in Path(root).parts for root in roots):
            raise ValueError("vibelab_allowed_root_invalid")
        now = time.time()
        with self._lock, self._connect() as connection:
            existing = connection.execute("SELECT capability_snapshot,quota_snapshot,created_at,handover_hint_usd FROM coding_agents WHERE ref=?", (clean_ref,)).fetchone()
            snapshot = str(existing["capability_snapshot"] if existing else "{}")
            quota_snapshot = str(existing["quota_snapshot"] if existing else "{}")
            created_at = float(existing["created_at"] if existing else now)
            hint = float(handover_hint_usd) if handover_hint_usd is not None else float(existing["handover_hint_usd"] if existing else 1.0)
            connection.execute(
                "INSERT OR REPLACE INTO coding_agents(ref,ssh_ref,agent_type,binary_path,allowed_roots,default_autonomy,budget_usd,capability_snapshot,quota_snapshot,inactivity_timeout_seconds,total_timeout_seconds,handover_hint_usd,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (clean_ref, clean_ssh, clean_type, clean_binary or clean_type, _json(roots), "L0", max(0.0, float(budget_usd)), snapshot, quota_snapshot, max(60, int(inactivity_timeout_seconds)), max(max(60, int(inactivity_timeout_seconds)), int(total_timeout_seconds)), max(0.0, min(1000.0, hint)), created_at, now),
            )
        return self.get_coding_agent(clean_ref) or {}

    def list_coding_agents(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT * FROM coding_agents ORDER BY ref").fetchall()
        return [self._coding_agent(row) for row in rows]

    @staticmethod
    def _coding_agent(row: sqlite3.Row) -> dict[str, Any]:
        result = {key: row[key] for key in row.keys()}
        result["allowed_roots"] = [str(value) for value in _list(result["allowed_roots"])]
        result["capability_snapshot"] = _dict(result["capability_snapshot"])
        result["quota_snapshot"] = _dict(result.get("quota_snapshot"))
        return result

    def get_coding_agent(self, ref: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM coding_agents WHERE ref=?", (_identifier(ref),)).fetchone()
        return self._coding_agent(row) if row else None

    def save_capability_snapshot(self, ref: str, snapshot: dict[str, Any]) -> None:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE coding_agents SET capability_snapshot=?,updated_at=? WHERE ref=?",
                (_json(snapshot), time.time(), _identifier(ref)),
            )
            if not cursor.rowcount:
                raise ValueError("vibelab_coding_agent_not_found")

    def save_quota_snapshot(self, ref: str, snapshot: dict[str, Any]) -> None:
        primary = dict(snapshot.get("primary") or {})
        secondary = dict(snapshot.get("secondary") or {})
        credits = dict(snapshot.get("credits") or {})
        clean = {
            "limitId": str(snapshot.get("limitId") or "")[:80],
            "primary": {
                "usedPercent": max(0.0, min(100.0, float(primary.get("usedPercent") or 0))),
                "windowDurationMins": max(0, int(primary.get("windowDurationMins") or 0)),
                "resetsAt": max(0, int(primary.get("resetsAt") or 0)),
            },
            **({"secondary": {
                "usedPercent": max(0.0, min(100.0, float(secondary.get("usedPercent") or 0))),
                "windowDurationMins": max(0, int(secondary.get("windowDurationMins") or 0)),
                "resetsAt": max(0, int(secondary.get("resetsAt") or 0)),
            }} if secondary else {}),
            "credits": {
                "hasCredits": bool(credits.get("hasCredits")),
                "unlimited": bool(credits.get("unlimited")),
                "balance": str(credits.get("balance") or "")[:80],
            },
            "planType": str(snapshot.get("planType") or "")[:80],
            "capturedAt": time.time(),
        }
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE coding_agents SET quota_snapshot=?,updated_at=? WHERE ref=?",
                (_json(clean), time.time(), _identifier(ref)),
            )

    def add_upload(self, *, owner_id: str, project_id: str, filename: str, size_bytes: int,
                   mime_type: str, sha256: str, remote_path: str, status: str = "stored") -> dict[str, Any]:
        upload_id, now = "vu-" + uuid4().hex[:20], time.time()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO uploads(upload_id,owner_id,project_id,filename,size_bytes,mime_type,sha256,remote_path,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (upload_id, _bounded(owner_id, 180), _identifier(project_id), _bounded(filename, 255), max(0, int(size_bytes)), _bounded(mime_type, 160), _bounded(sha256, 64), _bounded(remote_path, 800), _bounded(status, 40), now),
            )
        return self.get_upload(owner_id, project_id, upload_id) or {}

    def get_upload(self, owner_id: str, project_id: str, upload_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM uploads WHERE owner_id=? AND project_id=? AND upload_id=?",
                (_bounded(owner_id, 180), _identifier(project_id), _identifier(upload_id)),
            ).fetchone()
        return self._project(row) if row else None

    def list_uploads(self, owner_id: str, project_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM uploads WHERE owner_id=? AND project_id=? ORDER BY created_at DESC",
                (_bounded(owner_id, 180), _identifier(project_id)),
            ).fetchall()
        return [self._project(row) for row in rows]

    def upload_usage(self, owner_id: str, project_id: str) -> int:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(size_bytes),0) AS total FROM uploads WHERE owner_id=? AND project_id=? AND status='stored'",
                (_bounded(owner_id, 180), _identifier(project_id)),
            ).fetchone()
        return int(row["total"] if row else 0)

    def delete_upload_record(self, owner_id: str, project_id: str, upload_id: str) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM uploads WHERE owner_id=? AND project_id=? AND upload_id=?",
                (_bounded(owner_id, 180), _identifier(project_id), _identifier(upload_id)),
            )
        return bool(cursor.rowcount)

    def add_dev_event(
        self, *, owner_id: str, project_id: str, event_type: str, summary: str,
        decision: str = "", change_set: str = "", outcome: str = "",
        artifact_ref: str = "", embedding_fingerprint: str = "none",
        generation: str = "stage1",
        created_at: float | None = None,
    ) -> dict[str, Any]:
        event_id = "vd-" + uuid4().hex[:20]
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO dev_events(event_id,owner_id,project_id,event_type,summary,decision,change_set,outcome,artifact_ref,embedding_fingerprint,generation,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (event_id, _bounded(owner_id, 180), _identifier(project_id), _identifier(event_type, 80), _bounded(summary, 500), _bounded(decision, 500), _bounded(change_set, 500), _bounded(outcome, 500), _bounded(artifact_ref, 500), _bounded(embedding_fingerprint, 200), _identifier(generation, 80) or "stage1", float(created_at or time.time())),
            )
        return next(row for row in self.list_dev_events(owner_id, project_id) if row["event_id"] == event_id)

    def add_agent_run_dev_event_once(
        self, *, owner_id: str, project_id: str, session_id: str, status: str,
    ) -> tuple[dict[str, Any], bool]:
        """Create the compact run projection once, without storing prompt/output content."""

        owner = _bounded(owner_id, 180)
        project = _identifier(project_id)
        session = _identifier(session_id)
        with self._lock, self._connect() as connection:
            existing = connection.execute(
                "SELECT * FROM dev_events WHERE owner_id=? AND project_id=? "
                "AND event_type='agent_run' AND artifact_ref=? ORDER BY created_at DESC LIMIT 1",
                (owner, project, session),
            ).fetchone()
            if existing is not None:
                return self._project(existing), False
            event_id = "vd-" + uuid4().hex[:20]
            stamp = time.time()
            clean_status = _identifier(status, 80) or "unknown"
            connection.execute(
                "INSERT INTO dev_events(event_id,owner_id,project_id,event_type,summary,decision,"
                "change_set,outcome,artifact_ref,embedding_fingerprint,generation,created_at) "
                "VALUES(?,?,?,'agent_run',?,?,?,?,?,'none','agent-session',?)",
                (
                    event_id, owner, project,
                    "Coding-agent run finished",
                    "", "", clean_status, session, stamp,
                ),
            )
            row = connection.execute(
                "SELECT * FROM dev_events WHERE event_id=?", (event_id,),
            ).fetchone()
        return self._project(row), True

    def list_dev_events(self, owner_id: str, project_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM dev_events WHERE owner_id=? AND project_id=? ORDER BY created_at DESC LIMIT ?",
                (_bounded(owner_id, 180), _identifier(project_id), max(1, min(int(limit), 2000))),
            ).fetchall()
        return [self._project(row) for row in rows]

    def preview_dev_delete(
        self, owner_id: str, project_id: str, *, event_id: str = "",
        since: float | None = None, before: float | None = None,
        event_type: str = "", oldest: int = 0,
    ) -> dict[str, Any]:
        clauses = ["owner_id=?", "project_id=?"]
        values: list[Any] = [_bounded(owner_id, 180), _identifier(project_id)]
        if event_id:
            clauses.append("event_id=?"); values.append(_identifier(event_id))
        if since is not None:
            clauses.append("created_at>=?"); values.append(float(since))
        if before is not None:
            clauses.append("created_at<?"); values.append(float(before))
        if event_type:
            clauses.append("event_type=?"); values.append(_identifier(event_type, 80))
        order = "ASC" if oldest else "DESC"
        limit = max(1, min(int(oldest), 2000)) if oldest else 2000
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM dev_events WHERE {' AND '.join(clauses)} ORDER BY created_at {order} LIMIT ?",
                (*values, limit),
            ).fetchall()
            items = [self._project(row) for row in rows]
            operation_id = "vo-" + uuid4().hex[:20]
            now = time.time()
            connection.execute(
                "INSERT INTO operations(operation_id,owner_id,project_id,operation_type,status,phase,checkpoint,created_at,updated_at) VALUES(?,?,?,'delete_dev','preview','preview',?,?,?)",
                (operation_id, _bounded(owner_id, 180), _identifier(project_id), _json({"event_ids": [row["event_id"] for row in items]}), now, now),
            )
        return {"preview_token": operation_id, "count": len(items), "items": items}

    def delete_dev_preview(self, owner_id: str, project_id: str, preview_token: str) -> int:
        owner, project, token = _bounded(owner_id, 180), _identifier(project_id), _identifier(preview_token)
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            operation = connection.execute(
                "SELECT * FROM operations WHERE operation_id=? AND owner_id=? AND project_id=? AND operation_type='delete_dev'",
                (token, owner, project),
            ).fetchone()
            if operation is None:
                raise ValueError("vibelab_delete_preview_not_found")
            if str(operation["status"]) == "done":
                return int(_dict(operation["checkpoint"]).get("removed", 0) or 0)
            ids = [str(value) for value in _dict(operation["checkpoint"]).get("event_ids", [])]
            removed = 0
            if ids:
                placeholders = ",".join("?" for _ in ids)
                cursor = connection.execute(
                    f"DELETE FROM dev_events WHERE owner_id=? AND project_id=? AND event_id IN ({placeholders})",
                    (owner, project, *ids),
                )
                removed = int(cursor.rowcount or 0)
            connection.execute(
                "UPDATE operations SET status='done',phase='verified',checkpoint=?,updated_at=? WHERE operation_id=?",
                (_json({"event_ids": ids, "removed": removed}), time.time(), token),
            )
        return removed

    def dev_preview_event_ids(self, owner_id: str, project_id: str, preview_token: str) -> tuple[str, ...]:
        with self._lock, self._connect() as connection:
            operation = connection.execute(
                "SELECT checkpoint FROM operations WHERE operation_id=? AND owner_id=? AND project_id=? AND operation_type='delete_dev'",
                (_identifier(preview_token), _bounded(owner_id, 180), _identifier(project_id)),
            ).fetchone()
        if operation is None:
            raise ValueError("vibelab_delete_preview_not_found")
        return tuple(str(value) for value in _dict(operation["checkpoint"]).get("event_ids", []))

    def preview_project_delete(self, owner_id: str, project_id: str) -> dict[str, Any]:
        project = self.get_project(owner_id, project_id)
        if project is None:
            raise ValueError("vibelab_project_not_found")
        return {
            "project": project,
            "uploads": self.list_uploads(owner_id, project_id),
            "dev_events": self.list_dev_events(owner_id, project_id, limit=2000),
            "normal_chat_history": "kept_unless_explicitly_selected",
        }

    def project_delete_operation(self, owner_id: str, project_id: str) -> dict[str, Any]:
        """Create or resume the single idempotent delete operation for a project."""

        owner, project = _bounded(owner_id, 180), _identifier(project_id)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM operations WHERE owner_id=? AND project_id=? "
                "AND operation_type='delete_project' AND status<>'done' "
                "ORDER BY created_at DESC LIMIT 1",
                (owner, project),
            ).fetchone()
            if row is None:
                preview = self.preview_project_delete(owner, project)
                operation_id = "vo-" + uuid4().hex[:20]
                now = time.time()
                checkpoint = {
                    "upload_ids": [str(item["upload_id"]) for item in preview["uploads"]],
                    "remote_deleted": [],
                    "qdrant_deleted": False,
                    "chat_history_action": "",
                    "chat_history_processed": False,
                    "local_deleted": False,
                }
                connection.execute(
                    "INSERT INTO operations(operation_id,owner_id,project_id,operation_type,status,phase,checkpoint,created_at,updated_at) "
                    "VALUES(?,?,?,'delete_project','running','planned',?,?,?)",
                    (operation_id, owner, project, _json(checkpoint), now, now),
                )
                row = connection.execute(
                    "SELECT * FROM operations WHERE operation_id=?", (operation_id,),
                ).fetchone()
        result = self._project(row)
        result["checkpoint"] = _dict(result.get("checkpoint"))
        return result

    def update_project_delete_operation(
        self, operation_id: str, *, phase: str, checkpoint: dict[str, Any],
        status: str = "running", error: str = "",
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE operations SET status=?,phase=?,checkpoint=?,error=?,updated_at=? WHERE operation_id=? AND operation_type='delete_project'",
                (_bounded(status, 40), _bounded(phase, 80), _json(checkpoint), _bounded(error, 500), time.time(), _identifier(operation_id)),
            )

    def delete_project_local(self, owner_id: str, project_id: str) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM projects WHERE owner_id=? AND project_id=?",
                (_bounded(owner_id, 180), _identifier(project_id)),
            )
        return bool(cursor.rowcount)

    @staticmethod
    def approval_fingerprint(action: dict[str, Any]) -> str:
        """Stable identity of WHAT is approved. Per-request ids differ every time, so hashing the whole payload meant
        'allow for this session' never matched the next identical request."""
        import hashlib
        volatile = {"request_id", "item_id", "tool_use_id", "call_id", "id", "turn_id", "thread_id", "itemid", "turnid", "threadid"}
        stable = {key: value for key, value in dict(action or {}).items() if str(key).lower() not in volatile}
        return hashlib.sha256(_json(stable).encode("utf-8")).hexdigest()

    def create_agent_session(
        self, *, session_id: str, owner_id: str, project_id: str, pane_id: str,
        agent_ref: str, agent_type: str, autonomy: str, branch: str,
        worktree: str, prompt: str, base_commit: str = "",
        model: str = "", effort: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO agent_sessions(session_id,owner_id,project_id,pane_id,agent_ref,agent_type,autonomy,branch,worktree,prompt,status,base_commit,model,effort,last_event_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,\'running\',?,?,?,?,?,?)",
                (_identifier(session_id), _bounded(owner_id, 180), _identifier(project_id),
                 _identifier(pane_id), _identifier(agent_ref), _identifier(agent_type),
                 _bounded(autonomy, 2), _bounded(branch, 300), _bounded(worktree, 800),
                 _bounded(prompt, 4000), _bounded(base_commit, 80), _bounded(model, 160), _bounded(effort, 40), now, now, now),
            )
        return self.get_agent_session(owner_id, session_id) or {}

    def get_agent_session(self, owner_id: str, session_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM agent_sessions WHERE owner_id=? AND session_id=?",
                (_bounded(owner_id, 180), _identifier(session_id)),
            ).fetchone()
        if row is None:
            return None
        result = self._project(row)
        result["diagnostic"] = redact_structure(_dict(result.get("diagnostic")))
        return result

    def list_agent_sessions(self, owner_id: str, project_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_sessions WHERE owner_id=? AND project_id=? AND archived_at IS NULL ORDER BY created_at ASC, session_id ASC LIMIT 100",
                (_bounded(owner_id, 180), _identifier(project_id)),
            ).fetchall()
        result = [self._project(row) for row in rows]
        for row in result:
            row["diagnostic"] = redact_structure(_dict(row.get("diagnostic")))
        return result

    def project_agent_worktrees(self, owner_id: str, project_id: str) -> tuple[str, ...]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT worktree FROM agent_sessions WHERE owner_id=? AND project_id=? "
                "AND worktree<>'' ORDER BY created_at DESC,session_id DESC",
                (_bounded(owner_id, 180), _identifier(project_id)),
            ).fetchall()
        return tuple(dict.fromkeys(str(row["worktree"]) for row in rows))

    def list_agent_sessions_for_pane(self, owner_id: str, pane_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_sessions WHERE owner_id=? AND pane_id=? AND archived_at IS NULL ORDER BY created_at ASC, session_id ASC LIMIT 100",
                (_bounded(owner_id, 180), _identifier(pane_id)),
            ).fetchall()
        result = [self._project(row) for row in rows]
        for row in result:
            row["diagnostic"] = redact_structure(_dict(row.get("diagnostic")))
        return result

    def continue_candidate_for_pane(self, owner_id: str, pane_id: str, agent_ref: str = "") -> dict[str, Any] | None:
        """The run a window continues by default: the newest run of THIS window that is not archived and belongs to the
        window's agent. Archiving everything (`/cls`) leaves none, so the next prompt starts fresh; archiving or switching
        away from one newer run no longer hides the older open run behind it."""
        query = "SELECT * FROM agent_sessions WHERE owner_id=? AND pane_id=? AND archived_at IS NULL"
        args: list[Any] = [_bounded(owner_id, 180), _identifier(pane_id)]
        if str(agent_ref or "").strip():
            query += " AND agent_ref=?"
            args.append(_bounded(agent_ref, 180))
        query += " ORDER BY created_at DESC, session_id DESC LIMIT 1"
        with self._lock, self._connect() as connection:
            row = connection.execute(query, args).fetchone()
        if row is None:
            return None
        result = self._project(row)
        result["diagnostic"] = redact_structure(_dict(result.get("diagnostic")))
        return result

    def latest_agent_session_for_pane(self, owner_id: str, pane_id: str) -> dict[str, Any] | None:
        """Return the newest run even when archived, so fresh-context intent is preserved."""
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM agent_sessions WHERE owner_id=? AND pane_id=? "
                "ORDER BY created_at DESC, session_id DESC LIMIT 1",
                (_bounded(owner_id, 180), _identifier(pane_id)),
            ).fetchone()
        if row is None:
            return None
        result = self._project(row)
        result["diagnostic"] = redact_structure(_dict(result.get("diagnostic")))
        return result

    def list_waiting_approvals(self, owner_id: str) -> list[dict[str, Any]]:
        """Return pending approval metadata safe for the global shell."""
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT a.token,s.pane_id,s.session_id,s.project_id AS project_id,p.name AS project_name "
                "FROM agent_approvals a JOIN agent_sessions s ON s.session_id=a.session_id "
                "JOIN projects p ON p.project_id=s.project_id AND p.owner_id=s.owner_id "
                "WHERE a.owner_id=? AND a.state='pending' AND s.status='waiting_approval' "
                "AND s.archived_at IS NULL "
                "ORDER BY a.created_at",
                (_bounded(owner_id, 180),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_active_runs(self, owner_id: str) -> list[dict[str, Any]]:
        """Return the owner's live runs for the global activity indicators (logo, chip, tab title).

        The run status and ``last_event_at`` (updated by every event, heartbeats included) are the
        only source: nothing here depends on which browser tab started the run.
        """
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT s.session_id,s.pane_id,s.project_id,s.agent_type,s.status,s.created_at,s.last_event_at,"
                "s.autonomy,p.name AS project_name FROM agent_sessions s "
                "JOIN projects p ON p.project_id=s.project_id AND p.owner_id=s.owner_id "
                "WHERE s.owner_id=? AND s.status IN ('running','waiting_approval') AND s.archived_at IS NULL "
                "ORDER BY s.created_at DESC LIMIT 50",
                (_bounded(owner_id, 180),),
            ).fetchall()
            result = [dict(row) for row in rows]
            for row in result:
                beat = connection.execute(
                    "SELECT payload,created_at FROM agent_events WHERE session_id=? AND event_type='heartbeat' "
                    "ORDER BY event_id DESC LIMIT 1", (row["session_id"],),
                ).fetchone()
                row["heartbeat_silent_seconds"] = (
                    int(_dict(beat["payload"]).get("silent_seconds") or 0) if beat else None
                )
                row["heartbeat_at"] = float(beat["created_at"]) if beat else 0.0
                # A run that was continued keeps its creation time; the indicators show how long THIS turn works.
                prompt = connection.execute(
                    "SELECT created_at FROM agent_events WHERE session_id=? AND event_type='user_prompt' "
                    "ORDER BY event_id DESC LIMIT 1", (row["session_id"],),
                ).fetchone()
                row["turn_started_at"] = float(prompt["created_at"]) if prompt else float(row.get("created_at") or 0.0)
                last = connection.execute(
                    "SELECT event_type,payload FROM agent_events WHERE session_id=? AND event_type<>'heartbeat' "
                    "ORDER BY event_id DESC LIMIT 1", (row["session_id"],),
                ).fetchone()
                row["last_event_type"] = str(last["event_type"]) if last else ""
                row["last_event_payload"] = _dict(last["payload"]) if last else {}
        return result

    def enrich_pending_file_approval(
        self, session_id: str, item_id: str, details: dict[str, Any],
    ) -> int:
        """Attach late item/updated details to the matching pending request."""

        changed = 0
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT request_id,action FROM agent_approvals WHERE session_id=? AND state='pending'",
                (_identifier(session_id),),
            ).fetchall()
            for row in rows:
                action = _dict(row["action"])
                if str(action.get("itemId") or action.get("item_id") or "") != str(item_id):
                    continue
                action.update(dict(details))
                action.pop("details_pending", None)
                connection.execute(
                    "UPDATE agent_approvals SET action=? WHERE session_id=? AND request_id=?",
                    (_json(action), _identifier(session_id), str(row["request_id"])),
                )
                changed += 1
        return changed

    def list_archived_agent_sessions(
        self, owner_id: str, project_id: str, *, limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_sessions WHERE owner_id=? AND project_id=? "
                "AND archived_at IS NOT NULL ORDER BY archived_at DESC LIMIT ?",
                (_bounded(owner_id, 180), _identifier(project_id), max(1, min(int(limit), 500))),
            ).fetchall()
        result = [self._project(row) for row in rows]
        for row in result:
            row["diagnostic"] = redact_structure(_dict(row.get("diagnostic")))
        return result

    def archive_agent_session(self, owner_id: str, session_id: str, *, reason: str) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE agent_sessions SET archived_at=COALESCE(archived_at,?),archive_reason=?,updated_at=? "
                "WHERE owner_id=? AND session_id=?",
                (time.time(), _bounded(reason, 80), time.time(), _bounded(owner_id, 180), _identifier(session_id)),
            )
        return bool(cursor.rowcount)

    def archive_older_agent_sessions(self, owner_id: str, pane_id: str) -> list[str]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT session_id FROM agent_sessions WHERE owner_id=? AND pane_id=? "
                "AND archived_at IS NULL AND status IN ('done','error','cancelled','interrupted') "
                "ORDER BY created_at DESC",
                (_bounded(owner_id, 180), _identifier(pane_id)),
            ).fetchall()
            identifiers = [str(row["session_id"]) for row in rows[1:]]
            if identifiers:
                placeholders = ",".join("?" for _ in identifiers)
                stamp = time.time()
                connection.execute(
                    f"UPDATE agent_sessions SET archived_at=?,archive_reason='bulk',updated_at=? WHERE session_id IN ({placeholders})",
                    (stamp, stamp, *identifiers),
                )
        return identifiers

    def restore_agent_session(self, owner_id: str, session_id: str) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE agent_sessions SET archived_at=NULL,archive_reason='',updated_at=? "
                "WHERE owner_id=? AND session_id=? AND archived_at IS NOT NULL",
                (time.time(), _bounded(owner_id, 180), _identifier(session_id)),
            )
        return bool(cursor.rowcount)

    def mark_agent_session_discarded(self, owner_id: str, session_id: str) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE agent_sessions SET status='discarded',updated_at=? WHERE owner_id=? AND session_id=?",
                (time.time(), _bounded(owner_id, 180), _identifier(session_id)),
            )
        return bool(cursor.rowcount)

    def update_upload_path(self, owner_id: str, upload_id: str, remote_path: str) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE uploads SET remote_path=? WHERE owner_id=? AND upload_id=?",
                (_bounded(remote_path, 800), _bounded(owner_id, 180), _identifier(upload_id)),
            )
        return bool(cursor.rowcount)

    def auto_archive_terminal_sessions(self, *, now: float | None = None) -> int:
        current = float(now if now is not None else time.time())
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE agent_sessions SET archived_at=?,archive_reason='retention',updated_at=? "
                "WHERE archived_at IS NULL AND status IN ('done','error','cancelled','interrupted') "
                "AND project_id IN (SELECT project_id FROM projects WHERE auto_archive_days>0) "
                "AND updated_at <= (? - 86400 * (SELECT auto_archive_days FROM projects p "
                "WHERE p.project_id=agent_sessions.project_id AND p.owner_id=agent_sessions.owner_id))",
                (current, current, current),
            )
        return int(cursor.rowcount or 0)

    def preview_agent_session_delete(
        self, owner_id: str, session_id: str, *, include_dev_history: bool = False,
    ) -> dict[str, Any]:
        session = self.get_agent_session(owner_id, session_id)
        if session is None or session.get("archived_at") is None:
            raise ValueError("vibelab_agent_archive_required")
        thread_id = str(session.get("provider_thread_id") or "")
        if thread_id and (not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", thread_id) or ".." in thread_id):
            raise ValueError("vibelab_agent_thread_id_invalid")
        owner, project, clean_session = (
            _bounded(owner_id, 180), _identifier(session["project_id"]), _identifier(session_id)
        )
        with self._lock, self._connect() as connection:
            counts = {
                "events": int(connection.execute("SELECT COUNT(*) FROM agent_events WHERE session_id=?", (clean_session,)).fetchone()[0]),
                "approvals": int(connection.execute("SELECT COUNT(*) FROM agent_approvals WHERE session_id=?", (clean_session,)).fetchone()[0]),
                "grants": int(connection.execute("SELECT COUNT(*) FROM agent_session_grants WHERE session_id=?", (clean_session,)).fetchone()[0]),
            }
            dev_rows = connection.execute(
                "SELECT event_id FROM dev_events WHERE owner_id=? AND project_id=? AND artifact_ref=?",
                (owner, project, clean_session),
            ).fetchall()
            dev_event_ids = [str(row["event_id"]) for row in dev_rows]
            dev_history_count = len(dev_event_ids)
            token = "vo-" + uuid4().hex[:20]
            checkpoint = {
                "session_id": clean_session, "project_id": project,
                "provider_thread_id": thread_id,
                "worktree": str(session.get("worktree") or "")[:800],
                "branch": str(session.get("branch") or "")[:300],
                "include_dev_history": bool(include_dev_history), "dev_history_count": dev_history_count,
                "dev_event_ids": dev_event_ids,
                "counts": counts,
            }
            stamp = time.time()
            connection.execute(
                "INSERT INTO operations(operation_id,owner_id,project_id,operation_type,status,phase,checkpoint,created_at,updated_at) "
                "VALUES(?,?,?,'delete_agent_run','preview','preview',?,?,?)",
                (token, owner, project, _json(checkpoint), stamp, stamp),
            )
        return {"preview_token": token, **checkpoint}

    def delete_archived_agent_session(self, owner_id: str, preview_token: str) -> dict[str, Any]:
        owner, token = _bounded(owner_id, 180), _identifier(preview_token)
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            operation = connection.execute(
                "SELECT * FROM operations WHERE operation_id=? AND owner_id=? AND operation_type='delete_agent_run'",
                (token, owner),
            ).fetchone()
            if operation is None:
                raise ValueError("vibelab_delete_preview_not_found")
            checkpoint = _dict(operation["checkpoint"])
            if str(operation["status"]) == "done":
                return checkpoint
            session_id = _identifier(checkpoint.get("session_id"))
            row = connection.execute(
                "SELECT archived_at FROM agent_sessions WHERE owner_id=? AND session_id=?",
                (owner, session_id),
            ).fetchone()
            if row is None or row["archived_at"] is None:
                raise ValueError("vibelab_agent_archive_required")
            connection.execute("DELETE FROM agent_events WHERE session_id=?", (session_id,))
            connection.execute("DELETE FROM agent_approvals WHERE session_id=?", (session_id,))
            connection.execute("DELETE FROM agent_session_grants WHERE session_id=?", (session_id,))
            if checkpoint.get("include_dev_history"):
                connection.execute(
                    "DELETE FROM dev_events WHERE owner_id=? AND project_id=? AND artifact_ref=?",
                    (owner, str(operation["project_id"]), session_id),
                )
            removed = bool(connection.execute(
                "DELETE FROM agent_sessions WHERE owner_id=? AND session_id=?",
                (owner, session_id),
            ).rowcount)
            result = {**checkpoint, "removed": removed}
            connection.execute(
                "UPDATE operations SET status='done',phase='verified',checkpoint=?,updated_at=? WHERE operation_id=?",
                (_json(result), time.time(), token),
            )
        return result

    def update_agent_session_delete_preview(
        self, owner_id: str, preview_token: str, remote_preview: dict[str, Any],
    ) -> dict[str, Any]:
        owner, token = _bounded(owner_id, 180), _identifier(preview_token)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT checkpoint FROM operations WHERE operation_id=? AND owner_id=? "
                "AND operation_type='delete_agent_run' AND status='preview'",
                (token, owner),
            ).fetchone()
            if row is None:
                raise ValueError("vibelab_delete_preview_not_found")
            checkpoint = _dict(row["checkpoint"])
            checkpoint["remote"] = {
                "session_files": [str(value)[:1000] for value in remote_preview.get("session_files", [])[:20]],
                "thread_id_known": bool(remote_preview.get("thread_id_known")),
                "worktree": str(remote_preview.get("worktree") or checkpoint.get("worktree") or "")[:800],
                "branch": str(remote_preview.get("branch") or checkpoint.get("branch") or "")[:300],
                "changed": bool(remote_preview.get("changed")),
                "merged": bool(remote_preview.get("merged")),
                "unmerged_warning": bool(remote_preview.get("unmerged_warning")),
            }
            connection.execute(
                "UPDATE operations SET checkpoint=?,updated_at=? WHERE operation_id=?",
                (_json(checkpoint), time.time(), token),
            )
        return {"preview_token": token, **checkpoint}

    def get_agent_session_delete_preview(self, owner_id: str, preview_token: str) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT checkpoint FROM operations WHERE operation_id=? AND owner_id=? "
                "AND operation_type='delete_agent_run'",
                (_identifier(preview_token), _bounded(owner_id, 180)),
            ).fetchone()
        if row is None:
            raise ValueError("vibelab_delete_preview_not_found")
        return {"preview_token": _identifier(preview_token), **_dict(row["checkpoint"])}

    def finish_agent_session(self, session_id: str, *, status: str, result: str, cost_usd: float) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET status=?,result=?,cost_usd=cost_usd+?,updated_at=? WHERE session_id=?",
                (_bounded(status, 40), str(result or "")[:100_000], max(0.0, float(cost_usd)),
                 time.time(), _identifier(session_id)),
            )

    def set_agent_session_cost(self, session_id: str, cost_usd: float) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET cost_usd=?,updated_at=? WHERE session_id=?",
                (max(0.0, float(cost_usd)), time.time(), _identifier(session_id)),
            )

    def set_agent_session_tokens(self, session_id: str, token_count: int) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET token_count=?,updated_at=? WHERE session_id=?",
                (max(0, int(token_count)), time.time(), _identifier(session_id)),
            )

    def set_agent_session_autonomy(self, session_id: str, autonomy: str) -> None:
        """Adopt the attached agent's current autonomy level for a continuing run."""
        level = _bounded(autonomy, 2).upper()
        if level not in {"L0", "L1", "L2", "L3"}:
            raise ValueError("vibelab_autonomy_invalid")
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET autonomy=?,updated_at=? WHERE session_id=?",
                (level, time.time(), _identifier(session_id)),
            )

    def set_agent_session_status(self, session_id: str, status: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET status=?,updated_at=? WHERE session_id=?",
                (_bounded(status, 40), time.time(), _identifier(session_id)),
            )

    def mark_later_agent_sessions_rewound(
        self, owner_id: str, target: dict[str, Any],
    ) -> list[str]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT session_id,diagnostic FROM agent_sessions WHERE owner_id=? AND pane_id=? "
                "AND created_at>? AND archived_at IS NULL "
                # A merged run's code is in the project, and a live run is not to be relabelled: only idle runs are "rewound".
                "AND status IN ('done','error','interrupted','cancelled','discarded') ORDER BY created_at",
                (_bounded(owner_id, 180), _identifier(target.get("pane_id")), float(target.get("created_at") or 0)),
            ).fetchall()
            identifiers = [str(row["session_id"]) for row in rows]
            for row in rows:
                diagnostic = _dict(row["diagnostic"])
                diagnostic["rewound"] = True
                connection.execute(
                    "UPDATE agent_sessions SET status='rewound',diagnostic=?,updated_at=? WHERE session_id=?",
                    (_json(diagnostic), time.time(), str(row["session_id"])),
                )
        return identifiers

    def mark_agent_session_running(self, session_id: str) -> None:
        """Advance a live session without resurrecting a terminal one."""

        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET status='running',updated_at=? WHERE session_id=? "
                "AND status NOT IN ('done','error','interrupted','cancelled')",
                (time.time(), _identifier(session_id)),
            )

    def clear_agent_session_model(self, session_id: str) -> None:
        """Forget the model a run was started with (the agent refused it): the next prompt uses the agent's own default."""
        with self._lock, self._connect() as connection:
            connection.execute("UPDATE agent_sessions SET model='' WHERE session_id=?", (_identifier(session_id),))

    def set_agent_provider_thread(self, session_id: str, thread_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET provider_thread_id=?,updated_at=? WHERE session_id=?",
                (_bounded(thread_id, 180), time.time(), _identifier(session_id)),
            )

    def set_agent_model_truth(
        self, session_id: str, *, requested_model: str, requested_effort: str,
        model_used: str, effort_used: str,
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET model=?,effort=?,model_used=?,effort_used=?,updated_at=? WHERE session_id=?",
                (_bounded(requested_model, 160), _bounded(requested_effort, 40),
                 _bounded(model_used, 160), _bounded(effort_used, 40),
                 time.time(), _identifier(session_id)),
            )

    def update_agent_diagnostic(self, session_id: str, diagnostic: dict[str, Any]) -> None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT diagnostic FROM agent_sessions WHERE session_id=?",
                (_identifier(session_id),),
            ).fetchone()
            current = _dict(row["diagnostic"] if row else {})
            # Diagnostics are intentionally compact summaries, but an approval
            # investigation needs the whole bounded post-response sequence,
            # not only the first few frames after the click.
            messages = list(current.get("messages") or ())[-239:]
            diagnostic = redact_structure(dict(diagnostic))          # never store a credential in the details
            messages.append(dict(diagnostic))
            merged = {
                **current, **dict(diagnostic), "messages": messages[-240:],
            }
            connection.execute(
                "UPDATE agent_sessions SET diagnostic=?,updated_at=? WHERE session_id=?",
                (_json(merged), time.time(), _identifier(session_id)),
            )

    def consume_agent_rewind_note(self, session_id: str) -> str:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT diagnostic FROM agent_sessions WHERE session_id=?", (_identifier(session_id),),
            ).fetchone()
            diagnostic = _dict(row["diagnostic"] if row else {})
            note = str(diagnostic.pop("rewind_note", ""))
            if row is not None and note:
                connection.execute(
                    "UPDATE agent_sessions SET diagnostic=?,updated_at=? WHERE session_id=?",
                    (_json(diagnostic), time.time(), _identifier(session_id)),
                )
        return note

    def append_agent_result(self, session_id: str, text: str) -> None:
        value = str(text or "")
        if not value:
            return
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT result FROM agent_sessions WHERE session_id=?", (_identifier(session_id),)
            ).fetchone()
            merged = (str(row["result"] or "") + value)[-100_000:] if row else value[-100_000:]
            connection.execute(
                "UPDATE agent_sessions SET result=?,updated_at=? WHERE session_id=?",
                (merged, time.time(), _identifier(session_id)),
            )

    def set_agent_result(self, session_id: str, text: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE agent_sessions SET result=?,updated_at=? WHERE session_id=?",
                (str(text or "")[-100_000:], time.time(), _identifier(session_id)),
            )

    def save_agent_models(self, agent_ref: str, models: list[dict[str, Any]]) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO agent_model_cache(agent_ref,models,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(agent_ref) DO UPDATE SET models=excluded.models,updated_at=excluded.updated_at",
                (_identifier(agent_ref), _json(models), time.time()),
            )

    def get_agent_models(self, agent_ref: str, *, max_age_seconds: float | None = None) -> list[dict[str, Any]] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT models,updated_at FROM agent_model_cache WHERE agent_ref=?", (_identifier(agent_ref),),
            ).fetchone()
        if row is None or (max_age_seconds is not None and float(row["updated_at"]) < time.time() - max_age_seconds):
            return None
        return [dict(item) for item in _list(row["models"]) if isinstance(item, dict)]

    @staticmethod
    def month_start(now: float | None = None) -> float:
        """First second of the current calendar month (server local time): the budget window starts here."""
        local = time.localtime(float(now if now is not None else time.time()))
        return time.mktime((local.tm_year, local.tm_mon, 1, 0, 0, 0, 0, 0, -1))

    def agent_project_cost(self, owner_id: str, project_id: str, *, since: float | None = None) -> float:
        """Summed run cost of a project; ``since`` limits it to runs started at or after that time (alpha1163: the budget is monthly)."""
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(cost_usd),0) AS total FROM agent_sessions WHERE owner_id=? AND project_id=? AND created_at>=?",
                (_bounded(owner_id, 180), _identifier(project_id), float(since or 0.0)),
            ).fetchone()
        return float(row["total"] if row else 0.0)

    def coding_agent_cost_stats(self, owner_id: str, *, now: float | None = None) -> dict[str, Any]:
        current = float(now if now is not None else time.time())
        local = time.localtime(current)
        month_start = time.mktime((local.tm_year, local.tm_mon, 1, 0, 0, 0, 0, 0, -1))
        today_start = current - (local.tm_hour * 3600 + local.tm_min * 60 + local.tm_sec)
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT s.cost_usd,s.created_at,s.project_id,p.name AS project_name,s.agent_ref,s.model,"
                "COALESCE(NULLIF(s.agent_type,''),a.agent_type,'') AS agent_type "
                "FROM agent_sessions s LEFT JOIN projects p ON p.project_id=s.project_id "
                "LEFT JOIN coding_agents a ON a.ref=s.agent_ref "
                "WHERE s.owner_id=? AND s.status='done'",
                (_bounded(owner_id, 180),),
            ).fetchall()
        projected = [self._project(row) for row in rows]
        def total(after: float) -> float:
            return sum(float(row.get("cost_usd") or 0) for row in projected if float(row.get("created_at") or 0) >= after)
        def count(after: float) -> int:
            return sum(float(row.get("created_at") or 0) >= after for row in projected)
        def grouped(key: str) -> list[dict[str, Any]]:
            values: dict[str, dict[str, Any]] = {}
            for row in projected:
                label = str(row.get(key) or "—")
                item = values.setdefault(label, {"name": label, "cost_usd": 0.0, "runs": 0})
                item["cost_usd"] += float(row.get("cost_usd") or 0)
                item["runs"] += 1
            return sorted(values.values(), key=lambda item: (-item["cost_usd"], item["name"]))
        return {
            "today": total(today_start), "today_runs": count(today_start),
            "seven_days": total(current - 7 * 86400), "seven_days_runs": count(current - 7 * 86400),
            "month": total(month_start), "month_runs": count(month_start), "runs": len(projected),
            "projects": grouped("project_name"), "agents": grouped("agent_ref"), "models": grouped("model"),
            "types": self._cost_by_agent_type(projected),
            "quotas": [
                {"ref": agent["ref"], "agent_type": agent["agent_type"], **dict(agent.get("quota_snapshot") or {})}
                for agent in self.list_coding_agents() if agent.get("quota_snapshot")
            ],
        }

    @staticmethod
    def _cost_by_agent_type(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Runs and cost per agent type (Codex, Claude, ...). ``unknown_runs`` = finished runs that carry no cost at all,
        so the page can say «unknown» instead of presenting a missing price as 0 dollars."""
        values: dict[str, dict[str, Any]] = {}
        for row in rows:
            kind = str(row.get("agent_type") or "—")
            item = values.setdefault(kind, {"name": kind, "cost_usd": 0.0, "runs": 0, "unknown_runs": 0})
            cost = float(row.get("cost_usd") or 0)
            item["cost_usd"] += cost
            item["runs"] += 1
            item["unknown_runs"] += 1 if cost <= 0 else 0
        return sorted(values.values(), key=lambda item: (-item["runs"], item["name"]))

    def add_agent_event(self, session_id: str, event_type: str, payload: dict[str, Any]) -> None:
        now = time.time()
        with self._lock, self._connect() as connection:
            if event_type == "heartbeat":
                # One row per silent stretch: a heartbeat arrives every second while the agent is quiet, and the
                # event list is bounded, so unbounded heartbeat rows pushed the newest events (the final answer) out.
                last = connection.execute(
                    "SELECT event_id,event_type FROM agent_events WHERE session_id=? ORDER BY event_id DESC LIMIT 1",
                    (_identifier(session_id),),
                ).fetchone()
                if last is not None and str(last["event_type"]) == "heartbeat":
                    connection.execute(
                        "UPDATE agent_events SET payload=?,created_at=? WHERE event_id=?",
                        (_json(payload), now, int(last["event_id"])),
                    )
                    connection.execute(
                        "UPDATE agent_sessions SET last_event_at=?,updated_at=? WHERE session_id=?",
                        (now, now, _identifier(session_id)),
                    )
                    return
            connection.execute(
                "INSERT INTO agent_events(session_id,event_type,payload,created_at) VALUES(?,?,?,?)",
                (_identifier(session_id), _identifier(event_type, 80), _json(payload), now),
            )
            connection.execute(
                "UPDATE agent_sessions SET last_event_at=?,updated_at=? WHERE session_id=?",
                (now, now, _identifier(session_id)),
            )

    def hide_agent_turn(self, owner_id: str, session_id: str, prompt_event_id: int) -> int:
        """Hide one turn (its prompt row and everything until the next prompt) from the view.

        The rows stay stored: file changes keep feeding the merge/discard counters
        and the provider thread is untouched, so the coding agent still remembers
        the turn. Only the owner's chat view drops it.
        """
        clean_session = _identifier(session_id)
        with self._lock, self._connect() as connection:
            session = connection.execute(
                "SELECT status FROM agent_sessions WHERE owner_id=? AND session_id=?",
                (_bounded(owner_id, 180), clean_session),
            ).fetchone()
            if session is None:
                raise ValueError("vibelab_agent_session_not_found")
            if str(session["status"]) in {"running", "waiting_approval", "starting"}:
                raise ValueError("vibelab_agent_turn_run_active")
            prompts = connection.execute(
                "SELECT event_id,payload FROM agent_events WHERE session_id=? AND event_type='user_prompt' "
                "ORDER BY event_id",
                (clean_session,),
            ).fetchall()
            target = next((row for row in prompts if int(row["event_id"]) == int(prompt_event_id)), None)
            if target is None:
                raise ValueError("vibelab_agent_turn_not_found")
            visible = [row for row in prompts if not _dict(row["payload"]).get("hidden")]
            if _dict(target["payload"]).get("hidden"):
                return 0
            if len(visible) < 2:
                raise ValueError("vibelab_agent_turn_last_visible")
            payload = _dict(target["payload"])
            payload["hidden"] = True
            connection.execute(
                "UPDATE agent_events SET payload=? WHERE event_id=?", (_json(payload), int(target["event_id"])),
            )
        return 1

    def upsert_agent_stream_event(
        self, session_id: str, event_type: str, item_id: str, payload: dict[str, Any], *, append_text: bool = False,
    ) -> None:
        """Persist one mutable row per streaming protocol item."""
        now = time.time()
        identifier = _identifier(session_id)
        with self._lock, self._connect() as connection:
            # A streamed item is mutable only within its own turn. Providers restart their item counters per
            # turn (Claude: ``claude-answer-1``), so matching across the whole session appended the answer of a
            # follow-up to the answer of the first prompt (answer above the new prompt, nothing below it).
            turn_start = connection.execute(
                "SELECT COALESCE(MAX(event_id),0) FROM agent_events WHERE session_id=? AND event_type='user_prompt'",
                (identifier,),
            ).fetchone()[0]
            rows = connection.execute(
                "SELECT event_id,payload FROM agent_events WHERE session_id=? AND event_type=? AND event_id>? "
                "ORDER BY event_id DESC LIMIT 64", (identifier, _identifier(event_type, 80), int(turn_start or 0)),
            ).fetchall()
            match = next((row for row in rows if str(_dict(row["payload"]).get("item_id") or "") == item_id), None)
            if match is None:
                connection.execute(
                    "INSERT INTO agent_events(session_id,event_type,payload,created_at) VALUES(?,?,?,?)",
                    (identifier, _identifier(event_type, 80), _json(payload), now),
                )
            else:
                if append_text:
                    previous = _dict(match["payload"])
                    payload = {**previous, **payload, "text": str(previous.get("text") or "") + str(payload.get("text") or "")}
                connection.execute(
                    "UPDATE agent_events SET payload=? WHERE event_id=?", (_json(payload), int(match["event_id"])),
                )
            connection.execute(
                "UPDATE agent_sessions SET last_event_at=?,updated_at=? WHERE session_id=?", (now, now, identifier),
            )

    def list_agent_events(self, owner_id: str, session_id: str) -> list[dict[str, Any]]:
        """Return the bounded structured event stream for one owned session."""
        with self._lock, self._connect() as connection:
            # Newest rows win when the bound is hit (the final answer is the newest event), and heartbeat rows of
            # runs stored before they were collapsed are dropped except the latest event itself (stall detection).
            rows = connection.execute(
                "SELECT * FROM (SELECT e.* FROM agent_events e JOIN agent_sessions s ON s.session_id=e.session_id "
                "WHERE s.owner_id=? AND e.session_id=? AND (e.event_type<>'heartbeat' OR e.event_id="
                "(SELECT MAX(event_id) FROM agent_events WHERE session_id=e.session_id)) "
                "ORDER BY e.event_id DESC LIMIT 5000) ORDER BY event_id",
                (_bounded(owner_id, 180), _identifier(session_id)),
            ).fetchall()
        result = [self._project(row) for row in rows]
        for row in result:
            row["payload"] = _dict(row.get("payload"))
        return result

    def add_agent_approval(
        self, *, session_id: str, owner_id: str, request_id: str, token: str,
        action: dict[str, Any], state: str, reason: str,
    ) -> None:
        now = time.time()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO agent_approvals(session_id,owner_id,request_id,token,action,state,reason,created_at,decided_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (_identifier(session_id), _bounded(owner_id, 180), _bounded(request_id, 180),
                 _bounded(token, 64), _json(action), _bounded(state, 40), _bounded(reason, 180),
                 now, now if state != "pending" else None),
            )

    def list_agent_approvals(self, owner_id: str, session_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_approvals WHERE owner_id=? AND session_id=? ORDER BY created_at",
                (_bounded(owner_id, 180), _identifier(session_id)),
            ).fetchall()
        result = [self._project(row) for row in rows]
        for row in result:
            row["action"] = _dict(row.get("action"))
        return result

    def list_expired_agent_approvals(self, *, before: float) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_approvals WHERE state='pending' AND created_at<? ORDER BY created_at",
                (float(before),),
            ).fetchall()
        result = [self._project(row) for row in rows]
        for row in result:
            row["action"] = _dict(row.get("action"))
        return result

    def get_agent_approval(self, owner_id: str, session_id: str, token: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM agent_approvals WHERE owner_id=? AND session_id=? AND token=?",
                (_bounded(owner_id, 180), _identifier(session_id), _bounded(token, 64)),
            ).fetchone()
        if row is None:
            return None
        result = self._project(row)
        result["action"] = _dict(result.get("action"))
        return result

    def decide_agent_approval(
        self, owner_id: str, session_id: str, token: str, state: str, reason: str,
    ) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE agent_approvals SET state=?,reason=?,decided_at=? WHERE owner_id=? AND session_id=? AND token=? AND state=\'pending\'",
                (_bounded(state, 40), _bounded(reason, 180), time.time(), _bounded(owner_id, 180),
                 _identifier(session_id), _bounded(token, 64)),
            )
        return bool(cursor.rowcount)

    def queue_agent_approval_delivery(
        self, owner_id: str, session_id: str, token: str, decision: str,
    ) -> bool:
        """Durably hand a kernel-approved reply to the worker that owns the SSH stream.

        The browser request can land on a different web worker.  That worker
        deliberately has no SSH channel and must not pretend that it wrote a
        JSON-RPC frame.  The owning worker claims this SQLite-backed handoff
        from its stream loop instead.
        """
        target = "delivery_allow" if str(decision).lower() in {"once", "session", "allow"} else "delivery_deny"
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE agent_approvals SET state=?,reason=?,decided_at=? "
                "WHERE owner_id=? AND session_id=? AND token=? AND state='pending'",
                (target, f"queued:{decision}"[:180], time.time(), _bounded(owner_id, 180),
                 _identifier(session_id), _bounded(token, 64)),
            )
        return bool(cursor.rowcount)

    def claim_agent_approval_delivery(self, session_id: str) -> dict[str, Any] | None:
        """Claim one queued reply exactly once for the process owning *session_id*."""
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM agent_approvals WHERE session_id=? "
                "AND state IN ('delivery_allow','delivery_deny') ORDER BY created_at LIMIT 1",
                (_identifier(session_id),),
            ).fetchone()
            if row is None:
                return None
            cursor = connection.execute(
                "UPDATE agent_approvals SET state='delivery_sending',reason=?,decided_at=? "
                "WHERE approval_id=? AND state IN ('delivery_allow','delivery_deny')",
                (str(row["reason"] or "")[:180], time.time(), int(row["approval_id"])),
            )
            if not cursor.rowcount:
                return None
        result = self._project(row)
        result["action"] = _dict(result.get("action"))
        return result

    def finish_agent_approval_delivery(
        self, session_id: str, request_id: str, *, state: str, reason: str,
    ) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE agent_approvals SET state=?,reason=?,decided_at=? "
                "WHERE approval_id=(SELECT MAX(approval_id) FROM agent_approvals "
                "WHERE session_id=? AND request_id=? AND state='delivery_sending')",
                (_bounded(state, 40), _bounded(reason, 180), time.time(),
                 _identifier(session_id), _bounded(request_id, 180)),
            )
        return bool(cursor.rowcount)

    def add_agent_session_grant(self, session_id: str, action_fingerprint: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO agent_session_grants(session_id,action_fingerprint,created_at) VALUES(?,?,?)",
                (_identifier(session_id), _bounded(action_fingerprint, 64), time.time()),
            )

    def has_agent_session_grant(self, session_id: str, action_fingerprint: str) -> bool:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM agent_session_grants WHERE session_id=? AND action_fingerprint=?",
                (_identifier(session_id), _bounded(action_fingerprint, 64)),
            ).fetchone()
        return row is not None

    def interrupt_orphaned_agent_sessions(self) -> int:
        with self._lock, self._connect() as connection:
            now = time.time()
            # Say WHY the run ended: it used to turn "Cancelled" with no explanation after an ARIA restart/update.
            rows = connection.execute(
                "SELECT session_id FROM agent_sessions WHERE status IN ('running','waiting_approval')"
            ).fetchall()
            for row in rows:
                connection.execute(
                    "INSERT INTO agent_events(session_id,event_type,payload,created_at) VALUES(?,?,?,?)",
                    (row["session_id"], "progress", _json({"message": "worker_restart"}), now),
                )
            cursor = connection.execute(
                "UPDATE agent_sessions SET status='interrupted',result='worker_restart',updated_at=? WHERE status IN ('running','waiting_approval')",
                (now,),
            )
        return max(0, int(cursor.rowcount or 0))
