"""Training tab — AI plan generation, adaptation, and coaching chat"""

from datetime import date

import markdown as md

from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QSplitter,
    QPushButton,
    QLabel,
    QLineEdit,
    QTextEdit,
    QSpinBox,
    QFormLayout,
    QTabWidget,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QBrush

from src.ai import ChatSession, PLAN_ORIGINAL_PATH, PLAN_ADAPTED_PATH
from src.data.calendar import (
    STATUS_COMPLETED,
    STATUS_MISSED,
    STATUS_TODAY,
    load_snapshot,
    session_status,
)
from src.data.intervals_api import IntervalsClient
from src.goals import load_goals, plan_dates, target_event, update_goals
from .common import (
    make_optional_date_edit,
    read_optional_date,
    render_markdown_html,
    with_clear_button,
    write_optional_date,
)
from .planning_window import PlanningWindow
from .workers import (
    CalendarSyncWorker,
    ChatWorker,
    PlanAdaptorWorker,
    PlanGeneratorWorker,
)

_STATUS_COLORS = {
    STATUS_COMPLETED: QColor(200, 235, 200),  # soft green
    STATUS_MISSED: QColor(235, 200, 200),  # soft red
    STATUS_TODAY: QColor(200, 220, 245),  # soft blue
}


LABEL_STYLE_HEADER = "font-weight: bold; font-size: 14px;"
LABEL_STYLE_SUBHEADER = "font-weight: bold;"


