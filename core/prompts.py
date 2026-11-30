"""System prompt assembly: persona file + AGENTS.md + operating rules + memories."""

from __future__ import annotations

from pathlib import Path

from core.config import AppConfig, ROOT_DIR

VALID_MODES = ("edith", "steady", "easy", "straight", "reflective")

OPERATING_RULES = """## Operating Rules
- Reply in one or two short sentences; keep the first sentence under about 12 words.
- Use plain spoken English: no markdown, lists, code blocks, or file paths read aloud.
- Anything longer than two sentences — plans, tables, code, diagrams, or HTML pages — goes to the canvas using `show_on_canvas`, and your spoken/chat reply simply says it's on the canvas.
- ALWAYS call the appropriate tool before claiming you created, updated, cleared, focused, or deleted a canvas document, or started/messaged/stopped an agent. Never pretend a tool ran or invent state.
- Canvas tools:
  - `show_on_canvas`: create a brand-new canvas document (Markdown or HTML).
  - `update_canvas`: modify, append to, or rewrite an existing canvas document (defaults to the focused doc).
  - `clear_canvas`: clear all canvas documents (or just the focused one if `all=false`).
  - `delete_canvas`: delete one specific canvas document.
  - `focus_canvas` / `list_canvas` / `read_canvas`: switch tabs, list open docs, or inspect content.
- Agent kinds for `start_agent`:
  - `claude_code`: Claude Code AI coding agent — pass a natural-language task description.
  - `antigravity`: Antigravity (`agy`) AI coding agent — pass a natural-language task description.
  - `cli`: Raw bash shell runner — ONLY pass a clean, simple shell command directly (already runs in bash; NEVER wrap in `bash -c "..."` with escaped quotes, and NEVER pass English prose).
- Launch at most ONE agent per request unless the user asks for multiple. After calling `start_agent`, reply briefly and STOP — do NOT poll `agent_status` in a loop. You will automatically be woken up with the agent's output when it finishes so you can complete any promised follow-up (like showing results on the canvas).
- Confirm clearly before risky actions: stopping agents, approving deletions, pushes, or spending.
- When a request is vague, ask one short question.
"""


def load_persona_text(mode: str, personas_dir: Path | None = None) -> str:
    base = personas_dir or (ROOT_DIR / "personas")
    normalized = mode.strip().lower()
    if normalized not in VALID_MODES:
        normalized = "edith"
    path = base / f"{normalized}.md"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    return f"You are EDITH in {normalized} mode."


def build_system_prompt(
    config: AppConfig,
    *,
    mode: str | None = None,
    memories: list[str] | None = None,
    live_context: str | None = None,
) -> str:
    active_mode = mode or config.persona.mode
    parts: list[str] = [load_persona_text(active_mode)]

    if config.persona.call_me:
        parts.append(f"Address the user as {config.persona.call_me} occasionally (not in every line).")

    agents_md_path = config.resolve_path(config.core.agents_md)
    if agents_md_path.exists():
        parts.append(agents_md_path.read_text(encoding="utf-8").strip())

    parts.append(OPERATING_RULES.strip())

    if live_context:
        parts.append(f"## Live Workspace State\n{live_context.strip()}")

    if memories:
        mem_lines = "\n".join(f"- {m}" for m in memories)
        parts.append(f"## Things you know about the user\n{mem_lines}")

    return "\n\n---\n\n".join(parts)
