"""Tests for src/goals.py — store (load/convert/partial update), plan dates, and the shared context renderer"""

import datetime
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from src.goals import (
    load_goals,
    plan_dates,
    render_planning_context,
    require_plan_dates,
    target_event,
    update_goals,
)

TODAY = datetime.date(2026, 12, 6)

LEGACY_GOALS = {
    "age_years": 45,
    "weight_kg": 72,
    "gender": "Male",
    "main_goal": "Finish the brevet",
    "event_name": "Brevet 600",
    "event_date": "2027-05-15",
    "available_hours_per_week": 10,
    "sessions_per_week": 5,
    "current_ftp_watts": 343,
    "max_hr_bpm": 185,
    "experience_level": "Advanced",
    "additional_notes": "Ultra finisher 2025.\nWeekdays max 90 min.",
    "current_date": "2026-11-01",
    "days_until_event": 195,
    "weeks_until_event": 27,
}


def _write(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data))
    return path


class TestLoadGoals:
    def test_missing_file_returns_empty_dict(self, tmp_path: Path) -> None:
        with patch("src.goals.GOALS_PATH", tmp_path / "missing.json"):
            assert load_goals() == {}

    def test_malformed_json_returns_empty_dict(self, tmp_path: Path) -> None:
        goals_file = tmp_path / "goals.json"
        goals_file.write_text("not valid json{")
        with patch("src.goals.GOALS_PATH", goals_file):
            assert load_goals() == {}

    def test_new_format_returned_unchanged(self, tmp_path: Path) -> None:
        data = {"current_ftp_watts": 343, "ftp_tested_on": "2026-11-02"}
        with patch("src.goals.GOALS_PATH", _write(tmp_path / "g.json", data)):
            assert load_goals() == data


class TestLegacyConversion:
    def _load(self, tmp_path: Path) -> dict:
        with patch("src.goals.GOALS_PATH", _write(tmp_path / "g.json", LEGACY_GOALS)):
            return load_goals()

    def test_event_becomes_single_target_event(self, tmp_path: Path) -> None:
        goals = self._load(tmp_path)
        assert goals["events"] == [
            {
                "name": "Brevet 600",
                "date": "2027-05-15",
                "priority": "A",
                "description": "",
                "target": True,
            }
        ]

    def test_notes_become_background_verbatim(self, tmp_path: Path) -> None:
        assert self._load(tmp_path)["background"] == LEGACY_GOALS["additional_notes"]

    def test_athlete_keys_kept(self, tmp_path: Path) -> None:
        goals = self._load(tmp_path)
        for key in (
            "age_years",
            "weight_kg",
            "gender",
            "current_ftp_watts",
            "max_hr_bpm",
            "experience_level",
            "main_goal",
        ):
            assert goals[key] == LEGACY_GOALS[key]

    def test_dropped_keys_removed_and_no_ftp_test_date(self, tmp_path: Path) -> None:
        goals = self._load(tmp_path)
        for key in (
            "event_name",
            "event_date",
            "available_hours_per_week",
            "sessions_per_week",
            "additional_notes",
            "current_date",
            "days_until_event",
            "weeks_until_event",
        ):
            assert key not in goals
        assert "ftp_tested_on" not in goals

    def test_missing_event_name_gets_placeholder(self, tmp_path: Path) -> None:
        data = {"event_name": "", "event_date": "2027-05-15"}
        with patch("src.goals.GOALS_PATH", _write(tmp_path / "g.json", data)):
            assert load_goals()["events"][0]["name"] == "Target event"


class TestAvailabilityLocationDropped:
    def test_stored_location_dropped_on_load(self, tmp_path: Path) -> None:
        data = {
            "availability": {
                "tue": {"rest": False, "max_minutes": 90, "location": "indoor"},
                "sat": {"rest": False, "max_minutes": 300, "location": "outdoor"},
            }
        }
        with patch("src.goals.GOALS_PATH", _write(tmp_path / "g.json", data)):
            goals = load_goals()
        assert goals["availability"] == {
            "tue": {"rest": False, "max_minutes": 90},
            "sat": {"rest": False, "max_minutes": 300},
        }


