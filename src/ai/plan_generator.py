"""Training plan generator — plan narrative and structured session list"""

import datetime
import logging
import re

from src.constants import (
    APP_DIR,
    PLAN_ORIGINAL_PATH,
    SESSIONS_ORIGINAL_PATH,
    SESSIONS_CURRENT_PATH,
    CALENDAR_SNAPSHOT_PATH,
    AI_MODEL,
    PLAN_ADAPTED_PATH,
)
from src.data.calendar import save_sessions
from src.goals import render_planning_context, require_plan_dates
from .client import get_client
from .session_list import build_sessions_prompt, request_sessions

logger = logging.getLogger(__name__)

# Sonnet 5.5 thinks by default and thinking counts toward max_tokens; a 19-week
# plan plus thinking overran 32,768 (story 0018 verification). Streaming keeps
# this far from any HTTP timeout, and unused headroom costs nothing.
PLAN_MAX_TOKENS = 64000

# A recent test makes a baseline test at plan start redundant; 6 weeks is the
# common retest interval (roughly one training block).
FTP_TEST_MAX_AGE_WEEKS = 6


def _extract_text_content(content: list) -> str:
    # The response's first block isn't always text — a model may emit a
    # ThinkingBlock (or other non-text block) ahead of it, so scan for text
    # blocks by attribute rather than assuming content[0].
    return "\n".join(block.text for block in content if hasattr(block, "text"))


def _raise_if_truncated(stop_reason: str | None, what: str) -> None:
    # A single-shot create() call has no equivalent to adapt_plan()'s
    # tool-use loop, where hitting max_tokens is caught via stop_reason —
    # here it's the only signal that the response was cut off mid-output
    # (e.g. missing an entire tail of weeks from a session list) rather than
    # genuinely finished.
    if stop_reason != "end_turn":
        raise RuntimeError(
            f"{what} stopped unexpectedly (stop_reason={stop_reason!r}); "
            "this usually means the response was truncated — try again."
        )


def clear_derived_plan_data() -> None:
    # The adapted plan and the old plan's calendar snapshot are meaningless once
    # a new plan replaces it; the next sync rebuilds the snapshot.
    for path in (PLAN_ADAPTED_PATH, CALENDAR_SNAPSHOT_PATH):
        path.unlink(missing_ok=True)


def generate_plan(goals: dict) -> str:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.date.today()

    client = get_client()
    # A non-streaming create() call refuses to run if max_tokens implies more
    # than ~10 minutes of generation time (anthropic SDK's built-in guard) —
    # stream() has no such ceiling, so it's required at this max_tokens size.
    with client.messages.stream(
        model=AI_MODEL,
        max_tokens=PLAN_MAX_TOKENS,
        system=(
            "You are an expert cycling coach. Create detailed, structured training plans "
            "that are realistic, evidence-based, and tailored to the athlete's goals and "
            "current fitness. Always include reasoning for your session choices."
        ),
        messages=[{"role": "user", "content": _build_plan_prompt(goals, today)}],
    ) as stream:
        message = stream.get_final_message()
    logger.info(
        "Plan generation stop_reason=%s input_tokens=%s output_tokens=%s",
        message.stop_reason,
        message.usage.input_tokens,
        message.usage.output_tokens,
    )
    _raise_if_truncated(message.stop_reason, "Plan generation")

    plan = _extract_text_content(message.content)
    full_plan = _build_plan_header(goals, today) + "\n\n" + plan
    PLAN_ORIGINAL_PATH.write_text(full_plan)
    return full_plan


def generate_sessions(plan_text: str, goals: dict) -> list[dict]:
    sessions = request_sessions(
        build_sessions_prompt(plan_text, goals, datetime.date.today()),
        "Session list generation",
    )
    # The original list is frozen for later comparison; the current list is
    # what gets uploaded (and re-uploaded by Sync until that succeeds).
    save_sessions(SESSIONS_ORIGINAL_PATH, sessions, uploaded=False)
    save_sessions(SESSIONS_CURRENT_PATH, sessions, uploaded=False)
    return sessions


