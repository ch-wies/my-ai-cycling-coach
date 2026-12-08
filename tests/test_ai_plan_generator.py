"""Tests for src/ai/plan_generator.py (API mocked via the shared fake client)."""

import datetime
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.fake_anthropic import FakeClient, FakeResponse, FakeUsage

from src.ai.plan_generator import (
    FTP_TEST_MAX_AGE_WEEKS,
    PLAN_MAX_TOKENS,
    _build_plan_header,
    _build_plan_prompt,
    _extract_text_content,
    _raise_if_truncated,
    clear_derived_plan_data,
    generate_plan,
    generate_sessions,
    plan_generated_on,
)


class TestClearDerivedPlanData:
    def test_deletes_adapted_plan_and_snapshot(self, tmp_path: Path) -> None:
        adapted = tmp_path / "plan_adapted.md"
        snapshot = tmp_path / "calendar_snapshot.json"
        for f in (adapted, snapshot):
            f.write_text("stale")
        with (
            patch("src.ai.plan_generator.PLAN_ADAPTED_PATH", adapted),
            patch("src.ai.plan_generator.CALENDAR_SNAPSHOT_PATH", snapshot),
        ):
            clear_derived_plan_data()
        assert not adapted.exists()
        assert not snapshot.exists()

    def test_no_error_when_files_absent(self, tmp_path: Path) -> None:
        with (
            patch("src.ai.plan_generator.PLAN_ADAPTED_PATH", tmp_path / "a.md"),
            patch("src.ai.plan_generator.CALENDAR_SNAPSHOT_PATH", tmp_path / "s.json"),
        ):
            clear_derived_plan_data()  # must not raise


class TestGenerateSessions:
    def test_writes_original_and_current_with_upload_pending(
        self, tmp_path: Path
    ) -> None:
        sessions = [{"date": "2026-12-08", "name": "Endurance"}]
        original = tmp_path / "sessions_original.json"
        current = tmp_path / "sessions_current.json"
        with (
            patch("src.ai.plan_generator.request_sessions", return_value=sessions),
            patch("src.ai.plan_generator.SESSIONS_ORIGINAL_PATH", original),
            patch("src.ai.plan_generator.SESSIONS_CURRENT_PATH", current),
        ):
            assert generate_sessions("plan", GOALS) == sessions
        for path in (original, current):
            stored = json.loads(path.read_text())
            assert stored == {"uploaded": False, "sessions": sessions}


TODAY = datetime.date(2026, 12, 6)

GOALS = {
    "main_goal": "Finish the brevet",
    "current_ftp_watts": 280,
    "ftp_tested_on": "2026-11-01",
    "max_hr_bpm": 185,
    "experience_level": "Intermediate",
    "availability": {"tue": {"rest": False, "max_minutes": 90, "location": "indoor"}},
    "events": [
        {
            "name": "Spring 200",
            "date": "2027-01-10",
            "priority": "B",
            "description": "",
            "target": False,
        },
        {
            "name": "Brevet 600",
            "date": "2027-03-07",
            "priority": "A",
            "description": "600 km",
            "target": True,
        },
    ],
    "background": "No injuries",
    "history_summary": {"text": "Easy base weeks.", "created_on": "2026-12-06"},
    "clarifications": [{"question": "Trainer?", "rationale": "r", "answer": "Yes"}],
}


# ---------------------------------------------------------------------------
# _build_plan_header
# ---------------------------------------------------------------------------


class TestBuildPlanHeader:
    def test_contains_rendered_context_and_generation_date(self) -> None:
        header = _build_plan_header(GOALS, TODAY)
        assert header.startswith("## Plan parameters")
        assert "Finish the brevet" in header
        assert "Brevet 600 (plan target)" in header
        assert "280 W (tested 2026-11-01, 5 weeks ago)" in header
        assert "| Tuesday | max 90 min |" in header
        assert "No injuries" in header
        assert "Easy base weeks." in header
        assert "**A:** Yes" in header
        assert "Generated on 2026-12-06." in header

    def test_generation_date_is_recoverable(self) -> None:
        header = _build_plan_header(GOALS, TODAY)
        assert plan_generated_on(f"{header}\n\nplan body") == TODAY

    def test_empty_goals_only_generation_date(self) -> None:
        assert _build_plan_header({}, TODAY) == "Generated on 2026-12-06."


