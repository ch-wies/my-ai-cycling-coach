"""Tests for src/ai/plan_adaptor.py — pure helper functions plus adapt_plan() with a fake client."""

import copy
import datetime
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from anthropic.types import ToolUseBlock

from src.ai.plan_adaptor import (
    _build_log_section,
    _build_user_prompt,
    _extract_text,
    adapt_plan,
    adapt_sessions,
)
from src.data.intervals_api import IntervalsClient
from src.goals import load_goals


class _FakeTextBlock:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeOtherBlock:
    pass


class _FakeThinkingBlock:
    def __init__(self, thinking: str = "reasoning...") -> None:
        self.thinking = thinking


class _FakeUsage:
    def __init__(self, input_tokens: int = 100, output_tokens: int = 50) -> None:
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class _FakeResponse:
    def __init__(
        self, stop_reason: str, content: list, usage: _FakeUsage | None = None
    ) -> None:
        self.stop_reason = stop_reason
        self.content = content
        self.usage = usage or _FakeUsage()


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
    def __init__(
        self,
        response: _FakeResponse | None = None,
        responses: list[_FakeResponse] | None = None,
    ) -> None:
        self._response = response
        self._responses = list(responses) if responses is not None else None
        self.stream_calls: list[dict] = []

    def stream(self, **kwargs: object) -> _FakeStream:
        # Deep-copy so later in-place mutation of `messages` (moving the cache
        # breakpoint forward) doesn't retroactively change what earlier calls
        # appear to have been made with.
        self.stream_calls.append(copy.deepcopy(kwargs))
        resp = self._responses.pop(0) if self._responses is not None else self._response
        assert resp is not None
        return _FakeStream(resp)


class _FakeClient:
    def __init__(
        self,
        response: _FakeResponse | None = None,
        responses: list[_FakeResponse] | None = None,
    ) -> None:
        self.messages = _FakeMessages(response=response, responses=responses)


@pytest.fixture(autouse=True)
def _isolate_original_plan(tmp_path: Path) -> object:
    # adapt_sessions() reads the original plan for its start date; never touch
    # the real ~/.my-ai-cycling-coach copy. Tests that need one patch it again.
    with patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", tmp_path / "no_plan.md"):
        yield


@pytest.fixture
def activity_client(tmp_path: Path) -> IntervalsClient:
    with patch.object(IntervalsClient, "CONFIG_FILE", tmp_path / "missing.json"):
        return IntervalsClient(api_key="testkey", athlete_id="i12345")


class TestExtractText:
    def test_joins_text_from_all_text_blocks(self) -> None:
        blocks = [_FakeTextBlock("Hello"), _FakeTextBlock("World")]
        assert _extract_text(blocks) == "Hello\nWorld"

    def test_skips_blocks_without_text_attr(self) -> None:
        blocks = [_FakeOtherBlock(), _FakeTextBlock("only this")]
        assert _extract_text(blocks) == "only this"

    def test_empty_content_returns_empty_string(self) -> None:
        assert _extract_text([]) == ""

    def test_single_block_no_trailing_newline(self) -> None:
        blocks = [_FakeTextBlock("Just one")]
        assert _extract_text(blocks) == "Just one"


_TODAY = datetime.date(2026, 12, 6)


def _write_snapshot(path: Path, sessions: list[dict]) -> Path:
    path.write_text(
        json.dumps({"synced_at": "2026-12-06T08:00:00", "sessions": sessions})
    )
    return path


class TestBuildLogSection:
    def test_returns_empty_string_when_snapshot_missing(self, tmp_path: Path) -> None:
        with patch(
            "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
        ):
            assert _build_log_section(_TODAY) == ""

    def test_returns_empty_string_when_snapshot_malformed(self, tmp_path: Path) -> None:
        snapshot = tmp_path / "snap.json"
        snapshot.write_text("not valid json{")
        with patch("src.data.calendar.CALENDAR_SNAPSHOT_PATH", snapshot):
            assert _build_log_section(_TODAY) == ""

    def test_statuses_and_paired_activity(self, tmp_path: Path) -> None:
        snapshot = _write_snapshot(
            tmp_path / "snap.json",
            [
                {
                    "date": "2026-12-01",
                    "name": "Threshold",
                    "activity_id": "i1",
                    "activity_date": "2026-12-02",
                },
                {"date": "2026-12-03", "name": "Endurance", "activity_id": None},
                {"date": "2026-12-06", "name": "Recovery", "activity_id": None},
                {"date": "2026-12-09", "name": "Future", "activity_id": None},
            ],
        )
        with patch("src.data.calendar.CALENDAR_SNAPSHOT_PATH", snapshot):
            result = _build_log_section(_TODAY)
        assert "synced 2026-12-06T08:00:00" in result
        assert (
            "2026-12-01 Threshold: completed — paired activity i1 on 2026-12-02"
            in result
        )
        assert "2026-12-03 Endurance: missed" in result
        assert "2026-12-06 Recovery: today" in result
        assert "Future" not in result

    def test_only_future_sessions_gives_empty_section(self, tmp_path: Path) -> None:
        snapshot = _write_snapshot(
            tmp_path / "snap.json", [{"date": "2026-12-09", "name": "Future"}]
        )
        with patch("src.data.calendar.CALENDAR_SNAPSHOT_PATH", snapshot):
            assert _build_log_section(_TODAY) == ""


