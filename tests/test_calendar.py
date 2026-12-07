"""Tests for src/data/calendar.py — event mapping, replace logic, sync snapshot and status (intervals.icu faked)."""

import datetime
import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from src.data.calendar import (
    STATUS_COMPLETED,
    STATUS_MISSED,
    STATUS_PLANNED,
    STATUS_TODAY,
    assign_external_ids,
    load_sessions,
    load_snapshot,
    replace_future_events,
    save_sessions,
    session_status,
    session_to_event,
    sync_calendar,
    upload_current_sessions,
)
from src.data.intervals_api import IntervalsClientError

TODAY = datetime.date(2026, 12, 6)


def _session(date: str, name: str = "Endurance", week: int = 1) -> dict:
    return {
        "date": date,
        "week": week,
        "phase": "Base",
        "name": name,
        "duration_min": 60,
        "purpose": "Aerobic base.",
        "workout": "Main Set\n- 60m 65%",
        "setting": "indoor",
        "alternative": "Outdoors: steady flat road, about 10 min longer.",
    }


def _event(
    external_id: str | None,
    date: str,
    paired: str | None = None,
    event_id: int = 1,
    name: str = "Endurance",
) -> dict:
    return {
        "id": event_id,
        "external_id": external_id,
        "start_date_local": f"{date}T00:00:00",
        "name": name,
        "moving_time": 3600,
        "description": "Aerobic base.\n\nMain Set\n- 60m 65%",
        "paired_activity_id": paired,
    }


class _FakeClient:
    def __init__(
        self,
        events: list[dict] | None = None,
        activities: list[dict] | None = None,
        fail: bool = False,
    ) -> None:
        self.events = events or []
        self.activities = activities or []
        self.fail = fail
        self.calls: list[tuple] = []

    def list_events(self, oldest: datetime.date, newest: datetime.date) -> list[dict]:
        self.calls.append(("list_events", oldest, newest))
        if self.fail:
            raise IntervalsClientError("unreachable")
        return [
            e
            for e in self.events
            if oldest.isoformat() <= e["start_date_local"][:10] <= newest.isoformat()
        ]

    def list_activities(self, after: datetime.datetime) -> list[dict]:
        self.calls.append(("list_activities", after))
        return self.activities

    def delete_events(self, external_ids: list[str]) -> None:
        self.calls.append(("delete_events", sorted(external_ids)))

    def upsert_events(self, events: list[dict]) -> list[dict]:
        self.calls.append(("upsert_events", events))
        return events

    def call(self, name: str) -> tuple:
        return next(c for c in self.calls if c[0] == name)


@pytest.fixture
def paths(tmp_path: Path) -> Iterator[dict[str, Path]]:
    files = {
        "original": tmp_path / "sessions_original.json",
        "current": tmp_path / "sessions_current.json",
        "snapshot": tmp_path / "calendar_snapshot.json",
    }
    with (
        patch("src.data.calendar.SESSIONS_ORIGINAL_PATH", files["original"]),
        patch("src.data.calendar.SESSIONS_CURRENT_PATH", files["current"]),
        patch("src.data.calendar.CALENDAR_SNAPSHOT_PATH", files["snapshot"]),
    ):
        yield files


class TestEventMapping:
    def test_session_to_event(self) -> None:
        event = session_to_event(_session("2026-12-08"), "aicoach-2026-12-08-1")
        assert event == {
            "category": "WORKOUT",
            "type": "Ride",
            "start_date_local": "2026-12-08T00:00:00",
            "name": "Endurance",
            "moving_time": 3600,
            "description": (
                "Aerobic base.\n\n"
                "Outdoors: steady flat road, about 10 min longer.\n\n"
                "Main Set\n- 60m 65%"
            ),
            "indoor": True,
            "external_id": "aicoach-2026-12-08-1",
        }

    def test_outdoor_session_and_empty_alternative(self) -> None:
        session = {**_session("2026-12-12"), "setting": "outdoor", "alternative": " "}
        event = session_to_event(session, "aicoach-2026-12-12-1")
        assert event["indoor"] is False
        assert event["description"] == "Aerobic base.\n\nMain Set\n- 60m 65%"

    def test_session_saved_before_setting_existed_maps_to_indoor(self) -> None:
        session = {
            k: v
            for k, v in _session("2026-12-08").items()
            if k not in ("setting", "alternative")
        }
        event = session_to_event(session, "aicoach-2026-12-08-1")
        assert event["indoor"] is True
        assert event["description"] == "Aerobic base.\n\nMain Set\n- 60m 65%"

    def test_external_ids_numbered_per_day(self) -> None:
        sessions = [
            _session("2026-12-08", "AM"),
            _session("2026-12-08", "PM"),
            _session("2026-12-09"),
        ]
        ids = [ext_id for ext_id, _ in assign_external_ids(sessions)]
        assert ids == [
            "aicoach-2026-12-08-1",
            "aicoach-2026-12-08-2",
            "aicoach-2026-12-09-1",
        ]

    def test_external_ids_skip_taken(self) -> None:
        ids = [
            ext_id
            for ext_id, _ in assign_external_ids(
                [_session("2026-12-08")], {"aicoach-2026-12-08-1"}
            )
        ]
        assert ids == ["aicoach-2026-12-08-2"]


