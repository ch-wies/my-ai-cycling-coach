"""Tests for src/ui/workers.py — QThread.run() is a plain method, callable directly."""

from contextlib import ExitStack
from unittest.mock import Mock, patch

from src.ai.planning_review import AdaptContext, PlanningReview
from src.ui.workers import (
    CalendarSyncWorker,
    PlanAdaptorWorker,
    PlanGeneratorWorker,
    PlanningReviewWorker,
)


class TestPlanAdaptorWorker:
    def _run(self, **overrides: object) -> list[str]:
        events: list[str] = []
        worker = PlanAdaptorWorker(activity_client=None)  # type: ignore[arg-type]
        worker.finished.connect(lambda plan: events.append(f"finished:{plan}"))
        worker.error_occurred.connect(lambda err: events.append(f"error:{err}"))
        worker.sessions_failed.connect(lambda: events.append("sessions_failed"))
        worker.upload_failed.connect(lambda err: events.append(f"upload_failed:{err}"))
        mocks = {
            "sync_calendar": Mock(return_value={}),
            "adapt_plan": Mock(return_value="plan"),
            "adapt_sessions": Mock(return_value=[]),
            "upload_current_sessions": Mock(return_value=0),
        }
        mocks.update(overrides)  # type: ignore[arg-type]
        with ExitStack() as stack:
            for name, mock in mocks.items():
                stack.enter_context(patch(f"src.ui.workers.{name}", mock))
            worker.run()
        return events

    def test_success_emits_only_finished(self) -> None:
        assert self._run() == ["finished:plan"]

    def test_syncs_before_adapting(self) -> None:
        manager = Mock()
        manager.sync.return_value = {}
        manager.adapt.return_value = "plan"
        self._run(sync_calendar=manager.sync, adapt_plan=manager.adapt)
        assert [c[0] for c in manager.mock_calls][:2] == ["sync", "adapt"]

    def test_sync_failure_aborts_adaptation(self) -> None:
        adapt = Mock()
        events = self._run(
            sync_calendar=Mock(side_effect=RuntimeError("offline")), adapt_plan=adapt
        )
        assert events == ["error:offline"]
        adapt.assert_not_called()

    def test_session_failure_emits_sessions_failed_after_finished_and_skips_upload(
        self,
    ) -> None:
        upload = Mock()
        events = self._run(
            adapt_sessions=Mock(side_effect=RuntimeError("boom")),
            upload_current_sessions=upload,
        )
        # finished must fire first so the adapted plan is on screen before
        # the (modal, blocking) warning appears.
        assert events == ["finished:plan", "sessions_failed"]
        upload.assert_not_called()

    def test_upload_failure_keeps_plan_and_warns(self) -> None:
        events = self._run(
            upload_current_sessions=Mock(side_effect=RuntimeError("503"))
        )
        assert events == ["finished:plan", "upload_failed:503"]

    def test_plan_adaptation_failure_still_reports_error(self) -> None:
        adapt_sessions = Mock()
        events = self._run(
            adapt_plan=Mock(side_effect=RuntimeError("adapt failed")),
            adapt_sessions=adapt_sessions,
        )
        assert events == ["error:adapt failed"]
        adapt_sessions.assert_not_called()


class TestPlanGeneratorWorker:
    def _run(self, **overrides: object) -> list[str]:
        events: list[str] = []
        worker = PlanGeneratorWorker({}, activity_client=None)  # type: ignore[arg-type]
        worker.finished.connect(lambda plan: events.append(f"finished:{plan}"))
        worker.error_occurred.connect(lambda err: events.append(f"error:{err}"))
        worker.upload_failed.connect(lambda err: events.append(f"upload_failed:{err}"))
        mocks = {
            "generate_plan": Mock(return_value="plan"),
            "generate_sessions": Mock(return_value=[]),
            "clear_derived_plan_data": Mock(),
            "upload_current_sessions": Mock(return_value=0),
            "sync_calendar": Mock(return_value={}),
        }
        mocks.update(overrides)  # type: ignore[arg-type]
        with ExitStack() as stack:
            for name, mock in mocks.items():
                stack.enter_context(patch(f"src.ui.workers.{name}", mock))
            worker.run()
        return events

    def test_success_uploads_and_emits_finished(self) -> None:
        upload = Mock(return_value=3)
        assert self._run(upload_current_sessions=upload) == ["finished:plan"]
        upload.assert_called_once()

    def test_upload_failure_keeps_plan_and_warns(self) -> None:
        events = self._run(
            upload_current_sessions=Mock(side_effect=RuntimeError("401"))
        )
        assert events == ["finished:plan", "upload_failed:401"]

    def test_generation_failure_reports_error_without_upload(self) -> None:
        upload = Mock()
        events = self._run(
            generate_plan=Mock(side_effect=RuntimeError("api down")),
            upload_current_sessions=upload,
        )
        assert events == ["error:api down"]
        upload.assert_not_called()