# ------------------------------------------------------------------ #
# Prompt builders                                                      #
# ------------------------------------------------------------------ #


def _build_plan_header(goals: dict, today: datetime.date) -> str:
    context = render_planning_context(goals, "Plan parameters", today)
    generated = f"Generated on {today.isoformat()}."
    return f"{context}\n\n{generated}" if context else generated


_GENERATED_ON_RE = re.compile(r"^Generated on (\d{4}-\d{2}-\d{2})\.", re.MULTILINE)


def plan_generated_on(plan_text: str) -> datetime.date | None:
    match = _GENERATED_ON_RE.search(plan_text)
    return datetime.date.fromisoformat(match.group(1)) if match else None


def _build_plan_prompt(goals: dict, today: datetime.date) -> str:
    target_name, dates = require_plan_dates(goals, today)
    weeks = dates.weeks
    context = render_planning_context(goals, "Athlete planning context", today)

    return f"""Create a detailed cycling training plan in Markdown format.

## Planning frame
- Today's date: {today.isoformat()}
- Plan start: {dates.start.isoformat()} — never schedule anything for today or earlier
- Plan target: {target_name} on {dates.event.isoformat()} — a race or a goal date (see its description and the main goal); that is {weeks} weeks ({dates.days} days) from the plan start
- The plan must span exactly {weeks} weeks, starting on {dates.start.isoformat()} and finishing in the week of the plan target
- Season entries dated before the plan target are part of the plan: schedule them on their dates and plan the load around them according to their priority (A = key event, B = important, C = training race)
- Season entries after the plan target are context only — do not plan for them

{context}

The weekly availability table is binding: never schedule a session on a rest day or longer than that day's maximum duration. Treat the recent-training summary and the clarification answers as the athlete's current situation. Periods without training (holidays, travel, illness) and schedule changes mentioned in the background or the answers are binding: never schedule a session in a period the athlete can't train.

## Indoor and outdoor
Indoor or outdoor is decided per session, not per weekday:
- Before the date from which outdoor riding is realistic (or if none is set), plan every session indoors, and never longer than the longest indoor ride if one is given.
- From that date on, structured interval sessions are still written for the indoor trainer (precise power, no coasting). Long endurance rides are planned outdoors on days whose maximum duration allows them; they build the durability, bike handling and fuelling that long events need.
- A day's maximum duration sizes the work of the session as trainer time. A session planned indoors fits that maximum on the trainer; ridden outdoors, the same session keeps its main set and simply takes longer (getting to suitable terrain, coasting). Never reduce the work to make room for that extra time, and do not estimate how long it takes outdoors — that depends on where the athlete lives.
- A long ride planned outdoors fits the day's maximum as riding time.
- The athlete decides on the day (weather), so every session must also be rideable in the other setting; the session list will carry a short note for that.

## Required plan structure
1. **Overview**: Summarise the training approach and explain why it fits the available {weeks} weeks and the athlete's profile.
2. **Phase breakdown**: Divide the {weeks} weeks into phases (e.g. Base, Build, Peak, Taper) with exact calendar week ranges and the goal of each phase.
3. **Weekly structure**: For each phase, show a typical training week as a table with columns: Day | Session type | Setting (indoor/outdoor) | Duration | Intensity | Purpose.
4. **Key workouts**: Describe 2–3 signature workouts per phase with full instructions (warm-up, intervals, cool-down).
5. **Progression**: How training load increases week-to-week and the criteria for a recovery week.
6. **Metrics to track**: What the athlete should monitor to confirm the plan is working.
7. **FTP tests**: If the FTP test date is unknown or more than {FTP_TEST_MAX_AGE_WEEKS} weeks before the plan start, schedule an FTP test at the start of the plan to establish a baseline; otherwise the current FTP is fresh — do not test at the start, and schedule the first test at the first major phase transition. Retest after each major phase transition (e.g. end of Base, end of Build). Do not schedule a test within 2 weeks of the plan target.

Be specific and practical. All dates and week numbers must be consistent with the {weeks}-week window above."""
