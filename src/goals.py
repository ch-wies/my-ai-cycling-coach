"""Planning context store (goals.json) and the shared Markdown renderer used by all AI flows."""

import datetime
import json
from dataclasses import dataclass
from typing import Any

from src.constants import GOALS_PATH

WEEKDAYS: list[tuple[str, str]] = [
    ("mon", "Monday"),
    ("tue", "Tuesday"),
    ("wed", "Wednesday"),
    ("thu", "Thursday"),
    ("fri", "Friday"),
    ("sat", "Saturday"),
    ("sun", "Sunday"),
]
PRIORITIES = ["A", "B", "C"]

_LEGACY_KEYS = (
    "event_name",
    "event_date",
    "available_hours_per_week",
    "sessions_per_week",
    "additional_notes",
    "current_date",
    "days_until_event",
    "weeks_until_event",
)


@dataclass
class PlanDates:
    start: datetime.date
    event: datetime.date
    days: int
    weeks: int


def load_goals() -> dict:
    try:
        goals = json.loads(GOALS_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(goals, dict):
        return {}
    return _drop_availability_location(_convert_legacy(goals))


def _convert_legacy(goals: dict) -> dict:
    if not any(key in goals for key in _LEGACY_KEYS):
        return goals
    converted = {k: v for k, v in goals.items() if k not in _LEGACY_KEYS}
    if "events" not in converted and (
        goals.get("event_name") or goals.get("event_date")
    ):
        converted["events"] = [
            {
                "name": goals.get("event_name") or "Target event",
                "date": goals.get("event_date") or "",
                "priority": "A",
                "description": "",
                "target": True,
            }
        ]
    if "background" not in converted and goals.get("additional_notes"):
        converted["background"] = goals["additional_notes"]
    return converted


def _drop_availability_location(goals: dict) -> dict:
    # Indoor/outdoor used to be a per-weekday setting; it is now decided per
    # session (season, weather, session type), so a stored location is stale.
    availability = goals.get("availability")
    if isinstance(availability, dict):
        for day in availability.values():
            if isinstance(day, dict):
                day.pop("location", None)
    return goals


def save_goals(goals: dict) -> None:
    GOALS_PATH.parent.mkdir(parents=True, exist_ok=True)
    GOALS_PATH.write_text(json.dumps(goals, indent=2))


def update_goals(partial: dict) -> dict:
    # Each editor writes only its own keys, so fields owned by the other editor survive.
    goals = load_goals()
    for key, value in partial.items():
        if value is None:
            goals.pop(key, None)
        else:
            goals[key] = value
    save_goals(goals)
    return goals


def target_event(goals: dict) -> dict | None:
    for event in goals.get("events") or []:
        if event.get("target"):
            return event
    return None


def _parse_date(value: Any) -> datetime.date | None:
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError:
        return None


def plan_dates(goals: dict, planning_date: datetime.date) -> PlanDates | None:
    event = target_event(goals)
    event_date = _parse_date(event.get("date")) if event else None
    if event_date is None:
        return None
    # Plans never schedule or change anything on the planning day itself, so a
    # workout already ridden (or about to be) that day is never overwritten.
    start = planning_date + datetime.timedelta(days=1)
    days = (event_date - start).days
    return PlanDates(start=start, event=event_date, days=days, weeks=max(days // 7, 1))


def require_plan_dates(
    goals: dict, planning_date: datetime.date
) -> tuple[str, PlanDates]:
    dates = plan_dates(goals, planning_date)
    event = target_event(goals)
    if dates is None or event is None:
        raise ValueError("No plan target with a valid date is set.")
    return event.get("name") or "plan target", dates


def _ftp_line(goals: dict, today: datetime.date) -> str | None:
    ftp = goals.get("current_ftp_watts")
    if not ftp:
        return None
    tested = _parse_date(goals.get("ftp_tested_on"))
    if tested is None:
        return f"{ftp} W (test date unknown)"
    weeks = (today - tested).days // 7
    age = "this week" if weeks < 1 else f"{weeks} week{'s' if weeks != 1 else ''} ago"
    return f"{ftp} W (tested {tested.isoformat()}, {age})"


def _athlete_section(goals: dict, today: datetime.date) -> str:
    rows: list[tuple[str, str]] = []
    if goals.get("age_years"):
        rows.append(("Age", f"{goals['age_years']} yrs"))
    if goals.get("weight_kg"):
        rows.append(("Weight", f"{goals['weight_kg']} kg"))
    if goals.get("gender") and goals["gender"] != "Prefer not to say":
        rows.append(("Gender", str(goals["gender"])))
    if ftp := _ftp_line(goals, today):
        rows.append(("FTP", ftp))
    if goals.get("max_hr_bpm"):
        rows.append(("Max HR", f"{goals['max_hr_bpm']} bpm"))
    if goals.get("experience_level"):
        rows.append(("Experience", str(goals["experience_level"])))
    if not rows:
        return ""
    table = "\n".join(f"| {k} | {v} |" for k, v in rows)
    return f"### Athlete\n\n| Parameter | Value |\n|---|---|\n{table}"


def _availability_section(goals: dict) -> str:
    availability = goals.get("availability") or {}
    outdoor_from = _parse_date(goals.get("outdoor_from"))
    max_indoor = goals.get("max_indoor_minutes")
    if not availability and outdoor_from is None and not max_indoor:
        return ""
    lines = ["### Weekly availability", ""]
    if availability:
        lines += ["| Day | Availability |", "|---|---|"]
        for key, label in WEEKDAYS:
            day = availability.get(key) or {}
            if day.get("rest") or not day.get("max_minutes"):
                value = "Rest"
            else:
                value = f"max {day['max_minutes']} min"
            lines.append(f"| {label} | {value} |")
        lines.append(
            "Maximum durations are trainer time; an outdoor ride of the same "
            "session takes longer."
        )
        lines.append("")
    if outdoor_from is not None:
        lines.append(
            f"- Outdoor riding realistic from {outdoor_from.isoformat()} "
            "(until then indoor only)"
        )
    else:
        lines.append("- Outdoor riding: not set (plan indoors)")
    if max_indoor:
        lines.append(f"- Longest indoor ride: {max_indoor} min")
    return "\n".join(lines)


def _season_section(goals: dict, today: datetime.date) -> str:
    events = goals.get("events") or []
    lines: list[str] = []
    if goals.get("main_goal"):
        lines.append(f"Main goal: {goals['main_goal']}")
        lines.append("")
    if events:
        lines += ["| Date | Event | Priority | Description |", "|---|---|---|---|"]
        for event in sorted(events, key=lambda e: e.get("date") or ""):
            name = event.get("name") or "Unnamed event"
            if event.get("target"):
                name = f"**{name} (plan target)**"
            lines.append(
                f"| {event.get('date') or '?'} | {name} | {event.get('priority') or ''}"
                f" | {event.get('description') or ''} |"
            )
        dates = plan_dates(goals, today)
        if dates:
            lines.append("")
            lines.append(
                f"Plan target in {dates.weeks} weeks ({dates.days} days from the plan "
                f"start {dates.start.isoformat()})."
            )
    if not lines:
        return ""
    return "### Season\n\n" + "\n".join(lines).strip()


def _background_section(goals: dict) -> str:
    background = (goals.get("background") or "").strip()
    return f"### Background\n\n{background}" if background else ""


def _history_section(goals: dict) -> str:
    summary = goals.get("history_summary") or {}
    text = (summary.get("text") or "").strip()
    if not text:
        return ""
    created = summary.get("created_on")
    heading = (
        f"### Recent training (summary as of {created})"
        if created
        else "### Recent training"
    )
    return f"{heading}\n\n{text}"


def _clarifications_section(goals: dict) -> str:
    clarifications = goals.get("clarifications") or []
    if not clarifications:
        return ""
    lines = ["### Clarifications"]
    for item in clarifications:
        answer = (item.get("answer") or "").strip() or "(skipped — no answer given)"
        lines.append("")
        # Trailing double space = Markdown hard line break, so Q and A stay on separate lines.
        lines.append(f"- **Q:** {item.get('question', '')}  ")
        lines.append(f"  **A:** {answer}")
    return "\n".join(lines)


def render_planning_context(goals: dict, title: str, today: datetime.date) -> str:
    sections = [
        _athlete_section(goals, today),
        _availability_section(goals),
        _season_section(goals, today),
        _background_section(goals),
        _history_section(goals),
        _clarifications_section(goals),
    ]
    body = "\n\n".join(s for s in sections if s)
    if not body:
        return ""
    return f"## {title}\n\n{body}\n\n---"
