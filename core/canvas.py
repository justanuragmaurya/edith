"""Canvas document store, versioning, CSP injection, and WebSocket streaming."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import AsyncIterator

from core.config import CanvasConfig
from core.db import Database
from core.events import EventBus
from core.models import CanvasDoc, CanvasKind


class CanvasService:
    def __init__(self, db: Database, bus: EventBus, canvas_dir: Path, config: CanvasConfig) -> None:
        self._db = db
        self._bus = bus
        self._dir = canvas_dir
        self._config = config
        self._dir.mkdir(parents=True, exist_ok=True)
        self._focused_doc_id: str | None = None

    @property
    def focused_doc_id(self) -> str | None:
        return self._focused_doc_id

    def _ext(self, kind: CanvasKind) -> str:
        return "html" if kind == CanvasKind.HTML else "md"

    def _version_path(self, doc_id: str, version: int, kind: CanvasKind) -> Path:
        return self._dir / doc_id / f"v{version}.{self._ext(kind)}"

    def build_csp(self) -> str:
        hosts = " ".join(self._config.html_script_hosts)
        connect = "'self'" if self._config.html_network else "'none'"
        return (
            f"default-src 'none'; "
            f"script-src 'unsafe-inline' {hosts}; "
            f"style-src 'unsafe-inline' {hosts}; "
            f"img-src data: blob:; "
            f"font-src data: {hosts}; "
            f"connect-src {connect};"
        )

    def inject_csp(self, html: str) -> str:
        meta = f'<meta http-equiv="Content-Security-Policy" content="{self.build_csp()}">'
        lower = html.lower()
        head_idx = lower.find("<head>")
        if head_idx != -1:
            pos = head_idx + len("<head>")
            return html[:pos] + "\n" + meta + html[pos:]
        return f"<!doctype html><html><head>{meta}</head><body>{html}</body></html>"

    def read_content(self, doc: CanvasDoc, version: int | None = None) -> str:
        v = version or doc.current_version
        path = self._version_path(doc.id, v, doc.kind)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def list_versions(self, doc: CanvasDoc) -> list[int]:
        folder = self._dir / doc.id
        if not folder.exists():
            return []
        ext = f".{self._ext(doc.kind)}"
        versions = []
        for p in folder.iterdir():
            if p.name.startswith("v") and p.name.endswith(ext):
                try:
                    versions.append(int(p.name[1 : -len(ext)]))
                except ValueError:
                    pass
        return sorted(versions)

    async def create_doc(
        self,
        title: str,
        kind: CanvasKind,
        content: str = "",
        *,
        created_by: str = "edith",
        project_id: str | None = None,
        emit_replace: bool = True,
    ) -> CanvasDoc:
        doc_id = uuid.uuid4().hex[:10]
        doc = CanvasDoc(
            id=doc_id,
            title=title,
            kind=kind,
            created_by=created_by,
            project_id=project_id,
            current_version=1,
            content=content,
        )
        path = self._version_path(doc.id, 1, kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

        await self._db.insert_canvas_doc(doc)
        self._focused_doc_id = doc.id

        await self._bus.emit(
            "canvas.open",
            {
                "doc_id": doc.id,
                "title": doc.title,
                "kind": doc.kind.value,
                "version": 1,
                "author": doc.created_by,
                "streaming": not emit_replace,
            },
            persist=False,
        )
        if emit_replace:
            await self._bus.emit(
                "canvas.replace",
                {"doc_id": doc.id, "version": 1, "content": content},
                persist=False,
            )
            await self._bus.emit(
                "canvas.done",
                {"doc_id": doc.id, "version": 1, "chars": len(content)},
                persist=False,
            )
        return doc

    async def save_new_version(self, doc_id: str, content: str) -> CanvasDoc:
        doc = await self._db.get_canvas_doc(doc_id)
        if not doc:
            raise KeyError(f"Canvas document {doc_id} not found")
        next_version = doc.current_version + 1
        path = self._version_path(doc.id, next_version, doc.kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

        updated = await self._db.update_canvas_doc(doc.id, current_version=next_version)
        assert updated is not None
        updated.content = content
        self._focused_doc_id = doc.id

        await self._bus.emit(
            "canvas.replace",
            {"doc_id": doc.id, "version": next_version, "content": content},
            persist=False,
        )
        await self._bus.emit(
            "canvas.done",
            {"doc_id": doc.id, "version": next_version, "chars": len(content)},
            persist=False,
        )
        return updated

    async def stream_into_version(
        self, doc: CanvasDoc, version: int, chunks: AsyncIterator[str]
    ) -> CanvasDoc:
        """Stream chunks into a specific version, emitting canvas.chunk and canvas.done."""
        path = self._version_path(doc.id, version, doc.kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._focused_doc_id = doc.id

        if version > doc.current_version:
            await self._db.update_canvas_doc(doc.id, current_version=version)
            await self._bus.emit(
                "canvas.open",
                {
                    "doc_id": doc.id,
                    "title": doc.title,
                    "kind": doc.kind.value,
                    "version": version,
                    "author": doc.created_by,
                    "streaming": True,
                },
                persist=False,
            )

        parts: list[str] = []
        seq = 0
        try:
            async for chunk in chunks:
                if not chunk:
                    continue
                seq += 1
                parts.append(chunk)
                await self._bus.emit(
                    "canvas.chunk",
                    {"doc_id": doc.id, "version": version, "seq": seq, "text": chunk},
                    persist=False,
                )
        except Exception as exc:
            await self._bus.emit(
                "canvas.error",
                {"doc_id": doc.id, "version": version, "message": str(exc)},
                persist=False,
            )
            raise

        full_text = "".join(parts)
        path.write_text(full_text, encoding="utf-8")
        updated = await self._db.update_canvas_doc(doc.id, current_version=version)
        assert updated is not None
        updated.content = full_text

        await self._bus.emit(
            "canvas.done",
            {"doc_id": doc.id, "version": version, "chars": len(full_text)},
            persist=False,
        )
        return updated

    async def get_doc(self, doc_id: str, version: int | None = None) -> CanvasDoc | None:
        doc = await self._db.get_canvas_doc(doc_id)
        if not doc:
            return None
        doc.content = self.read_content(doc, version=version)
        return doc

    async def list_docs(self) -> list[CanvasDoc]:
        return await self._db.list_canvas_docs()

    async def resolve_doc(self, doc_ref: str | None = None) -> CanvasDoc | None:
        """Resolve a canvas document by ID, title, or currently focused doc."""
        if doc_ref:
            ref = doc_ref.strip()
            direct = await self.get_doc(ref)
            if direct:
                return direct
            docs = await self.list_docs()
            lowered = ref.lower()
            for d in docs:
                if d.title.strip().lower() == lowered:
                    return await self.get_doc(d.id)
            for d in docs:
                if lowered in d.title.strip().lower():
                    return await self.get_doc(d.id)
            return None

        if self._focused_doc_id:
            focused = await self.get_doc(self._focused_doc_id)
            if focused:
                return focused

        docs = await self.list_docs()
        if docs:
            self._focused_doc_id = docs[0].id
            return await self.get_doc(docs[0].id)
        return None

    async def focus(self, doc_id: str) -> None:
        self._focused_doc_id = doc_id
        await self._bus.emit("canvas.focus", {"doc_id": doc_id}, persist=False)

    async def close_doc(self, doc_id: str) -> None:
        if self._focused_doc_id == doc_id:
            self._focused_doc_id = None
        await self._bus.emit("canvas.close", {"doc_id": doc_id}, persist=False)

    async def delete_doc(self, doc_id: str) -> bool:
        deleted = await self._db.delete_canvas_doc(doc_id)
        folder = self._dir / doc_id
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
        if self._focused_doc_id == doc_id:
            remaining = await self._db.list_canvas_docs()
            self._focused_doc_id = remaining[0].id if remaining else None
        if deleted:
            await self._bus.emit(
                "canvas.close",
                {"doc_id": doc_id, "next_doc_id": self._focused_doc_id},
                persist=False,
            )
        return deleted

    async def clear_all(self) -> list[str]:
        docs = await self._db.list_canvas_docs()
        deleted_ids: list[str] = []
        for doc in docs:
            await self._db.delete_canvas_doc(doc.id)
            folder = self._dir / doc.id
            if folder.exists():
                shutil.rmtree(folder, ignore_errors=True)
            deleted_ids.append(doc.id)
        self._focused_doc_id = None
        await self._bus.emit(
            "canvas.clear",
            {"deleted_ids": deleted_ids, "count": len(deleted_ids)},
            persist=False,
        )
        return deleted_ids
