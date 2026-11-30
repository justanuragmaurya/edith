"""Per-mode spoken alert lines for core WebSocket events (no LLM call, instant)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

LINES: dict[str, dict[str, list[str]]] = {
    "edith": {
        "agent.finished": [
            "{name}'s done. Ready for a look?",
            "{name} wrapped up cleanly.",
        ],
        "agent.failed": [
            "{name} hit a snag and stopped.",
            "{name} failed. Want me to check what broke?",
        ],
        "approval.requested": [
            "{name} needs your OK on {action}.",
            "Quick check: {name} wants to run {action}.",
        ],
    },
    "steady": {
        "agent.finished": ["{name} has finished its task."],
        "agent.failed": ["{name} encountered an error and stopped."],
        "approval.requested": ["{name} is waiting for approval on {action}."],
    },
    "easy": {
        "agent.finished": ["{name}'s all done!"],
        "agent.failed": ["Heads up, {name} broke."],
        "approval.requested": ["{name} needs a quick yes or no for {action}."],
    },
    "straight": {
        "agent.finished": ["{name} done."],
        "agent.failed": ["{name} failed."],
        "approval.requested": ["Approval needed: {name}, {action}."],
    },
    "reflective": {
        "agent.finished": ["{name} finished up whenever you're ready to review."],
        "agent.failed": ["{name} ran into a problem and stopped."],
        "approval.requested": ["{name} paused to confirm {action}."],
    },
}


class Announcer:
    def __init__(self, mode: str = "edith") -> None:
        self.mode = mode
        self._counters: dict[str, int] = defaultdict(int)

    def format_event(self, event_type: str, payload: dict[str, Any]) -> str | None:
        mode_lines = LINES.get(self.mode, LINES["edith"])
        templates = mode_lines.get(event_type)
        if not templates:
            return None
        idx = self._counters[f"{self.mode}:{event_type}"] % len(templates)
        self._counters[f"{self.mode}:{event_type}"] += 1
        name = payload.get("name") or payload.get("agent_id") or "An agent"
        action = payload.get("action") or "an action"
        return templates[idx].format(name=name, action=action)