class TestPlanGeneratedOn:
    def test_none_when_missing(self) -> None:
        assert plan_generated_on("## Plan parameters\n\nno date") is None


# ---------------------------------------------------------------------------
# _build_plan_prompt
# ---------------------------------------------------------------------------


class TestBuildPlanPrompt:
    def test_contains_target_and_dates(self) -> None:
        prompt = _build_plan_prompt(GOALS, TODAY)
        assert "Plan target: Brevet 600 on 2027-03-07" in prompt
        assert "a race or a goal date" in prompt
        assert "12 weeks (90 days) from the plan start" in prompt
        assert "Today's date: 2026-12-06" in prompt
        assert "Plan start: 2026-12-07 — never schedule anything for today" in prompt
        assert "starting on 2026-12-07" in prompt

    def test_contains_rendered_context(self) -> None:
        prompt = _build_plan_prompt(GOALS, TODAY)
        assert "| Tuesday | max 90 min |" in prompt
        assert "Spring 200" in prompt
        assert "Easy base weeks." in prompt
        assert "**Q:** Trainer?" in prompt

    def test_horizon_rules(self) -> None:
        prompt = _build_plan_prompt(GOALS, TODAY)
        assert "before the plan target are part of the plan" in prompt
        assert "after the plan target are context only" in prompt

    def test_ftp_rule_uses_threshold(self) -> None:
        prompt = _build_plan_prompt(GOALS, TODAY)
        assert FTP_TEST_MAX_AGE_WEEKS == 6
        assert "more than 6 weeks before the plan start" in prompt
        assert "within 2 weeks of the plan target" in prompt

    def test_unknown_ftp_test_date_rendered(self) -> None:
        goals = {k: v for k, v in GOALS.items() if k != "ftp_tested_on"}
        assert "280 W (test date unknown)" in _build_plan_prompt(goals, TODAY)

    def test_no_legacy_keys_needed(self) -> None:
        prompt = _build_plan_prompt(GOALS, TODAY)
        for key in ("event_name", "weeks_until_event", "additional_notes"):
            assert key not in prompt

    def test_indoor_outdoor_rules(self) -> None:
        goals = {**GOALS, "outdoor_from": "2027-04-01", "max_indoor_minutes": 120}
        prompt = _build_plan_prompt(goals, TODAY)
        assert "## Indoor and outdoor" in prompt
        assert "Indoor or outdoor is decided per session, not per weekday" in prompt
        assert "plan every session indoors" in prompt
        assert "written for the indoor trainer" in prompt
        assert "Long endurance rides are planned outdoors" in prompt
        assert "15–25 %" not in prompt
        assert "sizes the work of the session as trainer time" in prompt
        assert "keeps its main set" in prompt
        assert "Never reduce the work" in prompt
        assert "do not estimate how long it takes outdoors" in prompt
        assert "Setting (indoor/outdoor)" in prompt
        assert "Outdoor riding realistic from 2027-04-01" in prompt
        assert "Longest indoor ride: 120 min" in prompt
        assert "respect the indoor/outdoor setting" not in prompt

    def test_periods_without_training_are_binding(self) -> None:
        prompt = _build_plan_prompt(GOALS, TODAY)
        assert "Periods without training" in prompt
        assert "never schedule a session in a period" in prompt

    def test_raises_without_target(self) -> None:
        goals = {**GOALS, "events": []}
        with pytest.raises(ValueError, match="target"):
            _build_plan_prompt(goals, TODAY)


