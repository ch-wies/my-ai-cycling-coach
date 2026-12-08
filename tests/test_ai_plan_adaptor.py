"""Tests for src/ai/plan_adaptor.py — pure helper functions plus adapt_plan() with a fake client."""

import datetime
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from anthropic.types import ToolUseBlock

from src.ai.plan_adaptor import (
    ADAPT_MAX_TOKENS,
    build_session_log,
    _build_user_prompt,
    _extract_text,
    adapt_plan,
    adapt_sessions,
    current_plan_text,
)
from src.data.intervals_api import IntervalsClient
from src.goals import load_goals
from tests.fake_anthropic import FakeClient, FakeMessages, FakeResponse


class _FakeTextBlock:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeOtherBlock:
    pass


class _FakeThinkingBlock:
    def __init__(self, thinking: str = "reasoning...") -> None:
        self.thinking = thinking


@pytest.fixture(autouse=True)
def _isolate_plans(tmp_path: Path) -> object:
    # adapt_sessions() reads the original plan for its start date and
    # current_plan_text() prefers the adapted plan; never touch the real
    # ~/.my-ai-cycling-coach copies. Tests that need one patch it again.
    with (
        patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", tmp_path / "no_plan.md"),
        patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", tmp_path / "no_adapted.md"),
    ):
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


class TestBuildSessionLog:
    def test_returns_empty_string_when_snapshot_missing(self, tmp_path: Path) -> None:
        with patch(
            "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
        ):
            assert build_session_log(_TODAY) == ""

    def test_returns_empty_string_when_snapshot_malformed(self, tmp_path: Path) -> None:
        snapshot = tmp_path / "snap.json"
        snapshot.write_text("not valid json{")
        with patch("src.data.calendar.CALENDAR_SNAPSHOT_PATH", snapshot):
            assert build_session_log(_TODAY) == ""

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
            result = build_session_log(_TODAY)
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
            assert build_session_log(_TODAY) == ""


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
                plan_text=self._ORIGINAL_PLAN_WITH_STALE_FTP,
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
                plan_text="plan text",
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
                plan_text="plan text", today="2026-08-15", goals={}
            )
        assert "## Current planning context (live)" not in prompt

    def test_today_and_original_plan_included(self, tmp_path: Path) -> None:
        with patch(
            "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
        ):
            prompt = _build_user_prompt(
                plan_text="my special plan text",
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
                plan_text="plan text", today="2026-12-06", goals=_WINDOW_GOALS
            )
        assert "| Tuesday | max 90 min |" in prompt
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
        client = FakeClient(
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
        assert "tool_choice" not in call


class TestAdaptPlanWritesAdaptedFile:
    def _run(self, tmp_path: Path, goals_path: Path) -> tuple[str, Path]:
        original = tmp_path / "plan_original.md"
        original.write_text("Original plan text")
        adapted_path = tmp_path / "plan_adapted.md"

        response = FakeResponse("end_turn", [_FakeTextBlock("Adapted plan body")])
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", adapted_path),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.ai.plan_adaptor.APP_DIR", tmp_path),
            patch("src.goals.GOALS_PATH", goals_path),
            patch("src.ai.plan_adaptor.get_client", return_value=FakeClient(response)),
        ):
            result = adapt_plan(Mock())
        return result, adapted_path

    def test_output_cap(self, tmp_path: Path) -> None:
        # Regression (story 0018 verification): thinking counts toward the cap.
        goals_path = tmp_path / "goals.json"
        goals_path.write_text("{}")
        original = tmp_path / "plan_original.md"
        original.write_text("Original plan")
        client = FakeClient(
            FakeResponse("end_turn", [_FakeTextBlock("Adapted plan body")])
        )
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", tmp_path / "adapted.md"),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.ai.plan_adaptor.APP_DIR", tmp_path),
            patch("src.goals.GOALS_PATH", goals_path),
            patch("src.ai.plan_adaptor.get_client", return_value=client),
        ):
            adapt_plan(Mock())
        assert ADAPT_MAX_TOKENS == 64000
        assert client.messages.stream_calls[0]["max_tokens"] == ADAPT_MAX_TOKENS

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
        response = FakeResponse("max_tokens", [_FakeTextBlock("partial plan")])
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", adapted_path),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.goals.GOALS_PATH", tmp_path / "missing.json"),
            patch("src.ai.plan_adaptor.get_client", return_value=FakeClient(response)),
        ):
            with pytest.raises(RuntimeError):
                adapt_plan(activity_client)
        assert not adapted_path.exists()

    def test_exception_message_includes_stop_reason(
        self, tmp_path: Path, activity_client: IntervalsClient
    ) -> None:
        original = tmp_path / "plan_original.md"
        original.write_text("# Original Plan")
        response = FakeResponse("max_tokens", [_FakeTextBlock("partial plan")])
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch(
                "src.ai.plan_adaptor.PLAN_ADAPTED_PATH", tmp_path / "plan_adapted.md"
            ),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.goals.GOALS_PATH", tmp_path / "missing.json"),
            patch("src.ai.plan_adaptor.get_client", return_value=FakeClient(response)),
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
        response = FakeResponse("max_tokens", [_FakeTextBlock("partial plan")])
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", adapted_path),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.goals.GOALS_PATH", tmp_path / "missing.json"),
            patch("src.ai.plan_adaptor.get_client", return_value=FakeClient(response)),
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
) -> FakeResponse:
    return FakeResponse(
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
        "setting": "indoor",
        "alternative": "Outdoors: steady flat road, about 10 min longer.",
    }


