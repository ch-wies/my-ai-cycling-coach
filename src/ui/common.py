"""UI helpers shared by the Training tab and the planning window"""

import markdown as md
from PyQt6.QtCore import QDate, QEvent, QObject
from PyQt6.QtWidgets import QDateEdit

# QDateEdit cannot be empty; its minimum date doubles as "not set" and is
# displayed via the special value text.
_UNSET_DATE = QDate(2000, 1, 1)


def render_markdown_html(text: str) -> str:
    body = md.markdown(text, extensions=["tables", "fenced_code"])
    return f"""<!DOCTYPE html><html><head><style>
        body {{ font-family: sans-serif; font-size: 13px; margin: 8px; }}
        h1 {{ font-size: 1.4em; margin-top: 12px; }}
        h2 {{ font-size: 1.2em; margin-top: 10px; }}
        h3 {{ font-size: 1.05em; margin-top: 8px; }}
        table {{ border-collapse: collapse; width: 100%; margin: 8px 0; }}
        th, td {{ border: 1px solid #ccc; padding: 4px 8px; text-align: left; }}
        th {{ background-color: #f0f0f0; font-weight: bold; }}
        tr:nth-child(even) {{ background-color: #fafafa; }}
        code {{ background: #f5f5f5; padding: 1px 4px; border-radius: 3px; font-size: 0.9em; }}
        pre {{ background: #f5f5f5; padding: 8px; border-radius: 4px; overflow-x: auto; }}
        ul, ol {{ padding-left: 20px; }}
        li {{ margin: 2px 0; }}
    </style></head><body>{body}</body></html>"""


class _PopupOpensOnToday(QObject):
    # An unset value is stored as 2000-01-01, so the popup would open there;
    # show the current month instead without changing the value.
    def __init__(self, edit: QDateEdit) -> None:
        super().__init__(edit)
        self._edit = edit

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if (
            event is not None
            and event.type() == QEvent.Type.Show
            and self._edit.date() == _UNSET_DATE
        ):
            today = QDate.currentDate()
            calendar = self._edit.calendarWidget()
            if calendar is not None:
                calendar.setCurrentPage(today.year(), today.month())
        return False


def make_optional_date_edit(max_today: bool = True) -> QDateEdit:
    edit = QDateEdit()
    edit.setCalendarPopup(True)
    edit.setDisplayFormat("yyyy-MM-dd")
    edit.setMinimumDate(_UNSET_DATE)
    edit.setSpecialValueText("unknown")
    if max_today:
        edit.setMaximumDate(QDate.currentDate())
    edit.setDate(_UNSET_DATE)
    calendar = edit.calendarWidget()
    if calendar is not None:
        calendar.installEventFilter(_PopupOpensOnToday(edit))
    return edit


def read_optional_date(edit: QDateEdit) -> str | None:
    value = edit.date()
    if value == _UNSET_DATE or not value.isValid():
        return None
    return value.toString("yyyy-MM-dd")


def write_optional_date(edit: QDateEdit, iso: str | None) -> None:
    value = QDate.fromString(iso or "", "yyyy-MM-dd")
    edit.setDate(value if value.isValid() else _UNSET_DATE)
