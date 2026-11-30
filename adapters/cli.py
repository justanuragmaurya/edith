"""Generic CLI subprocess agent adapter."""

from __future__ import annotations

import asyncio
import os
import signal
import uuid
from typing import AsyncIterator

from adapters.base import AdapterEvent, AgentTaskContext


STREAM_READER_LIMIT = 4 * 1024 * 1024


class CLIAdapter:
    kind = "cli"

    def __init__(self) -> None:
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    async def start(self, ctx: AgentTaskContext) -> str:
        session_id = f"cli-{uuid.uuid4().hex[:8]}"
        if ctx.command:
            proc = await asyncio.create_subprocess_exec(
                *ctx.command,
                cwd=ctx.worktree_path,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                limit=STREAM_READER_LIMIT,
            )
        else:
            cmd = ctx.task.strip()
            shell_exec = "/bin/bash" if os.path.exists("/bin/bash") else None
            proc = await asyncio.create_subprocess_shell(
                cmd,
                cwd=ctx.worktree_path,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                executable=shell_exec,
                limit=STREAM_READER_LIMIT,
            )
        self._procs[ctx.agent_id] = proc
        return session_id

    async def send(self, ctx: AgentTaskContext, text: str) -> None:
        proc = self._procs.get(ctx.agent_id)
        if not proc or proc.stdin is None or proc.returncode is not None:
            raise RuntimeError(f"CLI agent {ctx.name} is not accepting input")
        proc.stdin.write((text.rstrip("\n") + "\n").encode("utf-8"))
        await proc.stdin.drain()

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
        if not proc:
            yield AdapterEvent(type="agent.failed", text="Process not started")
            return

        last_lines: list[str] = []
        assert proc.stdout is not None
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip("\n")
                last_lines.append(text)
                if len(last_lines) > 80:
                    last_lines.pop(0)
                yield AdapterEvent(type="agent.output", text=text, payload={"line": text})

            code = await proc.wait()
            summary = "\n".join(last_lines)[:2000] if last_lines else f"Exited with code {code}"
            if code == 0:
                yield AdapterEvent(
                    type="agent.finished",
                    text=summary,
                    payload={"exit_code": code},
                )
            else:
                yield AdapterEvent(
                    type="agent.failed",
                    text=f"Exited with code {code}: {summary}",
                    payload={"exit_code": code},
                )
        finally:
            self._procs.pop(ctx.agent_id, None)
