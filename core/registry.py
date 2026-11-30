"""Task registry & agent lifecycle manager."""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path

from adapters.base import AgentAdapter, AgentTaskContext
from core.approvals import ApprovalGate
from core.config import AppConfig
from core.db import Database
from core.events import EventBus
from core.models import AgentCreate, AgentRecord, AgentStatus
from core.worktrees import create_worktree, get_worktree_diff

logger = logging.getLogger(__name__)

AGENT_CHARACTERS = [
    ("Forge", "Fast builder, loves clean diffs."),
    ("Scout", "Sharp researcher, checks twice before touching code."),
    ("Patch", "Pragmatic fixer, keeps changes minimal."),
    ("Verve", "Energetic prototyper, ships fast and tests right away."),
    ("Lens", "Picky reviewer, polite but catches every edge case."),
]


class TaskRegistry:
    def __init__(
        self,
        config: AppConfig,
        db: Database,
        bus: EventBus,
        approvals: ApprovalGate,
        adapters: dict[str, AgentAdapter],
    ) -> None:
        self._config = config
        self._db = db
        self._bus = bus
        self._approvals = approvals
        self._adapters = adapters
        self._sem = asyncio.Semaphore(config.core.max_parallel_agents)
        self._runners: dict[str, asyncio.Task[None]] = {}
        self._contexts: dict[str, AgentTaskContext] = {}
        self._char_idx = 0

    def _next_character(self) -> tuple[str, str]:
        name, blurb = AGENT_CHARACTERS[self._char_idx % len(AGENT_CHARACTERS)]
        self._char_idx += 1
        return name, blurb

    async def start_agent(self, req: AgentCreate) -> AgentRecord:
        if req.kind not in self._adapters:
            available = ", ".join(sorted(self._adapters))
            raise ValueError(f"Unknown agent kind {req.kind!r}. Available: {available}")

        agent_id = uuid.uuid4().hex[:10]
        char_name, char_blurb = self._next_character()
        agent_name = req.name or f"{char_name.lower()}-{agent_id[:4]}"

        project_id: str | None = None
        project_name: str | None = None
        repo_path: Path | None = None
        default_branch = "main"

        if req.project:
            proj = await self._db.get_project(req.project)
            if not proj:
                raise ValueError(f"Project {req.project!r} not found")
            project_id = proj.id
            project_name = proj.name
            repo_path = Path(proj.repo_path).expanduser()
            default_branch = proj.default_branch

        record = AgentRecord(
            id=agent_id,
            name=agent_name,
            kind=req.kind,
            project_id=project_id,
            task=req.task,
            status=AgentStatus.QUEUED,
            character=char_blurb if self._config.persona.agent_characters else None,
        )
        await self._db.insert_agent(record)
        await self._bus.emit(
            "agent.created",
            {"agent": record.model_dump()},
            agent_id=agent_id,
        )

        runner = asyncio.create_task(
            self._run_agent(
                record=record,
                req=req,
                repo_path=repo_path,
                default_branch=default_branch,
                project_name=project_name,
            ),
            name=f"agent-{agent_name}",
        )
        self._runners[agent_id] = runner
        return record

    async def _run_agent(
        self,
        *,
        record: AgentRecord,
        req: AgentCreate,
        repo_path: Path | None,
        default_branch: str,
        project_name: str | None,
    ) -> None:
        adapter = self._adapters[record.kind]
        async with self._sem:
            try:
                await self._set_status(record.id, AgentStatus.STARTING)

                if repo_path is not None:
                    workspaces_root = self._config.resolve_path(self._config.core.workspaces_root)
                    wt = await create_worktree(repo_path, workspaces_root, record.name, default_branch)
                    worktree_str = str(wt)
                else:
                    worktree_str = str(Path.cwd())

                await self._db.update_agent(record.id, worktree_path=worktree_str)

                ctx = AgentTaskContext(
                    agent_id=record.id,
                    name=record.name,
                    kind=record.kind,
                    task=record.task,
                    worktree_path=worktree_str,
                    project_name=project_name,
                    command=req.command,
                    template=req.template,
                )
                self._contexts[record.id] = ctx

                session_id = await adapter.start(ctx)
                ctx.session_id = session_id
                await self._db.update_agent(record.id, session_id=session_id)
                await self._set_status(record.id, AgentStatus.RUNNING)

                final_status: AgentStatus | None = None
                async for ev in adapter.events(ctx):
                    if ctx.session_id and ctx.session_id != session_id:
                        session_id = ctx.session_id
                        await self._db.update_agent(record.id, session_id=session_id)
                    if ev.type == "agent.output":
                        await self._db.update_agent(record.id, last_output=ev.text[:2000])
                        await self._bus.emit(
                            "agent.output",
                            {"agent_id": record.id, "name": record.name, "text": ev.text, **ev.payload},
                            agent_id=record.id,
                        )
                    elif ev.type == "agent.finished":
                        final_status = AgentStatus.DONE
                        await self._db.update_agent(
                            record.id,
                            status=AgentStatus.DONE,
                            last_output=ev.text[:2000],
                            cost_usd=ev.cost_usd,
                        )
                        await self._bus.emit(
                            "agent.finished",
                            {
                                "agent_id": record.id,
                                "name": record.name,
                                "summary": ev.text,
                                "cost_usd": ev.cost_usd,
                            },
                            agent_id=record.id,
                            speak=True,
                        )
                    elif ev.type == "agent.failed":
                        final_status = AgentStatus.FAILED
                        await self._db.update_agent(
                            record.id,
                            status=AgentStatus.FAILED,
                            last_output=ev.text[:2000],
                        )
                        await self._bus.emit(
                            "agent.failed",
                            {
                                "agent_id": record.id,
                                "name": record.name,
                                "error": ev.text,
                            },
                            agent_id=record.id,
                            speak=True,
                        )

                if final_status is None:
                    current = await self._db.get_agent(record.id)
                    if current and current.status not in {
                        AgentStatus.DONE,
                        AgentStatus.FAILED,
                        AgentStatus.STOPPED,
                    }:
                        await self._set_status(record.id, AgentStatus.DONE)
            except asyncio.CancelledError:
                await self._set_status(record.id, AgentStatus.STOPPED)
                raise
            except Exception as exc:
                logger.exception("Agent %s crashed", record.name)
                await self._db.update_agent(
                    record.id, status=AgentStatus.FAILED, last_output=str(exc)[:2000]
                )
                await self._bus.emit(
                    "agent.failed",
                    {"agent_id": record.id, "name": record.name, "error": str(exc)},
                    agent_id=record.id,
                    speak=True,
                )
            finally:
                self._contexts.pop(record.id, None)
                self._runners.pop(record.id, None)

    async def _set_status(self, agent_id: str, status: AgentStatus) -> None:
        updated = await self._db.update_agent(agent_id, status=status)
        if updated:
            await self._bus.emit(
                "agent.status",
                {"agent_id": agent_id, "name": updated.name, "status": status.value},
                agent_id=agent_id,
            )

    async def send_message(self, id_or_name: str, text: str) -> AgentRecord:
        agent = await self._db.get_agent(id_or_name)
        if not agent:
            raise KeyError(f"Agent {id_or_name!r} not found")
        ctx = self._contexts.get(agent.id)
        if ctx:
            adapter = self._adapters[agent.kind]
            await adapter.send(ctx, text)
            await self._bus.emit(
                "message.posted",
                {"from": "user", "to": agent.name, "text": text},
                agent_id=agent.id,
            )
            return agent

        # Allow resuming completed/stopped claude_code or antigravity sessions with a follow-up turn
        if agent.kind in {"claude_code", "antigravity"} and agent.session_id and agent.kind in self._adapters:
            await self._bus.emit(
                "message.posted",
                {"from": "user", "to": agent.name, "text": text},
                agent_id=agent.id,
            )
            resumed_record = agent.model_copy(update={"task": text, "status": AgentStatus.QUEUED})
            await self._db.update_agent(agent.id, task=text, status=AgentStatus.QUEUED)
            runner = asyncio.create_task(
                self._resume_agent(record=resumed_record),
                name=f"agent-resume-{agent.name}",
            )
            self._runners[agent.id] = runner
            return resumed_record

        raise RuntimeError(f"Agent {agent.name!r} is not currently running")

    async def _resume_agent(self, *, record: AgentRecord) -> None:
        adapter = self._adapters[record.kind]
        async with self._sem:
            try:
                await self._set_status(record.id, AgentStatus.STARTING)
                worktree_str = record.worktree_path or str(Path.cwd())
                ctx = AgentTaskContext(
                    agent_id=record.id,
                    name=record.name,
                    kind=record.kind,
                    task=record.task,
                    worktree_path=worktree_str,
                    session_id=record.session_id,
                )
                self._contexts[record.id] = ctx
                session_id = await adapter.start(ctx)
                ctx.session_id = session_id
                await self._db.update_agent(record.id, session_id=session_id)
                await self._set_status(record.id, AgentStatus.RUNNING)

                final_status: AgentStatus | None = None
                async for ev in adapter.events(ctx):
                    if ctx.session_id and ctx.session_id != session_id:
                        session_id = ctx.session_id
                        await self._db.update_agent(record.id, session_id=session_id)
                    if ev.type == "agent.output":
                        await self._db.update_agent(record.id, last_output=ev.text[:2000])
                        await self._bus.emit(
                            "agent.output",
                            {"agent_id": record.id, "name": record.name, "text": ev.text, **ev.payload},
                            agent_id=record.id,
                        )
                    elif ev.type == "agent.finished":
                        final_status = AgentStatus.DONE
                        await self._db.update_agent(
                            record.id,
                            status=AgentStatus.DONE,
                            last_output=ev.text[:2000],
                            cost_usd=record.cost_usd + ev.cost_usd,
                        )
                        await self._bus.emit(
                            "agent.finished",
                            {
                                "agent_id": record.id,
                                "name": record.name,
                                "summary": ev.text,
                                "cost_usd": record.cost_usd + ev.cost_usd,
                            },
                            agent_id=record.id,
                            speak=True,
                        )
                    elif ev.type == "agent.failed":
                        final_status = AgentStatus.FAILED
                        await self._db.update_agent(
                            record.id,
                            status=AgentStatus.FAILED,
                            last_output=ev.text[:2000],
                        )
                        await self._bus.emit(
                            "agent.failed",
                            {"agent_id": record.id, "name": record.name, "error": ev.text},
                            agent_id=record.id,
                            speak=True,
                        )
                if final_status is None:
                    await self._set_status(record.id, AgentStatus.DONE)
            except asyncio.CancelledError:
                await self._set_status(record.id, AgentStatus.STOPPED)
                raise
            except Exception as exc:
                logger.exception("Resumed agent %s crashed", record.name)
                await self._db.update_agent(
                    record.id, status=AgentStatus.FAILED, last_output=str(exc)[:2000]
                )
                await self._bus.emit(
                    "agent.failed",
                    {"agent_id": record.id, "name": record.name, "error": str(exc)},
                    agent_id=record.id,
                    speak=True,
                )
            finally:
                self._contexts.pop(record.id, None)
                self._runners.pop(record.id, None)

    async def stop_agent(self, id_or_name: str) -> AgentRecord:
        agent = await self._db.get_agent(id_or_name)
        if not agent:
            raise KeyError(f"Agent {id_or_name!r} not found")
        ctx = self._contexts.get(agent.id)
        if ctx:
            adapter = self._adapters[agent.kind]
            await adapter.stop(ctx)
        runner = self._runners.get(agent.id)
        if runner and not runner.done():
            runner.cancel()
        updated = await self._db.update_agent(agent.id, status=AgentStatus.STOPPED)
        await self._bus.emit(
            "agent.status",
            {"agent_id": agent.id, "name": agent.name, "status": AgentStatus.STOPPED.value},
            agent_id=agent.id,
        )
        return updated or agent

    async def stop_all(self) -> int:
        active = list(self._runners.keys())
        for agent_id in active:
            try:
                await self.stop_agent(agent_id)
            except Exception:
                logger.exception("Error stopping agent %s", agent_id)
        await self._approvals.deny_all_pending(decided_by="stop_all")
        return len(active)

    async def get_diff(self, id_or_name: str) -> str:
        agent = await self._db.get_agent(id_or_name)
        if not agent:
            raise KeyError(f"Agent {id_or_name!r} not found")
        if not agent.worktree_path:
            return ""
        return await get_worktree_diff(Path(agent.worktree_path))
