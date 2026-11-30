"""Claude Code adapter backed by the `claude` CLI (stream-json) with SDK fallback."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import uuid
from pathlib import Path
from typing import Any, AsyncIterator

from adapters.base import AdapterEvent, AgentTaskContext
from core.approvals import ApprovalGate

logger = logging.getLogger(__name__)

STREAM_READER_LIMIT = 4 * 1024 * 1024  # 4 MiB for large stream-json lines


def _find_claude_bin() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "claude"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def _extract_claude_text(msg: dict[str, Any]) -> list[str]:
    """Extract human-readable output lines from a claude stream-json event."""
    lines: list[str] = []
    ev_type = msg.get("type")
    if ev_type == "assistant":
        message = msg.get("message") or {}
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text = (block.get("text") or "").strip()
                if text:
                    lines.append(text)
            elif btype == "tool_use":
                tool_name = block.get("name") or "tool"
                tool_input = block.get("input") or {}
                summary = json.dumps(tool_input, ensure_ascii=False)
                if len(summary) > 160:
                    summary = summary[:157] + "..."
                lines.append(f"[tool:{tool_name}] {summary}")
    elif ev_type == "system" and msg.get("subtype") == "init":
        model = msg.get("model") or "claude"
        lines.append(f"[claude] session started ({model})")
    return lines


class ClaudeCodeAdapter:
    kind = "claude_code"

    def __init__(self, approval_gate: ApprovalGate | None = None) -> None:
        self._approval_gate = approval_gate
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._session_ids: dict[str, str] = {}

    async def start(self, ctx: AgentTaskContext) -> str:
        claude_bin = _find_claude_bin()
        if not claude_bin:
            raise RuntimeError(
                "Claude Code CLI (`claude`) not found in PATH or ~/.local/bin/claude. "
                "Install Claude Code CLI to run claude_code agents."
            )

        permission_mode = os.environ.get("EDITH_CLAUDE_PERMISSION_MODE", "acceptEdits")
        cmd = [
            claude_bin,
            "-p",
            ctx.task,
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            permission_mode,
        ]
        if ctx.session_id and not ctx.session_id.startswith("claude-pending-"):
            cmd.extend(["--resume", ctx.session_id])

        env = os.environ.copy()
        # Allow launching claude cleanly even if EDITH itself was started inside a Claude session.
        env.pop("CLAUDECODE", None)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=ctx.worktree_path,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            limit=STREAM_READER_LIMIT,
        )
        self._procs[ctx.agent_id] = proc
        session_id = ctx.session_id or f"claude-pending-{uuid.uuid4().hex[:8]}"
        self._session_ids[ctx.agent_id] = session_id
        return session_id

    async def send(self, ctx: AgentTaskContext, text: str) -> None:
        proc = self._procs.get(ctx.agent_id)
        if proc and proc.returncode is None:
            raise RuntimeError(
                f"Claude Code agent {ctx.name!r} is still running its current turn; wait for it to finish before sending a follow-up."
            )
        raise RuntimeError(f"Claude Code agent {ctx.name!r} is not active")

    async def stop(self, ctx: AgentTaskContext) -> None:
        proc = self._procs.get(ctx.agent_id)
        if not proc or proc.returncode is not None:
            return
        try:
            proc.send_signal(signal.SIGTERM)
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
        except ProcessLookupError:
            pass

    async def events(self, ctx: AgentTaskContext) -> AsyncIterator[AdapterEvent]:
        proc = self._procs.get(ctx.agent_id)
        if not proc or proc.stdout is None:
            yield AdapterEvent(type="agent.failed", text="Claude Code process not started")
            return

        last_text = ""
        final_result: str | None = None
        total_cost = 0.0
        is_error = False
        raw_tail: list[str] = []

        try:
            while True:
                raw_line = await proc.stdout.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue

                raw_tail.append(line)
                if len(raw_tail) > 15:
                    raw_tail.pop(0)

                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    yield AdapterEvent(type="agent.output", text=line, payload={"line": line})
                    last_text = line
                    continue

                if not isinstance(data, dict):
                    continue

                sid = data.get("session_id")
                if isinstance(sid, str) and sid:
                    ctx.session_id = sid
                    self._session_ids[ctx.agent_id] = sid

                ev_type = data.get("type")
                if ev_type == "result":
                    total_cost = float(data.get("total_cost_usd") or 0.0)
                    is_error = bool(data.get("is_error"))
                    res_text = data.get("result")
                    if isinstance(res_text, str) and res_text.strip():
                        final_result = res_text.strip()
                    continue

                for text in _extract_claude_text(data):
                    last_text = text
                    yield AdapterEvent(
                        type="agent.output",
                        text=text,
                        payload={"session_id": ctx.session_id},
                    )

            code = await proc.wait()
            summary = final_result or last_text or "\n".join(raw_tail[-3:]) or f"Exited with code {code}"
            if code == 0 and not is_error:
                yield AdapterEvent(
                    type="agent.finished",
                    text=summary,
                    cost_usd=total_cost,
                    payload={"exit_code": code, "session_id": ctx.session_id},
                )
            else:
                yield AdapterEvent(
                    type="agent.failed",
                    text=summary if is_error else f"Claude Code exited with code {code}: {summary}",
                    cost_usd=total_cost,
                    payload={"exit_code": code, "session_id": ctx.session_id},
                )
        finally:
            self._procs.pop(ctx.agent_id, None)
