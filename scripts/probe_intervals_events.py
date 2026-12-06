"""Probe the intervals.icu calendar (events) API against the configured account.

Verifies the assumptions the calendar sync is built on:
1. GET /athlete/{id}/events lists events and whether they carry `external_id`
   and any pairing-related field.
2. GET /athlete/{id}/activities: which field links an activity to its planned
   event (e.g. `paired_event_id`).
3. Write access: upserts one test event on 2030-01-01 (external_id
   `aicoach-probe-1`), lists it back, deletes it via bulk-delete by
   external_id, and checks it is gone.

Requires a configured intervals.icu API key/athlete id (see IntervalsClient)
and network access. Writes to the real calendar (one far-future test event,
removed again), so this stays a manual dev tool — not wired into pytest.

Usage:
    python -m scripts.probe_intervals_events
"""

import datetime
import json
import sys
from typing import Any

import requests

from src.data.intervals_api import IntervalsClient

_PROBE_DATE = "2030-01-01"
_PROBE_EXTERNAL_ID = "aicoach-probe-1"


def _get(client: IntervalsClient, path: str, params: dict) -> Any:
    response = requests.get(
        f"{client.BASE_URL}{path}", auth=client.auth, params=params, timeout=30
    )
    print(f"GET {path} -> {response.status_code}")
    response.raise_for_status()
    return response.json()


def _pairing_keys(record: dict) -> dict:
    return {
        k: v
        for k, v in record.items()
        if "pair" in k.lower() or k in ("external_id", "event_id", "workout_id")
    }


def probe_events(client: IntervalsClient) -> None:
    today = datetime.date.today()
    events = _get(
        client,
        f"/athlete/{client.athlete_id}/events",
        {
            "oldest": (today - datetime.timedelta(days=60)).isoformat(),
            "newest": (today + datetime.timedelta(days=180)).isoformat(),
        },
    )
    print(f"  {len(events)} events")
    if events:
        print(f"  keys of first event: {sorted(events[0])}")
    with_ext = [e for e in events if e.get("external_id")]
    print(f"  events with external_id: {len(with_ext)}")
    for event in with_ext[:3]:
        print(
            f"    {event.get('start_date_local')} {event.get('category')} "
            f"{event.get('name')!r} pairing/id fields: {_pairing_keys(event)}"
        )


def probe_activities(client: IntervalsClient) -> None:
    oldest = datetime.date.today() - datetime.timedelta(days=60)
    activities = _get(
        client,
        f"/athlete/{client.athlete_id}/activities",
        {"oldest": f"{oldest.isoformat()}T00:00:00"},
    )
    print(f"  {len(activities)} activities")
    if activities:
        candidates = sorted(k for k in activities[0] if "pair" in k.lower())
        print(f"  pairing-like keys on activities: {candidates}")
    paired = [a for a in activities if any(a.get(k) for k in a if "pair" in k.lower())]
    print(f"  activities with a non-empty pairing field: {len(paired)}")
    for activity in paired[:3]:
        print(
            f"    {activity.get('id')} {activity.get('start_date_local')}: "
            f"{_pairing_keys(activity)}"
        )


def probe_write(client: IntervalsClient) -> None:
    base = f"{client.BASE_URL}/athlete/{client.athlete_id}"
    event: dict[str, Any] = {
        "category": "WORKOUT",
        "start_date_local": f"{_PROBE_DATE}T00:00:00",
        "type": "Ride",
        "name": "AI coach API probe (safe to delete)",
        "description": "Probe\n\nMain Set\n- 10m 50%",
        "moving_time": 600,
        "external_id": _PROBE_EXTERNAL_ID,
    }
    response = requests.post(
        f"{base}/events/bulk",
        auth=client.auth,
        params={"upsert": "true"},
        json=[event],
        timeout=30,
    )
    print(f"POST /events/bulk?upsert=true -> {response.status_code}")
    response.raise_for_status()
    created = response.json()
    print(
        f"  response: list of {len(created)}; keys: {sorted(created[0]) if created else []}"
    )

    listed = _get(
        client,
        f"/athlete/{client.athlete_id}/events",
        {"oldest": _PROBE_DATE, "newest": _PROBE_DATE},
    )
    found = [e for e in listed if e.get("external_id") == _PROBE_EXTERNAL_ID]
    print(f"  listed back with external_id: {bool(found)}")

    response = requests.put(
        f"{base}/events/bulk-delete",
        auth=client.auth,
        json=[{"external_id": _PROBE_EXTERNAL_ID}],
        timeout=30,
    )
    print(f"PUT /events/bulk-delete -> {response.status_code} {response.text[:200]}")
    response.raise_for_status()

    listed = _get(
        client,
        f"/athlete/{client.athlete_id}/events",
        {"oldest": _PROBE_DATE, "newest": _PROBE_DATE},
    )
    still_there = [e for e in listed if e.get("external_id") == _PROBE_EXTERNAL_ID]
    print(f"  deleted by external_id: {not still_there}")
    if still_there:
        print(f"  leftover probe event(s): {json.dumps(still_there)[:300]}")


def main() -> int:
    client = IntervalsClient()
    print("== Events ==")
    probe_events(client)
    print("\n== Activities ==")
    probe_activities(client)
    print("\n== Write / delete ==")
    probe_write(client)
    return 0


if __name__ == "__main__":
    sys.exit(main())
