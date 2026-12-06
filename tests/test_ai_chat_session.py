"""Tests for src/ai/chat_session.py"""

import json
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from src.ai.chat_session import ChatSession, _SYSTEM_BASE, _build_session_table


def _write_snapshot(path: Path, sessions: list[dict]) -> Path:
    path.write_text(
        json.dumps({"synced_at": "2026-12-06T08:00:00", "sessions": sessions})
    )
    return path


def _snap_session(
    plan_date: str,
    name: str = "Z2 Endurance",
    activity_id: str | None = None,
    activity_date: str | None = None,
) -> dict:
    return {
        "date": plan_date,
        "name": name,
        "duration_min": 90,
        "activity_id": activity_id,
        "activity_date": activity_date,
    }


class TestReloadPlans:
    def test_loads_original_plan_when_present(self, tmp_path: Path) -> None:
        plan_file = tmp_path / "plan.md"
        plan_file.write_text("# My Plan")
        with (
            patch("src.ai.chat_session.PLAN_ORIGINAL_PATH", plan_file),
            patch("src.ai.chat_session.PLAN_ADAPTED_PATH", tmp_path / "missing.md"),
        ):
            session = ChatSession()
        assert session.original_plan == "# My Plan"

    def test_loads_adapted_plan_when_present(self, tmp_path: Path) -> None:
        plan_file = tmp_path / "adapted.md"
        plan_file.write_text("# Adapted Plan")
        with (
            patch("src.ai.chat_session.PLAN_ORIGINAL_PATH", tmp_path / "missing.md"),
            patch("src.ai.chat_session.PLAN_ADAPTED_PATH", plan_file),
        ):
            session = ChatSession()
        assert session.adapted_plan == "# Adapted Plan"

    def test_plans_empty_when_files_missing(self, tmp_path: Path) -> None:
        with (
            patch("src.ai.chat_session.PLAN_ORIGINAL_PATH", tmp_path / "a.md"),
            patch("src.ai.chat_session.PLAN_ADAPTED_PATH", tmp_path / "b.md"),
        ):
            session = ChatSession()
        assert session.original_plan == ""
        assert session.adapted_plan == ""

    def test_reload_updates_plans(self, tmp_path: Path) -> None:
        original = tmp_path / "original.md"
        with (
            patch("src.ai.chat_session.PLAN_ORIGINAL_PATH", original),
            patch("src.ai.chat_session.PLAN_ADAPTED_PATH", tmp_path / "missing.md"),
        ):
            session = ChatSession()
            assert session.original_plan == ""
            original.write_text("# New Plan")
            session.reload_plans()
        assert session.original_plan == "# New Plan"

    def test_reload_clears_deleted_adapted_plan(self, tmp_path: Path) -> None:
        adapted = tmp_path / "adapted.md"
        adapted.write_text("# Adapted")
        with (
            patch("src.ai.chat_session.PLAN_ORIGINAL_PATH", tmp_path / "missing.md"),
            patch("src.ai.chat_session.PLAN_ADAPTED_PATH", adapted),
        ):
            session = ChatSession()
            assert session.adapted_plan == "# Adapted"
            adapted.unlink()  # e.g. a new plan was generated
            session.reload_plans()
        assert session.adapted_plan == ""  # stale plan no longer lingers in memory


