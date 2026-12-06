"""Tests for src/ai/planning_review.py — question-round loop with a fake client (no API calls)."""

import copy
import datetime
from unittest.mock import Mock, patch

import pytest
from anthropic.types import ToolUseBlock

from src.ai.planning_review import (
    MAX_QUESTIONS,
    SUBMIT_TOOL_NAME,
    PlanningReview,
    _build_user_prompt,
    run_planning_review,
)


class _FakeUsage:
    input_tokens = 100
    output_tokens = 50


class _FakeResponse:
    def __init__(self, stop_reason: str, content: list) -> None:
        self.stop_reason = stop_reason
        self.content = content
        self.usage = _FakeUsage()


class _FakeStream:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    def __enter__(self) -> "_FakeStream":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def get_final_message(self) -> _FakeResponse:
        return self._response


class _FakeMessages:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.stream_calls: list[dict] = []

    def stream(self, **kwargs: object) -> _FakeStream:
        self.stream_calls.append(copy.deepcopy(kwargs))
        return _FakeStream(self._responses.pop(0))


class _FakeClient:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self.messages = _FakeMessages(responses)


def _tool_use(name: str, tool_input: dict, block_id: str = "tu_1") -> ToolUseBlock:
    return ToolUseBlock(id=block_id, name=name, input=tool_input, type="tool_use")


def _submit(questions: list[dict], summary: str = "Three easy weeks.") -> _FakeResponse:
    return _FakeResponse(
        "tool_use",
        [
            _tool_use(
                SUBMIT_TOOL_NAME,
                {"history_summary": summary, "questions": questions},
                "tu_submit",
            )
        ],
    )


def _run(responses: list[_FakeResponse]) -> tuple[PlanningReview, _FakeClient, Mock]:
    client = _FakeClient(responses)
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
                _FakeResponse(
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
                _FakeResponse("tool_use", [_tool_use("list_recent_activities", {})]),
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
            _run([_FakeResponse("end_turn", [])])

    def test_unexpected_stop_reason_raises(self) -> None:
        with pytest.raises(RuntimeError, match="max_tokens"):
            _run([_FakeResponse("max_tokens", [])])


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
