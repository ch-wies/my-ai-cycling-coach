"""Tests for the planning window's plan-target validation (offscreen Qt, no API calls)."""

import datetime
import json
import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.ai.planning_review import PlanningReview  # noqa: E402
from src.ui.common import write_optional_date  # noqa: E402
from src.ui.planning_window import PlanningWindow  # noqa: E402

# Leaves room for window decorations and display scaling on a Full HD screen.
_MAX_MIN_WIDTH_PX = 900


@pytest.fixture
def window(tmp_path: Path) -> Iterator[PlanningWindow]:
    _app = QApplication.instance() or QApplication([])
    with patch("src.goals.GOALS_PATH", tmp_path / "missing.json"):
        yield PlanningWindow(Mock())


def _target(days_from_today: int) -> list[dict]:
    date = datetime.date.today() + datetime.timedelta(days=days_from_today)
    return [{"name": "Goal", "date": date.isoformat(), "target": True}]


class TestValidateTarget:
    def test_no_target_rejected(self, window: PlanningWindow) -> None:
        window.goals["events"] = []
        assert "plan target" in (window._validate_target() or "")

    def test_target_tomorrow_rejected(self, window: PlanningWindow) -> None:
        # Plans start tomorrow, so the target must lie after that.
        window.goals["events"] = _target(1)
        assert "after the plan start" in (window._validate_target() or "")

    def test_target_day_after_tomorrow_accepted(self, window: PlanningWindow) -> None:
        window.goals["events"] = _target(2)
        assert window._validate_target() is None

    def test_season_text_mentions_goal_dates(self, window: PlanningWindow) -> None:
        texts = [
            label.text()
            for label in window.findChildren(type(window.step_label))
            if "goal dates" in label.text()
        ]
        assert texts


class TestWindowFitsScreen:
    def test_minimum_width_fits_full_hd(self, window: PlanningWindow) -> None:
        # Regression (story 0018 verification): an unwrapped Season hint label
        # forced a minimum width of ~1600 px.
        assert window.minimumSizeHint().width() <= _MAX_MIN_WIDTH_PX
        for i in range(window.stack.count()):
            page = window.stack.widget(i)
            assert page is not None
            assert page.minimumSizeHint().width() <= _MAX_MIN_WIDTH_PX

    def test_long_review_content_still_fits(self, window: PlanningWindow) -> None:
        long = "A rather long sentence about recent training and constraints. " * 8
        window._on_review_finished(
            PlanningReview(
                history_summary=long,
                questions=[{"question": long, "rationale": long}] * 5,
            )
        )
        window._on_review_error(long)
        assert window.minimumSizeHint().width() <= _MAX_MIN_WIDTH_PX


class TestAvailabilityStep:
    def test_hint_says_trainer_time(self, window: PlanningWindow) -> None:
        page = window.stack.widget(1)
        assert page is not None
        texts = [label.text() for label in page.findChildren(type(window.step_label))]
        assert any("on the trainer" in t and "takes longer" in t for t in texts)

    def test_no_location_widgets(self, window: PlanningWindow) -> None:
        from PyQt6.QtWidgets import QComboBox

        page = window.stack.widget(1)
        assert page is not None
        assert page.findChildren(QComboBox) == []

    def test_new_fields_round_trip(self, tmp_path: Path) -> None:
        _app = QApplication.instance() or QApplication([])
        goals_file = tmp_path / "goals.json"
        goals_file.write_text(
            json.dumps(
                {
                    "availability": {
                        "tue": {"rest": False, "max_minutes": 90, "location": "indoor"}
                    },
                    "outdoor_from": "2027-04-01",
                    "max_indoor_minutes": 120,
                }
            )
        )
        with patch("src.goals.GOALS_PATH", goals_file):
            window = PlanningWindow(Mock())
            window._on_save_close()
            stored = json.loads(goals_file.read_text())
        assert stored["outdoor_from"] == "2027-04-01"
        assert stored["max_indoor_minutes"] == 120
        assert stored["availability"]["tue"] == {"rest": False, "max_minutes": 90}

    def test_unknown_and_zero_are_not_stored(self, tmp_path: Path) -> None:
        _app = QApplication.instance() or QApplication([])
        goals_file = tmp_path / "goals.json"
        goals_file.write_text(json.dumps({"outdoor_from": "2027-04-01"}))
        with patch("src.goals.GOALS_PATH", goals_file):
            window = PlanningWindow(Mock())
            write_optional_date(window.date_outdoor_from, None)
            window.spin_max_indoor.setValue(0)
            window._on_save_close()
            stored = json.loads(goals_file.read_text())
        assert "outdoor_from" not in stored
        assert "max_indoor_minutes" not in stored
