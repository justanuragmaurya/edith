"""Async SQLite persistence layer for EDITH Core."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import aiosqlite

from core.models import (
    AgentRecord,
    AgentStatus,
    ApprovalRecord,
    ApprovalStatus,
    CanvasDoc,
    CanvasKind,
    EventRecord,
    Project,
    utc_now_iso,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    repo_path TEXT NOT NULL,
    default_branch TEXT NOT NULL DEFAULT 'main',
    conventions TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    project_id TEXT,
    task TEXT NOT NULL,
    status TEXT NOT NULL,
    session_id TEXT,
    worktree_path TEXT,
    character TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    last_output TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    agent_id TEXT,
    type TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    speak INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    from_agent TEXT NOT NULL,
    to_target TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    action TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    decided_by TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS canvas_docs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    created_by TEXT NOT NULL,
    project_id TEXT,
    current_version INTEGER NOT NULL DEFAULT 1,
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS screen_actions (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    step INTEGER NOT NULL,
    action TEXT NOT NULL,
    screenshot_thumb TEXT,
    approved INTEGER,
    result TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    system_prompt TEXT NOT NULL DEFAULT '',
    allowed_tools TEXT NOT NULL DEFAULT '[]',
    permission_mode TEXT NOT NULL DEFAULT 'default'
);
"""


