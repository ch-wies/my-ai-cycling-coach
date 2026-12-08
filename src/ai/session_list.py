"""Session list — converts a plan into structured sessions via a forced submit_sessions tool call"""

import datetime
import logging
from typing import Any

from anthropic.types import ToolParam, ToolUseBlock

from src.constants import AI_MODEL
from src.goals import require_plan_dates
from .client import get_client

logger = logging.getLogger(__name__)

# The session list grows with the plan length (~400 output tokens per session
# incl. thinking); a 19-week plan needs ~40k. Use the model's output maximum.
SESSIONS_MAX_TOKENS = 128000

SUBMIT_SESSIONS_TOOL_NAME = "submit_sessions"
SETTINGS = ["indoor", "outdoor"]

SUBMIT_SESSIONS_TOOL: ToolParam = {
    "name": SUBMIT_SESSIONS_TOOL_NAME,
    "description": "Submit the complete list of training sessions of the plan.",
    # Sonnet 5.5 rejects a forced tool_choice, so the call is steered by the
    # prompt; strict keeps the tool input schema-valid whenever it is called.
    "strict": True,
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
                            # Strict mode enforces "format" during decoding; the
                            # description alone once let "2further" through.
                            "format": "date",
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
                        "setting": {
                            "type": "string",
                            "enum": SETTINGS,
                            "description": "Where the session is planned: indoor trainer or outdoor ride",
                        },
                        "alternative": {
                            "type": "string",
                            "description": (
                                "One or two plain sentences on how to ride this session in "
                                "the other setting; never lines starting with '-'. May be "
                                "empty if it makes no difference."
                            ),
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
                        "setting",
                        "alternative",
                    ],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["sessions"],
        "additionalProperties": False,
    },
}

SESSIONS_SYSTEM = (
    "You are a cycling coach assistant that converts training plans into structured "
    "session data for the intervals.icu calendar. Submit all sessions in exactly one "
    f"{SUBMIT_SESSIONS_TOOL_NAME} tool call; do not answer in text."
)

_REQUIRED_FIELDS: dict[str, type] = {
    "date": str,
    "week": int,
    "phase": str,
    "name": str,
    "duration_min": int,
    "purpose": str,
    "workout": str,
    "setting": str,
    "alternative": str,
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
    plan_text: str, goals: dict, planning_date: datetime.date
) -> str:
    _, dates = require_plan_dates(goals, planning_date)
    plan_start = dates.start
    weeks = dates.weeks

    return f"""Convert the training plan below into a complete list of individual training sessions.

## Training plan
{plan_text}

## Planning context
- Plan start date: {plan_start.isoformat()}
- Plan target date: {dates.event.isoformat()}
- Total weeks: {weeks}

## Requirements
- Include every training session of the plan — typically 2–6 per week. Do not include rest days.
- date: calculated from the plan start date {plan_start.isoformat()}; no session before that date; week: 1 to {weeks}.
- setting: take it from the plan (indoor trainer or outdoor ride).
- alternative: one or two plain sentences on riding the session in the other setting, never lines starting with "-". For a trainer session: how to ride it outdoors with the same main set (suitable terrain, how to pace the intervals); say that it takes longer outdoors, but give no time estimate and never reduce the work. For an outdoor ride: the indoor fallback (shorter and denser, within the longest indoor ride if one is set). Leave it empty only if the setting makes no difference.
- Submit all sessions in exactly one {SUBMIT_SESSIONS_TOOL_NAME} call, ordered by date; do not answer in text.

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
        if session["setting"] not in SETTINGS:
            raise ValueError(
                f"submit_sessions: session {i} has invalid setting {session['setting']!r}"
            )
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
        max_tokens=SESSIONS_MAX_TOKENS,
        system=SESSIONS_SYSTEM,
        tools=[SUBMIT_SESSIONS_TOOL],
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
    if message.stop_reason == "tool_use":
        for block in message.content:
            if (
                isinstance(block, ToolUseBlock)
                and block.name == SUBMIT_SESSIONS_TOOL_NAME
            ):
                tool_input = block.input if isinstance(block.input, dict) else {}
                return validate_sessions(tool_input.get("sessions"))
    if message.stop_reason in ("tool_use", "end_turn"):
        # The tool isn't forced (Sonnet 5.5 rejects that), so a text-only
        # answer is possible and must not be mistaken for truncation.
        raise RuntimeError(
            f"{what}: the model did not call {SUBMIT_SESSIONS_TOOL_NAME} — try again."
        )
    raise RuntimeError(
        f"{what} stopped unexpectedly (stop_reason={message.stop_reason!r}); "
        "this usually means the response was truncated — try again."
    )
