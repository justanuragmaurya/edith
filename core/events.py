"""In-process event bus and WebSocket fan-out for EDITH Core."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from fastapi import WebSocket

from core.db import Database
from core.models import EventRecord, utc_now_iso

logger = logging.getLogger(__name__)


class EventBus:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._subscribers: set[asyncio.Queue[EventRecord]] = set()
        self._websockets: set[WebSocket] = set()

    def subscribe(self) -> asyncio.Queue[EventRecord]:
        q: asyncio.Queue[EventRecord] = asyncio.Queue(maxsize=256)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[EventRecord]) -> None:
        self._subscribers.discard(q)

    def register_ws(self, ws: WebSocket) -> None:
        self._websockets.add(ws)

    def unregister_ws(self, ws: WebSocket) -> None:
        self._websockets.discard(ws)

    async def emit(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        agent_id: str | None = None,
        speak: bool = False,
        persist: bool = True,
    ) -> EventRecord:
        event = EventRecord(
            id=uuid.uuid4().hex[:12],
            agent_id=agent_id,
            type=event_type,
            payload=payload or {},
            speak=speak,
            created_at=utc_now_iso(),
        )
        if persist:
            await self._db.insert_event(event)

        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                logger.warning("Dropping event %s for slow subscriber", event.type)

        if self._websockets:
            msg = event.model_dump()
            dead: list[WebSocket] = []
            for ws in list(self._websockets):
                try:
                    await ws.send_json(msg)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self._websockets.discard(ws)

        return event
