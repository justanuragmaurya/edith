"""Tests for EDITH Core MVP: config, prompts, DB, registry, approvals, canvas, and REST/WS API."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from adapters.base import AdapterEvent, AgentTaskContext
from core.app import create_app
from core.approvals import ApprovalGate
from core.canvas import CanvasService
from core.config import AppConfig, CanvasConfig, CoreConfig, load_config
from core.db import Database
from core.events import EventBus
from core.models import AgentCreate, AgentStatus, ApprovalStatus, CanvasKind
from core.prompts import VALID_MODES, build_system_prompt
from core.registry import TaskRegistry
from voice.announcer import Announcer


class FakeAdapter:
    kind = "fake"

    def __init__(self, lines: list[str] | None = None, fail: bool = False) -> None:
        self._lines = lines or ["step 1", "step 2"]
        self._fail = fail
        self.received_messages: list[str] = []
        self.stopped = False

    async def start(self, ctx: AgentTaskContext) -> str:
        return f"fake-{ctx.agent_id}"

    async def send(self, ctx: AgentTaskContext, text: str) -> None:
        self.received_messages.append(text)

    async def stop(self, ctx: AgentTaskContext) -> None:
        self.stopped = True

    async def events(self, ctx: AgentTaskContext) -> AsyncIterator[AdapterEvent]:
        for line in self._lines:
            await asyncio.sleep(0.01)
            yield AdapterEvent(type="agent.output", text=line, payload={"line": line})
        if self._fail:
            yield AdapterEvent(type="agent.failed", text="boom")
        else:
            yield AdapterEvent(type="agent.finished", text="all good", cost_usd=0.02)


def test_config_loads_qwen_brain():
    cfg = load_config()
    assert cfg.llm.model == "qwen/qwen3.8-27b"
    assert cfg.persona.name == "EDITH"
    assert cfg.persona.mode == "edith"


def test_system_prompt_assembly_all_modes():
    cfg = load_config()
    for mode in VALID_MODES:
        prompt = build_system_prompt(cfg, mode=mode, memories=["Prefers uv for Python"])
        assert "Operating Rules" in prompt
        assert "Prefers uv for Python" in prompt
        assert "AGENTS.md" in prompt or "Standing Instructions" in prompt


def test_announcer_rotates_lines():
    ann = Announcer(mode="edith")
    a = ann.format_event("agent.finished", {"name": "forge-1"})
    b = ann.format_event("agent.finished", {"name": "forge-1"})
    assert a and b
    assert "forge-1" in a
    assert a != b


async def test_registry_lifecycle_with_fake_adapter(tmp_path: Path):
    cfg = AppConfig(core=CoreConfig(db_path=str(tmp_path / "test.db")))
    db = Database(tmp_path / "test.db")
    await db.connect()
    try:
        bus = EventBus(db)
        gate = ApprovalGate(db, bus, default_timeout_sec=1.0)
        fake = FakeAdapter(lines=["compiling", "tests green"])
        reg = TaskRegistry(cfg, db, bus, gate, {"fake": fake})

        rec = await reg.start_agent(AgentCreate(kind="fake", task="run tests", name="tester"))
        assert rec.name == "tester"

        # Wait for fake runner to finish
        for _ in range(50):
            cur = await db.get_agent(rec.id)
            if cur and cur.status == AgentStatus.DONE:
                break
            await asyncio.sleep(0.02)

        final = await db.get_agent(rec.id)
        assert final is not None
        assert final.status == AgentStatus.DONE
        assert final.cost_usd == pytest.approx(0.02)
        events = await db.list_events(agent_id=rec.id)
        types = [e.type for e in events]
        assert "agent.created" in types
        assert "agent.output" in types
        assert "agent.finished" in types
    finally:
        await db.close()


async def test_approval_gate_auto_approve_decide_and_timeout(tmp_path: Path):
    db = Database(tmp_path / "approvals.db")
    await db.connect()
    try:
        bus = EventBus(db)
        gate = ApprovalGate(db, bus, default_timeout_sec=0.15)
        wt = tmp_path / "wt"
        wt.mkdir()
        inside = wt / "app.py"
        outside = tmp_path / "secret.txt"

        # Inside worktree edit auto-approves
        assert await gate.request_approval("a1", "edit_file", {"path": str(inside)}, worktree_path=str(wt)) is True
        # Outside worktree edit times out to deny
        assert await gate.request_approval("a1", "edit_file", {"path": str(outside)}, worktree_path=str(wt), timeout_sec=0.05) is False
        # git_push always requires approval; explicitly approve it
        req_task = asyncio.create_task(gate.request_approval("a1", "git_push", {"branch": "main"}, timeout_sec=2.0))
        await asyncio.sleep(0.03)
        pending = await db.list_approvals(pending_only=True)
        assert len(pending) == 1
        decided = await gate.decide(pending[0].id, "approve", decided_by="test")
        assert decided and decided.status == ApprovalStatus.APPROVED
        assert await req_task is True
    finally:
        await db.close()


async def test_canvas_versioning_streaming_and_csp(tmp_path: Path):
    db = Database(tmp_path / "canvas.db")
    await db.connect()
    try:
        bus = EventBus(db)
        q = bus.subscribe()
        svc = CanvasService(db, bus, tmp_path / "canvas_files", CanvasConfig())

        doc = await svc.create_doc("Architecture", CanvasKind.MARKDOWN, "# Hello")
        assert doc.current_version == 1

        updated = await svc.save_new_version(doc.id, "# Hello v2")
        assert updated.current_version == 2
        assert svc.list_versions(updated) == [1, 2]

        async def chunk_gen() -> AsyncIterator[str]:
            yield "Part 1 "
            yield "Part 2"

        streamed = await svc.stream_into_version(updated, 3, chunk_gen())
        assert streamed.current_version == 3
        assert streamed.content == "Part 1 Part 2"

        seen_types = []
        while not q.empty():
            seen_types.append(q.get_nowait().type)
        assert "canvas.open" in seen_types
        assert "canvas.chunk" in seen_types
        assert "canvas.done" in seen_types

        csp_html = svc.inject_csp("<html><head></head><body><h1>Hi</h1></body></html>")
        assert "Content-Security-Policy" in csp_html
        assert "connect-src 'none'" in csp_html
    finally:
        await db.close()


def test_rest_and_websocket_api(tmp_path: Path):
    cfg = AppConfig(
        core=CoreConfig(db_path=str(tmp_path / "api.db")),
        canvas=CanvasConfig(dir=str(tmp_path / "canvas")),
    )
    app = create_app(config=cfg, adapters={"fake": FakeAdapter()})

    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["brain_model"] == "qwen/qwen3.8-27b"

        # Switch persona
        r = client.post("/api/persona", json={"mode": "steady"})
        assert r.status_code == 200
        assert r.json()["mode"] == "steady"

        # Create & read canvas doc
        r = client.post(
            "/api/canvas",
            json={"title": "Plan", "kind": "markdown", "content": "## Step 1"},
        )
        assert r.status_code == 201
        doc_id = r.json()["id"]
        r = client.get(f"/api/canvas/{doc_id}")
        assert r.status_code == 200
        assert r.json()["content"] == "## Step 1"

        # Create project
        r = client.post("/api/projects", json={"name": "demo", "repo_path": str(tmp_path)})
        assert r.status_code == 201

        # Start agent & verify websocket ping
        r = client.post("/api/agents", json={"kind": "fake", "task": "hello", "name": "bot1"})
        assert r.status_code == 201
        assert r.json()["name"] == "bot1"

        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}

        # DELETE /api/canvas clears all docs
        r = client.delete("/api/canvas")
        assert r.status_code == 200
        assert r.json()["cleared"] == 1
        assert client.get("/api/canvas").json()["docs"] == []


async def test_canvas_empty_doc_emits_done_and_brain_tools(tmp_path: Path):
    from adapters.antigravity import _extract_agy_text
    from adapters.claude_code import _extract_claude_text
    from core.chat import BrainService
    from core.writer import CanvasWriter

    cfg = AppConfig(
        core=CoreConfig(db_path=str(tmp_path / "brain.db")),
        canvas=CanvasConfig(dir=str(tmp_path / "canvas")),
    )
    db = Database(tmp_path / "brain.db")
    await db.connect()
    try:
        bus = EventBus(db)
        q = bus.subscribe()
        gate = ApprovalGate(db, bus)
        reg = TaskRegistry(cfg, db, bus, gate, {"fake": FakeAdapter()})
        svc = CanvasService(db, bus, tmp_path / "canvas", cfg.canvas)
        writer = CanvasWriter(cfg.canvas.writer)
        brain = BrainService(cfg, db, reg, gate, svc, writer)

        # Empty non-streaming doc must emit canvas.open (streaming=False) + canvas.replace + canvas.done
        empty_doc = await svc.create_doc("Scratch", CanvasKind.MARKDOWN, "")
        ev_types = []
        while not q.empty():
            ev = q.get_nowait()
            ev_types.append((ev.type, ev.payload))
        assert ev_types[0][0] == "canvas.open"
        assert ev_types[0][1]["streaming"] is False
        assert any(t == "canvas.done" for t, _ in ev_types)

        # Brain canvas tools: show, update(append), read, list, focus, delete, clear
        res_show = await brain._execute_tool(
            "show_on_canvas", {"title": "Checklist", "content": "# Checklist\n- Item 1"}
        )
        assert res_show["ok"] is True

        res_upd = await brain._execute_tool(
            "update_canvas", {"doc": "Checklist", "append": "- Item 2"}
        )
        assert res_upd["ok"] is True
        assert res_upd["version"] == 2

        res_read = await brain._execute_tool("read_canvas", {"doc": "Checklist"})
        assert "Item 1" in res_read["content"]
        assert "Item 2" in res_read["content"]

        res_list = await brain._execute_tool("list_canvas", {})
        assert len(res_list["docs"]) == 2

        res_focus = await brain._execute_tool("focus_canvas", {"doc": empty_doc.id})
        assert res_focus["ok"] is True
        assert svc.focused_doc_id == empty_doc.id

        res_del = await brain._execute_tool("delete_canvas", {"doc": empty_doc.id})
        assert res_del["ok"] is True

        res_clear = await brain._execute_tool("clear_canvas", {"all": True})
        assert res_clear["ok"] is True
        assert res_clear["cleared"] == 1
        assert await svc.list_docs() == []

        # History trimming never orphans tool messages
        brain._history = [
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
            {"role": "tool", "tool_call_id": "1", "content": "{}"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "a2"},
        ]
        brain._trim_history(max_messages=4)
        assert brain._history[0]["role"] == "user"
        assert brain._history[0]["content"] == "u2"

        # Stream-json parser helpers
        assert _extract_claude_text(
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "PONG"}]}}
        ) == ["PONG"]
        assert _extract_agy_text({"event": "assistant", "text": "Hello from agy"}) == ["Hello from agy"]
        assert _extract_agy_text(
            {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "PONG"}}
        ) == ["PONG"]
    finally:
        await db.close()


def test_default_app_registers_all_agent_adapters(tmp_path: Path):
    cfg = AppConfig(
        core=CoreConfig(db_path=str(tmp_path / "adapters.db")),
        canvas=CanvasConfig(dir=str(tmp_path / "canvas")),
    )
    app = create_app(config=cfg)
    adapters = app.state.registry._adapters
    assert "cli" in adapters
    assert "claude_code" in adapters
    assert "antigravity" in adapters


def test_agent_completion_emits_proactive_chat_ping(tmp_path: Path):
    cfg = AppConfig(
        core=CoreConfig(db_path=str(tmp_path / "ping.db")),
        canvas=CanvasConfig(dir=str(tmp_path / "canvas")),
    )
    app = create_app(config=cfg, adapters={"fake": FakeAdapter(lines=["done!"])})

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            r = client.post("/api/agents", json={"kind": "fake", "task": "build app", "name": "builder"})
            assert r.status_code == 201

            seen_chat_ping = None
            for _ in range(15):
                ev = ws.receive_json()
                if ev.get("type") == "chat.assistant":
                    seen_chat_ping = ev
                    break
            assert seen_chat_ping is not None
            assert "builder" in seen_chat_ping["payload"]["text"]
            assert seen_chat_ping["payload"]["event_type"] == "agent.finished"