class TestReplaceFutureEvents:
    def test_deletes_only_unpaired_future_app_events(self) -> None:
        client = _FakeClient(
            [
                _event("aicoach-2026-12-01-1", "2026-12-01"),  # past, unpaired
                _event("aicoach-2026-12-03-1", "2026-12-03", paired="i1"),  # past
                _event("aicoach-2026-12-08-1", "2026-12-08"),  # future, unpaired
                _event("aicoach-2026-12-10-1", "2026-12-10"),  # future, unpaired
                _event("plan-2026-12-09", "2026-12-09"),  # foreign
                _event(None, "2026-12-11"),  # manual note
            ]
        )
        replace_future_events(client, [_session("2026-12-09")], TODAY)  # type: ignore[arg-type]
        assert client.call("delete_events")[1] == [
            "aicoach-2026-12-08-1",
            "aicoach-2026-12-10-1",
        ]

    def test_delete_happens_before_upsert(self) -> None:
        client = _FakeClient([_event("aicoach-2026-12-08-1", "2026-12-08")])
        replace_future_events(client, [_session("2026-12-08")], TODAY)  # type: ignore[arg-type]
        names = [c[0] for c in client.calls]
        assert names.index("delete_events") < names.index("upsert_events")

    def test_past_sessions_not_uploaded(self) -> None:
        client = _FakeClient()
        uploaded = replace_future_events(
            client,  # type: ignore[arg-type]
            [_session("2026-12-01"), _session("2026-12-06"), _session("2026-12-08")],
            TODAY,
        )
        # Plans start the day after planning: today's sessions aren't uploaded.
        assert [s["date"] for s in uploaded] == ["2026-12-08"]
        events = client.call("upsert_events")[1]
        assert [e["external_id"] for e in events] == ["aicoach-2026-12-08-1"]

    def test_todays_events_never_touched(self) -> None:
        client = _FakeClient(
            [
                _event("aicoach-2026-12-06-1", "2026-12-06"),  # unpaired today
                _event("aicoach-2026-12-06-2", "2026-12-06", paired="i9"),
            ]
        )
        uploaded = replace_future_events(
            client,  # type: ignore[arg-type]
            [_session("2026-12-06"), _session("2026-12-08")],
            TODAY,
        )
        assert client.call("delete_events")[1] == []
        assert [s["date"] for s in uploaded] == ["2026-12-08"]

    def test_moved_kept_event_id_not_reused(self) -> None:
        # Originally planned for 12-08, moved to 12-04 and ridden: keeps its id.
        client = _FakeClient(
            [_event("aicoach-2026-12-08-1", "2026-12-04", paired="i3")]
        )
        uploaded = replace_future_events(client, [_session("2026-12-08")], TODAY)  # type: ignore[arg-type]
        assert uploaded[0]["external_id"] == "aicoach-2026-12-08-2"
        assert client.call("delete_events")[1] == []


class TestSessionFiles:
    def test_round_trip(self, tmp_path: Path) -> None:
        path = tmp_path / "s.json"
        save_sessions(path, [_session("2026-12-08")], uploaded=False)
        assert load_sessions(path) == ([_session("2026-12-08")], False)

    def test_missing_file(self, tmp_path: Path) -> None:
        assert load_sessions(tmp_path / "missing.json") == ([], True)

    def test_upload_current_marks_uploaded_and_stores_ids(
        self, paths: dict[str, Path]
    ) -> None:
        save_sessions(paths["current"], [_session("2026-12-08")], uploaded=False)
        assert upload_current_sessions(_FakeClient(), TODAY) == 1  # type: ignore[arg-type]
        sessions, uploaded = load_sessions(paths["current"])
        assert uploaded is True
        assert sessions[0]["external_id"] == "aicoach-2026-12-08-1"


