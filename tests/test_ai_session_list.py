"""Tests for src/ai/session_list.py — sessions prompt, schema validation and the forced submit_sessions call (no API calls)."""

import copy
import datetime
from typing import Any
from unittest.mock import patch

import pytest
from anthropic.types import ToolUseBlock

from src.ai.session_list import (
    SUBMIT_SESSIONS_TOOL_NAME,
    build_sessions_prompt,
    request_sessions,
    validate_sessions,
)

TODAY = datetime.date(2026, 12, 6)
GOALS = {
    "events": [
        {"name": "Brevet 600", "date": "2027-03-07", "priority": "A", "target": True}
    ]
}


def _session(**overrides: Any) -> dict:
    session = {
        "date": "2026-12-08",
        "week": 1,
        "phase": "Base",
        "name": "Endurance",
        "duration_min": 60,
        "purpose": "Aerobic base.",
        "workout": "Main Set\n- 60m 65%",
    }
    session.update(overrides)
    return session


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
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response
        self.stream_calls: list[dict] = []

    def stream(self, **kwargs: object) -> _FakeStream:
        self.stream_calls.append(copy.deepcopy(kwargs))
        return _FakeStream(self._response)


class _FakeClient:
    def __init__(self, response: _FakeResponse) -> None:
        self.messages = _FakeMessages(response)


def _submit(sessions: Any, stop_reason: str = "tool_use") -> _FakeResponse:
    return _FakeResponse(
        stop_reason,
        [
            ToolUseBlock(
                id="tu_1",
                name=SUBMIT_SESSIONS_TOOL_NAME,
                input={"sessions": sessions},
                type="tool_use",
            )
        ],
    )


def _request(response: _FakeResponse) -> tuple[list[dict], _FakeClient]:
    client = _FakeClient(response)
    with patch("src.ai.session_list.get_client", return_value=client):
        return request_sessions("prompt", "Session list generation"), client


class TestBuildSessionsPrompt:
    PLAN = "Week 1: Base training..."

    def test_contains_plan_text(self) -> None:
        assert self.PLAN in build_sessions_prompt(self.PLAN, GOALS, TODAY)

    def test_contains_planning_context(self) -> None:
        prompt = build_sessions_prompt(self.PLAN, GOALS, TODAY)
        # Plans start the day after planning.
        assert "Plan start date: 2026-12-07" in prompt
        assert "no session before that date" in prompt
        assert "Plan target date: 2027-03-07" in prompt
        assert "Total weeks: 12" in prompt

    def test_plan_start_drives_week_count(self) -> None:
        # Adaptation passes the original generation date, not today.
        prompt = build_sessions_prompt(self.PLAN, GOALS, datetime.date(2026, 11, 29))
        assert "Plan start date: 2026-11-30" in prompt
        assert "Total weeks: 13" in prompt

    def test_raises_without_target(self) -> None:
        with pytest.raises(ValueError, match="plan target"):
            build_sessions_prompt(self.PLAN, {}, TODAY)

    def test_teaches_workout_syntax(self) -> None:
        prompt = build_sessions_prompt(self.PLAN, GOALS, TODAY)
        assert "% of FTP" in prompt
        assert "- 10m ramp 50-65%" in prompt
        assert "3x" in prompt
        assert "rpm" in prompt
        assert "Warmup" in prompt and "Main Set" in prompt and "Cooldown" in prompt
        assert SUBMIT_SESSIONS_TOOL_NAME in prompt


class TestValidateSessions:
    def test_valid_sessions_sorted_by_date(self) -> None:
        result = validate_sessions(
            [_session(date="2026-12-10"), _session(date="2026-12-08")]
        )
        assert [s["date"] for s in result] == ["2026-12-08", "2026-12-10"]

    def test_strips_strings(self) -> None:
        assert validate_sessions([_session(name="  Endurance  ")])[0]["name"] == (
            "Endurance"
        )

    @pytest.mark.parametrize(
        "overrides",
        [
            {"date": "08.12.2026"},
            {"week": "1"},
            {"week": True},
            {"duration_min": 0},
            {"duration_min": 60.5},
            {"workout": None},
            {"purpose": 3},
        ],
    )
    def test_schema_violations_raise(self, overrides: dict) -> None:
        with pytest.raises(ValueError):
            validate_sessions([_session(**overrides)])

    def test_missing_field_raises(self) -> None:
        session = _session()
        del session["phase"]
        with pytest.raises(ValueError, match="phase"):
            validate_sessions([session])

    def test_non_list_raises(self) -> None:
        with pytest.raises(ValueError):
            validate_sessions(None)


class TestRequestSessions:
    def test_forced_tool_call_parsed(self) -> None:
        sessions, client = _request(_submit([_session()]))
        assert sessions == [_session()]
        call = client.messages.stream_calls[0]
        assert call["tool_choice"] == {
            "type": "tool",
            "name": SUBMIT_SESSIONS_TOOL_NAME,
        }
        assert [t["name"] for t in call["tools"]] == [SUBMIT_SESSIONS_TOOL_NAME]

    def test_truncation_raises(self) -> None:
        with pytest.raises(RuntimeError, match="max_tokens"):
            _request(_submit([_session()], stop_reason="max_tokens"))

    def test_schema_violation_raises(self) -> None:
        with pytest.raises(ValueError):
            _request(_submit([_session(duration_min=-5)]))

    def test_missing_tool_call_raises(self) -> None:
        with pytest.raises(RuntimeError, match="did not call"):
            _request(_FakeResponse("tool_use", []))