class TestAdaptSessions:
    def _run(self, tmp_path: Path, response: FakeResponse) -> tuple[list[dict], Path]:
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
                return_value=FakeClient(response=response),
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
    def _run_two_turns(self, tmp_path: Path) -> FakeMessages:
        original = tmp_path / "plan_original.md"
        original.write_text("Original plan text")
        tool_use_response = FakeResponse("tool_use", [_FakeToolUseBlock()])
        end_turn_response = FakeResponse(
            "end_turn", [_FakeTextBlock("Adapted plan body")]
        )
        client = FakeClient(responses=[tool_use_response, end_turn_response])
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


class TestCurrentPlanText:
    def test_prefers_adapted_plan(self, tmp_path: Path) -> None:
        original, adapted = tmp_path / "o.md", tmp_path / "a.md"
        original.write_text("original")
        adapted.write_text("adapted")
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", adapted),
        ):
            assert current_plan_text() == "adapted"

    def test_falls_back_to_original(self, tmp_path: Path) -> None:
        original = tmp_path / "o.md"
        original.write_text("original")
        with patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original):
            assert current_plan_text() == "original"

    def test_raises_without_any_plan(self) -> None:
        with pytest.raises(FileNotFoundError):
            current_plan_text()

    def test_adapt_plan_sends_adapted_plan(self, tmp_path: Path) -> None:
        original, adapted = tmp_path / "o.md", tmp_path / "a.md"
        original.write_text("ORIGINAL PLAN TEXT")
        adapted.write_text("ADAPTED PLAN TEXT")
        goals_path = tmp_path / "goals.json"
        goals_path.write_text("{}")
        client = FakeClient(FakeResponse("end_turn", [_FakeTextBlock("New plan")]))
        with (
            patch("src.ai.plan_adaptor.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.plan_adaptor.PLAN_ADAPTED_PATH", adapted),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.ai.plan_adaptor.APP_DIR", tmp_path),
            patch("src.goals.GOALS_PATH", goals_path),
            patch("src.ai.plan_adaptor.get_client", return_value=client),
        ):
            adapt_plan(Mock())
        text = client.messages.stream_calls[0]["messages"][0]["content"][0]["text"]
        assert "ADAPTED PLAN TEXT" in text
        assert "ORIGINAL PLAN TEXT" not in text


class TestAdaptPromptRules:
    def test_current_plan_wording_and_no_training_periods(self) -> None:
        prompt = _build_user_prompt(plan_text="p", today="2026-12-08", goals={})
        assert "Here is the current training plan" in prompt
        assert "may already be an adaptation" in prompt
        assert "periods without training" in prompt
        assert "never schedule a" in prompt
