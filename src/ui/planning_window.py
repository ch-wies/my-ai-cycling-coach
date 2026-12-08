"""Modal planning window — guides the user through the planning context, runs the AI review, and triggers plan generation or adaptation"""

import copy
import datetime
import logging

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.ai.planning_review import PlanningReview
from src.constants import PLAN_ORIGINAL_PATH
from src.data.intervals_api import IntervalsClient
from src.goals import (
    PRIORITIES,
    WEEKDAYS,
    load_goals,
    plan_dates,
    render_planning_context,
    save_goals,
)
from .common import (
    make_optional_date_edit,
    read_optional_date,
    render_markdown_html,
    with_clear_button,
    write_optional_date,
)
from .workers import PlanningReviewWorker

logger = logging.getLogger(__name__)

STEP_TITLES = [
    "Athlete",
    "Availability",
    "Season",
    "Background",
    "AI review",
    "Review & generate",
]
_FINAL_TITLE_ADAPT = "Review & adapt"
_REVIEW_STEP = 4
_FINAL_STEP = 5

_GENDERS = ["Prefer not to say", "Male", "Female", "Other"]
_LEVELS = ["Beginner", "Intermediate", "Advanced"]

_COL_TARGET, _COL_NAME, _COL_DATE, _COL_PRIORITY, _COL_DESCRIPTION = range(5)