# ---------------------------------------------------------------------------
# _raise_if_truncated
# ---------------------------------------------------------------------------


class TestRaiseIfTruncated:
    def test_does_not_raise_on_end_turn(self) -> None:
        _raise_if_truncated("end_turn", "Plan generation")  # must not raise

    def test_raises_on_max_tokens(self) -> None:
        with pytest.raises(RuntimeError, match="max_tokens"):
            _raise_if_truncated("max_tokens", "Plan generation")

    def test_error_message_includes_context(self) -> None:
        with pytest.raises(RuntimeError, match="Session list generation"):
            _raise_if_truncated("max_tokens", "Session list generation")


# ---------------------------------------------------------------------------
# _extract_text_content
# ---------------------------------------------------------------------------


class _FakeTextBlock:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeThinkingBlock:
    def __init__(self, thinking: str) -> None:
        self.thinking = thinking


class TestExtractTextContent:
    def test_skips_leading_thinking_block(self) -> None:
        # Regression: a model may emit a ThinkingBlock ahead of the text
        # block, so content[0] can't be assumed to be the text.
        content = [_FakeThinkingBlock("reasoning..."), _FakeTextBlock("the plan")]
        assert _extract_text_content(content) == "the plan"

    def test_single_text_block(self) -> None:
        assert _extract_text_content([_FakeTextBlock("only this")]) == "only this"

    def test_empty_content_returns_empty_string(self) -> None:
        assert _extract_text_content([]) == ""


class _TextBlock:
    def __init__(self, text: str) -> None:
        self.text = text


class TestGeneratePlan:
    def _run(
        self, tmp_path: Path, response: FakeResponse
    ) -> tuple[FakeClient, Path, str | None, Exception | None]:
        client = FakeClient(response)
        plan_path = tmp_path / "plan_original.md"
        goals = {
            **GOALS,
            "events": [
                {
                    "name": "Brevet",
                    "date": (
                        datetime.date.today() + datetime.timedelta(weeks=12)
                    ).isoformat(),
                    "target": True,
                }
            ],
        }
        plan: str | None = None
        error: Exception | None = None
        with (
            patch("src.ai.plan_generator.get_client", return_value=client),
            patch("src.ai.plan_generator.PLAN_ORIGINAL_PATH", plan_path),
            patch("src.ai.plan_generator.APP_DIR", tmp_path),
        ):
            try:
                plan = generate_plan(goals)
            except RuntimeError as exc:
                error = exc
        return client, plan_path, plan, error

    def test_output_cap_leaves_room_for_thinking(self) -> None:
        # Regression (story 0018 verification): 32,768 tokens were too few for
        # a 19-week plan plus Sonnet 5.5's default thinking.
        assert PLAN_MAX_TOKENS == 64000

    def test_request_uses_cap_and_saves_plan(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        response = FakeResponse(
            "end_turn", [_TextBlock("Plan body")], FakeUsage(1200, 15000)
        )
        with caplog.at_level("INFO", logger="src.ai.plan_generator"):
            client, plan_path, plan, error = self._run(tmp_path, response)
        assert error is None
        assert client.messages.stream_calls[0]["max_tokens"] == PLAN_MAX_TOKENS
        assert plan is not None and plan.endswith("Plan body")
        assert plan_path.read_text() == plan
        assert (
            "Plan generation stop_reason=end_turn input_tokens=1200 "
            "output_tokens=15000" in caplog.text
        )

    def test_truncation_logs_usage_and_saves_nothing(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        response = FakeResponse(
            "max_tokens", [_TextBlock("Half a plan")], FakeUsage(1200, 64000)
        )
        with caplog.at_level("INFO", logger="src.ai.plan_generator"):
            _, plan_path, plan, error = self._run(tmp_path, response)
        assert plan is None
        assert error is not None and "max_tokens" in str(error)
        assert not plan_path.exists()
        assert "stop_reason=max_tokens" in caplog.text
        assert "output_tokens=64000" in caplog.text
