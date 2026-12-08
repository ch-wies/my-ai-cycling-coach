"""Tests for src/ai/planning_review.py — question-round loop with a fake client (no API calls)."""

import datetime
from unittest.mock import Mock, patch

import pytest
from anthropic.types import ToolUseBlock

from tests.fake_anthropic import FakeClient, FakeResponse
from src.ai.planning_review import (
    MAX_QUESTIONS,
    AdaptContext,
    SUBMIT_TOOL_NAME,
    PlanningReview,
    _build_user_prompt,
    run_planning_review,
)


def _tool_use(name: str, tool_input: dict, block_id: str = "tu_1") -> ToolUseBlock:
    return ToolUseBlock(id=block_id, name=name, input=tool_input, type="tool_use")


def _submit(questions: list[dict], summary: str = "Three easy weeks.") -> FakeResponse:
    return FakeResponse(
        "tool_use",
        [
            _tool_use(
                SUBMIT_TOOL_NAME,
                {"history_summary": summary, "questions": questions},
                "tu_submit",
            )
        ],
    )


def _run(responses: list[FakeResponse]) -> tuple[PlanningReview, FakeClient, Mock]:
    client = FakeClient(responses=responses)
    execute = Mock(
        return_value=[
            {"type": "tool_result", "tool_use_id": "tu_1", "content": "activities"}
        ]
    )
    with (
        patch("src.ai.planning_review.get_client", return_value=client),
        patch("src.ai.planning_review.execute_tools", execute),
    ):
        review = run_planning_review({"current_ftp_watts": 265}, Mock())
    return review, client, execute


class TestRunPlanningReview:
    def test_executes_activity_tools_then_returns_submission(self) -> None:
        review, client, execute = _run(
            [
                FakeResponse(
                    "tool_use", [_tool_use("list_recent_activities", {"weeks": 8})]
                ),
                _submit([{"question": "Any injuries?", "rationale": "Load."}]),
            ]
        )
        assert execute.call_count == 1
        assert len(client.messages.stream_calls) == 2
        assert review.history_summary == "Three easy weeks."
        assert review.questions == [{"question": "Any injuries?", "rationale": "Load."}]

    def test_offers_activity_tools_plus_submit_tool(self) -> None:
        _, client, _ = _run([_submit([])])
        names = [t["name"] for t in client.messages.stream_calls[0]["tools"]]
        assert SUBMIT_TOOL_NAME in names
        assert "list_recent_activities" in names

    def test_tool_results_appended_with_moving_cache_breakpoint(self) -> None:
        _, client, _ = _run(
            [
                FakeResponse("tool_use", [_tool_use("list_recent_activities", {})]),
                _submit([]),
            ]
        )
        messages = client.messages.stream_calls[1]["messages"]
        assert "cache_control" not in messages[0]["content"][-1]
        assert messages[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}

    def test_more_than_max_questions_truncated(self) -> None:
        questions = [
            {"question": f"Q{i}?", "rationale": "r"} for i in range(MAX_QUESTIONS + 2)
        ]
        review, _, _ = _run([_submit(questions)])
        assert len(review.questions) == MAX_QUESTIONS
        assert review.questions[0]["question"] == "Q0?"

    def test_empty_questions_dropped(self) -> None:
        review, _, _ = _run(
            [_submit([{"question": "  ", "rationale": "r"}, {"question": "Real?"}])]
        )
        assert review.questions == [{"question": "Real?", "rationale": ""}]

    def test_end_turn_without_submission_raises(self) -> None:
        with pytest.raises(RuntimeError, match="without submitting"):
            _run([FakeResponse("end_turn", [])])

    def test_unexpected_stop_reason_raises(self) -> None:
        with pytest.raises(RuntimeError, match="max_tokens"):
            _run([FakeResponse("max_tokens", [])])


class TestBuildUserPrompt:
    def test_previous_summary_and_answers_excluded(self) -> None:
        goals = {
            "current_ftp_watts": 265,
            "history_summary": {"text": "OLD SUMMARY", "created_on": "2026-10-01"},
            "clarifications": [
                {"question": "OLD QUESTION", "rationale": "r", "answer": "x"}
            ],
        }
        prompt = _build_user_prompt(goals, datetime.date(2026, 12, 6))
        assert "265 W" in prompt
        assert "OLD SUMMARY" not in prompt
        assert "OLD QUESTION" not in prompt

    def test_tells_model_not_to_ask_about_ftp_test(self) -> None:
        prompt = _build_user_prompt({}, datetime.date(2026, 12, 6))
        assert "Do not ask about FTP test timing" in prompt
        assert f"at most {MAX_QUESTIONS}" in prompt


class TestAdaptPrompt:
    _TODAY = datetime.date(2026, 12, 8)
    _ADAPT = AdaptContext(
        plan_text="## Week 3\n- Tue sweet spot", session_log="- 2026-12-02 Z2: missed"
    )

    def test_adapt_prompt_contains_plan_log_and_instructions(self) -> None:
        prompt = _build_user_prompt({}, self._TODAY, self._ADAPT)
        assert "## Current training plan (in progress)" in prompt
        assert "- Tue sweet spot" in prompt
        assert "- 2026-12-02 Z2: missed" in prompt
        assert "already running" in prompt
        assert "why planned sessions were" in prompt
        assert "Do not ask about FTP test timing" in prompt

    def test_empty_session_log_is_named(self) -> None:
        prompt = _build_user_prompt(
            {}, self._TODAY, AdaptContext(plan_text="plan", session_log="")
        )
        assert "(no sessions logged yet)" in prompt

    def test_plan_mode_prompt_unchanged(self) -> None:
        goals = {"main_goal": "Brevet"}
        plain = _build_user_prompt(goals, self._TODAY)
        assert plain == _build_user_prompt(goals, self._TODAY, None)
        assert "Current training plan" not in plain

    def test_run_planning_review_sends_adapt_context(self) -> None:
        client = FakeClient(responses=[_submit([])])
        with patch("src.ai.planning_review.get_client", return_value=client):
            run_planning_review({}, Mock(), self._ADAPT)
        text = client.messages.stream_calls[0]["messages"][0]["content"][0]["text"]
        assert "- Tue sweet spot" in text
