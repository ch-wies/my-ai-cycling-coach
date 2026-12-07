"""Tests for the shared optional date picker (offscreen Qt)."""

import os
from collections.abc import Iterator

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QDate, QPoint, Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QCalendarWidget, QDateEdit  # noqa: E402

from src.ui.common import (  # noqa: E402
    make_optional_date_edit,
    read_optional_date,
    write_optional_date,
)


@pytest.fixture(autouse=True)
def _app() -> Iterator[QApplication]:
    # Keep a reference: a collected QApplication aborts the next widget creation.
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    yield app


def _open_popup(edit: QDateEdit) -> QCalendarWidget:
    edit.resize(160, 30)
    edit.show()
    # The PyQt6 stubs declare QTest's static helpers as instance methods.
    QTest.mouseClick(  # type: ignore[call-overload]
        edit,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(edit.width() - 5, 15),
    )
    calendar = edit.calendarWidget()
    assert calendar is not None and calendar.isVisible()
    return calendar


class TestOptionalDatePopup:
    @pytest.mark.parametrize("max_today", [True, False])
    def test_unset_value_opens_on_current_month(self, max_today: bool) -> None:
        edit = make_optional_date_edit(max_today=max_today)
        calendar = _open_popup(edit)
        today = QDate.currentDate()
        assert (calendar.yearShown(), calendar.monthShown()) == (
            today.year(),
            today.month(),
        )
        assert read_optional_date(edit) is None
        assert edit.text() == "unknown"

    def test_set_value_opens_on_its_month(self) -> None:
        edit = make_optional_date_edit()
        write_optional_date(edit, "2026-03-15")
        calendar = _open_popup(edit)
        assert (calendar.yearShown(), calendar.monthShown()) == (2026, 3)
        assert read_optional_date(edit) == "2026-03-15"