class Database:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_SQL)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    # --- Projects ---
    async def create_project(
        self, name: str, repo_path: str, default_branch: str = "main", conventions: str = ""
    ) -> Project:
        pid = uuid.uuid4().hex[:10]
        await self.conn.execute(
            "INSERT INTO projects (id, name, repo_path, default_branch, conventions) VALUES (?, ?, ?, ?, ?)",
            (pid, name, repo_path, default_branch, conventions),
        )
        await self.conn.commit()
        return Project(
            id=pid,
            name=name,
            repo_path=repo_path,
            default_branch=default_branch,
            conventions=conventions,
        )

    async def list_projects(self) -> list[Project]:
        cur = await self.conn.execute("SELECT * FROM projects ORDER BY name")
        rows = await cur.fetchall()
        return [Project(**dict(r)) for r in rows]

    async def get_project(self, name_or_id: str) -> Project | None:
        cur = await self.conn.execute(
            "SELECT * FROM projects WHERE id = ? OR name = ?", (name_or_id, name_or_id)
        )
        row = await cur.fetchone()
        return Project(**dict(row)) if row else None

    # --- Agents ---
    async def insert_agent(self, agent: AgentRecord) -> None:
        await self.conn.execute(
            """
            INSERT INTO agents (
                id, name, kind, project_id, task, status, session_id,
                worktree_path, character, created_at, updated_at, cost_usd, last_output
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                agent.id,
                agent.name,
                agent.kind,
                agent.project_id,
                agent.task,
                agent.status.value,
                agent.session_id,
                agent.worktree_path,
                agent.character,
                agent.created_at,
                agent.updated_at,
                agent.cost_usd,
                agent.last_output,
            ),
        )
        await self.conn.commit()

    async def update_agent(self, agent_id: str, **fields: Any) -> AgentRecord | None:
        if not fields:
            return await self.get_agent(agent_id)
        fields["updated_at"] = utc_now_iso()
        cols = []
        vals = []
        for k, v in fields.items():
            cols.append(f"{k} = ?")
            vals.append(v.value if isinstance(v, AgentStatus) else v)
        vals.append(agent_id)
        await self.conn.execute(f"UPDATE agents SET {', '.join(cols)} WHERE id = ?", vals)
        await self.conn.commit()
        return await self.get_agent(agent_id)

    async def get_agent(self, id_or_name: str) -> AgentRecord | None:
        cur = await self.conn.execute(
            "SELECT * FROM agents WHERE id = ? OR name = ?", (id_or_name, id_or_name)
        )
        row = await cur.fetchone()
        return AgentRecord(**dict(row)) if row else None

    async def list_agents(self, status: str | None = None) -> list[AgentRecord]:
        if status:
            cur = await self.conn.execute(
                "SELECT * FROM agents WHERE status = ? ORDER BY created_at DESC", (status,)
            )
        else:
            cur = await self.conn.execute("SELECT * FROM agents ORDER BY created_at DESC")
        rows = await cur.fetchall()
        return [AgentRecord(**dict(r)) for r in rows]

    # --- Events ---
    async def insert_event(self, event: EventRecord) -> None:
        await self.conn.execute(
            "INSERT INTO events (id, agent_id, type, payload, speak, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                event.id,
                event.agent_id,
                event.type,
                json.dumps(event.payload),
                1 if event.speak else 0,
                event.created_at,
            ),
        )
        await self.conn.commit()

    async def list_events(
        self, agent_id: str | None = None, limit: int = 100
    ) -> list[EventRecord]:
        if agent_id:
            cur = await self.conn.execute(
                "SELECT * FROM events WHERE agent_id = ? ORDER BY created_at DESC LIMIT ?",
                (agent_id, limit),
            )
        else:
            cur = await self.conn.execute(
                "SELECT * FROM events ORDER BY created_at DESC LIMIT ?", (limit,)
            )
        rows = await cur.fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"] or "{}")
            d["speak"] = bool(d["speak"])
            result.append(EventRecord(**d))
        return list(reversed(result))

    # --- Approvals ---
    async def insert_approval(self, approval: ApprovalRecord) -> None:
        await self.conn.execute(
            """
            INSERT INTO approvals (id, agent_id, action, details, status, decided_by, created_at, decided_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                approval.id,
                approval.agent_id,
                approval.action,
                json.dumps(approval.details),
                approval.status.value,
                approval.decided_by,
                approval.created_at,
                approval.decided_at,
            ),
        )
        await self.conn.commit()

    async def update_approval(
        self, approval_id: str, status: ApprovalStatus, decided_by: str
    ) -> ApprovalRecord | None:
        now = utc_now_iso()
        await self.conn.execute(
            "UPDATE approvals SET status = ?, decided_by = ?, decided_at = ? WHERE id = ?",
            (status.value, decided_by, now, approval_id),
        )
        await self.conn.commit()
        return await self.get_approval(approval_id)

    async def get_approval(self, approval_id: str) -> ApprovalRecord | None:
        cur = await self.conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,))
        row = await cur.fetchone()
        if not row:
            return None
        d = dict(row)
        d["details"] = json.loads(d["details"] or "{}")
        return ApprovalRecord(**d)

    async def list_approvals(self, pending_only: bool = False) -> list[ApprovalRecord]:
        if pending_only:
            cur = await self.conn.execute(
                "SELECT * FROM approvals WHERE status = ? ORDER BY created_at DESC",
                (ApprovalStatus.PENDING.value,),
            )
        else:
            cur = await self.conn.execute("SELECT * FROM approvals ORDER BY created_at DESC")
        rows = await cur.fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["details"] = json.loads(d["details"] or "{}")
            out.append(ApprovalRecord(**d))
        return out

    # --- Canvas ---
    async def insert_canvas_doc(self, doc: CanvasDoc) -> None:
        await self.conn.execute(
            """
            INSERT INTO canvas_docs (
                id, title, kind, created_by, project_id, current_version, pinned, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc.id,
                doc.title,
                doc.kind.value,
                doc.created_by,
                doc.project_id,
                doc.current_version,
                1 if doc.pinned else 0,
                doc.created_at,
                doc.updated_at,
            ),
        )
        await self.conn.commit()

    async def update_canvas_doc(self, doc_id: str, **fields: Any) -> CanvasDoc | None:
        if not fields:
            return await self.get_canvas_doc(doc_id)
        fields["updated_at"] = utc_now_iso()
        cols = []
        vals = []
        for k, v in fields.items():
            cols.append(f"{k} = ?")
            if isinstance(v, CanvasKind):
                vals.append(v.value)
            elif isinstance(v, bool):
                vals.append(1 if v else 0)
            else:
                vals.append(v)
        vals.append(doc_id)
        await self.conn.execute(f"UPDATE canvas_docs SET {', '.join(cols)} WHERE id = ?", vals)
        await self.conn.commit()
        return await self.get_canvas_doc(doc_id)

    async def get_canvas_doc(self, doc_id: str) -> CanvasDoc | None:
        cur = await self.conn.execute("SELECT * FROM canvas_docs WHERE id = ?", (doc_id,))
        row = await cur.fetchone()
        if not row:
            return None
        d = dict(row)
        d["pinned"] = bool(d["pinned"])
        return CanvasDoc(**d)

    async def list_canvas_docs(self) -> list[CanvasDoc]:
        cur = await self.conn.execute("SELECT * FROM canvas_docs ORDER BY updated_at DESC")
        rows = await cur.fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["pinned"] = bool(d["pinned"])
            out.append(CanvasDoc(**d))
        return out

    async def delete_canvas_doc(self, doc_id: str) -> bool:
        cur = await self.conn.execute("DELETE FROM canvas_docs WHERE id = ?", (doc_id,))
        await self.conn.commit()
        return cur.rowcount > 0
