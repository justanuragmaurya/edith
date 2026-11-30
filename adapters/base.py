"""AgentAdapter protocol and event structures."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol


@dataclass
class AdapterEvent:
    type: str  # agent.output | agent.finished | agent.failed
    text: str = ""
    cost_usd: float = 0.0
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentTaskContext:
    agent_id: str
    name: str
    kind: str
    task: str
    worktree_path: str
    project_name: str | None = None
    command: list[str] | None = None
    template: str | None = None
    session_id: str | None = None


class AgentAdapter(Protocol):
    kind: str

    async def start(self, ctx: AgentTaskContext) -> str:
        """Start the agent task and return a session id."""
        ...

    async def send(self, ctx: AgentTaskContext, text: str) -> None:
        """Send a follow-up message to a running agent."""
        ...

    async def stop(self, ctx: AgentTaskContext) -> None:
        """Stop the running agent."""
        ...

    def events(self, ctx: AgentTaskContext) -> AsyncIterator[AdapterEvent]:
        """Yield events until the agent finishes, fails, or stops."""
        ...