class TestUpdateGoals:
    def test_partial_update_leaves_other_keys_untouched(self, tmp_path: Path) -> None:
        data = {
            "current_ftp_watts": 300,
            "background": "window-only text",
            "events": [{"name": "X", "date": "2027-01-01", "target": True}],
        }
        goals_file = _write(tmp_path / "g.json", data)
        with patch("src.goals.GOALS_PATH", goals_file):
            update_goals({"current_ftp_watts": 320})
            stored = json.loads(goals_file.read_text())
        assert stored["current_ftp_watts"] == 320
        assert stored["background"] == "window-only text"
        assert stored["events"] == data["events"]

    def test_none_removes_key(self, tmp_path: Path) -> None:
        goals_file = _write(tmp_path / "g.json", {"ftp_tested_on": "2026-11-02"})
        with patch("src.goals.GOALS_PATH", goals_file):
            update_goals({"ftp_tested_on": None})
            assert "ftp_tested_on" not in json.loads(goals_file.read_text())

    def test_update_persists_legacy_conversion(self, tmp_path: Path) -> None:
        goals_file = _write(tmp_path / "g.json", LEGACY_GOALS)
        with patch("src.goals.GOALS_PATH", goals_file):
            update_goals({"weight_kg": 70})
            stored = json.loads(goals_file.read_text())
        assert "event_name" not in stored
        assert stored["events"][0]["name"] == "Brevet 600"


class TestPlanDates:
    def test_computed_from_target_event(self) -> None:
        goals = {
            "events": [
                {"name": "B", "date": "2027-01-10", "target": False},
                {"name": "A", "date": "2027-03-07", "target": True},
            ]
        }
        dates = plan_dates(goals, TODAY)
        assert dates is not None
        # Plans start the day after planning.
        assert dates.start == datetime.date(2026, 12, 7)
        assert dates.event == datetime.date(2027, 3, 7)
        assert dates.days == 90
        assert dates.weeks == 12

    def test_weeks_at_least_one(self) -> None:
        goals = {"events": [{"name": "A", "date": "2026-12-08", "target": True}]}
        dates = plan_dates(goals, TODAY)
        assert dates is not None and dates.weeks == 1

    def test_none_without_target(self) -> None:
        goals = {"events": [{"name": "A", "date": "2027-03-07", "target": False}]}
        assert plan_dates(goals, TODAY) is None
        assert target_event(goals) is None

    def test_require_plan_dates_returns_name_and_dates(self) -> None:
        goals = {"events": [{"name": "A", "date": "2027-03-07", "target": True}]}
        name, dates = require_plan_dates(goals, TODAY)
        assert name == "A"
        assert dates.start == datetime.date(2026, 12, 7)

    def test_require_plan_dates_raises_without_target(self) -> None:
        with pytest.raises(ValueError, match="plan target"):
            require_plan_dates({"events": []}, TODAY)

    def test_none_with_invalid_date(self) -> None:
        goals = {"events": [{"name": "A", "date": "", "target": True}]}
        assert plan_dates(goals, TODAY) is None


FULL_GOALS = {
    "age_years": 45,
    "weight_kg": 72,
    "gender": "Male",
    "current_ftp_watts": 265,
    "ftp_tested_on": "2026-11-01",
    "max_hr_bpm": 185,
    "experience_level": "Advanced",
    "main_goal": "Finish the brevet",
    "availability": {
        "mon": {"rest": True, "max_minutes": 60, "location": "either"},
        "tue": {"rest": False, "max_minutes": 90, "location": "indoor"},
    },
    "events": [
        {
            "name": "Spring 200",
            "date": "2027-04-01",
            "priority": "B",
            "description": "200 km",
            "target": False,
        },
        {
            "name": "Brevet 600",
            "date": "2027-05-15",
            "priority": "A",
            "description": "600 km, 6000 m",
            "target": True,
        },
    ],
    "background": "Ultra finisher 2025.",
    "history_summary": {
        "text": "Three easy weeks after a break.",
        "created_on": "2026-12-06",
    },
    "clarifications": [
        {"question": "Any injuries?", "rationale": "r", "answer": "Knee is fine"},
        {"question": "Trainer available?", "rationale": "r", "answer": ""},
    ],
}