class TestSyncCalendar:
    def test_snapshot_built_from_events_and_paired_activities(
        self, paths: dict[str, Path]
    ) -> None:
        save_sessions(
            paths["original"],
            [_session("2026-12-01", week=1), _session("2026-12-08", week=2)],
            uploaded=True,
        )
        save_sessions(paths["current"], [_session("2026-12-08", week=2)], uploaded=True)
        client = _FakeClient(
            events=[
                _event("aicoach-2026-12-01-1", "2026-12-02", paired="i5", event_id=11),
                _event("aicoach-2026-12-08-1", "2026-12-09", event_id=12),
                _event("plan-2026-12-05", "2026-12-05", event_id=13),
            ],
            activities=[{"id": "i5", "start_date_local": "2026-12-02T17:30:00"}],
        )
        snapshot = sync_calendar(client, TODAY)  # type: ignore[arg-type]

        assert [s["external_id"] for s in snapshot["sessions"]] == [
            "aicoach-2026-12-01-1",
            "aicoach-2026-12-08-1",
        ]
        first, second = snapshot["sessions"]
        # moved events show their intervals.icu date; week comes from the local files
        assert first["date"] == "2026-12-02"
        assert first["week"] == 1
        assert first["activity_id"] == "i5"
        assert first["activity_date"] == "2026-12-02"
        assert first["duration_min"] == 60
        assert second["date"] == "2026-12-09"
        assert second["week"] == 2
        assert second["activity_id"] is None
        assert load_snapshot() == snapshot

    def test_snapshot_setting_from_event_indoor_flag(
        self, paths: dict[str, Path]
    ) -> None:
        save_sessions(paths["current"], [_session("2026-12-08")], uploaded=True)
        client = _FakeClient(
            events=[
                {**_event("aicoach-2026-12-08-1", "2026-12-08"), "indoor": True},
                {**_event("aicoach-2026-12-09-1", "2026-12-09"), "indoor": False},
            ]
        )
        snapshot = sync_calendar(client, TODAY)  # type: ignore[arg-type]
        assert [s["setting"] for s in snapshot["sessions"]] == ["indoor", "outdoor"]

    def test_sync_range_from_original_start_to_current_end_plus_margin(
        self, paths: dict[str, Path]
    ) -> None:
        save_sessions(paths["original"], [_session("2026-11-20")], uploaded=True)
        save_sessions(paths["current"], [_session("2027-03-07")], uploaded=True)
        client = _FakeClient()
        sync_calendar(client, TODAY)  # type: ignore[arg-type]
        _, oldest, newest = client.call("list_events")
        assert oldest == datetime.date(2026, 11, 20)
        assert newest == datetime.date(2027, 3, 7) + datetime.timedelta(days=60)

    def test_pending_upload_is_retried_first(self, paths: dict[str, Path]) -> None:
        save_sessions(paths["original"], [_session("2026-12-08")], uploaded=False)
        save_sessions(paths["current"], [_session("2026-12-08")], uploaded=False)
        client = _FakeClient()
        sync_calendar(client, TODAY)  # type: ignore[arg-type]
        assert "upsert_events" in [c[0] for c in client.calls]
        assert load_sessions(paths["current"])[1] is True

    def test_no_upload_when_already_uploaded(self, paths: dict[str, Path]) -> None:
        save_sessions(paths["current"], [_session("2026-12-08")], uploaded=True)
        client = _FakeClient()
        sync_calendar(client, TODAY)  # type: ignore[arg-type]
        assert "upsert_events" not in [c[0] for c in client.calls]
        assert "delete_events" not in [c[0] for c in client.calls]

    def test_no_local_sessions_gives_empty_snapshot_without_requests(
        self, paths: dict[str, Path]
    ) -> None:
        client = _FakeClient()
        snapshot = sync_calendar(client, TODAY)  # type: ignore[arg-type]
        assert snapshot["sessions"] == []
        assert client.calls == []

    def test_unreachable_api_keeps_previous_snapshot_and_raises(
        self, paths: dict[str, Path]
    ) -> None:
        previous = {"synced_at": "2026-12-05T08:00:00", "sessions": [{"date": "x"}]}
        paths["snapshot"].write_text(json.dumps(previous))
        save_sessions(paths["current"], [_session("2026-12-08")], uploaded=True)
        with pytest.raises(IntervalsClientError):
            sync_calendar(_FakeClient(fail=True), TODAY)  # type: ignore[arg-type]
        assert load_snapshot() == previous

    def test_load_snapshot_missing(self, paths: dict[str, Path]) -> None:
        assert load_snapshot() == {"synced_at": None, "sessions": []}


class TestSessionStatus:
    @pytest.mark.parametrize(
        ("session", "expected"),
        [
            ({"date": "2026-12-01", "activity_id": "i1"}, STATUS_COMPLETED),
            ({"date": "2026-12-08", "activity_id": "i1"}, STATUS_COMPLETED),
            ({"date": "2026-12-01", "activity_id": None}, STATUS_MISSED),
            ({"date": "2026-12-06", "activity_id": None}, STATUS_TODAY),
            ({"date": "2026-12-08", "activity_id": None}, STATUS_PLANNED),
        ],
    )
    def test_status(self, session: dict, expected: str) -> None:
        assert session_status(session, TODAY) == expected
