"""Voice tool handlers that forward tool calls to EDITH Core's REST API."""

from __future__ import annotations

from typing import Any

import httpx


class CoreToolClient:
    def __init__(self, core_base_url: str = "http://127.0.0.1:8000") -> None:
        self._base = core_base_url.rstrip("/")

    async def start_agent(self, kind: str, task: str, project: str | None = None) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                f"{self._base}/api/agents",
                json={"kind": kind, "task": task, "project": project},
            )
            r.raise_for_status()
            return r.json()

    async def list_agents(self, status: str | None = None) -> list[dict[str, Any]]:
        params = {"status": status} if status else {}
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(f"{self._base}/api/agents", params=params)
            r.raise_for_status()
            return r.json()

    async def agent_status(self, agent: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(f"{self._base}/api/agents/{agent}")
            r.raise_for_status()
            return r.json()

    async def stop_agent(self, agent: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(f"{self._base}/api/agents/{agent}/stop")
            r.raise_for_status()
            return r.json()

    async def show_on_canvas(
        self, title: str, kind: str = "markdown", content: str | None = None, brief: str | None = None
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                f"{self._base}/api/canvas",
                json={"title": title, "kind": kind, "content": content, "brief": brief},
            )
            r.raise_for_status()
            return r.json()

    async def set_persona(self, mode: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(f"{self._base}/api/persona", json={"mode": mode})
            r.raise_for_status()
            return r.json()
