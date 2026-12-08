"""Tests for the planning window's plan-target validation (offscreen Qt, no API calls)."""

import datetime
import json
import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDateEdit  # noqa: E402

from src.ai.planning_review import PlanningReview  # noqa: E402
from src.ui.planning_window import PlanningWindow  # noqa: E402

# Leaves room for window decorations and display scaling on a Full HD screen.
_MAX_MIN_WIDTH_PX = 900


@pytest.fixture
def window(tmp_path: Path) -> Iterator[PlanningWindow]:
    _app = QApplication.instance() or QApplication([])
    with patch("src.goals.GOALS_PATH", tmp_path / "missing.json"):
        yield PlanningWindow(Mock())


def _in_weeks(weeks: int) -> str:
    return (datetime.date.today() + datetime.timedelta(weeks=weeks)).isoformat()


def _adapt_goals() -> dict:
    return {
        "events": [
            {"name": "Spring race", "date": _in_weeks(6), "priority": "B"},
            {"name": "Brevet", "date": _in_weeks(20), "priority": "A", "target": True},
        ]
    }


@pytest.fixture
def adapt_window(tmp_path: Path) -> Iterator[PlanningWindow]:
    _app = QApplication.instance() or QApplication([])
    goals_file = tmp_path / "goals.json"
    goals_file.write_text(json.dumps(_adapt_goals()))
    with patch("src.goals.GOALS_PATH", goals_file):
        yield PlanningWindow(Mock(), adapt_mode=True)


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
    def test_adapt_mode_fits_full_hd(self, adapt_window: PlanningWindow) -> None:
        assert adapt_window.minimumSizeHint().width() <= _MAX_MIN_WIDTH_PX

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
            window.date_outdoor_from.reset_to_unknown()
            window.spin_max_indoor.setValue(0)
            window._on_save_close()
            stored = json.loads(goals_file.read_text())
        assert "outdoor_from" not in stored
        assert "max_indoor_minutes" not in stored


_REVIEW = PlanningReview(history_summary="Summary.", questions=[])


def _checkable(window: PlanningWindow, row: int) -> bool:
    item = window.events_table.item(row, 0)
    assert item is not None
    return bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable)


class TestAdaptMode:
    def test_titles_and_button(self, adapt_window: PlanningWindow) -> None:
        assert adapt_window.windowTitle() == "Adapt Plan"
        assert adapt_window.btn_run.text() == "Adapt plan"
        adapt_window._go_to(5)
        assert adapt_window.step_label.text().endswith("Review & adapt")

    def test_target_row_locked(self, adapt_window: PlanningWindow) -> None:
        table = adapt_window.events_table
        name = table.item(1, 1)
        date = table.cellWidget(1, 2)
        assert name is not None and isinstance(date, QDateEdit)
        assert not name.flags() & Qt.ItemFlag.ItemIsEditable
        assert not date.isEnabled()
        assert not _checkable(adapt_window, 1)

    def test_other_rows_cannot_become_target(
        self, adapt_window: PlanningWindow
    ) -> None:
        assert not _checkable(adapt_window, 0)
        adapt_window._add_event_row({})
        assert not _checkable(adapt_window, 2)
        name = adapt_window.events_table.item(0, 1)
        assert name is not None and name.flags() & Qt.ItemFlag.ItemIsEditable

    def test_target_row_cannot_be_removed(self, adapt_window: PlanningWindow) -> None:
        table = adapt_window.events_table
        table.setCurrentCell(1, 1)
        with patch("src.ui.planning_window.QMessageBox.information") as info:
            adapt_window._remove_event_row()
        info.assert_called_once()
        assert table.rowCount() == 2
        table.setCurrentCell(0, 1)
        adapt_window._remove_event_row()
        assert table.rowCount() == 1

    def test_run_disabled_until_review(self, adapt_window: PlanningWindow) -> None:
        adapt_window._update_buttons()
        assert not adapt_window.btn_run.isEnabled()
        adapt_window._on_review_finished(_REVIEW)
        assert adapt_window.btn_run.isEnabled()

    def test_run_saves_without_regenerate_confirmation(self, tmp_path: Path) -> None:
        _app = QApplication.instance() or QApplication([])
        goals_file = tmp_path / "goals.json"
        goals_file.write_text(json.dumps(_adapt_goals()))
        existing_plan = tmp_path / "plan_original.md"
        existing_plan.write_text("plan")
        with (
            patch("src.goals.GOALS_PATH", goals_file),
            patch("src.ui.planning_window.PLAN_ORIGINAL_PATH", existing_plan),
            patch("src.ui.planning_window.QMessageBox.question") as question,
        ):
            window = PlanningWindow(Mock(), adapt_mode=True)
            window._on_review_finished(_REVIEW)
            window.input_background.setPlainText("Holiday 2027-02-20 to 2027-02-27")
            window._on_run()
            stored = json.loads(goals_file.read_text())
        question.assert_not_called()
        assert window.run_requested
        assert stored["background"] == "Holiday 2027-02-20 to 2027-02-27"
        assert [e["target"] for e in stored["events"]] == [False, True]


class TestPlanModeUnchanged:
    def test_target_checkbox_stays_checkable(self, tmp_path: Path) -> None:
        _app = QApplication.instance() or QApplication([])
        goals_file = tmp_path / "goals.json"
        goals_file.write_text(json.dumps(_adapt_goals()))
        with patch("src.goals.GOALS_PATH", goals_file):
            window = PlanningWindow(Mock())
        assert _checkable(window, 0) and _checkable(window, 1)
        assert window.btn_run.text() == "Generate Plan"
        assert window.windowTitle() == "Training Planning"

    def test_run_asks_before_replacing_a_plan(self, tmp_path: Path) -> None:
        from PyQt6.QtWidgets import QMessageBox

        _app = QApplication.instance() or QApplication([])
        goals_file = tmp_path / "goals.json"
        goals_file.write_text(json.dumps(_adapt_goals()))
        existing_plan = tmp_path / "plan_original.md"
        existing_plan.write_text("plan")
        with (
            patch("src.goals.GOALS_PATH", goals_file),
            patch("src.ui.planning_window.PLAN_ORIGINAL_PATH", existing_plan),
            patch(
                "src.ui.planning_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ) as question,
        ):
            window = PlanningWindow(Mock())
            window._on_review_finished(_REVIEW)
            window._on_run()
        question.assert_called_once()
        assert window.run_requested


class TestBackgroundHint:
    def test_mentions_periods_without_training(self, window: PlanningWindow) -> None:
        page = window.stack.widget(3)
        assert page is not None
        texts = [label.text() for label in page.findChildren(type(window.step_label))]
        assert any(
            "periods without training" in t and "changes to your schedule" in t
            for t in texts
        )