class TestBuildUserPrompt:
    _ORIGINAL_PLAN_WITH_STALE_FTP = (
        "## Plan parameters\n\n| Parameter | Value |\n|-----------|-------|\n"
        "| FTP | 325 W |\n\n---\n\nWeek 1: Base training..."
    )

    def test_live_goals_reach_prompt_alongside_stale_original(
        self, tmp_path: Path
    ) -> None:
        goals_file = tmp_path / "goals.json"
        goals_file.write_text(json.dumps({"current_ftp_watts": 343}))
        with (
            patch("src.goals.GOALS_PATH", goals_file),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
        ):
            goals = load_goals()
            prompt = _build_user_prompt(
                original_plan=self._ORIGINAL_PLAN_WITH_STALE_FTP,
                today="2026-08-15",
                goals=goals,
            )
        assert "325 W" in prompt  # historical value from the original plan retained
        assert "343 W" in prompt  # live value reaches the model text
        assert "Current planning context (live)" in prompt

    def test_authoritative_wording_present_when_profile_included(
        self, tmp_path: Path
    ) -> None:
        with patch(
            "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
        ):
            prompt = _build_user_prompt(
                original_plan="plan text",
                today="2026-08-15",
                goals={"main_goal": "Race"},
            )
        assert "authoritative" in prompt

    def test_empty_goals_omit_profile_section(self, tmp_path: Path) -> None:
        # The section itself (the rendered table) is omitted; the surrounding
        # conditional instruction ("if a section appears above...") still stands
        # since it's static prompt text, not part of render_planning_context's output.
        with patch(
            "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
        ):
            prompt = _build_user_prompt(
                original_plan="plan text", today="2026-08-15", goals={}
            )
        assert "## Current planning context (live)" not in prompt

    def test_today_and_original_plan_included(self, tmp_path: Path) -> None:
        with patch(
            "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
        ):
            prompt = _build_user_prompt(
                original_plan="my special plan text",
                today="2026-08-15",
                goals={},
            )
        assert "2026-08-15" in prompt
        assert "my special plan text" in prompt


_WINDOW_GOALS = {
    "current_ftp_watts": 343,
    "availability": {"tue": {"rest": False, "max_minutes": 90, "location": "indoor"}},
    "events": [
        {"name": "Brevet 600", "date": "2027-03-07", "priority": "A", "target": True}
    ],
    "history_summary": {"text": "Easy base weeks.", "created_on": "2026-12-01"},
    "clarifications": [{"question": "Trainer?", "rationale": "r", "answer": "Yes"}],
}


class TestBuildUserPromptPlanningContext:
    def test_window_fields_reach_prompt(self, tmp_path: Path) -> None:
        with patch(
            "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
        ):
            prompt = _build_user_prompt(
                original_plan="plan text", today="2026-12-06", goals=_WINDOW_GOALS
            )
        assert "| Tuesday | max 90 min, indoor |" in prompt
        assert "Brevet 600 (plan target)" in prompt
        assert "Easy base weeks." in prompt
        assert "**A:** Yes" in prompt


class TestAdaptSessionsPlanStart:
    def test_sessions_prompt_anchored_to_original_generation_date(
        self, tmp_path: Path
    ) -> None:
        goals_path = tmp_path / "goals.json"
        goals_path.write_text(json.dumps(_WINDOW_GOALS))
        plan_original = tmp_path / "plan_original.md"
        plan_original.write_text(
            "## Plan parameters\n\nGenerated on 2026-11-29.\n\nbody"
        )
        client = _FakeClient(
            response=_submit_sessions_response([_session("2999-01-01")])
        )
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", plan_original),
            patch(
                "src.ai.plan_adaptor.SESSIONS_CURRENT_PATH", tmp_path / "current.json"
            ),
            patch("src.ai.plan_adaptor.APP_DIR", tmp_path),
            patch("src.goals.GOALS_PATH", goals_path),
            patch("src.ai.session_list.get_client", return_value=client),
        ):
            adapt_sessions("adapted plan text")
        call = client.messages.stream_calls[0]
        prompt = call["messages"][0]["content"]
        assert "Plan start date: 2026-11-30" in prompt
        assert "Plan target date: 2027-03-07" in prompt
        assert call["tool_choice"] == {"type": "tool", "name": "submit_sessions"}