def _hint(text: str) -> QLabel:
    # Without word wrap a QLabel's minimum width is its full text width, which
    # forced the whole window wider than a Full HD screen.
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class PlanningWindow(QDialog):
    def __init__(
        self,
        activity_client: IntervalsClient,
        parent: QWidget | None = None,
        *,
        adapt_mode: bool = False,
    ):
        super().__init__(parent)
        self.adapt_mode = adapt_mode
        self.setWindowTitle("Adapt Plan" if adapt_mode else "Training Planning")
        self._step_titles = (
            [*STEP_TITLES[:-1], _FINAL_TITLE_ADAPT] if adapt_mode else STEP_TITLES
        )
        self.setModal(True)
        self.resize(820, 640)

        self.activity_client = activity_client
        # A planning session works on a copy; only Save & close / the run button persist it.
        self.goals: dict = copy.deepcopy(load_goals())
        self.run_requested = False
        self._review_done = False
        self._review_worker: PlanningReviewWorker | None = None
        self._answer_edits: list[QLineEdit] = []
        self._updating_targets = False

        self._init_ui()
        self._load_all()
        self._go_to(0)

    # ------------------------------------------------------------------ #
    # Layout                                                               #
    # ------------------------------------------------------------------ #

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)

        self.step_label = QLabel()
        self.step_label.setStyleSheet("font-weight: bold; font-size: 14px;")
        root.addWidget(self.step_label)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_athlete_step())
        self.stack.addWidget(self._build_availability_step())
        self.stack.addWidget(self._build_season_step())
        self.stack.addWidget(self._build_background_step())
        self.stack.addWidget(self._build_review_step())
        self.stack.addWidget(self._build_final_step())
        root.addWidget(self.stack, 1)

        buttons = QHBoxLayout()
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("Save && close")
        self.btn_save.clicked.connect(self._on_save_close)
        self.btn_back = QPushButton("Back")
        self.btn_back.clicked.connect(
            lambda: self._go_to(self.stack.currentIndex() - 1)
        )
        self.btn_next = QPushButton("Next")
        self.btn_next.clicked.connect(
            lambda: self._go_to(self.stack.currentIndex() + 1)
        )
        buttons.addWidget(self.btn_cancel)
        buttons.addWidget(self.btn_save)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_back)
        buttons.addWidget(self.btn_next)
        root.addLayout(buttons)

    def _build_athlete_step(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)

        self.spin_age = QSpinBox()
        self.spin_age.setRange(0, 100)
        self.spin_age.setSuffix(" yrs  (0 = unknown)")
        form.addRow("Age:", self.spin_age)

        self.spin_weight = QSpinBox()
        self.spin_weight.setRange(0, 200)
        self.spin_weight.setSuffix(" kg  (0 = unknown)")
        form.addRow("Weight:", self.spin_weight)

        self.combo_gender = QComboBox()
        self.combo_gender.addItems(_GENDERS)
        form.addRow("Gender:", self.combo_gender)

        self.spin_ftp = QSpinBox()
        self.spin_ftp.setRange(0, 600)
        self.spin_ftp.setSuffix(" W  (0 = unknown)")
        form.addRow("Current FTP:", self.spin_ftp)

        self.date_ftp_tested = make_optional_date_edit()
        form.addRow("Last FTP test:", with_clear_button(self.date_ftp_tested))

        self.spin_max_hr = QSpinBox()
        self.spin_max_hr.setRange(0, 250)
        self.spin_max_hr.setSuffix(" bpm  (0 = unknown)")
        form.addRow("Max heart rate:", self.spin_max_hr)

        self.combo_level = QComboBox()
        self.combo_level.addItems(_LEVELS)
        form.addRow("Experience:", self.combo_level)
        return page

    def _build_availability_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(
            _hint(
                "For each weekday: rest day, or the longest session you can do on "
                "the trainer. This sizes the work of the session; ridden outdoors, "
                "the same session takes longer (getting to suitable terrain, "
                "coasting). Whether a session is planned indoors or outdoors "
                "follows from the settings below; each session also gets a note on "
                "how to ride it in the other setting."
            )
        )
        grid = QGridLayout()
        self._availability_rows: dict[str, tuple[QCheckBox, QSpinBox]] = {}
        for row, (key, label) in enumerate(WEEKDAYS):
            rest = QCheckBox("Rest")
            minutes = QSpinBox()
            minutes.setRange(15, 720)
            minutes.setSingleStep(15)
            minutes.setSuffix(" min max")
            rest.toggled.connect(minutes.setDisabled)
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(rest, row, 1)
            grid.addWidget(minutes, row, 2)
            self._availability_rows[key] = (rest, minutes)
        layout.addLayout(grid)

        form = QFormLayout()
        self.date_outdoor_from = make_optional_date_edit(max_today=False)
        form.addRow(
            "Outdoor riding realistic from:", with_clear_button(self.date_outdoor_from)
        )
        self.spin_max_indoor = QSpinBox()
        self.spin_max_indoor.setRange(0, 600)
        self.spin_max_indoor.setSingleStep(15)
        self.spin_max_indoor.setSuffix(" min  (0 = no limit)")
        form.addRow("Longest indoor ride:", self.spin_max_indoor)
        layout.addLayout(form)
        layout.addStretch(1)
        return page

    def _build_season_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        layout.addWidget(QLabel("Main goal:"))
        self.input_goal = QTextEdit()
        self.input_goal.setPlaceholderText(
            "e.g. Finish the brevet comfortably, improve climbing"
        )
        self.input_goal.setFixedHeight(60)
        layout.addWidget(self.input_goal)

        layout.addWidget(
            _hint(
                "Events and goal dates this season. Tick exactly one as the plan "
                "target: a race, or a date you want to reach a goal by (e.g. 'End of "
                "winter FTP block'; describe the goal in the description). The plan "
                "runs until the target; earlier entries are built into the plan, later "
                "ones are context only."
            )
        )
        self.events_table = QTableWidget(0, 5)
        self.events_table.setHorizontalHeaderLabels(
            ["Target", "Name", "Date", "Priority", "Description"]
        )
        if header := self.events_table.horizontalHeader():
            header.setStretchLastSection(True)
        if vh := self.events_table.verticalHeader():
            vh.setVisible(False)
        self.events_table.itemChanged.connect(self._on_event_item_changed)
        layout.addWidget(self.events_table, 1)

        row = QHBoxLayout()
        btn_add = QPushButton("Add event")
        btn_add.clicked.connect(lambda: self._add_event_row({}))
        btn_remove = QPushButton("Remove selected")
        btn_remove.clicked.connect(self._remove_event_row)
        row.addWidget(btn_add)
        row.addWidget(btn_remove)
        row.addStretch(1)
        layout.addLayout(row)
        return page

    def _build_background_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(
            _hint(
                "Anything else the coach should know: past achievements, injuries, "
                "recent breaks, constraints, preferences — and periods without "
                "training (holidays, travel) or changes to your schedule."
            )
        )
        self.input_background = QTextEdit()
        layout.addWidget(self.input_background, 1)
        return page

    def _build_review_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        top = QHBoxLayout()
        self.review_status = QLabel()
        self.review_status.setWordWrap(True)
        self.review_status.setStyleSheet("color: grey; font-style: italic;")
        top.addWidget(self.review_status, 1)
        self.btn_rerun = QPushButton("Re-run")
        self.btn_rerun.clicked.connect(self._start_review)
        top.addWidget(self.btn_rerun)
        layout.addLayout(top)

        self.summary_label = QLabel("Recent training summary (editable):")
        layout.addWidget(self.summary_label)
        self.input_summary = QTextEdit()
        self.input_summary.setFixedHeight(140)
        layout.addWidget(self.input_summary)

        layout.addWidget(QLabel("Questions from the coach (leave empty to skip):"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.questions_container = QWidget()
        self.questions_layout = QVBoxLayout(self.questions_container)
        self.questions_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(self.questions_container)
        layout.addWidget(scroll, 1)
        return page

    def _build_final_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("This is the planning context sent to the coach:"))
        self.context_view = QTextBrowser()
        layout.addWidget(self.context_view, 1)
        self.btn_run = QPushButton("Adapt plan" if self.adapt_mode else "Generate Plan")
        self.btn_run.clicked.connect(self._on_run)
        layout.addWidget(self.btn_run)
        return page

    # ------------------------------------------------------------------ #
    # Navigation                                                           #
    # ------------------------------------------------------------------ #

    def _go_to(self, index: int) -> None:
        if not 0 <= index < self.stack.count():
            return
        self._collect_all()
        self.stack.setCurrentIndex(index)
        self.step_label.setText(
            f"Step {index + 1} of {len(self._step_titles)} — {self._step_titles[index]}"
        )
        if (
            index == _REVIEW_STEP
            and not self._review_done
            and not self._review_running()
        ):
            self._start_review()
        if index == _FINAL_STEP:
            self._refresh_final_step()
        self._update_buttons()

    def _review_running(self) -> bool:
        return self._review_worker is not None and self._review_worker.isRunning()

    def _update_buttons(self) -> None:
        busy = self._review_running()
        index = self.stack.currentIndex()
        self.btn_back.setEnabled(not busy and index > 0)
        self.btn_next.setEnabled(not busy and index < self.stack.count() - 1)
        self.btn_save.setEnabled(not busy)
        self.btn_cancel.setEnabled(not busy)
        self.btn_rerun.setEnabled(not busy)
        self.input_summary.setEnabled(not busy)
        self.questions_container.setEnabled(not busy)
        self.btn_run.setEnabled(not busy and self._review_done)

    # ------------------------------------------------------------------ #
    # Load / collect                                                       #
    # ------------------------------------------------------------------ #

    def _load_all(self) -> None:
        g = self.goals
        self.spin_age.setValue(int(g.get("age_years") or 0))
        self.spin_weight.setValue(int(g.get("weight_kg") or 0))
        self.combo_gender.setCurrentText(g.get("gender") or _GENDERS[0])
        self.spin_ftp.setValue(int(g.get("current_ftp_watts") or 0))
        write_optional_date(self.date_ftp_tested, g.get("ftp_tested_on"))
        self.spin_max_hr.setValue(int(g.get("max_hr_bpm") or 0))
        self.combo_level.setCurrentText(g.get("experience_level") or "Intermediate")

        availability = g.get("availability") or {}
        for key, (rest, minutes) in self._availability_rows.items():
            day = availability.get(key) or {}
            rest.setChecked(bool(day.get("rest")))
            minutes.setValue(int(day.get("max_minutes") or 60))
        write_optional_date(self.date_outdoor_from, g.get("outdoor_from"))
        self.spin_max_indoor.setValue(int(g.get("max_indoor_minutes") or 0))

        self.input_goal.setPlainText(g.get("main_goal") or "")
        for event in g.get("events") or []:
            self._add_event_row(event)

        self.input_background.setPlainText(g.get("background") or "")

        self.review_status.setText("The coach review runs when you reach this step.")

    def _collect_all(self) -> None:
        g = self.goals
        athlete = {
            "age_years": self.spin_age.value() or None,
            "weight_kg": self.spin_weight.value() or None,
            "gender": self.combo_gender.currentText(),
            "current_ftp_watts": self.spin_ftp.value() or None,
            "ftp_tested_on": read_optional_date(self.date_ftp_tested),
            "max_hr_bpm": self.spin_max_hr.value() or None,
            "experience_level": self.combo_level.currentText(),
        }
        for key, value in athlete.items():
            if value is None:
                g.pop(key, None)
            else:
                g[key] = value

        g["availability"] = {
            key: {"rest": rest.isChecked(), "max_minutes": minutes.value()}
            for key, (rest, minutes) in self._availability_rows.items()
        }
        season_settings = {
            "outdoor_from": read_optional_date(self.date_outdoor_from),
            "max_indoor_minutes": self.spin_max_indoor.value() or None,
        }
        for key, value in season_settings.items():
            if value is None:
                g.pop(key, None)
            else:
                g[key] = value

        g["main_goal"] = self.input_goal.toPlainText().strip()
        g["events"] = self._collect_events()
        g["background"] = self.input_background.toPlainText().strip()

        if self._review_done:
            summary = g.get("history_summary") or {}
            summary["text"] = self.input_summary.toPlainText().strip()
            g["history_summary"] = summary
            for item, edit in zip(g.get("clarifications") or [], self._answer_edits):
                item["answer"] = edit.text().strip()

    # ------------------------------------------------------------------ #
    # Season table                                                         #
    # ------------------------------------------------------------------ #

    def _add_event_row(self, event: dict) -> None:
        self._updating_targets = True
        row = self.events_table.rowCount()
        self.events_table.insertRow(row)

        # While adapting, the plan target is fixed: no row can change it.
        is_target = bool(event.get("target"))
        target = QTableWidgetItem()
        target_flags = Qt.ItemFlag.ItemIsEnabled
        if not self.adapt_mode:
            target_flags |= Qt.ItemFlag.ItemIsUserCheckable
        target.setFlags(target_flags)
        target.setCheckState(
            Qt.CheckState.Checked if is_target else Qt.CheckState.Unchecked
        )
        self.events_table.setItem(row, _COL_TARGET, target)
        name = QTableWidgetItem(event.get("name", ""))
        if self.adapt_mode and is_target:
            name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.events_table.setItem(row, _COL_NAME, name)

        date_edit = QDateEdit()
        date_edit.setCalendarPopup(True)
        date_edit.setDisplayFormat("yyyy-MM-dd")
        parsed = QDate.fromString(event.get("date") or "", "yyyy-MM-dd")
        date_edit.setDate(
            parsed if parsed.isValid() else QDate.currentDate().addMonths(3)
        )
        date_edit.setEnabled(not (self.adapt_mode and is_target))
        self.events_table.setCellWidget(row, _COL_DATE, date_edit)

        priority = QComboBox()
        priority.addItems(PRIORITIES)
        priority.setCurrentText(event.get("priority") or "A")
        self.events_table.setCellWidget(row, _COL_PRIORITY, priority)

        self.events_table.setItem(
            row, _COL_DESCRIPTION, QTableWidgetItem(event.get("description", ""))
        )
        self._updating_targets = False

    def _remove_event_row(self) -> None:
        row = self.events_table.currentRow()
        if row < 0:
            return
        target = self.events_table.item(row, _COL_TARGET)
        if (
            self.adapt_mode
            and target is not None
            and target.checkState() == Qt.CheckState.Checked
        ):
            QMessageBox.information(
                self,
                "Plan target",
                "The plan target can't be changed while adapting; start a new plan "
                "via Plan… instead.",
            )
            return
        self.events_table.removeRow(row)

    def _on_event_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_targets or item.column() != _COL_TARGET:
            return
        if item.checkState() != Qt.CheckState.Checked:
            return
        self._updating_targets = True
        for row in range(self.events_table.rowCount()):
            other = self.events_table.item(row, _COL_TARGET)
            if other is not None and other is not item:
                other.setCheckState(Qt.CheckState.Unchecked)
        self._updating_targets = False

    def _collect_events(self) -> list[dict]:
        events = []
        for row in range(self.events_table.rowCount()):
            target = self.events_table.item(row, _COL_TARGET)
            name = self.events_table.item(row, _COL_NAME)
            description = self.events_table.item(row, _COL_DESCRIPTION)
            date_edit = self.events_table.cellWidget(row, _COL_DATE)
            priority = self.events_table.cellWidget(row, _COL_PRIORITY)
            events.append(
                {
                    "name": name.text().strip() if name else "",
                    "date": date_edit.date().toString("yyyy-MM-dd")
                    if isinstance(date_edit, QDateEdit)
                    else "",
                    "priority": priority.currentText()
                    if isinstance(priority, QComboBox)
                    else "A",
                    "description": description.text().strip() if description else "",
                    "target": target is not None
                    and target.checkState() == Qt.CheckState.Checked,
                }
            )
        return events

    # ------------------------------------------------------------------ #
    # AI review                                                            #
    # ------------------------------------------------------------------ #

    def _start_review(self) -> None:
        if self._review_running():
            return
        self._collect_all()
        self.review_status.setText(
            "The coach is reviewing your recent activities and planning context — "
            "this may take a minute…"
        )
        self.review_status.setStyleSheet("color: grey; font-style: italic;")
        worker = PlanningReviewWorker(
            copy.deepcopy(self.goals), self.activity_client, self.adapt_mode
        )
        worker.finished.connect(self._on_review_finished)
        worker.error_occurred.connect(self._on_review_error)
        self._review_worker = worker
        worker.start()
        self._update_buttons()

    def _on_review_finished(self, review: PlanningReview) -> None:
        today = datetime.date.today().isoformat()
        self.goals["history_summary"] = {
            "text": review.history_summary,
            "created_on": today,
        }
        self.goals["clarifications"] = [
            {"question": q["question"], "rationale": q["rationale"], "answer": ""}
            for q in review.questions
        ]
        self._review_done = True
        self.summary_label.setText(f"Recent training summary as of {today} (editable):")
        self.input_summary.setPlainText(review.history_summary)
        self._render_questions()
        self.review_status.setText(
            "Review complete. Edit the summary if something is off, answer what you "
            "can, then continue."
        )
        self.review_status.setStyleSheet("color: grey; font-style: italic;")
        self._update_buttons()

    def _on_review_error(self, error: str) -> None:
        self.review_status.setText(
            f"The review failed: {error}\nUse Re-run to try again."
        )
        self.review_status.setStyleSheet("color: #b00020;")
        self._update_buttons()

    def _render_questions(self) -> None:
        while self.questions_layout.count():
            child = self.questions_layout.takeAt(0)
            if child is not None and (widget := child.widget()) is not None:
                widget.deleteLater()
        self._answer_edits = []
        clarifications = self.goals.get("clarifications") or []
        if not clarifications:
            self.questions_layout.addWidget(QLabel("The coach has no questions."))
            return
        for i, item in enumerate(clarifications, start=1):
            question = QLabel(f"<b>{i}. {item['question']}</b>")
            question.setWordWrap(True)
            rationale = QLabel(item.get("rationale", ""))
            rationale.setWordWrap(True)
            rationale.setStyleSheet("color: grey; font-style: italic;")
            answer = QLineEdit(item.get("answer", ""))
            answer.setPlaceholderText("Your answer (optional)")
            self.questions_layout.addWidget(question)
            self.questions_layout.addWidget(rationale)
            self.questions_layout.addWidget(answer)
            self._answer_edits.append(answer)

    # ------------------------------------------------------------------ #
    # Final step / persistence                                             #
    # ------------------------------------------------------------------ #

    def _refresh_final_step(self) -> None:
        context = render_planning_context(
            self.goals, "Planning context", datetime.date.today()
        )
        self.context_view.setHtml(
            render_markdown_html(context or "_No planning context entered yet._")
        )

    def _validate_target(self) -> str | None:
        targets = [e for e in self.goals.get("events") or [] if e.get("target")]
        if len(targets) != 1:
            return "Mark exactly one entry as the plan target in the Season step."
        dates = plan_dates(self.goals, datetime.date.today())
        if dates is None or dates.days <= 0:
            return (
                "The plan target must be dated after the plan start (tomorrow); "
                "plans never schedule anything for today."
            )
        return None

    def _on_run(self) -> None:
        self._collect_all()
        if not self._review_done:
            return
        if problem := self._validate_target():
            QMessageBox.warning(self, "Plan target missing", problem)
            return
        if not self.adapt_mode and PLAN_ORIGINAL_PATH.exists():
            confirm = QMessageBox.question(
                self,
                "Regenerate plan?",
                "Generating a new plan replaces the current session list and "
                "permanently deletes the plan and all logged session "
                "completions.\n\nContinue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
        save_goals(self.goals)
        self.run_requested = True
        self.accept()

    def _on_save_close(self) -> None:
        self._collect_all()
        save_goals(self.goals)
        self.accept()

    def reject(self) -> None:
        # Destroying a running QThread aborts the process, so the dialog stays
        # open until the review call returns.
        if self._review_running():
            return
        super().reject()

    def closeEvent(self, event: QCloseEvent | None) -> None:
        if self._review_running() and event is not None:
            event.ignore()
            return
        super().closeEvent(event)
