"""intervals.icu calendar — uploads the plan's sessions as workouts and syncs their state back into a local snapshot"""

import datetime
import json
import logging
from pathlib import Path
from typing import Any

from src.constants import (
    CALENDAR_SNAPSHOT_PATH,
    EXTERNAL_ID_PREFIX,
    SESSIONS_CURRENT_PATH,
    SESSIONS_ORIGINAL_PATH,
)
from .intervals_api import IntervalsClient

logger = logging.getLogger(__name__)

# Lets workouts dragged past the last plan day in intervals.icu still show up.
SYNC_MARGIN_DAYS = 60

STATUS_COMPLETED = "completed"
STATUS_MISSED = "missed"
STATUS_TODAY = "today"
STATUS_PLANNED = "planned"


# ---------------------------------------------------------------------- #
# Local session files                                                     #
# ---------------------------------------------------------------------- #


def save_sessions(path: Path, sessions: list[dict], uploaded: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"uploaded": uploaded, "sessions": sessions}, indent=2))


def load_sessions(path: Path) -> tuple[list[dict], bool]:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return [], True
    if not isinstance(data, dict):
        return [], True
    return list(data.get("sessions") or []), bool(data.get("uploaded", True))


# ---------------------------------------------------------------------- #
# Push                                                                    #
# ---------------------------------------------------------------------- #


def assign_external_ids(
    sessions: list[dict], taken: set[str] | None = None
) -> list[tuple[str, dict]]:
    # `taken` holds ids of kept events: a workout moved in intervals.icu keeps
    # the id of its original date, so a new session on that date must skip it.
    used = set(taken or ())
    result = []
    for session in sessions:
        n = 1
        while (ext_id := f"{EXTERNAL_ID_PREFIX}{session['date']}-{n}") in used:
            n += 1
        used.add(ext_id)
        result.append((ext_id, session))
    return result


def session_to_event(session: dict, external_id: str) -> dict:
    # Free text before the workout sections parses safely in intervals.icu;
    # text after them could be read as workout steps.
    parts = [session["purpose"]]
    if alternative := (session.get("alternative") or "").strip():
        parts.append(alternative)
    parts.append(session["workout"])
    return {
        "category": "WORKOUT",
        "type": "Ride",
        "start_date_local": f"{session['date']}T00:00:00",
        "name": session["name"],
        "moving_time": int(session["duration_min"]) * 60,
        "description": "\n\n".join(parts),
        # Sessions saved before the setting existed were all planned indoors.
        "indoor": session.get("setting", "indoor") == "indoor",
        "external_id": external_id,
    }


def _event_date(event: dict) -> str:
    return str(event.get("start_date_local") or "")[:10]


def _is_app_event(event: dict) -> bool:
    return str(event.get("external_id") or "").startswith(EXTERNAL_ID_PREFIX)


def replace_future_events(
    client: IntervalsClient, sessions: list[dict], today: datetime.date
) -> list[dict]:
    # Plans start the day after planning: today's and past events are never
    # touched, so a workout already ridden today can't be overwritten.
    first = today + datetime.timedelta(days=1)
    first_iso = first.isoformat()
    future = [s for s in sessions if s["date"] >= first_iso]
    newest = max(
        [datetime.date.fromisoformat(s["date"]) for s in future] + [first]
    ) + datetime.timedelta(days=SYNC_MARGIN_DAYS)
    oldest = today - datetime.timedelta(days=SYNC_MARGIN_DAYS)

    app_events = [e for e in client.list_events(oldest, newest) if _is_app_event(e)]
    replaceable = [
        e
        for e in app_events
        if _event_date(e) >= first_iso and not e.get("paired_activity_id")
    ]
    kept = [e for e in app_events if e not in replaceable]

    client.delete_events([str(e["external_id"]) for e in replaceable])
    assigned = assign_external_ids(future, {str(e["external_id"]) for e in kept})
    client.upsert_events([session_to_event(s, ext_id) for ext_id, s in assigned])
    logger.info(
        "calendar upload: deleted %d unpaired future app events, kept %d, uploaded %d",
        len(replaceable),
        len(kept),
        len(assigned),
    )
    return [{**s, "external_id": ext_id} for ext_id, s in assigned]