class TestAdaptPlanWritesAdaptedFile:
    def _run(self, tmp_path: Path, goals_path: Path) -> tuple[str, Path]:
        original = tmp_path / "plan_original.md"
        original.write_text("Original plan text")
        adapted_path = tmp_path / "plan_adapted.md"

        response = _FakeResponse("end_turn", [_FakeTextBlock("Adapted plan body")])
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", adapted_path),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.ai.plan_adaptor.APP_DIR", tmp_path),
            patch("src.goals.GOALS_PATH", goals_path),
            patch("src.ai.plan_adaptor.get_client", return_value=_FakeClient(response)),
        ):
            result = adapt_plan(Mock())
        return result, adapted_path

    def test_prepends_header_when_goals_present(self, tmp_path: Path) -> None:
        goals_path = tmp_path / "goals.json"
        goals_path.write_text(json.dumps({"current_ftp_watts": 343}))
        result, adapted_path = self._run(tmp_path, goals_path)
        assert result.startswith("## Plan parameters (at adaptation)")
        assert "343 W" in result
        assert adapted_path.read_text() == result

    def test_no_header_when_goals_missing(self, tmp_path: Path) -> None:
        result, adapted_path = self._run(tmp_path, tmp_path / "missing.json")
        assert result == "Adapted plan body"
        assert "Plan parameters (at adaptation)" not in result
        assert adapted_path.read_text() == result


class TestAdaptPlanTruncatedResponse:
    def test_raises_when_stop_reason_is_not_end_turn_or_tool_use(
        self, tmp_path: Path, activity_client: IntervalsClient
    ) -> None:
        original = tmp_path / "plan_original.md"
        original.write_text("# Original Plan")
        adapted_path = tmp_path / "plan_adapted.md"
        response = _FakeResponse("max_tokens", [_FakeTextBlock("partial plan")])
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", adapted_path),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.goals.GOALS_PATH", tmp_path / "missing.json"),
            patch("src.ai.plan_adaptor.get_client", return_value=_FakeClient(response)),
        ):
            with pytest.raises(RuntimeError):
                adapt_plan(activity_client)
        assert not adapted_path.exists()

    def test_exception_message_includes_stop_reason(
        self, tmp_path: Path, activity_client: IntervalsClient
    ) -> None:
        original = tmp_path / "plan_original.md"
        original.write_text("# Original Plan")
        response = _FakeResponse("max_tokens", [_FakeTextBlock("partial plan")])
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch(
                "src.ai.plan_adaptor.PLAN_ADAPTED_PATH", tmp_path / "plan_adapted.md"
            ),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.goals.GOALS_PATH", tmp_path / "missing.json"),
            patch("src.ai.plan_adaptor.get_client", return_value=_FakeClient(response)),
        ):
            with pytest.raises(RuntimeError, match="max_tokens") as exc_info:
                adapt_plan(activity_client)
        assert "max_tokens" in str(exc_info.value)

    def test_does_not_overwrite_existing_adapted_plan(
        self, tmp_path: Path, activity_client: IntervalsClient
    ) -> None:
        original = tmp_path / "plan_original.md"
        original.write_text("# Original Plan")
        adapted_path = tmp_path / "plan_adapted.md"
        adapted_path.write_text("PREVIOUS ADAPTED PLAN")
        response = _FakeResponse("max_tokens", [_FakeTextBlock("partial plan")])
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", adapted_path),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.goals.GOALS_PATH", tmp_path / "missing.json"),
            patch("src.ai.plan_adaptor.get_client", return_value=_FakeClient(response)),
        ):
            with pytest.raises(RuntimeError):
                adapt_plan(activity_client)
        assert adapted_path.read_text() == "PREVIOUS ADAPTED PLAN"


class _FakeToolUseBlock:
    def __init__(self, tool_use_id: str = "tool1") -> None:
        self.type = "tool_use"
        self.id = tool_use_id
        self.name = "list_recent_activities"
        self.input: dict = {}