class TestCalendarSyncWorker:
    def test_emits_snapshot_on_success(self) -> None:
        captured: dict = {}
        worker = CalendarSyncWorker(activity_client=None)  # type: ignore[arg-type]
        worker.finished.connect(lambda snap: captured.setdefault("finished", snap))
        worker.error_occurred.connect(lambda err: captured.setdefault("error", err))
        with patch("src.ui.workers.sync_calendar", return_value={"sessions": []}):
            worker.run()
        assert captured == {"finished": {"sessions": []}}

    def test_emits_error_on_failure(self) -> None:
        captured: dict = {}
        worker = CalendarSyncWorker(activity_client=None)  # type: ignore[arg-type]
        worker.finished.connect(lambda snap: captured.setdefault("finished", snap))
        worker.error_occurred.connect(lambda err: captured.setdefault("error", err))
        with patch(
            "src.ui.workers.sync_calendar", side_effect=RuntimeError("unreachable")
        ):
            worker.run()
        assert captured == {"error": "unreachable"}


class TestPlanningReviewWorker:
    def test_emits_review_on_success(self) -> None:
        captured: dict = {}
        review = PlanningReview(history_summary="summary", questions=[])
        worker = PlanningReviewWorker({}, activity_client=None)  # type: ignore[arg-type]
        worker.finished.connect(lambda r: captured.setdefault("finished", r))
        worker.error_occurred.connect(lambda err: captured.setdefault("error", err))

        with patch("src.ui.workers.run_planning_review", return_value=review):
            worker.run()

        assert captured == {"finished": review}

    def test_emits_error_on_failure(self) -> None:
        captured: dict = {}
        worker = PlanningReviewWorker({}, activity_client=None)  # type: ignore[arg-type]
        worker.finished.connect(lambda r: captured.setdefault("finished", r))
        worker.error_occurred.connect(lambda err: captured.setdefault("error", err))

        with patch(
            "src.ui.workers.run_planning_review", side_effect=RuntimeError("boom")
        ):
            worker.run()

        assert captured == {"error": "boom"}

    def test_plan_mode_does_not_sync(self) -> None:
        sync = Mock()
        review = PlanningReview(history_summary="s", questions=[])
        worker = PlanningReviewWorker({}, activity_client=None)  # type: ignore[arg-type]
        with (
            patch("src.ui.workers.sync_calendar", sync),
            patch("src.ui.workers.run_planning_review", return_value=review) as run,
        ):
            worker.run()
        sync.assert_not_called()
        assert run.call_args.args[2] is None

    def test_adapt_mode_syncs_then_reviews_with_plan_and_log(self) -> None:
        manager = Mock()
        manager.run_planning_review.return_value = PlanningReview("s", [])
        worker = PlanningReviewWorker(
            {},
            activity_client=None,  # type: ignore[arg-type]
            adapt_mode=True,
        )
        with (
            patch("src.ui.workers.sync_calendar", manager.sync_calendar),
            patch("src.ui.workers.run_planning_review", manager.run_planning_review),
            patch("src.ui.workers.current_plan_text", return_value="current plan"),
            patch("src.ui.workers.build_session_log", return_value="log"),
        ):
            worker.run()
        names = [c[0] for c in manager.mock_calls]
        assert names.index("sync_calendar") < names.index("run_planning_review")
        adapt = manager.run_planning_review.call_args.args[2]
        assert adapt == AdaptContext(plan_text="current plan", session_log="log")

    def test_adapt_mode_sync_failure_emits_error(self) -> None:
        captured: dict = {}
        worker = PlanningReviewWorker(
            {},
            activity_client=None,  # type: ignore[arg-type]
            adapt_mode=True,
        )
        worker.finished.connect(lambda r: captured.setdefault("finished", r))
        worker.error_occurred.connect(lambda err: captured.setdefault("error", err))
        review = Mock()
        with (
            patch("src.ui.workers.sync_calendar", side_effect=RuntimeError("offline")),
            patch("src.ui.workers.run_planning_review", review),
        ):
            worker.run()
        assert captured == {"error": "offline"}
        review.assert_not_called()
