"""Pydantic domain models for EDITH Core."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentStatus(StrEnum):
    QUEUED = "queued"
    STARTING = "starting"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    TIMED_OUT = "timed_out"


class CanvasKind(StrEnum):
    MARKDOWN = "markdown"
    HTML = "html"


class ProjectCreate(BaseModel):
    name: str
    repo_path: str
    default_branch: str = "main"
    conventions: str = ""


class Project(ProjectCreate):
    id: str


class AgentCreate(BaseModel):
    kind: str = "cli"  # claude_code | antigravity | cli
    task: str
    project: str | None = None
    name: str | None = None
    template: str | None = None
    command: list[str] | None = None  # optional explicit command for cli adapter


class AgentRecord(BaseModel):
    id: str
    name: str
    kind: str
    project_id: str | None = None
    task: str
    status: AgentStatus = AgentStatus.QUEUED
    session_id: str | None = None
    worktree_path: str | None = None
    character: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    cost_usd: float = 0.0
    last_output: str = ""


class EventRecord(BaseModel):
    id: str
    agent_id: str | None = None
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    speak: bool = False
    created_at: str = Field(default_factory=utc_now_iso)


class ApprovalRecord(BaseModel):
    id: str
    agent_id: str
    action: str
    details: dict[str, Any] = Field(default_factory=dict)
    status: ApprovalStatus = ApprovalStatus.PENDING
    decided_by: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    decided_at: str | None = None


class ApprovalDecision(BaseModel):
    decision: str  # approve | deny
    decided_by: str = "user"


class CanvasCreate(BaseModel):
    title: str
    kind: CanvasKind = CanvasKind.MARKDOWN
    content: str | None = None
    brief: str | None = None
    created_by: str = "edith"
    project_id: str | None = None


class CanvasUpdate(BaseModel):
    instruction: str | None = None
    content: str | None = None


class CanvasDoc(BaseModel):
    id: str
    title: str
    kind: CanvasKind
    created_by: str = "edith"
    project_id: str | None = None
    current_version: int = 1
    pinned: bool = False
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    content: str | None = None


class ChatRequest(BaseModel):
    message: str
    focused_doc_id: str | None = None


class ChatResponse(BaseModel):
    reply: str
    mode: str
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)


class PersonaUpdate(BaseModel):
    mode: str
