"""Plan adaptor agent — compares original plan to recent activities and produces an adapted plan"""

import datetime
import logging
from typing import Any

from src.constants import (
    APP_DIR,
    PLAN_ORIGINAL_PATH,
    PLAN_ADAPTED_PATH,
    SESSIONS_CURRENT_PATH,
    AI_MODEL,
    ACTIVITY_HISTORY_WEEKS,
)
from src.data.calendar import load_snapshot, save_sessions, session_status
from src.data.intervals_api import IntervalsClient
from src.goals import load_goals, render_planning_context
from .client import get_client
from .plan_generator import plan_generated_on
from .session_list import build_sessions_prompt, request_sessions
from .tools import TOOLS, execute_tools

logger = logging.getLogger(__name__)

# Each turn may rewrite a long plan, with thinking counted toward the cap.
ADAPT_MAX_TOKENS = 64000

_SYSTEM = (
    "You are an expert cycling coach. You will analyse a training plan against the athlete's "
    "actual completed workouts, identify gaps and achievements, and "
    "produce an adapted plan that accounts for their real progress. "
    "Use the provided tools to query recent activity data before drawing conclusions."
)
_SYSTEM_BLOCKS: list[Any] = [
    {"type": "text", "text": _SYSTEM, "cache_control": {"type": "ephemeral"}}
]

_USER_PROMPT = """\
Today's date is {today}. Use this as your reference for past vs future.

Here is the current training plan (it may already be an adaptation of the original plan):

{plan_text}

{current_profile_section}
If a "Current planning context (live)" section appears above, treat its values as authoritative \
over the plan's parameters section where the two disagree (e.g. FTP, availability, \
events) — the plan's parameters are a snapshot from when the plan was generated or last \
adapted and may be stale.
Treat the background and the clarification answers as the athlete's current situation, including \
periods without training (holidays, travel, illness) and schedule changes: never schedule a \
session in a period the athlete can't train.

{log_section}
Please:
1. Use the tools to retrieve recent activities (start with the last {weeks} weeks).
2. Compare completed workouts against the planned sessions — what was done, what was skipped, \
and what the current fitness trajectory looks like. The session log above comes from the \
intervals.icu calendar: where it lists a paired activity, use that activity (id and date) to \
assess how the session was executed.
3. Identify 3-5 key observations about adherence and progress.
4. Produce a complete adapted training plan in Markdown format that retains the original goals \
but adjusts timing, intensity, and session structure based on what was actually completed.

IMPORTANT: Only modify sessions scheduled for {tomorrow} or later. Sessions on or before today \
({today}) are history — include them in your analysis but do not change their prescriptions.

Begin the adapted plan with a short "Adaptation Notes" section summarising your findings before \
the full plan."""


def build_session_log(today: datetime.date) -> str:
    snapshot = load_snapshot()
    today_iso = today.isoformat()
    past = [
        x for x in snapshot.get("sessions") or [] if (x.get("date") or "") <= today_iso
    ]
    if not past:
        return ""
    lines = [
        f"## Session log (intervals.icu calendar, synced {snapshot.get('synced_at')})\n"
    ]
    for session in past:
        status = session_status(session, today)
        line = f"- {session.get('date')} {session.get('name')}: {status}"
        if session.get("activity_id"):
            line += (
                f" — paired activity {session['activity_id']}"
                f" on {session.get('activity_date') or '?'}"
            )
        lines.append(line)
    return "\n".join(lines) + "\n\n"


def _build_user_prompt(plan_text: str, today: str, goals: dict) -> str:
    return _USER_PROMPT.format(
        today=today,
        tomorrow=(
            datetime.date.fromisoformat(today) + datetime.timedelta(days=1)
        ).isoformat(),
        plan_text=plan_text,
        current_profile_section=render_planning_context(
            goals,
            "Current planning context (live)",
            datetime.date.fromisoformat(today),
        ),
        log_section=build_session_log(datetime.date.fromisoformat(today)),
        weeks=ACTIVITY_HISTORY_WEEKS,
    )


