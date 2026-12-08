"""Background QThread workers for AI operations — keeps the UI responsive"""

import datetime
import logging
from typing import Any

from PyQt6.QtCore import QThread, pyqtSignal

from src.ai.client import get_client
from src.ai.plan_generator import (
    generate_plan,
    generate_sessions,
    clear_derived_plan_data,
)
from src.ai.plan_adaptor import (
    adapt_plan,
    adapt_sessions,
    build_session_log,
    current_plan_text,
)
from src.ai.chat_session import ChatSession
from src.ai.planning_review import AdaptContext, run_planning_review
from src.ai.tools import TOOLS, TOOL_STATUS_MESSAGES, execute_tools
from src.constants import AI_MODEL
from src.data.calendar import sync_calendar, upload_current_sessions
from src.data.intervals_api import IntervalsClient

logger = logging.getLogger(__name__)


def _upload_and_sync(activity_client: IntervalsClient) -> dict:
    today = datetime.date.today()
    upload_current_sessions(activity_client, today)
    return sync_calendar(activity_client, today)


class CalendarSyncWorker(QThread):
    """Retries a pending upload, then pulls the calendar state into the snapshot."""

    finished = pyqtSignal(object)
    error_occurred = pyqtSignal(str)

    def __init__(self, activity_client: IntervalsClient):
        super().__init__()
        self.activity_client = activity_client

    def run(self) -> None:
        try:
            snapshot = sync_calendar(self.activity_client, datetime.date.today())
        except Exception as exc:
            logger.exception("calendar sync failed")
            self.error_occurred.emit(str(exc))
            return
        self.finished.emit(snapshot)


class PlanGeneratorWorker(QThread):
    """Generates a training plan and its session list, then uploads it to intervals.icu."""

    status_update = pyqtSignal(str)
    finished = pyqtSignal(str)
    error_occurred = pyqtSignal(str)
    upload_failed = pyqtSignal(str)

    def __init__(self, goals: dict, activity_client: IntervalsClient):
        super().__init__()
        self.goals = goals
        self.activity_client = activity_client

    def run(self) -> None:
        try:
            self.status_update.emit("Generating training plan…")
            plan = generate_plan(self.goals)
            self.status_update.emit("Generating session list…")
            generate_sessions(plan, self.goals)
            # The new plan invalidates any adapted plan and the old snapshot.
            clear_derived_plan_data()
        except Exception as exc:
            self.error_occurred.emit(str(exc))
            return

        upload_error = None
        try:
            self.status_update.emit("Uploading sessions to intervals.icu…")
            _upload_and_sync(self.activity_client)
        except Exception as exc:
            logger.exception("upload after plan generation failed")
            upload_error = str(exc)

        # finished first, so the plan is on screen before the modal warning.
        self.finished.emit(plan)
        if upload_error is not None:
            self.upload_failed.emit(upload_error)


class PlanningReviewWorker(QThread):
    """Runs the planning question round (history summary + clarifying questions)."""

    finished = pyqtSignal(object)
    error_occurred = pyqtSignal(str)

    def __init__(
        self, goals: dict, activity_client: IntervalsClient, adapt_mode: bool = False
    ):
        super().__init__()
        self.goals = goals
        self.activity_client = activity_client
        self.adapt_mode = adapt_mode

    def run(self) -> None:
        try:
            adapt = None
            if self.adapt_mode:
                # The review judges adherence from the session log, so the
                # snapshot must be current.
                today = datetime.date.today()
                sync_calendar(self.activity_client, today)
                adapt = AdaptContext(current_plan_text(), build_session_log(today))
            review = run_planning_review(self.goals, self.activity_client, adapt)
        except Exception as exc:
            logger.exception("planning review failed")
            self.error_occurred.emit(str(exc))
            return
        self.finished.emit(review)


class PlanAdaptorWorker(QThread):
    """Syncs the calendar, runs the agentic plan adaptation, and uploads the adapted sessions."""

    finished = pyqtSignal(str)
    error_occurred = pyqtSignal(str)
    sessions_failed = pyqtSignal()
    upload_failed = pyqtSignal(str)

    def __init__(self, activity_client: IntervalsClient):
        super().__init__()
        self.activity_client = activity_client

    def run(self) -> None:
        try:
            # The adaptor reads completion state from the snapshot, so it must be current.
            sync_calendar(self.activity_client, datetime.date.today())
            plan = adapt_plan(self.activity_client)
        except Exception as exc:
            logger.exception("plan adaptor failed")
            self.error_occurred.emit(str(exc))
            return

        sessions_failed = False
        upload_error = None
        try:
            adapt_sessions(plan)
        except Exception:
            logger.exception(
                "session list generation failed after successful plan adaptation"
            )
            sessions_failed = True

        if not sessions_failed:
            try:
                _upload_and_sync(self.activity_client)
            except Exception as exc:
                logger.exception("upload after plan adaptation failed")
                upload_error = str(exc)

        # Emit finished first so the adapted plan is on screen before the
        # (modal) warning appears — otherwise the user sees a dialog with no
        # context yet.
        self.finished.emit(plan)
        if sessions_failed:
            self.sessions_failed.emit()
        elif upload_error is not None:
            self.upload_failed.emit(upload_error)


class ChatWorker(QThread):
    """Streams a coaching chat response, executing activity-data tool calls as needed."""

    chunk_received = pyqtSignal(str)
    tool_status = pyqtSignal(str)
    finished = pyqtSignal(str)
    error_occurred = pyqtSignal(str)

    def __init__(self, session: ChatSession, activity_client: IntervalsClient):
        super().__init__()
        self.session = session
        self.activity_client = activity_client

    def run(self) -> None:
        messages: list[Any] = list(self.session.history)
        client = get_client()
        full_response = ""

        try:
            while True:
                with client.messages.stream(
                    model=AI_MODEL,
                    max_tokens=8192,
                    system=self.session.build_system(),
                    tools=TOOLS,
                    messages=messages,
                ) as stream:
                    for text in stream.text_stream:
                        full_response += text
                        self.chunk_received.emit(text)
                    final = stream.get_final_message()

                usage = final.usage
                logger.info(
                    "chat turn stop_reason=%s input_tokens=%s output_tokens=%s "
                    "cache_creation=%s cache_read=%s",
                    final.stop_reason,
                    usage.input_tokens,
                    usage.output_tokens,
                    getattr(usage, "cache_creation_input_tokens", None),
                    getattr(usage, "cache_read_input_tokens", None),
                )
                logger.debug("chat turn full response so far: %r", full_response)

                if final.stop_reason == "tool_use":
                    messages.append({"role": "assistant", "content": final.content})
                    for block in final.content:
                        if hasattr(block, "type") and block.type == "tool_use":
                            status = TOOL_STATUS_MESSAGES.get(
                                block.name, f"Using tool: {block.name}…"
                            )
                            self.tool_status.emit(status)
                    results = execute_tools(final.content, self.activity_client)
                    messages.append({"role": "user", "content": results})
                    continue

                if final.stop_reason != "end_turn":
                    logger.warning(
                        "chat turn ended on unhandled stop_reason=%s — response may be truncated",
                        final.stop_reason,
                    )
                break

            self.finished.emit(full_response)
        except Exception as exc:
            logger.exception("chat worker failed")
            self.error_occurred.emit(str(exc))
