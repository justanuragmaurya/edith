"""Approval gate for risky agent actions (timeouts default to deny)."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

from core.db import Database
from core.events import EventBus
from core.models import ApprovalRecord, ApprovalStatus

ALWAYS_REQUIRE_APPROVAL = {
    "git_push",
    "delete_outside_worktree",
    "package_install",
    "network_call",
    "shell_destructive",
}


class ApprovalGate:
    def __init__(
        self,
        db: Database,
        bus: EventBus,
        default_timeout_sec: float = 300.0,
    ) -> None:
        self._db = db
        self._bus = bus
        self._default_timeout_sec = default_timeout_sec
        self._waiters: dict[str, asyncio.Future[bool]] = {}

    @staticmethod
    def should_auto_approve(action: str, details: dict[str, Any], worktree_path: str | None) -> bool:
        """Auto-approve edits strictly inside the agent's own worktree; deny-by-default for risky ops."""
        if action in ALWAYS_REQUIRE_APPROVAL:
            return False
        if action in {"read_file", "search", "edit_file", "write_file"} and worktree_path:
            target = details.get("path")
            if not target:
                return action in {"read_file", "search"}
            try:
                wt = Path(worktree_path).resolve()
                tp = Path(target).resolve()
                return wt == tp or wt in tp.parents
            except Exception:
                return False
        return False

    async def request_approval(
        self,
        agent_id: str,
        action: str,
        details: dict[str, Any] | None = None,
        *,
        worktree_path: str | None = None,
        timeout_sec: float | None = None,
    ) -> bool:
        details = details or {}
        if self.should_auto_approve(action, details, worktree_path):
            return True

        approval = ApprovalRecord(
            id=uuid.uuid4().hex[:10],
            agent_id=agent_id,
            action=action,
            details=details,
            status=ApprovalStatus.PENDING,
        )
        await self._db.insert_approval(approval)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._waiters[approval.id] = fut

        await self._bus.emit(
            "approval.requested",
            {
                "approval_id": approval.id,
                "agent_id": agent_id,
                "action": action,
                "details": details,
            },
            agent_id=agent_id,
            speak=True,
        )

        wait_time = timeout_sec if timeout_sec is not None else self._default_timeout_sec
        try:
            approved = await asyncio.wait_for(fut, timeout=wait_time)
            return approved
        except asyncio.TimeoutError:
            await self._db.update_approval(approval.id, ApprovalStatus.TIMED_OUT, "timeout")
            await self._bus.emit(
                "approval.decided",
                {
                    "approval_id": approval.id,
                    "agent_id": agent_id,
                    "decision": "deny",
                    "decided_by": "timeout",
                },
                agent_id=agent_id,
            )
            return False
        finally:
            self._waiters.pop(approval.id, None)

    async def decide(
        self, approval_id: str, decision: str, decided_by: str = "user"
    ) -> ApprovalRecord | None:
        normalized = decision.strip().lower()
        if normalized not in {"approve", "approved", "deny", "denied"}:
            raise ValueError(f"Invalid decision: {decision!r}")
        approved = normalized in {"approve", "approved"}
        status = ApprovalStatus.APPROVED if approved else ApprovalStatus.DENIED

        record = await self._db.update_approval(approval_id, status, decided_by)
        if not record:
            return None

        fut = self._waiters.get(approval_id)
        if fut and not fut.done():
            fut.set_result(approved)

        await self._bus.emit(
            "approval.decided",
            {
                "approval_id": approval_id,
                "agent_id": record.agent_id,
                "decision": "approve" if approved else "deny",
                "decided_by": decided_by,
            },
            agent_id=record.agent_id,
        )
        return record

    async def deny_all_pending(self, decided_by: str = "stop_all") -> int:
        pending = await self._db.list_approvals(pending_only=True)
        for item in pending:
            await self.decide(item.id, "deny", decided_by=decided_by)
        return len(pending)