def current_plan_text() -> str:
    # Adapting the latest adapted plan keeps earlier adaptations; a new plan
    # deletes plan_adapted.md, so this falls back to the new original.
    for path in (PLAN_ADAPTED_PATH, PLAN_ORIGINAL_PATH):
        if path.exists():
            return path.read_text()
    raise FileNotFoundError(
        "No original plan found. Generate a plan first using the Training tab."
    )


def adapt_plan(activity_client: IntervalsClient) -> str:
    plan_text = current_plan_text()
    today = datetime.date.today().isoformat()
    current_goals = load_goals()
    client = get_client()
    prompt = _build_user_prompt(plan_text, today, current_goals)
    messages: list[Any] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt, "cache_control": {"type": "ephemeral"}}
            ],
        }
    ]

    while True:
        with client.messages.stream(
            model=AI_MODEL,
            max_tokens=ADAPT_MAX_TOKENS,
            system=_SYSTEM_BLOCKS,
            tools=TOOLS,
            messages=messages,
        ) as stream:
            response = stream.get_final_message()

        usage = response.usage
        logger.info(
            "plan adaptation turn stop_reason=%s input_tokens=%s output_tokens=%s "
            "cache_creation=%s cache_read=%s",
            response.stop_reason,
            usage.input_tokens,
            usage.output_tokens,
            getattr(usage, "cache_creation_input_tokens", None),
            getattr(usage, "cache_read_input_tokens", None),
        )

        if response.stop_reason == "end_turn":
            adapted = _extract_text(response.content)
            header = render_planning_context(
                current_goals,
                "Plan parameters (at adaptation)",
                datetime.date.fromisoformat(today),
            )
            full_adapted = f"{header}\n\n{adapted}" if header else adapted
            APP_DIR.mkdir(parents=True, exist_ok=True)
            PLAN_ADAPTED_PATH.write_text(full_adapted)
            return full_adapted

        if response.stop_reason == "tool_use":
            # Move the cache breakpoint forward instead of stacking one on every
            # historical message — keeps each request under the API's 4-block
            # cache_control cap regardless of how many tool round-trips this loop takes.
            last_content = messages[-1]["content"]
            if isinstance(last_content, list) and last_content:
                last_content[-1].pop("cache_control", None)

            messages.append({"role": "assistant", "content": response.content})
            tool_results = execute_tools(response.content, activity_client)
            if tool_results:
                tool_results[-1]["cache_control"] = {"type": "ephemeral"}
            messages.append({"role": "user", "content": tool_results})
            continue

        raise RuntimeError(
            f"Plan adaptation stopped unexpectedly (stop_reason={response.stop_reason!r}); "
            "no adapted plan was saved. This usually means the response was truncated — "
            "try again."
        )


def _extract_text(content: list) -> str:
    return "\n".join(block.text for block in content if hasattr(block, "text"))


def adapt_sessions(plan_text: str) -> list[dict]:
    goals = load_goals()
    # Week numbers and dates must stay anchored to the original plan's start,
    # not to the adaptation date.
    try:
        original_plan = PLAN_ORIGINAL_PATH.read_text()
    except OSError:
        original_plan = ""
    today = datetime.date.today()
    planning_date = plan_generated_on(original_plan) or today
    sessions = request_sessions(
        build_sessions_prompt(plan_text, goals, planning_date),
        "Adapted session list generation",
    )
    # Today and the past live on untouched in intervals.icu; only sessions from
    # tomorrow on are replaced.
    tomorrow = (today + datetime.timedelta(days=1)).isoformat()
    future = [s for s in sessions if s["date"] >= tomorrow]
    APP_DIR.mkdir(parents=True, exist_ok=True)
    save_sessions(SESSIONS_CURRENT_PATH, future, uploaded=False)
    return future
