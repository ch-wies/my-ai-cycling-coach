"""Planning review — one question round that reads recent activities and returns a history summary plus clarifying questions"""

import datetime
import logging
from dataclasses import dataclass, field
from typing import Any

from anthropic.types import ToolParam, ToolUseBlock

from src.constants import ACTIVITY_HISTORY_WEEKS, AI_MODEL
from src.data.intervals_api import IntervalsClient
from src.goals import render_planning_context
from .client import get_client
from .tools import TOOLS, execute_tools

logger = logging.getLogger(__name__)

MAX_QUESTIONS = 5
SUBMIT_TOOL_NAME = "submit_planning_review"

SUBMIT_REVIEW_TOOL: ToolParam = {
    "name": SUBMIT_TOOL_NAME,
    "description": (
        "Submit the planning review. Call this exactly once, after you have looked at the "
        "athlete's recent activities. This ends the review."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "history_summary": {
                "type": "string",
                "description": (
                    "Short summary (max ~150 words) of the athlete's recent training: volume, "
                    "intensity distribution, consistency, breaks, notable sessions, and what "
                    "it says about current form. Mention the time span covered."
                ),
            },
            "questions": {
                "type": "array",
                "maxItems": MAX_QUESTIONS,
                "description": (
                    f"At most {MAX_QUESTIONS} clarifying questions whose answers would change "
                    "the plan. May be empty."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"},
                        "rationale": {
                            "type": "string",
                            "description": "One sentence: why the answer matters for the plan.",
                        },
                    },
                    "required": ["question", "rationale"],
                },
            },
        },
        "required": ["history_summary", "questions"],
    },
}

_SYSTEM = (
    "You are an expert cycling coach preparing to write a training plan. Before the plan is "
    "written, you review the athlete's planning context and recent training, summarise the "
    "recent training, and ask the few clarifying questions that would most improve the plan."
)
_SYSTEM_BLOCKS: list[Any] = [
    {"type": "text", "text": _SYSTEM, "cache_control": {"type": "ephemeral"}}
]

_USER_PROMPT = """\
Today's date is {today}.

{context}

Please:
1. Use the tools to look at the athlete's recent activities (start with the last {weeks} weeks; \
drill into individual activities only where it helps you judge current form).
2. Write a short summary of the recent training.
3. Ask at most {max_questions} clarifying questions — only questions whose answers would change \
the plan and that the context above does not already answer. Do not ask about FTP test timing; \
the FTP test date is handled separately.
4. Submit both with the {tool} tool. Do not write a plan."""


_ADAPT_SECTION = """\

## Current training plan (in progress)

{plan_text}

## Session log

{session_log}

This plan is already running and is about to be adapted. Focus your questions on what has \
changed (schedule, holidays, travel, illness, motivation) and on why planned sessions were \
missed — not on things the plan or the context above already answer."""


@dataclass
class AdaptContext:
    plan_text: str
    session_log: str


@dataclass
class PlanningReview:
    history_summary: str
    questions: list[dict] = field(default_factory=list)


def _build_user_prompt(
    goals: dict, today: datetime.date, adapt: AdaptContext | None = None
) -> str:
    # A previous run's summary and answers are replaced by this run, so they
    # must not steer it.
    fresh = {
        k: v for k, v in goals.items() if k not in ("history_summary", "clarifications")
    }
    context = render_planning_context(fresh, "Athlete planning context", today)
    if adapt is not None:
        context = (context or "") + _ADAPT_SECTION.format(
            plan_text=adapt.plan_text.strip(),
            session_log=adapt.session_log.strip() or "(no sessions logged yet)",
        )
    return _USER_PROMPT.format(
        today=today.isoformat(),
        context=context or "(No planning context entered yet.)",
        weeks=ACTIVITY_HISTORY_WEEKS,
        max_questions=MAX_QUESTIONS,
        tool=SUBMIT_TOOL_NAME,
    )


def _parse_submission(tool_input: Any) -> PlanningReview:
    data = tool_input if isinstance(tool_input, dict) else {}
    questions = [
        {
            "question": str(q.get("question", "")).strip(),
            "rationale": str(q.get("rationale", "")).strip(),
        }
        for q in data.get("questions") or []
        if isinstance(q, dict) and str(q.get("question", "")).strip()
    ]
    if len(questions) > MAX_QUESTIONS:
        logger.warning(
            "planning review returned %d questions; keeping the first %d",
            len(questions),
            MAX_QUESTIONS,
        )
        questions = questions[:MAX_QUESTIONS]
    return PlanningReview(
        history_summary=str(data.get("history_summary", "")).strip(),
        questions=questions,
    )


def run_planning_review(
    goals: dict,
    activity_client: IntervalsClient,
    adapt: AdaptContext | None = None,
) -> PlanningReview:
    client = get_client()
    today = datetime.date.today()
    messages: list[Any] = [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": _build_user_prompt(goals, today, adapt),
                    "cache_control": {"type": "ephemeral"},
                }
            ],
        }
    ]

    while True:
        with client.messages.stream(
            model=AI_MODEL,
            max_tokens=8192,
            system=_SYSTEM_BLOCKS,
            tools=[*TOOLS, SUBMIT_REVIEW_TOOL],
            messages=messages,
        ) as stream:
            response = stream.get_final_message()

        usage = response.usage
        logger.info(
            "planning review turn stop_reason=%s input_tokens=%s output_tokens=%s "
            "cache_creation=%s cache_read=%s",
            response.stop_reason,
            usage.input_tokens,
            usage.output_tokens,
            getattr(usage, "cache_creation_input_tokens", None),
            getattr(usage, "cache_read_input_tokens", None),
        )

        if response.stop_reason == "tool_use":
            for block in response.content:
                if isinstance(block, ToolUseBlock) and block.name == SUBMIT_TOOL_NAME:
                    return _parse_submission(block.input)

            # Same moving cache breakpoint as adapt_plan(): stays under the
            # 4-block cache_control cap however many round-trips this takes.
            last_content = messages[-1]["content"]
            if isinstance(last_content, list) and last_content:
                last_content[-1].pop("cache_control", None)

            messages.append({"role": "assistant", "content": response.content})
            tool_results = execute_tools(response.content, activity_client)
            if tool_results:
                tool_results[-1]["cache_control"] = {"type": "ephemeral"}
            messages.append({"role": "user", "content": tool_results})
            continue

        if response.stop_reason == "end_turn":
            raise RuntimeError(
                "The planning review ended without submitting a summary and questions — "
                "try again."
            )

        raise RuntimeError(
            f"Planning review stopped unexpectedly (stop_reason={response.stop_reason!r}); "
            "this usually means the response was truncated — try again."
        )
