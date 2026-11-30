"""Antigravity (`agy` CLI) coding agent adapter."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import uuid
import webbrowser
from pathlib import Path
from typing import Any, AsyncIterator

from adapters.base import AdapterEvent, AgentTaskContext

logger = logging.getLogger(__name__)

STREAM_READER_LIMIT = 4 * 1024 * 1024  # 4 MiB for large stream-json lines

# Nested agent/SSH env vars that redirect `agy` away from the user's desktop login/keyring
_STRIP_ENV_EXACT = {
    "GEMINI_HOME",
    "SSH_CONNECTION",
    "SSH_CLIENT",
    "SSH_TTY",
}
_STRIP_ENV_PREFIXES = (
    "ANTIGRAVITY_",
    "AGY_",
)


def _find_agy_bin() -> str | None:
    found = shutil.which("agy")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "agy"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def _clean_agy_env() -> dict[str, str]:
    """Return a child environment where `agy` uses the user's normal desktop session/keyring."""
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        if k in _STRIP_ENV_EXACT or k.startswith(_STRIP_ENV_PREFIXES):
            continue
        env[k] = v
    return env


def _extract_agy_text(data: dict[str, Any]) -> list[str]:
    """Extract displayable text from an `agy --output-format stream-json` event."""
    lines: list[str] = []
    event = data.get("event") or data.get("type")

    if event == "init":
        lines.append("[antigravity] session started")
    elif event == "step_update":
        su = data.get("step_update")
        if isinstance(su, dict):
            step_type = su.get("step_type")
            text_delta = su.get("text_delta")
            if isinstance(text_delta, str) and text_delta.strip():
                lines.append(text_delta.strip())
            elif step_type and step_type not in {"user_input", "agent_response"}:
                tool_name = su.get("tool_name") or su.get("name") or step_type
                state = su.get("state") or ""
                if state in {"ACTIVE", "RUNNING"}:
                    tool_info = su.get("tool_info")
                    params = tool_info.get("parameters") if isinstance(tool_info, dict) else None
                    if isinstance(params, dict) and params:
                        summary = json.dumps(params, ensure_ascii=False)
                        if len(summary) > 160:
                            summary = summary[:157] + "..."
                        lines.append(f"[tool:{tool_name}] {summary}")
                    else:
                        lines.append(f"[tool:{tool_name}]")
    elif event in {"assistant", "message", "delta", "text", "response"}:
        for key in ("text", "delta", "content", "message"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                lines.append(val.strip())
                break
            if isinstance(val, dict):
                inner = val.get("text") or val.get("content")
                if isinstance(inner, str) and inner.strip():
                    lines.append(inner.strip())
                    break
    elif event in {"tool_call", "tool_use"}:
        name = data.get("name") or data.get("tool") or "tool"
        args = data.get("args") or data.get("input") or {}
        summary = json.dumps(args, ensure_ascii=False)
        if len(summary) > 160:
            summary = summary[:157] + "..."
        lines.append(f"[tool:{name}] {summary}")
    return lines


class AntigravityAdapter:
    kind = "antigravity"

    def __init__(self) -> None:
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._session_ids: dict[str, str] = {}

    async def start(self, ctx: AgentTaskContext) -> str:
        agy_bin = _find_agy_bin()
        if not agy_bin:
            raise RuntimeError(
                "Antigravity CLI (`agy`) not found in PATH or ~/.local/bin/agy. "
                "Install the Antigravity CLI to run antigravity agents."
            )

        mode = os.environ.get("EDITH_AGY_MODE", "accept-edits")
        skip_perms = os.environ.get("EDITH_AGY_SKIP_PERMISSIONS", "1").lower() not in {"0", "false", "no"}
        cmd = [
            agy_bin,
            "-p",
            ctx.task,
            "--output-format",
            "stream-json",
            "--mode",
            mode,
        ]
        if skip_perms:
            cmd.append("--dangerously-skip-permissions")
        if ctx.session_id and not ctx.session_id.startswith("agy-pending-"):
            cmd.extend(["--conversation", ctx.session_id])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=ctx.worktree_path,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=_clean_agy_env(),
            limit=STREAM_READER_LIMIT,
        )
        self._procs[ctx.agent_id] = proc
        session_id = ctx.session_id or f"agy-pending-{uuid.uuid4().hex[:8]}"
        self._session_ids[ctx.agent_id] = session_id
        return session_id

    async def send(self, ctx: AgentTaskContext, text: str) -> None:
        proc = self._procs.get(ctx.agent_id)
        if proc and proc.returncode is None and proc.stdin is not None:
            proc.stdin.write((text.rstrip("\n") + "\n").encode("utf-8"))
            await proc.stdin.drain()
            return
        raise RuntimeError(f"Antigravity agent {ctx.name!r} is not active")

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
            yield AdapterEvent(type="agent.failed", text="Antigravity process not started")
            return

        last_text = ""
        final_response: str | None = None
        result_error: str | None = None
        auth_required = False
        opened_auth_url = False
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

                if "Authentication required" in line or "paste the authorization code" in line:
                    auth_required = True
                    yield AdapterEvent(type="agent.output", text=line, payload={"line": line, "auth_required": True})
                    continue

                if auth_required and not opened_auth_url:
                    url_match = re.search(r"https?://\S+", line)
                    if url_match:
                        auth_url = url_match.group(0)
                        opened_auth_url = True
                        try:
                            webbrowser.open(auth_url)
                            notice = f"[antigravity] Opened sign-in page in browser: {auth_url}"
                        except Exception as exc:
                            notice = f"[antigravity] Open sign-in page manually ({exc}): {auth_url}"
                        yield AdapterEvent(
                            type="agent.output",
                            text=notice,
                            payload={"auth_url": auth_url, "auth_required": True},
                        )
                        continue

                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    yield AdapterEvent(type="agent.output", text=line, payload={"line": line})
                    last_text = line
                    continue

                if not isinstance(data, dict):
                    continue

                # Capture conversation ID from top-level, step_update, or result object
                conv_id = data.get("conversation_id")
                if not conv_id and isinstance(data.get("step_update"), dict):
                    conv_id = data["step_update"].get("conversation_id")
                if not conv_id and isinstance(data.get("result"), dict):
                    conv_id = data["result"].get("conversation_id")
                if isinstance(conv_id, str) and conv_id:
                    ctx.session_id = conv_id
                    self._session_ids[ctx.agent_id] = conv_id

                event = data.get("event") or data.get("type")
                if event == "result":
                    res = data.get("result") if isinstance(data.get("result"), dict) else data
                    status = str(res.get("status") or "").upper()
                    resp_text = res.get("response") or res.get("result") or ""
                    err_text = res.get("error") or ""
                    if isinstance(resp_text, str) and resp_text.strip():
                        final_response = resp_text.strip()
                    if status == "ERROR" or err_text:
                        result_error = str(err_text or "Antigravity task failed")
                    continue

                for text in _extract_agy_text(data):
                    last_text = text
                    yield AdapterEvent(
                        type="agent.output",
                        text=text,
                        payload={"session_id": ctx.session_id},
                    )

            code = await proc.wait()
            if result_error:
                yield AdapterEvent(
                    type="agent.failed",
                    text=result_error,
                    payload={"exit_code": code, "session_id": ctx.session_id},
                )
            elif code == 0:
                summary = final_response or last_text or "\n".join(raw_tail[-3:]) or "Antigravity task completed"
                yield AdapterEvent(
                    type="agent.finished",
                    text=summary,
                    payload={"exit_code": code, "session_id": ctx.session_id},
                )
            elif auth_required:
                yield AdapterEvent(
                    type="agent.failed",
                    text="Antigravity sign-in was not completed before timeout. Complete sign-in in the browser window and retry.",
                    payload={"exit_code": code, "auth_required": True},
                )
            else:
                summary = final_response or last_text or "\n".join(raw_tail[-3:]) or f"Exited with code {code}"
                yield AdapterEvent(
                    type="agent.failed",
                    text=f"Antigravity exited with code {code}: {summary}",
                    payload={"exit_code": code, "session_id": ctx.session_id},
                )
        finally:
            self._procs.pop(ctx.agent_id, None)