def _submit_sessions_response(
    sessions: list[dict], stop_reason: str = "tool_use"
) -> _FakeResponse:
    return _FakeResponse(
        stop_reason,
        [
            ToolUseBlock(
                id="tu_sessions",
                name="submit_sessions",
                input={"sessions": sessions},
                type="tool_use",
            )
        ],
    )


def _session(date: str, name: str = "Endurance") -> dict:
    return {
        "date": date,
        "week": 1,
        "phase": "Base",
        "name": name,
        "duration_min": 60,
        "purpose": "Aerobic base.",
        "workout": "Main Set\n- 60m 65%",
    }


class TestAdaptSessions:
    def _run(self, tmp_path: Path, response: _FakeResponse) -> tuple[list[dict], Path]:
        current_path = tmp_path / "sessions_current.json"
        goals_path = tmp_path / "goals.json"
        goals_path.write_text(
            json.dumps(
                {"events": [{"name": "Far", "date": "2099-01-01", "target": True}]}
            )
        )
        with (
            patch("src.ai.plan_adaptor.SESSIONS_CURRENT_PATH", current_path),
            patch("src.ai.plan_adaptor.APP_DIR", tmp_path),
            patch("src.goals.GOALS_PATH", goals_path),
            patch(
                "src.ai.session_list.get_client",
                return_value=_FakeClient(response=response),
            ),
        ):
            result = adapt_sessions("adapted plan text")
        return result, current_path

    def test_keeps_only_sessions_from_tomorrow_and_marks_upload_pending(
        self, tmp_path: Path
    ) -> None:
        today = datetime.date.today()
        past = (today - datetime.timedelta(days=3)).isoformat()
        future = (today + datetime.timedelta(days=2)).isoformat()
        response = _submit_sessions_response(
            [
                _session(past, "Past"),
                _session(today.isoformat(), "Today"),
                _session(future, "Future"),
            ]
        )
        result, current_path = self._run(tmp_path, response)
        # Plans start the day after planning: today's session is history too.
        assert [s["name"] for s in result] == ["Future"]
        stored = json.loads(current_path.read_text())
        assert stored["uploaded"] is False
        assert [s["name"] for s in stored["sessions"]] == ["Future"]

    def test_raises_when_response_truncated(self, tmp_path: Path) -> None:
        # Regression (story 0010): a real run hit max_tokens partway through a
        # multi-week session list; that must fail loudly, not ship a partial list.
        response = _submit_sessions_response([_session("2999-01-01")], "max_tokens")
        with pytest.raises(RuntimeError, match="max_tokens"):
            self._run(tmp_path, response)
        assert not (tmp_path / "sessions_current.json").exists()


class TestAdaptPlanCaching:
    def _run_two_turns(self, tmp_path: Path) -> _FakeMessages:
        original = tmp_path / "plan_original.md"
        original.write_text("Original plan text")
        tool_use_response = _FakeResponse("tool_use", [_FakeToolUseBlock()])
        end_turn_response = _FakeResponse(
            "end_turn", [_FakeTextBlock("Adapted plan body")]
        )
        client = _FakeClient(responses=[tool_use_response, end_turn_response])
        tool_result = [{"type": "tool_result", "tool_use_id": "tool1", "content": "ok"}]
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch(
                "src.ai.plan_adaptor.PLAN_ADAPTED_PATH", tmp_path / "plan_adapted.md"
            ),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.ai.plan_adaptor.APP_DIR", tmp_path),
            patch("src.goals.GOALS_PATH", tmp_path / "missing.json"),
            patch("src.ai.plan_adaptor.get_client", return_value=client),
            patch("src.ai.plan_adaptor.execute_tools", return_value=tool_result),
        ):
            adapt_plan(Mock())
        return client.messages

    def test_system_prompt_carries_cache_control(self, tmp_path: Path) -> None:
        messages = self._run_two_turns(tmp_path)
        system = messages.stream_calls[0]["system"]
        assert system[-1]["cache_control"] == {"type": "ephemeral"}

    def test_breakpoint_moves_forward_across_turns(self, tmp_path: Path) -> None:
        messages = self._run_two_turns(tmp_path)
        first_call_messages = messages.stream_calls[0]["messages"]
        second_call_messages = messages.stream_calls[1]["messages"]

        assert first_call_messages[-1]["content"][-1]["cache_control"] == {
            "type": "ephemeral"
        }
        # The initial user message's breakpoint has been stripped by turn 2,
        # and the newly-appended tool-result message carries it instead.
        assert "cache_control" not in second_call_messages[0]["content"][-1]
        assert second_call_messages[-1]["content"][-1]["cache_control"] == {
            "type": "ephemeral"
        }
