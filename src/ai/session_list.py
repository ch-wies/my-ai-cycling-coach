"""Session list — converts a plan into structured sessions via a forced submit_sessions tool call"""

import datetime
import logging
from typing import Any

from anthropic.types import ToolParam, ToolUseBlock

from src.constants import AI_MODEL
from src.goals import plan_dates
from .client import get_client

logger = logging.getLogger(__name__)

SUBMIT_SESSIONS_TOOL_NAME = "submit_sessions"

SUBMIT_SESSIONS_TOOL: ToolParam = {
    "name": SUBMIT_SESSIONS_TOOL_NAME,
    "description": "Submit the complete list of training sessions of the plan.",
    "input_schema": {
        "type": "object",
        "properties": {
            "sessions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "date": {
                            "type": "string",
                            "description": "ISO date YYYY-MM-DD",
                        },
                        "week": {
                            "type": "integer",
                            "description": "Week number within the plan, starting at 1",
                        },
                        "phase": {
                            "type": "string",
                            "description": "Training phase, e.g. Base, Build, Peak, Taper",
                        },
                        "name": {
                            "type": "string",
                            "description": "Short session name, e.g. Threshold Intervals",
                        },
                        "duration_min": {
                            "type": "integer",
                            "description": "Total session duration in minutes",
                        },
                        "purpose": {
                            "type": "string",
                            "description": "One sentence: purpose and expected adaptation",
                        },
                        "workout": {
                            "type": "string",
                            "description": "Structured workout in intervals.icu workout-builder syntax",
                        },
                    },
                    "required": [
                        "date",
                        "week",
                        "phase",
                        "name",
                        "duration_min",
                        "purpose",
                        "workout",
                    ],
                },
            }
        },
        "required": ["sessions"],
    },
}

SESSIONS_SYSTEM = (
    "You are a cycling coach assistant that converts training plans into structured "
    "session data for the intervals.icu calendar. Submit the sessions with the "
    f"{SUBMIT_SESSIONS_TOOL_NAME} tool."
)

_REQUIRED_FIELDS: dict[str, type] = {
    "date": str,
    "week": int,
    "phase": str,
    "name": str,
    "duration_min": int,
    "purpose": str,
    "workout": str,
}

_WORKOUT_SYNTAX = """\
## Workout syntax (intervals.icu workout builder)
The `workout` field is plain text, one step per line:
- Section headers on their own line: `Warmup`, `Main Set`, `Cooldown` (other short headers are allowed).
- A step: `- <duration> <power>` — duration as `30s`, `10m`, `1h30m`; power ALWAYS as % of FTP: `65%` or a range `88-94%`.
- A ramp: `- 10m ramp 50-75%`.
- Optional cadence target appended to a step: `- 5m 70% 55-65rpm`.
- Repeats: a line `4x` followed by its steps; leave a blank line before and after a repeat block.
- Free-text cues (e.g. how to pace a test) belong in `purpose`, not in `workout`.
- Step durations should add up to `duration_min`.

Example (a 65-min session):
Warmup
- 10m ramp 50-65%

Main Set
3x
- 8m 91-95%
- 4m 55%

- 5m 60%

Cooldown
- 14m 50%"""


def build_sessions_prompt(
    plan_text: str, goals: dict, plan_start: datetime.date
) -> str:
    # Lenient on purpose: adaptation may run after the target was edited away,
    # and the plan text itself carries the dates.
    dates = plan_dates(goals, plan_start)
    event_date = dates.event.isoformat() if dates else "as stated in the plan"
    weeks: int | str = dates.weeks if dates else "as stated in the plan"

    return f"""Convert the training plan below into a complete list of individual training sessions.

## Training plan
{plan_text}

## Planning context
- Plan start date: {plan_start.isoformat()}
- Event date: {event_date}
- Total weeks: {weeks}

## Requirements
- Include every training session of the plan — typically 2–6 per week. Do not include rest days.
- date: calculated from the plan start date {plan_start.isoformat()}; week: 1 to {weeks}.
- Submit all sessions in a single {SUBMIT_SESSIONS_TOOL_NAME} call, ordered by date.

{_WORKOUT_SYNTAX}
"""


def validate_sessions(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        raise ValueError("submit_sessions: 'sessions' must be a list")
    sessions = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"submit_sessions: session {i} is not an object")
        session: dict[str, Any] = {}
        for key, expected in _REQUIRED_FIELDS.items():
            value = item.get(key)
            # bool is a subclass of int; a JSON true is not a week number.
            if not isinstance(value, expected) or isinstance(value, bool):
                raise ValueError(
                    f"submit_sessions: session {i} has invalid {key!r}: {value!r}"
                )
            session[key] = value.strip() if isinstance(value, str) else value
        try:
            datetime.date.fromisoformat(session["date"])
        except ValueError as e:
            raise ValueError(
                f"submit_sessions: session {i} has invalid date {session['date']!r}"
            ) from e
        if session["duration_min"] <= 0:
            raise ValueError(
                f"submit_sessions: session {i} has non-positive duration_min"
            )
        sessions.append(session)
    return sorted(sessions, key=lambda s: s["date"])


def request_sessions(prompt: str, what: str) -> list[dict]:
    client = get_client()
    with client.messages.stream(
        model=AI_MODEL,
        max_tokens=32768,
        system=SESSIONS_SYSTEM,
        tools=[SUBMIT_SESSIONS_TOOL],
        tool_choice={"type": "tool", "name": SUBMIT_SESSIONS_TOOL_NAME},
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        message = stream.get_final_message()

    logger.info(
        "%s stop_reason=%s input_tokens=%s output_tokens=%s",
        what,
        message.stop_reason,
        message.usage.input_tokens,
        message.usage.output_tokens,
    )
    # A forced tool call ends on tool_use; anything else (max_tokens) means the
    # tool input was cut off mid-list.
    if message.stop_reason != "tool_use":
        raise RuntimeError(
            f"{what} stopped unexpectedly (stop_reason={message.stop_reason!r}); "
            "this usually means the response was truncated — try again."
        )
    for block in message.content:
        if isinstance(block, ToolUseBlock) and block.name == SUBMIT_SESSIONS_TOOL_NAME:
            tool_input = block.input if isinstance(block.input, dict) else {}
            return validate_sessions(tool_input.get("sessions"))
    raise RuntimeError(f"{what}: the model did not call {SUBMIT_SESSIONS_TOOL_NAME}.")
