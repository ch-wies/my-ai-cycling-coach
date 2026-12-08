"""Tests for src/ai/session_list.py — sessions prompt, schema validation and the forced submit_sessions call (no API calls)."""

import datetime
from typing import Any
from unittest.mock import patch

import pytest
from anthropic.types import ToolUseBlock

from tests.fake_anthropic import FakeClient, FakeResponse
from src.ai.session_list import (
    SESSIONS_MAX_TOKENS,
    SUBMIT_SESSIONS_TOOL,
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
        "setting": "indoor",
        "alternative": "Outdoors: same intervals on a steady flat road.",
    }
    session.update(overrides)
    return session


def _submit(sessions: Any, stop_reason: str = "tool_use") -> FakeResponse:
    return FakeResponse(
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


def _request(response: FakeResponse) -> tuple[list[dict], FakeClient]:
    client = FakeClient(response)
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


class TestSessionSchema:
    def test_setting_and_alternative_in_strict_schema(self) -> None:
        schema: Any = SUBMIT_SESSIONS_TOOL["input_schema"]
        item = schema["properties"]["sessions"]["items"]
        assert item["properties"]["setting"]["enum"] == ["indoor", "outdoor"]
        assert item["properties"]["alternative"]["type"] == "string"
        assert {"setting", "alternative"} <= set(item["required"])

    def test_prompt_explains_setting_and_alternative(self) -> None:
        prompt = build_sessions_prompt("plan", GOALS, TODAY)
        assert "- setting: take it from the plan" in prompt
        assert "- alternative:" in prompt
        assert 'never lines starting with "-"' in prompt
        assert "with the same main set" in prompt
        assert "give no time estimate and never reduce the work" in prompt
        assert "extra time for coasting" not in prompt
        assert "indoor fallback" in prompt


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

    def test_invalid_setting_raises(self) -> None:
        with pytest.raises(ValueError, match="setting"):
            validate_sessions([_session(setting="garage")])

    def test_empty_alternative_allowed(self) -> None:
        assert validate_sessions([_session(alternative="")])[0]["alternative"] == ""

    def test_outdoor_setting_accepted(self) -> None:
        assert validate_sessions([_session(setting="outdoor")])[0]["setting"] == (
            "outdoor"
        )

    def test_non_list_raises(self) -> None:
        with pytest.raises(ValueError):
            validate_sessions(None)


class TestRequestSessions:
    def test_tool_call_parsed(self) -> None:
        sessions, _ = _request(_submit([_session()]))
        assert sessions == [_session()]

    def test_output_cap_is_model_maximum(self) -> None:
        # Regression (story 0018 verification): the list grows with the plan
        # length; a 19-week plan needs more than the old 32,768 tokens.
        _, client = _request(_submit([_session()]))
        assert SESSIONS_MAX_TOKENS == 128000
        assert client.messages.stream_calls[0]["max_tokens"] == SESSIONS_MAX_TOKENS

    def test_date_format_enforced_by_schema(self) -> None:
        # Regression (story 0017 verification): a session came back with
        # date "2further"; strict mode only enforces what the schema states.
        schema: Any = SUBMIT_SESSIONS_TOOL["input_schema"]
        item = schema["properties"]["sessions"]["items"]
        assert item["properties"]["date"]["format"] == "date"

    def test_tool_not_forced_and_strict(self) -> None:
        # Sonnet 5.5 rejects a forced tool_choice (story 0019); the shared
        # fake enforces that, this pins the request shape on top.
        _, client = _request(_submit([_session()]))
        call = client.messages.stream_calls[0]
        assert call.get("tool_choice", {"type": "auto"}) == {"type": "auto"}
        (tool,) = call["tools"]
        assert tool["name"] == SUBMIT_SESSIONS_TOOL_NAME
        assert tool["strict"] is True
        schema = tool["input_schema"]
        assert schema["additionalProperties"] is False
        assert (
            schema["properties"]["sessions"]["items"]["additionalProperties"] is False
        )

    def test_prompt_tells_model_to_use_the_tool(self) -> None:
        _, client = _request(_submit([_session()]))
        system = client.messages.stream_calls[0]["system"]
        assert f"exactly one {SUBMIT_SESSIONS_TOOL_NAME} tool call" in system
        assert "do not answer in text" in system

    def test_text_only_answer_raises_did_not_call(self) -> None:
        response = FakeResponse("end_turn", [])
        with pytest.raises(RuntimeError, match="did not call submit_sessions"):
            _request(response)

    def test_tool_use_without_submit_raises_did_not_call(self) -> None:
        response = FakeResponse("tool_use", [])
        with pytest.raises(RuntimeError, match="did not call submit_sessions"):
            _request(response)

    def test_truncation_raises(self) -> None:
        with pytest.raises(RuntimeError, match="max_tokens"):
            _request(_submit([_session()], stop_reason="max_tokens"))

    def test_schema_violation_raises(self) -> None:
        with pytest.raises(ValueError):
            _request(_submit([_session(duration_min=-5)]))
