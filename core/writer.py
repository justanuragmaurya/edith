"""Streaming canvas writer using an OpenAI-compatible chat endpoint (Groq)."""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator

import httpx

from core.config import WriterConfig
from core.models import CanvasKind

logger = logging.getLogger(__name__)

MARKDOWN_WRITER_PROMPT = (
    "You write clear, well-structured GitHub-Flavored Markdown documents for a live canvas.\n"
    "Rules:\n"
    "- Use headings, tables, code fences, and Mermaid diagrams (```mermaid) where they help.\n"
    "- No preamble or meta-commentary; start directly with the document.\n"
    "- Never include secrets, API keys, tokens, or contents of .env files.\n"
)

HTML_WRITER_PROMPT = (
    "You write a single self-contained HTML5 document for a sandboxed live canvas.\n"
    "Rules:\n"
    "- Inline CSS and JS in one file. Only load external libraries from https://cdn.jsdelivr.net or https://cdnjs.cloudflare.com.\n"
    "- Support dark and light styles cleanly and work at any viewport width.\n"
    "- Do not make fetch/XHR network calls (connect-src is 'none').\n"
    "- Output raw HTML only — no markdown fences or preamble.\n"
    "- Never include secrets, API keys, or tokens.\n"
)


class CanvasWriter:
    def __init__(self, config: WriterConfig) -> None:
        self._config = config

    async def stream_document(
        self,
        *,
        title: str,
        kind: CanvasKind,
        brief: str,
        existing_content: str | None = None,
    ) -> AsyncIterator[str]:
        api_key = self._config.api_key
        if not api_key:
            # Helpful fallback when GROQ_API_KEY is not configured yet
            if kind == CanvasKind.HTML:
                yield (
                    f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title>"
                    "<style>body{font-family:system-ui;padding:24px;background:#0f172a;color:#e2e8f0}</style>"
                    f"</head><body><h1>{title}</h1><p>{brief}</p>"
                    "<p><em>Set GROQ_API_KEY in .env to enable live LLM canvas generation.</em></p>"
                    "</body></html>"
                )
            else:
                yield (
                    f"# {title}\n\n{brief}\n\n"
                    "> **Note:** Set `GROQ_API_KEY` in `.env` to enable streaming generation via the canvas writer.\n"
                )
            return

        system_prompt = HTML_WRITER_PROMPT if kind == CanvasKind.HTML else MARKDOWN_WRITER_PROMPT
        if existing_content:
            user_prompt = (
                f"Title: {title}\n\n"
                f"Current document:\n{existing_content}\n\n"
                f"Revision instruction:\n{brief}\n\n"
                "Rewrite the full updated document."
            )
        else:
            user_prompt = f"Title: {title}\n\nBrief:\n{brief}"

        url = f"{self._config.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": self._config.model,
            "max_completion_tokens": self._config.max_completion_tokens,
            "stream": True,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        async with httpx.AsyncClient(timeout=120.0) as client:
            async with client.stream("POST", url, headers=headers, json=body) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:") :].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                        delta = chunk["choices"][0]["delta"].get("content")
                        if delta:
                            yield delta
                    except Exception:
                        logger.debug("Skipping non-content SSE chunk: %s", data[:120])