class TestHistory:
    def _make_session(self, tmp_path: Path) -> ChatSession:
        with (
            patch("src.ai.chat_session.PLAN_ORIGINAL_PATH", tmp_path / "a.md"),
            patch("src.ai.chat_session.PLAN_ADAPTED_PATH", tmp_path / "b.md"),
        ):
            return ChatSession()

    def test_starts_empty(self, tmp_path: Path) -> None:
        assert self._make_session(tmp_path).history == []

    def test_add_user_message(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        session.add_user_message("Hello")
        assert session.history == [{"role": "user", "content": "Hello"}]

    def test_add_assistant_message(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        session.add_assistant_message("Hi there")
        assert session.history == [{"role": "assistant", "content": "Hi there"}]

    def test_messages_accumulate_in_order(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        session.add_user_message("Question")
        session.add_assistant_message("Answer")
        session.add_user_message("Follow-up")
        assert [m["role"] for m in session.history] == ["user", "assistant", "user"]


class TestBuildSystem:
    def _make_session(
        self, tmp_path: Path, original: str = "", adapted: str = ""
    ) -> ChatSession:
        orig = tmp_path / "original.md"
        adpt = tmp_path / "adapted.md"
        if original:
            orig.write_text(original)
        if adapted:
            adpt.write_text(adapted)
        with (
            patch("src.ai.chat_session.PLAN_ORIGINAL_PATH", orig),
            patch("src.ai.chat_session.PLAN_ADAPTED_PATH", adpt),
        ):
            return ChatSession()

    @staticmethod
    def _text(session: ChatSession) -> str:
        # build_system() returns content blocks, not plain text — flatten for assertions.
        # GOALS_PATH is patched to a nonexistent file so these tests stay isolated from
        # the real ~/.my-ai-cycling-coach/goals.json; goal-specific behavior has its own
        # test class (TestBuildSystemLiveGoals) below.
        with (
            patch("src.goals.GOALS_PATH", Path("/nonexistent/goals.json")),
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH",
                Path("/nonexistent/snapshot.json"),
            ),
        ):
            return "".join(block["text"] for block in session.build_system())

    def test_always_contains_base_prompt(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        assert _SYSTEM_BASE in self._text(session)

    def test_no_plans_returns_base_only(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        system = self._text(session)
        assert "Original Training Plan" not in system
        assert "Adapted Training Plan" not in system

    def test_includes_original_plan_when_set(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path, original="# Week 1")
        system = self._text(session)
        assert "Original Training Plan" in system
        assert "# Week 1" in system

    def test_includes_adapted_plan_when_set(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path, adapted="# Adapted")
        system = self._text(session)
        assert "Adapted Training Plan" in system
        assert "# Adapted" in system

    def test_includes_both_plans_when_both_set(self, tmp_path: Path) -> None:
        session = self._make_session(
            tmp_path, original="# Original", adapted="# Adapted"
        )
        system = self._text(session)
        assert "Original Training Plan" in system
        assert "Adapted Training Plan" in system

    def test_original_plan_precedes_adapted_plan(self, tmp_path: Path) -> None:
        session = self._make_session(
            tmp_path, original="# Original", adapted="# Adapted"
        )
        system = self._text(session)
        assert system.index("Original Training Plan") < system.index(
            "Adapted Training Plan"
        )

    def test_includes_session_table_when_sessions_present(self, tmp_path: Path) -> None:
        recent = (date.today() - timedelta(days=3)).isoformat()
        snapshot = _write_snapshot(tmp_path / "snap.json", [_snap_session(recent)])
        session = self._make_session(tmp_path)
        with (
            patch("src.data.calendar.CALENDAR_SNAPSHOT_PATH", snapshot),
            patch("src.goals.GOALS_PATH", tmp_path / "missing_goals.json"),
        ):
            blocks = session.build_system()
        text = "".join(b["text"] for b in blocks)
        assert "Session log" in text
        assert recent in text

    def test_stable_prefix_is_cached_session_table_is_not(self, tmp_path: Path) -> None:
        # plans live in the cached prefix block; the volatile session table
        # (today's date + log) is a separate, uncached block after it.
        recent = (date.today() - timedelta(days=3)).isoformat()
        snapshot = _write_snapshot(tmp_path / "snap.json", [_snap_session(recent)])
        session = self._make_session(tmp_path, original="# Original")
        with (
            patch("src.data.calendar.CALENDAR_SNAPSHOT_PATH", snapshot),
            patch("src.goals.GOALS_PATH", tmp_path / "missing_goals.json"),
        ):
            blocks = session.build_system()
        assert blocks[0]["cache_control"] == {"type": "ephemeral"}
        assert "Original Training Plan" in blocks[0]["text"]
        assert "cache_control" not in blocks[-1]  # session table block
        assert "Session log" in blocks[-1]["text"]

    def test_no_session_table_means_single_cached_block(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path, original="# Original")
        with (
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.goals.GOALS_PATH", tmp_path / "missing_goals.json"),
        ):
            blocks = session.build_system()
        assert len(blocks) == 1
        assert blocks[0]["cache_control"] == {"type": "ephemeral"}


class TestBuildSystemLiveGoals:
    def _make_session(self, tmp_path: Path) -> ChatSession:
        with (
            patch("src.ai.chat_session.PLAN_ORIGINAL_PATH", tmp_path / "a.md"),
            patch("src.ai.chat_session.PLAN_ADAPTED_PATH", tmp_path / "b.md"),
        ):
            return ChatSession()

    def _blocks(self, session: ChatSession, tmp_path: Path, goals_path: Path) -> list:
        with (
            patch(
                "src.data.calendar.CALENDAR_SNAPSHOT_PATH", tmp_path / "missing.json"
            ),
            patch("src.goals.GOALS_PATH", goals_path),
        ):
            return session.build_system()

    def test_includes_live_profile_section(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        goals_path = tmp_path / "goals.json"
        goals_path.write_text(json.dumps({"current_ftp_watts": 343}))
        blocks = self._blocks(session, tmp_path, goals_path)
        text = "".join(b["text"] for b in blocks)
        assert "Current planning context (live)" in text
        assert "343 W" in text

    def test_live_context_includes_window_fields(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        goals_path = tmp_path / "goals.json"
        goals_path.write_text(
            json.dumps(
                {
                    "availability": {
                        "sat": {
                            "rest": False,
                            "max_minutes": 300,
                            "location": "outdoor",
                        }
                    },
                    "events": [
                        {"name": "Brevet 600", "date": "2099-05-15", "target": True}
                    ],
                    "background": "Ultra finisher.",
                    "history_summary": {
                        "text": "Easy weeks.",
                        "created_on": "2026-12-01",
                    },
                    "clarifications": [
                        {"question": "Trainer?", "rationale": "r", "answer": "Yes"}
                    ],
                }
            )
        )
        text = "".join(b["text"] for b in self._blocks(session, tmp_path, goals_path))
        assert "| Saturday | max 300 min, outdoor |" in text
        assert "Brevet 600 (plan target)" in text
        assert "Ultra finisher." in text
        assert "Easy weeks." in text
        assert "**A:** Yes" in text

    def test_profile_section_is_in_volatile_block(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        goals_path = tmp_path / "goals.json"
        goals_path.write_text(json.dumps({"current_ftp_watts": 343}))
        blocks = self._blocks(session, tmp_path, goals_path)
        assert "cache_control" not in blocks[-1]
        assert "Current planning context" in blocks[-1]["text"]

    def test_no_profile_section_when_goals_missing(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        blocks = self._blocks(session, tmp_path, tmp_path / "missing_goals.json")
        text = "".join(b["text"] for b in blocks)
        assert "Current planning context" not in text
        assert len(blocks) == 1

    def test_edited_goals_reflected_without_reload(self, tmp_path: Path) -> None:
        session = self._make_session(tmp_path)
        goals_path = tmp_path / "goals.json"
        goals_path.write_text(json.dumps({"current_ftp_watts": 325}))
        first_text = "".join(
            b["text"] for b in self._blocks(session, tmp_path, goals_path)
        )
        goals_path.write_text(json.dumps({"current_ftp_watts": 343}))
        second_text = "".join(
            b["text"] for b in self._blocks(session, tmp_path, goals_path)
        )
        assert "325 W" in first_text
        assert "343 W" not in first_text
        assert "343 W" in second_text


class TestBuildSessionTable:
    def _table(self, tmp_path: Path, sessions: list[dict] | None) -> str:
        path = tmp_path / "snap.json"
        if sessions is not None:
            _write_snapshot(path, sessions)
        with patch("src.data.calendar.CALENDAR_SNAPSHOT_PATH", path):
            return _build_session_table()

    def test_returns_empty_when_no_snapshot(self, tmp_path: Path) -> None:
        assert self._table(tmp_path, None) == ""

    def test_returns_empty_when_snapshot_malformed(self, tmp_path: Path) -> None:
        path = tmp_path / "snap.json"
        path.write_text("not valid json{")
        with patch("src.data.calendar.CALENDAR_SNAPSHOT_PATH", path):
            assert _build_session_table() == ""

    def test_returns_empty_when_all_sessions_outside_window(
        self, tmp_path: Path
    ) -> None:
        old = (date.today() - timedelta(weeks=9)).isoformat()
        future = (date.today() + timedelta(days=1)).isoformat()
        assert self._table(tmp_path, [_snap_session(old), _snap_session(future)]) == ""

    def test_includes_session_within_window(self, tmp_path: Path) -> None:
        recent = (date.today() - timedelta(days=3)).isoformat()
        result = self._table(tmp_path, [_snap_session(recent, "Long Ride")])
        assert recent in result
        assert "Long Ride" in result
        assert "90 min" in result
        assert "synced 2026-12-06T08:00:00" in result

    def test_missed_session_shows_dash_for_activity(self, tmp_path: Path) -> None:
        recent = (date.today() - timedelta(days=3)).isoformat()
        result = self._table(tmp_path, [_snap_session(recent)])
        assert "| missed | — |" in result

    def test_completed_session_shows_activity_date(self, tmp_path: Path) -> None:
        recent = (date.today() - timedelta(days=3)).isoformat()
        ridden = (date.today() - timedelta(days=2)).isoformat()
        result = self._table(
            tmp_path, [_snap_session(recent, activity_id="i1", activity_date=ridden)]
        )
        assert f"| completed | {ridden} |" in result

    def test_today_session_included(self, tmp_path: Path) -> None:
        today = date.today().isoformat()
        assert "| today |" in self._table(tmp_path, [_snap_session(today)])
