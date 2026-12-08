"""Chat session — maintains conversation history and system context for the coaching chat"""

import datetime

from src.constants import (
    PLAN_ORIGINAL_PATH,
    PLAN_ADAPTED_PATH,
    ACTIVITY_HISTORY_WEEKS,
)
from src.data.calendar import load_snapshot, session_status
from src.goals import load_goals, render_planning_context

_SYSTEM_BASE = (
    "You are an expert cycling coach assistant. Help the athlete understand their training "
    "progress, compare completed workouts against the plan, and provide actionable advice. "
    "Be concise and practical. Reference specific sessions or metrics when relevant. "
    "Use the available tools to fetch activity data whenever it would help you give "
    "a more specific or accurate answer."
)


def _build_session_table() -> str:
    snapshot = load_snapshot()
    today = datetime.date.today()
    cutoff = (today - datetime.timedelta(weeks=ACTIVITY_HISTORY_WEEKS)).isoformat()
    today_iso = today.isoformat()

    lines = [
        f"## Session log (intervals.icu calendar, synced {snapshot.get('synced_at')})\n",
        "| Planned date | Session | Duration | Status | Activity date |",
        "|---|---|---|---|---|",
    ]
    for session in snapshot.get("sessions") or []:
        session_date = session.get("date") or ""
        if not cutoff <= session_date <= today_iso:
            continue
        duration = session.get("duration_min")
        lines.append(
            f"| {session_date}"
            f" | {session.get('name', '')}"
            f" | {f'{duration} min' if duration else ''}"
            f" | {session_status(session, today)}"
            f" | {session.get('activity_date') or '—'} |"
        )
    if len(lines) == 3:  # only header rows, no data
        return ""
    return "\n".join(lines) + "\n\n"


class ChatSession:
    def __init__(self) -> None:
        self.history: list = []
        self.original_plan: str = ""
        self.adapted_plan: str = ""
        self.reload_plans()

    def reload_plans(self) -> None:
        # Clears the in-memory copy when a file is absent, so a plan deleted on
        # disk (e.g. the adapted plan after regenerating) doesn't linger in the
        # cached system prompt.
        self.original_plan = (
            PLAN_ORIGINAL_PATH.read_text() if PLAN_ORIGINAL_PATH.exists() else ""
        )
        self.adapted_plan = (
            PLAN_ADAPTED_PATH.read_text() if PLAN_ADAPTED_PATH.exists() else ""
        )

    def add_user_message(self, text: str) -> None:
        self.history.append({"role": "user", "content": text})

    def add_assistant_message(self, text: str) -> None:
        self.history.append({"role": "assistant", "content": text})

    def build_system(self) -> list:
        # The stable prefix (base instructions + plans) carries a prompt-cache
        # breakpoint, so it is re-read at ~0.1x input cost on every tool
        # round-trip and follow-up turn instead of being re-billed in full. The
        # volatile session table (today's date + completion log) is kept *after*
        # the breakpoint, so changing it never invalidates the cached plans.
        parts = [_SYSTEM_BASE]
        if self.original_plan:
            parts.append(f"\n\n## Original Training Plan\n\n{self.original_plan}")
        if self.adapted_plan:
            parts.append(f"\n\n## Adapted Training Plan\n\n{self.adapted_plan}")

        blocks = [
            {
                "type": "text",
                "text": "\n".join(parts),
                "cache_control": {"type": "ephemeral"},
            }
        ]

        session_table = _build_session_table()
        if session_table:
            blocks.append({"type": "text", "text": f"\n\n{session_table}"})

        profile_section = render_planning_context(
            load_goals(), "Current planning context (live)", datetime.date.today()
        )
        if profile_section:
            blocks.append({"type": "text", "text": f"\n\n{profile_section}"})

        return blocks
