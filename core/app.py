"""FastAPI application for EDITH Core (/api REST + /ws WebSocket)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from adapters.antigravity import AntigravityAdapter
from adapters.base import AgentAdapter
from adapters.claude_code import ClaudeCodeAdapter
from adapters.cli import CLIAdapter
from core.approvals import ApprovalGate
from core.canvas import CanvasService
from core.chat import BrainService
from core.config import AppConfig, load_config
from core.db import Database
from core.events import EventBus
from core.models import (
    AgentCreate,
    ApprovalDecision,
    CanvasCreate,
    CanvasKind,
    CanvasUpdate,
    ChatRequest,
    PersonaUpdate,
    ProjectCreate,
)
from core.prompts import VALID_MODES
from core.registry import TaskRegistry
from core.writer import CanvasWriter

logger = logging.getLogger(__name__)


def create_app(
    config: AppConfig | None = None,
    adapters: dict[str, AgentAdapter] | None = None,
) -> FastAPI:
    cfg = config or load_config()

    db = Database(cfg.resolve_path(cfg.core.db_path))
    bus = EventBus(db)
    approvals = ApprovalGate(db, bus, default_timeout_sec=cfg.core.approval_timeout_sec)

    adapter_map: dict[str, AgentAdapter] = adapters or {
        "cli": CLIAdapter(),
        "claude_code": ClaudeCodeAdapter(approval_gate=approvals),
        "antigravity": AntigravityAdapter(),
    }

    registry = TaskRegistry(cfg, db, bus, approvals, adapter_map)
    canvas = CanvasService(db, bus, cfg.resolve_path(cfg.canvas.dir), cfg.canvas)
    writer = CanvasWriter(cfg.canvas.writer)
    brain = BrainService(cfg, db, registry, approvals, canvas, writer, bus=bus)
    bg_tasks: set[asyncio.Task[Any]] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await db.connect()
        event_queue = bus.subscribe()

        async def _announce_loop() -> None:
            try:
                while True:
                    ev = await event_queue.get()
                    try:
                        await brain.handle_event(ev)
                    except Exception:
                        logger.exception("Error announcing event %s", ev.type)
            except asyncio.CancelledError:
                pass

        announcer_task = asyncio.create_task(_announce_loop(), name="edith-announcer")
        logger.info("EDITH Core ready (brain=%s, mode=%s)", cfg.llm.model, brain.mode)
        try:
            yield
        finally:
            announcer_task.cancel()
            bus.unsubscribe(event_queue)
            await registry.stop_all()
            await db.close()

    app = FastAPI(title="EDITH Core", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Expose services on app.state for tests and extensions
    app.state.config = cfg
    app.state.db = db
    app.state.bus = bus
    app.state.approvals = approvals
    app.state.registry = registry
    app.state.canvas = canvas
    app.state.writer = writer
    app.state.brain = brain

    # --- Health & Persona ---
    @app.get("/api/health")
    async def health():
        return {
            "status": "ok",
            "name": cfg.persona.name,
            "mode": brain.mode,
            "brain_model": cfg.llm.model,
            "writer_model": cfg.canvas.writer.model,
            "groq_configured": bool(cfg.llm.api_key),
        }

    @app.get("/api/persona")
    async def get_persona():
        return {"name": cfg.persona.name, "mode": brain.mode, "modes": list(VALID_MODES)}

    @app.post("/api/persona")
    async def update_persona(body: PersonaUpdate):
        try:
            mode = brain.set_mode(body.mode)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        await bus.emit("persona.changed", {"mode": mode}, persist=False)
        return {"mode": mode}

    # --- Projects ---
    @app.get("/api/projects")
    async def list_projects():
        return [p.model_dump() for p in await db.list_projects()]

    @app.post("/api/projects", status_code=201)
    async def create_project(body: ProjectCreate):
        try:
            proj = await db.create_project(
                body.name, body.repo_path, body.default_branch, body.conventions
            )
        except Exception as exc:
            raise HTTPException(400, str(exc)) from exc
        return proj.model_dump()

    # --- Agents ---
    @app.get("/api/agents")
    async def list_agents(status: str | None = None):
        return [a.model_dump() for a in await db.list_agents(status=status)]

    @app.post("/api/agents", status_code=201)
    async def start_agent(body: AgentCreate):
        try:
            rec = await registry.start_agent(body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return rec.model_dump()

    @app.get("/api/agents/{agent_id}")
    async def get_agent(agent_id: str):
        rec = await db.get_agent(agent_id)
        if not rec:
            raise HTTPException(404, "Agent not found")
        return rec.model_dump()

    @app.post("/api/agents/{agent_id}/messages")
    async def message_agent(agent_id: str, body: dict[str, str]):
        text = body.get("text", "").strip()
        if not text:
            raise HTTPException(400, "Message text is required")
        try:
            rec = await registry.send_message(agent_id, text)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "agent": rec.name}

    @app.post("/api/agents/{agent_id}/stop")
    async def stop_agent(agent_id: str):
        try:
            rec = await registry.stop_agent(agent_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        return rec.model_dump()

    @app.get("/api/agents/{agent_id}/events")
    async def agent_events(agent_id: str, limit: int = Query(100, ge=1, le=500)):
        return [e.model_dump() for e in await db.list_events(agent_id=agent_id, limit=limit)]

    @app.get("/api/agents/{agent_id}/diff")
    async def agent_diff(agent_id: str):
        try:
            diff = await registry.get_diff(agent_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"agent_id": agent_id, "diff": diff}

    @app.get("/api/events")
    async def recent_events(limit: int = Query(100, ge=1, le=500)):
        return [e.model_dump() for e in await db.list_events(limit=limit)]

    # --- Approvals ---
    @app.get("/api/approvals")
    async def list_approvals(pending: bool = False):
        return [a.model_dump() for a in await db.list_approvals(pending_only=pending)]

    @app.post("/api/approvals/{approval_id}")
    async def decide_approval(approval_id: str, body: ApprovalDecision):
        try:
            rec = await approvals.decide(approval_id, body.decision, decided_by=body.decided_by)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not rec:
            raise HTTPException(404, "Approval not found")
        return rec.model_dump()

    # --- Canvas ---
    @app.get("/api/canvas")
    async def list_canvas():
        docs = await canvas.list_docs()
        return {
            "focused_doc_id": canvas.focused_doc_id,
            "docs": [d.model_dump() for d in docs],
        }

    @app.post("/api/canvas", status_code=201)
    async def create_canvas(body: CanvasCreate):
        if body.brief and not body.content:
            doc = await canvas.create_doc(
                title=body.title,
                kind=body.kind,
                content="",
                created_by=body.created_by,
                project_id=body.project_id,
                emit_replace=False,
            )
            task = asyncio.create_task(
                canvas.stream_into_version(
                    doc,
                    1,
                    writer.stream_document(title=body.title, kind=body.kind, brief=body.brief),
                )
            )
            bg_tasks.add(task)
            task.add_done_callback(bg_tasks.discard)
            return {**doc.model_dump(), "streaming": True}

        doc = await canvas.create_doc(
            title=body.title,
            kind=body.kind,
            content=body.content or "",
            created_by=body.created_by,
            project_id=body.project_id,
        )
        return {**doc.model_dump(), "streaming": False}

    @app.get("/api/canvas/{doc_id}")
    async def get_canvas(doc_id: str, version: int | None = None):
        doc = await canvas.get_doc(doc_id, version=version)
        if not doc:
            raise HTTPException(404, "Canvas document not found")
        data = doc.model_dump()
        data["versions"] = canvas.list_versions(doc)
        if doc.kind == CanvasKind.HTML and doc.content:
            data["sandboxed_html"] = canvas.inject_csp(doc.content)
        return data

    @app.post("/api/canvas/{doc_id}/update")
    async def update_canvas(doc_id: str, body: CanvasUpdate):
        doc = await canvas.get_doc(doc_id)
        if not doc:
            raise HTTPException(404, "Canvas document not found")
        if body.content is not None:
            updated = await canvas.save_new_version(doc_id, body.content)
            return {**updated.model_dump(), "streaming": False}
        if not body.instruction:
            raise HTTPException(400, "Provide either content or instruction")
        next_v = doc.current_version + 1
        task = asyncio.create_task(
            canvas.stream_into_version(
                doc,
                next_v,
                writer.stream_document(
                    title=doc.title,
                    kind=doc.kind,
                    brief=body.instruction,
                    existing_content=doc.content or "",
                ),
            )
        )
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)
        return {**doc.model_dump(), "current_version": next_v, "streaming": True}

    @app.post("/api/canvas/{doc_id}/focus")
    async def focus_canvas(doc_id: str):
        doc = await db.get_canvas_doc(doc_id)
        if not doc:
            raise HTTPException(404, "Canvas document not found")
        await canvas.focus(doc_id)
        return {"ok": True, "doc_id": doc_id}

    @app.delete("/api/canvas")
    async def clear_canvas():
        deleted_ids = await canvas.clear_all()
        return {"ok": True, "cleared": len(deleted_ids), "deleted_ids": deleted_ids}

    @app.delete("/api/canvas/{doc_id}")
    async def delete_canvas(doc_id: str):
        deleted = await canvas.delete_doc(doc_id)
        if not deleted:
            raise HTTPException(404, "Canvas document not found")
        return {"ok": True}

    # --- Chat & Briefing & Kill Switch ---
    @app.post("/api/chat")
    async def chat_endpoint(body: ChatRequest):
        try:
            resp = await brain.chat(body.message, focused_doc_id=body.focused_doc_id)
            return resp.model_dump()
        except RuntimeError as exc:
            status = 429 if "429" in str(exc) else 502
            raise HTTPException(status_code=status, detail=str(exc)) from exc

    @app.get("/api/briefing")
    async def briefing():
        agents = await db.list_agents()
        pending = await db.list_approvals(pending_only=True)
        events = await db.list_events(limit=20)
        return {
            "agents": [a.model_dump() for a in agents],
            "pending_approvals": [a.model_dump() for a in pending],
            "recent_events": [e.model_dump() for e in events],
        }

    @app.post("/api/stop-all")
    async def stop_all():
        stopped = await registry.stop_all()
        await bus.emit("system.stop_all", {"stopped_agents": stopped}, speak=True)
        return {"ok": True, "stopped_agents": stopped}

    # --- WebSocket ---
    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        bus.register_ws(ws)
        try:
            while True:
                msg = await ws.receive_json()
                event_type = msg.get("type")
                if event_type == "ping":
                    await ws.send_json({"type": "pong"})
                elif event_type in {"hotkey.talk_down", "hotkey.talk_up", "hotkey.stop"}:
                    await bus.emit(event_type, msg.get("payload") or {}, persist=False)
                    if event_type == "hotkey.stop":
                        await registry.stop_all()
        except WebSocketDisconnect:
            pass
        finally:
            bus.unregister_ws(ws)

    return app


app = create_app()