def upload_current_sessions(client: IntervalsClient, today: datetime.date) -> int:
    sessions, _ = load_sessions(SESSIONS_CURRENT_PATH)
    uploaded = replace_future_events(client, sessions, today)
    # Store the ids actually used, so sync can map events back to week/phase.
    save_sessions(SESSIONS_CURRENT_PATH, uploaded, uploaded=True)
    return len(uploaded)


# ---------------------------------------------------------------------- #
# Pull                                                                    #
# ---------------------------------------------------------------------- #


def _sync_range(
    original: list[dict], current: list[dict]
) -> tuple[datetime.date, datetime.date] | None:
    start_source = original or current
    end_source = current or original
    if not start_source or not end_source:
        return None
    start = min(datetime.date.fromisoformat(s["date"]) for s in start_source)
    end = max(datetime.date.fromisoformat(s["date"]) for s in end_source)
    return start, max(start, end) + datetime.timedelta(days=SYNC_MARGIN_DAYS)


def _planned_fields(original: list[dict], current: list[dict]) -> dict[str, dict]:
    # Week/phase aren't intervals.icu fields; recover them by external_id.
    # Current wins over original for the dates both cover.
    fields: dict[str, dict] = {}
    for sessions in (original, current):
        for ext_id, session in assign_external_ids(sessions):
            fields[session.get("external_id") or ext_id] = session
    return fields


def sync_calendar(client: IntervalsClient, today: datetime.date) -> dict:
    current, uploaded = load_sessions(SESSIONS_CURRENT_PATH)
    if current and not uploaded:
        upload_current_sessions(client, today)

    original, _ = load_sessions(SESSIONS_ORIGINAL_PATH)
    date_range = _sync_range(original, current)
    sessions: list[dict] = []
    if date_range is not None:
        oldest, newest = date_range
        events = [e for e in client.list_events(oldest, newest) if _is_app_event(e)]
        activity_dates: dict[str, str] = {}
        if any(e.get("paired_activity_id") for e in events):
            activities = client.list_activities(
                datetime.datetime.combine(oldest, datetime.time())
            )
            activity_dates = {
                str(a["id"]): str(a.get("start_date_local") or "")[:10]
                for a in activities
                if a.get("id")
            }
        planned = _planned_fields(original, current)
        for event in sorted(events, key=_event_date):
            ext_id = str(event["external_id"])
            plan = planned.get(ext_id, {})
            activity_id = event.get("paired_activity_id")
            moving_time = event.get("moving_time") or 0
            sessions.append(
                {
                    "event_id": event.get("id"),
                    "external_id": ext_id,
                    "date": _event_date(event),
                    "name": event.get("name") or "",
                    "duration_min": round(moving_time / 60) if moving_time else None,
                    "description": event.get("description") or "",
                    "setting": "indoor" if event.get("indoor") else "outdoor",
                    "week": plan.get("week"),
                    "phase": plan.get("phase"),
                    "activity_id": str(activity_id) if activity_id else None,
                    "activity_date": activity_dates.get(str(activity_id))
                    if activity_id
                    else None,
                }
            )

    snapshot = {
        "synced_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "sessions": sessions,
    }
    CALENDAR_SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CALENDAR_SNAPSHOT_PATH.write_text(json.dumps(snapshot, indent=2))
    return snapshot


def load_snapshot() -> dict:
    try:
        data = json.loads(CALENDAR_SNAPSHOT_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return {"synced_at": None, "sessions": []}
    if not isinstance(data, dict):
        return {"synced_at": None, "sessions": []}
    data.setdefault("sessions", [])
    return data


def session_status(session: dict[str, Any], today: datetime.date) -> str:
    if session.get("activity_id"):
        return STATUS_COMPLETED
    session_date = str(session.get("date") or "")
    today_iso = today.isoformat()
    if session_date < today_iso:
        return STATUS_MISSED
    if session_date == today_iso:
        return STATUS_TODAY
    return STATUS_PLANNED