class TestRenderPlanningContext:
    def test_empty_goals_returns_empty_string(self) -> None:
        assert render_planning_context({}, "Any title", TODAY) == ""

    def test_title_and_trailing_rule(self) -> None:
        text = render_planning_context(FULL_GOALS, "Plan parameters", TODAY)
        assert text.startswith("## Plan parameters")
        assert text.endswith("---")

    def test_ftp_with_test_date_and_age(self) -> None:
        text = render_planning_context(FULL_GOALS, "T", TODAY)
        assert "| FTP | 265 W (tested 2026-11-01, 5 weeks ago) |" in text

    def test_ftp_test_date_unknown(self) -> None:
        goals = {"current_ftp_watts": 265}
        text = render_planning_context(goals, "T", TODAY)
        assert "265 W (test date unknown)" in text

    def test_ftp_tested_this_week(self) -> None:
        goals = {"current_ftp_watts": 265, "ftp_tested_on": "2026-12-04"}
        assert "this week" in render_planning_context(goals, "T", TODAY)

    def test_availability_table(self) -> None:
        text = render_planning_context(FULL_GOALS, "T", TODAY)
        assert "| Monday | Rest |" in text
        assert "| Tuesday | max 90 min |" in text
        assert "Maximum durations are trainer time" in text
        # Days missing from the stored dict are rendered as rest rather than dropped.
        assert "| Sunday | Rest |" in text

    def test_season_marks_target_and_sorts_by_date(self) -> None:
        text = render_planning_context(FULL_GOALS, "T", TODAY)
        assert "**Brevet 600 (plan target)**" in text
        assert text.index("Spring 200") < text.index("Brevet 600")
        assert "Main goal: Finish the brevet" in text
        assert (
            "Plan target in 22 weeks (159 days from the plan start 2026-12-07)" in text
        )

    def test_background_summary_and_clarifications(self) -> None:
        text = render_planning_context(FULL_GOALS, "T", TODAY)
        assert "### Background\n\nUltra finisher 2025." in text
        assert "### Recent training (summary as of 2026-12-06)" in text
        assert "Three easy weeks after a break." in text
        assert "**Q:** Any injuries?" in text
        assert "**A:** Knee is fine" in text

    def test_skipped_answer_rendered_as_skipped(self) -> None:
        text = render_planning_context(FULL_GOALS, "T", TODAY)
        skipped = text[text.index("Trainer available?") :]
        assert "(skipped" in skipped

    def test_empty_sections_omitted(self) -> None:
        text = render_planning_context({"current_ftp_watts": 265}, "T", TODAY)
        for heading in (
            "### Weekly availability",
            "### Season",
            "### Background",
            "### Recent training",
            "### Clarifications",
        ):
            assert heading not in text

    def test_prefer_not_to_say_gender_omitted(self) -> None:
        goals = {"gender": "Prefer not to say", "age_years": 40}
        assert "Gender" not in render_planning_context(goals, "T", TODAY)


class TestRenderIndoorOutdoor:
    def test_outdoor_date_and_indoor_cap(self) -> None:
        goals = {
            "availability": {"tue": {"rest": False, "max_minutes": 90}},
            "outdoor_from": "2027-04-01",
            "max_indoor_minutes": 120,
        }
        text = render_planning_context(goals, "T", TODAY)
        assert "| Tuesday | max 90 min |" in text
        assert (
            "- Outdoor riding realistic from 2027-04-01 (until then indoor only)"
            in text
        )
        assert "- Longest indoor ride: 120 min" in text

    def test_unknown_outdoor_date_and_no_cap(self) -> None:
        goals = {"availability": {"tue": {"rest": False, "max_minutes": 90}}}
        text = render_planning_context(goals, "T", TODAY)
        assert "- Outdoor riding: not set (plan indoors)" in text
        assert "Longest indoor ride" not in text

    def test_section_rendered_with_only_new_fields(self) -> None:
        text = render_planning_context({"max_indoor_minutes": 90}, "T", TODAY)
        assert "### Weekly availability" in text
        assert "- Longest indoor ride: 90 min" in text
        assert "Maximum durations are trainer time" not in text
        assert "| Day |" not in text
