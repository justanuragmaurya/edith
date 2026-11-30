"""EDITH Brain chat service (OpenAI-compatible / Groq with tool calling)."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

from core.approvals import ApprovalGate
from core.canvas import CanvasService
from core.config import AppConfig
from core.db import Database
from core.events import EventBus
from core.models import AgentCreate, CanvasKind, ChatResponse, EventRecord
from core.prompts import VALID_MODES, build_system_prompt
from core.registry import TaskRegistry
from core.writer import CanvasWriter
from voice.announcer import Announcer

logger = logging.getLogger(__name__)

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "start_agent",
            "description": (
                "Start an agent on a task. Use 'claude_code' (Claude Code AI agent) or "
                "'antigravity' (Antigravity agy AI agent) for natural-language coding/research tasks. "
                "Use 'cli' ONLY for a raw executable shell command (never English prose)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["claude_code", "antigravity", "cli"],
                        "default": "claude_code",
                        "description": "claude_code or antigravity for AI tasks; cli strictly for raw shell commands",
                    },
                    "task": {
                        "type": "string",
                        "description": "Natural-language task for claude_code/antigravity, or raw shell command for cli",
                    },
                    "project": {"type": "string", "description": "Optional registered project name"},
                    "name": {"type": "string", "description": "Optional short name for the agent"},
                },
                "required": ["task"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_agents",
            "description": "List coding agents and their current status.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "Optional status filter"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "agent_status",
            "description": "Get detailed status and last output for a specific agent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "agent": {"type": "string", "description": "Agent ID or name"},
                },
                "required": ["agent"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "message_agent",
            "description": "Send a follow-up message to a running agent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "agent": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["agent", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_agent",
            "description": "Stop a running agent (confirm with the user first).",
            "parameters": {
                "type": "object",
                "properties": {"agent": {"type": "string"}},
                "required": ["agent"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_approvals",
            "description": "List pending approval requests from agents.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "decide_approval",
            "description": "Approve or deny a pending approval request.",
            "parameters": {
                "type": "object",
                "properties": {
                    "approval_id": {"type": "string"},
                    "decision": {"type": "string", "enum": ["approve", "deny"]},
                },
                "required": ["approval_id", "decision"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_on_canvas",
            "description": (
                "Create and display a NEW Markdown or HTML document on the live canvas. "
                "Use 'content' for direct short text/HTML, or 'brief' to stream a rich generated document."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "kind": {"type": "string", "enum": ["markdown", "html"], "default": "markdown"},
                    "content": {"type": "string", "description": "Direct content to display immediately"},
                    "brief": {"type": "string", "description": "Prompt for the canvas writer to stream a full document"},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_canvas",
            "description": (
                "Update, append to, or rewrite an existing canvas document (defaults to the focused doc). "
                "Provide 'append' to add text to the end, 'content' to replace directly, or 'instruction' to rewrite via the canvas writer."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "instruction": {"type": "string", "description": "Rewrite instruction for the canvas writer"},
                    "content": {"type": "string", "description": "Direct replacement content for a new version"},
                    "append": {"type": "string", "description": "Text/markdown to append to the end of the document"},
                    "doc": {"type": "string", "description": "Optional doc_id or title; defaults to focused doc"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_canvas",
            "description": "Read the current content of a canvas document (defaults to focused doc).",
            "parameters": {
                "type": "object",
                "properties": {"doc": {"type": "string", "description": "Optional doc_id or title"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_canvas",
            "description": "List all open canvas documents with their IDs, titles, kinds, versions, and focus state.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_canvas",
            "description": "Switch the active canvas tab to a specific document by ID or title.",
            "parameters": {
                "type": "object",
                "properties": {
                    "doc": {"type": "string", "description": "Document ID or title to focus"},
                },
                "required": ["doc"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_canvas",
            "description": "Delete a single canvas document by ID or title (defaults to the focused doc).",
            "parameters": {
                "type": "object",
                "properties": {
                    "doc": {"type": "string", "description": "Optional doc_id or title; defaults to focused doc"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clear_canvas",
            "description": "Clear the canvas by deleting all open canvas documents (or only the focused one if all=false).",
            "parameters": {
                "type": "object",
                "properties": {
                    "all": {
                        "type": "boolean",
                        "default": True,
                        "description": "True to remove all canvas documents, false to remove only the focused doc",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_projects",
            "description": "List registered code projects.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_persona",
            "description": "Switch EDITH's personality mode.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": list(VALID_MODES)},
                },
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "briefing",
            "description": "Get a short summary of active agents, pending approvals, and recent events.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


class BrainService:
    def __init__(
        self,
        config: AppConfig,
        db: Database,
        registry: TaskRegistry,
        approvals: ApprovalGate,
        canvas: CanvasService,
        writer: CanvasWriter,
        bus: EventBus | None = None,
    ) -> None:
        self._config = config
        self._db = db
        self._registry = registry
        self._approvals = approvals
        self._canvas = canvas
        self._writer = writer
        self._bus = bus
        self.mode: str = config.persona.mode
        self._announcer = Announcer(mode=self.mode)
        self._history: list[dict[str, Any]] = []
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._chat_lock = asyncio.Lock()
        self._chat_started_agents: set[str] = set()
        self._followup_retries: int = 0

    def set_mode(self, mode: str) -> str:
        normalized = mode.strip().lower()
        if normalized not in VALID_MODES:
            raise ValueError(f"Unknown mode {mode!r}. Choose from: {', '.join(VALID_MODES)}")
        self.mode = normalized
        self._announcer.mode = normalized
        return self.mode

    async def handle_event(self, ev: EventRecord) -> str | None:
        """Turn key agent/approval lifecycle events into proactive EDITH pings & follow-ups."""
        if ev.type not in {"agent.finished", "agent.failed", "approval.requested"}:
            return None

        payload = dict(ev.payload or {})
        if ev.type == "approval.requested" and "name" not in payload and ev.agent_id:
            agent = await self._db.get_agent(ev.agent_id)
            if agent:
                payload["name"] = agent.name

        # Wait for any in-flight /api/chat turn to finish so completion pings never arrive before EDITH's ack
        async with self._chat_lock:
            await asyncio.sleep(0.05)

            agent_id = ev.agent_id
            from_chat = bool(agent_id and agent_id in self._chat_started_agents)
            if from_chat and agent_id:
                self._chat_started_agents.discard(agent_id)

            # If EDITH started this agent during chat, wake up the Brain to fulfill promised follow-ups
            # (e.g. putting the agent's results onto the canvas or summarizing them cleanly).
            if (
                from_chat
                and ev.type in {"agent.finished", "agent.failed"}
                and self._config.llm.api_key
            ):
                agent_rec = await self._db.get_agent(agent_id) if agent_id else None
                agent_name = payload.get("name") or (agent_rec.name if agent_rec else agent_id)
                agent_kind = agent_rec.kind if agent_rec else "agent"
                raw_out = (
                    (agent_rec.last_output if agent_rec and agent_rec.last_output else "")
                    or str(payload.get("summary") or payload.get("error") or "")
                ).strip()
                clipped = raw_out[:3000]
                outcome = "finished successfully" if ev.type == "agent.finished" else "failed"
                retry_rule = (
                    "You may retry ONCE with a fixed command/agent if needed."
                    if ev.type == "agent.failed" and self._followup_retries < 1
                    else "Do NOT start another agent right now; just report or show what you have."
                )
                followup_prompt = (
                    f"[Agent update] Agent '{agent_name}' ({agent_kind}) {outcome}.\n"
                    f"Output:\n{clipped or '(no output)'}\n\n"
                    "Fulfill any promised follow-up from the user's request right now (for example, "
                    "call `show_on_canvas` if they asked to put the summary on the canvas), then give "
                    f"a concise 1-2 sentence spoken update. {retry_rule}"
                )
                try:
                    resp = await self._run_chat_locked(
                        followup_prompt,
                        max_iterations=3,
                        allow_start_agent=(ev.type == "agent.failed" and self._followup_retries < 1),
                        is_followup=True,
                    )
                    if self._bus is not None:
                        await self._bus.emit(
                            "chat.assistant",
                            {
                                "text": resp.reply,
                                "tools": resp.tool_calls,
                                "event_type": ev.type,
                                "agent_id": agent_id,
                                "agent_name": agent_name,
                                "summary": clipped[:220],
                            },
                            agent_id=agent_id,
                            persist=False,
                        )
                    return resp.reply
                except Exception as exc:
                    logger.warning("Brain follow-up failed on %s (%s); falling back to announcer: %s", agent_name, ev.type, exc)

        lead = self._announcer.format_event(ev.type, payload)
        if not lead:
            return None

        detail = ""
        if ev.type == "agent.finished":
            raw = str(payload.get("summary") or "").strip()
            if raw:
                first_line = " ".join(raw.splitlines()).strip()
                detail = first_line[:220] + ("..." if len(first_line) > 220 else "")
        elif ev.type == "agent.failed":
            raw = str(payload.get("error") or "").strip()
            if raw:
                first_line = " ".join(raw.splitlines()).strip()
                detail = first_line[:220] + ("..." if len(first_line) > 220 else "")

        text = f"{lead} {detail}".strip() if detail else lead
        if self._bus is not None:
            await self._bus.emit(
                "chat.assistant",
                {
                    "text": text,
                    "event_type": ev.type,
                    "agent_id": ev.agent_id,
                    "agent_name": payload.get("name") or ev.agent_id,
                    "summary": detail,
                },
                agent_id=ev.agent_id,
                persist=False,
            )
        return text

    def _trim_history(self, max_messages: int = 40) -> None:
        """Trim history while never breaking an assistant(tool_calls) -> tool message sequence."""
        if len(self._history) <= max_messages:
            return
        trimmed = self._history[-max_messages:]
        while trimmed and trimmed[0].get("role") != "user":
            trimmed.pop(0)
        self._history = trimmed

    @staticmethod
    def _sanitize_assistant_msg(msg: dict[str, Any]) -> dict[str, Any]:
        """Keep only standard OpenAI chat fields so history replays cleanly across providers."""
        cleaned: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
        if msg.get("tool_calls"):
            cleaned["tool_calls"] = msg["tool_calls"]
        return cleaned

    async def _build_live_context(self) -> str:
        docs = await self._canvas.list_docs()
        focused_id = self._canvas.focused_doc_id
        lines: list[str] = []
        if docs:
            lines.append("Open canvas documents:")
            for d in docs:
                marker = " [FOCUSED]" if d.id == focused_id else ""
                lines.append(f"- id={d.id} title={d.title!r} kind={d.kind.value} v{d.current_version}{marker}")
        else:
            lines.append("Canvas: empty (no documents open).")

        agents = await self._db.list_agents()
        active = [a for a in agents if a.status.value in {"queued", "starting", "running", "waiting_approval"}]
        if active:
            summary = ", ".join(f"{a.name}({a.kind}:{a.status.value})" for a in active[:6])
            lines.append(f"Active agents ({len(active)}): {summary}")
        else:
            lines.append(f"Active agents: 0 (total recorded: {len(agents)}).")
        recent_done = [a for a in agents if a.status.value in {"done", "failed"}][:3]
        if recent_done:
            lines.append("Recent finished/failed agents:")
            for a in recent_done:
                snippet = " ".join((a.last_output or "").splitlines()).strip()[:140]
                lines.append(f"- {a.name} ({a.kind}, {a.status.value}): {snippet}")
        return "\n".join(lines)

    async def chat(self, user_message: str, focused_doc_id: str | None = None) -> ChatResponse:
        if focused_doc_id:
            if await self._db.get_canvas_doc(focused_doc_id):
                await self._canvas.focus(focused_doc_id)

        api_key = self._config.llm.api_key
        if not api_key:
            return ChatResponse(
                reply=(
                    "I'm online, but `GROQ_API_KEY` isn't set in `.env` yet. "
                    "Add it and restart Core, or use the Dashboard buttons directly."
                ),
                mode=self.mode,
                tool_calls=[],
            )

        async with self._chat_lock:
            self._followup_retries = 0
            return await self._run_chat_locked(user_message, max_iterations=4)

    async def _run_chat_locked(
        self,
        user_message: str,
        *,
        max_iterations: int = 4,
        allow_start_agent: bool = True,
        is_followup: bool = False,
    ) -> ChatResponse:
        turn_messages: list[dict[str, Any]] = [{"role": "user", "content": user_message}]
        executed_tools: list[dict[str, Any]] = []

        for _ in range(max_iterations):
            live_context = await self._build_live_context()
            system_prompt = build_system_prompt(
                self._config, mode=self.mode, live_context=live_context
            )
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": system_prompt},
                *self._history,
                *turn_messages,
            ]
            assistant_msg = await self._call_llm(messages)
            tool_calls = assistant_msg.get("tool_calls") or []
            if not tool_calls:
                reply = (assistant_msg.get("content") or "").strip() or "Done."
                turn_messages.append({"role": "assistant", "content": reply})
                self._history.extend(turn_messages)
                self._trim_history()
                return ChatResponse(reply=reply, mode=self.mode, tool_calls=executed_tools)

            turn_messages.append(self._sanitize_assistant_msg(assistant_msg))
            for tc in tool_calls:
                fn = tc["function"]["name"]
                raw_args = tc["function"].get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    args = {}
                if fn == "start_agent" and not allow_start_agent:
                    result = {"ok": False, "error": "Retry limit reached; report current result to the user instead."}
                else:
                    result = await self._execute_tool(fn, args)
                    if fn == "start_agent" and result.get("ok") and result.get("agent_id"):
                        self._chat_started_agents.add(str(result["agent_id"]))
                        if is_followup:
                            self._followup_retries += 1
                executed_tools.append({"name": fn, "args": args, "result": result})
                serialized = json.dumps(result)
                if len(serialized) > 3500:
                    serialized = serialized[:3450] + '..." [truncated]}'
                turn_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": serialized,
                    }
                )

        reply = "Finished running those tools."
        turn_messages.append({"role": "assistant", "content": reply})
        self._history.extend(turn_messages)
        self._trim_history()
        return ChatResponse(reply=reply, mode=self.mode, tool_calls=executed_tools)

    async def _call_llm(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        url = f"{self._config.llm.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._config.llm.api_key}",
            "Content-Type": "application/json",
        }
        models_to_try = [self._config.llm.model]
        if self._config.llm.fallback_model and self._config.llm.fallback_model != self._config.llm.model:
            models_to_try.append(self._config.llm.fallback_model)

        last_err: Exception | None = None
        last_status: int | None = None
        async with httpx.AsyncClient(timeout=60.0) as client:
            for model in models_to_try:
                body: dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    "tools": TOOL_SCHEMAS,
                    "tool_choice": "auto",
                    "temperature": self._config.llm.temperature,
                    "max_completion_tokens": self._config.llm.max_completion_tokens,
                    **self._config.llm.extra,
                }
                for attempt in range(2):
                    try:
                        resp = await client.post(url, headers=headers, json=body)
                        if resp.status_code in {429, 503} and attempt == 0:
                            retry_hdr = resp.headers.get("retry-after")
                            try:
                                delay = min(max(float(retry_hdr), 1.0), 6.0) if retry_hdr else 2.5
                            except ValueError:
                                delay = 2.5
                            logger.warning(
                                "Model %s returned %s; retrying in %.1fs",
                                model,
                                resp.status_code,
                                delay,
                            )
                            await asyncio.sleep(delay)
                            continue
                        resp.raise_for_status()
                        data = resp.json()
                        msg = data["choices"][0]["message"]
                        if not msg.get("tool_calls") and not (msg.get("content") or "").strip():
                            logger.warning(
                                "Model %s returned empty content with no tool calls; trying fallback",
                                model,
                            )
                            last_err = RuntimeError(f"Empty response from {model}")
                            break
                        return msg
                    except httpx.HTTPStatusError as exc:
                        last_status = exc.response.status_code
                        logger.warning("LLM call failed on model %s (%s): %s", model, last_status, exc)
                        last_err = exc
                        break
                    except Exception as exc:
                        logger.warning("LLM call failed on model %s: %s", model, exc)
                        last_err = exc
                        break

        if last_status == 429:
            raise RuntimeError("Rate limit hit (429 Too Many Requests) on Groq. Please wait a few seconds and try again.")
        raise RuntimeError(f"All configured LLM models failed: {last_err}")

    async def _execute_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "start_agent":
                rec = await self._registry.start_agent(
                    AgentCreate(
                        kind=args.get("kind", "claude_code"),
                        task=args["task"],
                        project=args.get("project"),
                        name=args.get("name"),
                    )
                )
                return {
                    "ok": True,
                    "agent_id": rec.id,
                    "name": rec.name,
                    "kind": rec.kind,
                    "status": rec.status.value,
                }

            if name == "list_agents":
                agents = await self._db.list_agents(status=args.get("status"))
                return {
                    "ok": True,
                    "agents": [
                        {"id": a.id, "name": a.name, "kind": a.kind, "status": a.status.value, "task": a.task}
                        for a in agents
                    ],
                }

            if name == "agent_status":
                agent = await self._db.get_agent(args["agent"])
                if not agent:
                    return {"ok": False, "error": "Agent not found"}
                return {"ok": True, "agent": agent.model_dump()}

            if name == "message_agent":
                agent = await self._registry.send_message(args["agent"], args["text"])
                return {"ok": True, "agent": agent.name}

            if name == "stop_agent":
                agent = await self._registry.stop_agent(args["agent"])
                return {"ok": True, "agent": agent.name, "status": agent.status.value}

            if name == "list_approvals":
                items = await self._db.list_approvals(pending_only=True)
                return {"ok": True, "approvals": [a.model_dump() for a in items]}

            if name == "decide_approval":
                rec = await self._approvals.decide(args["approval_id"], args["decision"], decided_by="edith")
                if not rec:
                    return {"ok": False, "error": "Approval not found"}
                return {"ok": True, "approval": rec.model_dump()}

            if name == "show_on_canvas":
                kind = CanvasKind(args.get("kind", "markdown"))
                title = args["title"]
                content = args.get("content")
                brief = args.get("brief")
                if content is not None and not brief:
                    doc = await self._canvas.create_doc(title=title, kind=kind, content=content)
                    return {"ok": True, "doc_id": doc.id, "title": doc.title, "kind": doc.kind.value, "streaming": False}
                doc = await self._canvas.create_doc(
                    title=title, kind=kind, content="", emit_replace=False
                )
                task = asyncio.create_task(
                    self._canvas.stream_into_version(
                        doc,
                        1,
                        self._writer.stream_document(title=title, kind=kind, brief=brief or title),
                    )
                )
                self._bg_tasks.add(task)
                task.add_done_callback(self._bg_tasks.discard)
                return {"ok": True, "doc_id": doc.id, "title": doc.title, "kind": doc.kind.value, "streaming": True}

            if name == "update_canvas":
                doc = await self._canvas.resolve_doc(args.get("doc"))
                if not doc:
                    return {"ok": False, "error": "No canvas document found to update"}

                direct_content = args.get("content")
                append_text = args.get("append")
                instruction = args.get("instruction")

                if direct_content is not None and not instruction:
                    updated = await self._canvas.save_new_version(doc.id, direct_content)
                    return {
                        "ok": True,
                        "doc_id": updated.id,
                        "title": updated.title,
                        "version": updated.current_version,
                        "streaming": False,
                    }

                if append_text is not None and not instruction:
                    base = (doc.content or "").rstrip()
                    combined = f"{base}\n{append_text.lstrip()}" if base else append_text
                    updated = await self._canvas.save_new_version(doc.id, combined)
                    return {
                        "ok": True,
                        "doc_id": updated.id,
                        "title": updated.title,
                        "version": updated.current_version,
                        "streaming": False,
                    }

                if not instruction:
                    return {"ok": False, "error": "Provide 'instruction', 'content', or 'append'"}

                next_v = doc.current_version + 1
                task = asyncio.create_task(
                    self._canvas.stream_into_version(
                        doc,
                        next_v,
                        self._writer.stream_document(
                            title=doc.title,
                            kind=doc.kind,
                            brief=instruction,
                            existing_content=doc.content or "",
                        ),
                    )
                )
                self._bg_tasks.add(task)
                task.add_done_callback(self._bg_tasks.discard)
                return {
                    "ok": True,
                    "doc_id": doc.id,
                    "title": doc.title,
                    "version": next_v,
                    "streaming": True,
                }

            if name == "read_canvas":
                doc = await self._canvas.resolve_doc(args.get("doc"))
                if not doc:
                    return {"ok": False, "error": "No canvas document found"}
                return {
                    "ok": True,
                    "doc_id": doc.id,
                    "title": doc.title,
                    "kind": doc.kind.value,
                    "version": doc.current_version,
                    "content": (doc.content or "")[:6000],
                }

            if name == "list_canvas":
                docs = await self._canvas.list_docs()
                return {
                    "ok": True,
                    "focused_doc_id": self._canvas.focused_doc_id,
                    "docs": [
                        {
                            "id": d.id,
                            "title": d.title,
                            "kind": d.kind.value,
                            "version": d.current_version,
                            "focused": d.id == self._canvas.focused_doc_id,
                        }
                        for d in docs
                    ],
                }

            if name == "focus_canvas":
                doc = await self._canvas.resolve_doc(args.get("doc"))
                if not doc:
                    return {"ok": False, "error": f"Canvas document {args.get('doc')!r} not found"}
                await self._canvas.focus(doc.id)
                return {"ok": True, "doc_id": doc.id, "title": doc.title}

            if name == "delete_canvas":
                doc = await self._canvas.resolve_doc(args.get("doc"))
                if not doc:
                    return {"ok": False, "error": "No canvas document found to delete"}
                deleted = await self._canvas.delete_doc(doc.id)
                return {"ok": deleted, "doc_id": doc.id, "title": doc.title}

            if name == "clear_canvas":
                clear_all = args.get("all", True)
                if clear_all:
                    deleted_ids = await self._canvas.clear_all()
                    return {"ok": True, "cleared": len(deleted_ids), "deleted_ids": deleted_ids}
                doc = await self._canvas.resolve_doc(None)
                if not doc:
                    return {"ok": True, "cleared": 0, "deleted_ids": []}
                await self._canvas.delete_doc(doc.id)
                return {"ok": True, "cleared": 1, "deleted_ids": [doc.id]}

            if name == "list_projects":
                projs = await self._db.list_projects()
                return {"ok": True, "projects": [p.model_dump() for p in projs]}

            if name == "set_persona":
                new_mode = self.set_mode(args["mode"])
                return {"ok": True, "mode": new_mode}

            if name == "briefing":
                agents = await self._db.list_agents()
                approvals = await self._db.list_approvals(pending_only=True)
                events = await self._db.list_events(limit=10)
                return {
                    "ok": True,
                    "agents_total": len(agents),
                    "running": sum(1 for a in agents if a.status.value in {"running", "starting", "queued"}),
                    "pending_approvals": len(approvals),
                    "recent_events": [e.type for e in events],
                }

            return {"ok": False, "error": f"Unknown tool {name}"}
        except Exception as exc:
            logger.exception("Tool %s failed", name)
            return {"ok": False, "error": str(exc)}