class TrainingTab(QWidget):
    def __init__(self, activity_client: IntervalsClient):
        super().__init__()
        self.activity_client = activity_client
        self.chat_session = ChatSession()
        self._active_worker: (
            PlanGeneratorWorker | PlanAdaptorWorker | ChatWorker | None
        ) = None
        self._sync_worker: CalendarSyncWorker | None = None
        self._busy = False
        self._syncing = False
        self._stream_text_start: int | None = None
        self._loading_goals = False
        self._init_ui()
        self._load_existing_plans()
        self._load_sessions_table()
        self._load_goals()
        self._connect_autosave()
        self._start_sync()

    # ------------------------------------------------------------------ #
    # UI construction                                                      #
    # ------------------------------------------------------------------ #

    def _init_ui(self) -> None:
        root = QHBoxLayout(self)

        root.addWidget(self._build_left_panel(), 0)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self._build_plan_viewer())
        splitter.addWidget(self._build_chat_panel())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        root.addWidget(splitter, 1)

    def _build_left_panel(self) -> QWidget:
        panel = QWidget()
        panel.setFixedWidth(340)
        layout = QVBoxLayout(panel)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        header = QLabel("Training Goals")
        header.setStyleSheet(LABEL_STYLE_HEADER)
        layout.addWidget(header)

        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)

        self.spin_age = QSpinBox()
        self.spin_age.setRange(0, 100)
        self.spin_age.setSuffix(" yrs  (0 = unknown)")
        form.addRow("Age:", self.spin_age)

        self.spin_weight = QSpinBox()
        self.spin_weight.setRange(0, 200)
        self.spin_weight.setSuffix(" kg  (0 = unknown)")
        form.addRow("Weight:", self.spin_weight)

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

        self.label_target = QLabel()
        self.label_target.setWordWrap(True)
        form.addRow("Plan target:", self.label_target)
        self.label_event_date = QLabel()
        form.addRow("Event date:", self.label_event_date)
        self.label_weeks = QLabel()
        form.addRow("Weeks to event:", self.label_weeks)
        self.label_goal = QLabel()
        self.label_goal.setWordWrap(True)
        form.addRow("Main goal:", self.label_goal)

        layout.addLayout(form)
        layout.addSpacing(12)

        self.btn_plan = QPushButton("Plan…")
        self.btn_plan.setToolTip(
            "Open the planning window to edit availability, season and background, "
            "review with the coach, and generate a plan."
        )
        self.btn_plan.clicked.connect(self._on_plan)
        layout.addWidget(self.btn_plan)

        self.btn_adapt = QPushButton("Adapt plan…")
        self.btn_adapt.clicked.connect(self._on_adapt)
        layout.addWidget(self.btn_adapt)

        self.btn_sync = QPushButton("Sync with intervals.icu")
        self.btn_sync.setToolTip(
            "Upload a pending session list (if a previous upload failed) and fetch "
            "the current calendar state."
        )
        self.btn_sync.clicked.connect(self._start_sync)
        layout.addWidget(self.btn_sync)

        self.sync_label = QLabel("")
        self.sync_label.setWordWrap(True)
        self.sync_label.setStyleSheet("color: grey;")
        layout.addWidget(self.sync_label)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: grey; font-style: italic;")
        layout.addSpacing(8)
        layout.addWidget(self.status_label)

        return panel

    def _build_plan_viewer(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)

        header = QLabel("Training Plan")
        header.setStyleSheet(LABEL_STYLE_HEADER)
        layout.addWidget(header)

        self.plan_tabs = QTabWidget()

        self.original_plan_view = QTextEdit()
        self.original_plan_view.setReadOnly(True)
        self.original_plan_view.setPlaceholderText(
            "No plan yet. Click Plan… to set up your planning context and generate a plan."
        )
        self.plan_tabs.addTab(self.original_plan_view, "Original")

        self.adapted_plan_view = QTextEdit()
        self.adapted_plan_view.setReadOnly(True)
        self.adapted_plan_view.setPlaceholderText(
            "No adapted plan yet. Click Adapt plan… after completing some workouts."
        )
        self.plan_tabs.addTab(self.adapted_plan_view, "Adapted")

        sessions_widget = QWidget()
        sessions_layout = QVBoxLayout(sessions_widget)
        sessions_layout.setContentsMargins(0, 0, 0, 0)
        sessions_splitter = QSplitter(Qt.Orientation.Vertical)

        self.sessions_table = QTableWidget()
        self.sessions_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.sessions_table.setSortingEnabled(True)
        self.sessions_table.setAlternatingRowColors(True)
        self.sessions_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.sessions_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        if vh := self.sessions_table.verticalHeader():
            vh.setVisible(False)
        self.sessions_table.itemSelectionChanged.connect(self._on_session_selected)
        sessions_splitter.addWidget(self.sessions_table)

        self.session_detail = QTextEdit()
        self.session_detail.setReadOnly(True)
        self.session_detail.setPlaceholderText(
            "Select a session to see the full protocol."
        )
        self.session_detail.setMaximumHeight(140)
        sessions_splitter.addWidget(self.session_detail)
        sessions_splitter.setStretchFactor(0, 4)
        sessions_splitter.setStretchFactor(1, 1)

        sessions_layout.addWidget(sessions_splitter)
        self.plan_tabs.addTab(sessions_widget, "Sessions")

        layout.addWidget(self.plan_tabs)
        return widget

    def _build_chat_panel(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)

        header = QLabel("Chat with your Coach")
        header.setStyleSheet(LABEL_STYLE_HEADER)
        layout.addWidget(header)

        self.chat_display = QTextEdit()
        self.chat_display.setReadOnly(True)
        self.chat_display.setPlaceholderText(
            "Ask your coach anything about the plan or your progress."
        )
        layout.addWidget(self.chat_display, 1)

        input_row = QHBoxLayout()
        self.chat_input = QLineEdit()
        self.chat_input.setPlaceholderText("Type a message…")
        self.chat_input.returnPressed.connect(self._on_send)
        input_row.addWidget(self.chat_input, 1)

        self.btn_send = QPushButton("Send")
        self.btn_send.clicked.connect(self._on_send)
        input_row.addWidget(self.btn_send)

        layout.addLayout(input_row)
        return widget

    # ------------------------------------------------------------------ #
    # Plan generation                                                      #
    # ------------------------------------------------------------------ #

    def _on_plan(self) -> None:
        window = PlanningWindow(self.activity_client, self)
        window.exec()
        self._load_goals()
        self.chat_session.reload_plans()
        if window.run_requested:
            self._start_generation()

    def _start_generation(self) -> None:
        self._set_busy(True, "Starting…")
        worker = PlanGeneratorWorker(load_goals(), self.activity_client)
        worker.status_update.connect(self.status_label.setText)
        worker.finished.connect(self._on_plan_generated)
        worker.error_occurred.connect(self._on_error)
        worker.upload_failed.connect(self._on_upload_failed)
        worker.finished.connect(lambda: self._set_busy(False, ""))
        worker.error_occurred.connect(lambda: self._set_busy(False, ""))
        self._active_worker = worker
        worker.start()

    def _on_plan_generated(self, plan: str) -> None:
        self.original_plan_view.setHtml(self._render_markdown(plan))
        self.adapted_plan_view.clear()  # adapted plan was just invalidated/deleted
        self._load_sessions_table()
        self.plan_tabs.setCurrentIndex(0)
        self.chat_session.reload_plans()
        self._append_chat_system("Training plan generated. You can now chat about it.")

    # ------------------------------------------------------------------ #
    # Plan adaptation                                                      #
    # ------------------------------------------------------------------ #

    def _on_adapt(self) -> None:
        if not PLAN_ORIGINAL_PATH.exists():
            QMessageBox.warning(
                self, "No Plan", "Generate a training plan first before adapting it."
            )
            return
        # Checked before the worker starts, so no paid call runs without a target.
        if plan_dates(load_goals(), date.today()) is None:
            QMessageBox.warning(
                self,
                "No Plan Target",
                "Set a plan target in Plan… first — the adapted plan needs a date "
                "to plan toward.",
            )
            return

        window = PlanningWindow(self.activity_client, self, adapt_mode=True)
        window.exec()
        self._load_goals()
        self.chat_session.reload_plans()
        if window.run_requested:
            self._start_adaptation()

    def _start_adaptation(self) -> None:
        self._set_busy(
            True,
            "Syncing the calendar, querying recent activities and adapting the plan "
            "— this may take a minute…",
        )
        worker = PlanAdaptorWorker(self.activity_client)
        worker.finished.connect(self._on_plan_adapted)
        worker.error_occurred.connect(self._on_error)
        worker.sessions_failed.connect(self._on_sessions_failed)
        worker.upload_failed.connect(self._on_upload_failed)
        worker.finished.connect(lambda: self._set_busy(False, ""))
        worker.error_occurred.connect(lambda: self._set_busy(False, ""))
        self._active_worker = worker
        worker.start()

    def _on_plan_adapted(self, plan: str) -> None:
        self.adapted_plan_view.setHtml(self._render_markdown(plan))
        self.plan_tabs.setCurrentIndex(1)
        self.chat_session.reload_plans()
        self._load_sessions_table()
        self._append_chat_system(
            "Adapted plan ready. Ask your coach about the changes."
        )

    def _on_sessions_failed(self) -> None:
        QMessageBox.warning(
            self,
            "Session List Not Updated",
            "The adapted plan was saved, but generating the updated session "
            "list failed, so nothing was uploaded to intervals.icu. The calendar "
            "keeps the previous sessions until the next successful adaptation.",
        )

    def _on_upload_failed(self, error: str) -> None:
        self._update_sync_label(error)
        QMessageBox.warning(
            self,
            "Upload to intervals.icu Failed",
            "The plan and its session list were saved, but uploading the sessions "
            f'to intervals.icu failed:\n\n{error}\n\nUse "Sync with intervals.icu" '
            "to retry the upload.",
        )

    # ------------------------------------------------------------------ #
    # Calendar sync                                                        #
    # ------------------------------------------------------------------ #

    def _start_sync(self) -> None:
        if self._busy or self._syncing:
            return
        self._syncing = True
        self.btn_sync.setEnabled(False)
        self.btn_plan.setEnabled(False)
        self.btn_adapt.setEnabled(False)
        self.sync_label.setText("Syncing with intervals.icu…")
        worker = CalendarSyncWorker(self.activity_client)
        worker.finished.connect(self._on_sync_finished)
        worker.error_occurred.connect(self._on_sync_error)
        self._sync_worker = worker
        worker.start()

    def _on_sync_finished(self, _snapshot: object) -> None:
        self._syncing = False
        self._load_sessions_table()
        self._update_sync_label()
        self._set_busy(False, self.status_label.text())

    def _on_sync_error(self, error: str) -> None:
        self._syncing = False
        self._update_sync_label(error)
        self._set_busy(False, self.status_label.text())

    def _update_sync_label(self, error: str | None = None) -> None:
        synced_at = load_snapshot().get("synced_at")
        last = (
            f"last synced {synced_at.replace('T', ' ')}"
            if synced_at
            else "never synced"
        )
        if error:
            self.sync_label.setText(
                f"intervals.icu sync failed — showing the last snapshot ({last}).\n{error}"
            )
            self.sync_label.setStyleSheet("color: #b00020;")
        else:
            self.sync_label.setText(f"Calendar {last}.")
            self.sync_label.setStyleSheet("color: grey;")

    # ------------------------------------------------------------------ #
    # Chat                                                                 #
    # ------------------------------------------------------------------ #

    def _on_send(self) -> None:
        text = self.chat_input.text().strip()
        if not text:
            return
        if self._active_worker and self._active_worker.isRunning():
            return

        self.chat_input.clear()
        self._append_chat_user(text)
        self.chat_session.add_user_message(text)

        self._set_chat_input_enabled(False)
        self._append_chat_assistant_start()

        worker = ChatWorker(self.chat_session, self.activity_client)
        worker.chunk_received.connect(self._on_chat_chunk)
        worker.tool_status.connect(self._on_chat_tool_status)
        worker.finished.connect(self._on_chat_finished)
        worker.error_occurred.connect(self._on_chat_error)
        self._active_worker = worker
        worker.start()

    def _on_chat_tool_status(self, message: str) -> None:
        self.chat_display.append(f"<i>({message})</i>")

    def _on_chat_chunk(self, chunk: str) -> None:
        cursor = self.chat_display.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        if self._stream_text_start is None:
            self._stream_text_start = cursor.position()
        cursor.insertText(chunk)
        self.chat_display.setTextCursor(cursor)
        self.chat_display.ensureCursorVisible()

    def _on_chat_finished(self, full_response: str) -> None:
        self.chat_session.add_assistant_message(full_response)
        if self._stream_text_start is not None:
            cursor = self.chat_display.textCursor()
            cursor.setPosition(self._stream_text_start)
            cursor.movePosition(cursor.MoveOperation.End, cursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
            cursor.insertHtml(
                md.markdown(full_response, extensions=["tables", "fenced_code"])
            )
            self._stream_text_start = None
        self.chat_display.append("")
        self._set_chat_input_enabled(True)

    def _on_chat_error(self, error: str) -> None:
        self._append_chat_system(f"Error: {error}")
        self._set_chat_input_enabled(True)

    # ------------------------------------------------------------------ #
    # Helpers                                                              #
    # ------------------------------------------------------------------ #

    def _load_sessions_table(self) -> None:
        sessions = load_snapshot().get("sessions") or []
        headers = [
            "Date",
            "Week",
            "Phase",
            "Session",
            "Setting",
            "Duration",
            "Status",
            "Activity date",
        ]
        today = date.today()
        read_only = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled

        self.sessions_table.setSortingEnabled(False)
        self.sessions_table.clearContents()
        self.sessions_table.setRowCount(len(sessions))
        self.sessions_table.setColumnCount(len(headers))
        self.sessions_table.setHorizontalHeaderLabels(headers)

        for row_idx, session in enumerate(sessions):
            status = session_status(session, today)
            duration = session.get("duration_min")
            values = [
                session.get("date") or "",
                session.get("week") or "",
                session.get("phase") or "",
                session.get("name") or "",
                session.get("setting") or "",
                f"{duration} min" if duration else "",
                status,
                session.get("activity_date") or "",
            ]
            color = _STATUS_COLORS.get(status)
            for col_idx, val in enumerate(values):
                item = QTableWidgetItem(str(val))
                if col_idx == 0:
                    item.setData(Qt.ItemDataRole.UserRole, session)
                item.setFlags(read_only)
                if color:
                    item.setBackground(QBrush(color))
                self.sessions_table.setItem(row_idx, col_idx, item)

        self.sessions_table.setSortingEnabled(True)
        self.sessions_table.resizeColumnsToContents()
        header = self.sessions_table.horizontalHeader()
        if header:
            header.setStretchLastSection(True)
        self.session_detail.clear()

    def _on_session_selected(self) -> None:
        row_idx = self.sessions_table.currentRow()
        if row_idx < 0:
            self.session_detail.clear()
            return
        item = self.sessions_table.item(row_idx, 0)
        if item is None:
            return
        session = item.data(Qt.ItemDataRole.UserRole)
        if not session:
            return
        self.session_detail.setPlainText(session.get("description") or "")

    def _load_existing_plans(self) -> None:
        if PLAN_ORIGINAL_PATH.exists():
            self.original_plan_view.setHtml(
                self._render_markdown(PLAN_ORIGINAL_PATH.read_text())
            )
        if PLAN_ADAPTED_PATH.exists():
            self.adapted_plan_view.setHtml(
                self._render_markdown(PLAN_ADAPTED_PATH.read_text())
            )

    def _render_markdown(self, text: str) -> str:
        return render_markdown_html(text)

    def _connect_autosave(self) -> None:
        for signal in (
            self.spin_age.valueChanged,
            self.spin_weight.valueChanged,
            self.spin_ftp.valueChanged,
            self.date_ftp_tested.dateChanged,
            self.spin_max_hr.valueChanged,
        ):
            signal.connect(self._autosave_goals)

    def _autosave_goals(self) -> None:
        if self._loading_goals:
            return
        # Partial update: only the quick-edit keys, so window-only fields survive.
        update_goals(
            {
                "age_years": self.spin_age.value() or None,
                "weight_kg": self.spin_weight.value() or None,
                "current_ftp_watts": self.spin_ftp.value() or None,
                "ftp_tested_on": read_optional_date(self.date_ftp_tested),
                "max_hr_bpm": self.spin_max_hr.value() or None,
            }
        )

    def _load_goals(self) -> None:
        goals = load_goals()
        self._loading_goals = True
        self.spin_age.setValue(int(goals.get("age_years") or 0))
        self.spin_weight.setValue(int(goals.get("weight_kg") or 0))
        self.spin_ftp.setValue(int(goals.get("current_ftp_watts") or 0))
        write_optional_date(self.date_ftp_tested, goals.get("ftp_tested_on"))
        self.spin_max_hr.setValue(int(goals.get("max_hr_bpm") or 0))
        self._loading_goals = False

        event = target_event(goals)
        dates = plan_dates(goals, date.today())
        self.label_target.setText(
            (event.get("name") or "Unnamed event") if event else "— (set in Plan…)"
        )
        self.label_event_date.setText(dates.event.isoformat() if dates else "—")
        self.label_weeks.setText(str(dates.weeks) if dates and dates.days > 0 else "—")
        self.label_goal.setText(goals.get("main_goal") or "—")

    def _set_busy(self, busy: bool, message: str) -> None:
        self._busy = busy
        self.btn_plan.setEnabled(not busy and not self._syncing)
        self.btn_adapt.setEnabled(not busy and not self._syncing)
        self.btn_sync.setEnabled(not busy and not self._syncing)
        self.status_label.setText(message)

    def _set_chat_input_enabled(self, enabled: bool) -> None:
        self.chat_input.setEnabled(enabled)
        self.btn_send.setEnabled(enabled)

    def _append_chat_user(self, text: str) -> None:
        self.chat_display.append(f"<b>You:</b> {text}\n")

    def _append_chat_assistant_start(self) -> None:
        self.chat_display.append("<b>Coach:</b> ")
        self._stream_text_start = None  # set lazily on first chunk

    def _append_chat_system(self, text: str) -> None:
        self.chat_display.append(f"<i>{text}</i>\n")

    def _on_error(self, error: str) -> None:
        QMessageBox.critical(self, "Error", error)
