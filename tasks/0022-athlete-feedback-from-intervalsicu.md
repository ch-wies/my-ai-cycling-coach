---
title: Athlete feedback from intervals.icu for the coach
status: draft   # see tasks/WORKFLOW.md for the lifecycle
release: v7     # see tasks/WORKFLOW.md; can be set before status: ready
---

## Problem / Context

The coach cannot read any subjective feedback from the athlete. Story 0017 removed the in-app Completed/Comment columns ("Comments live in intervals.icu (activity notes)"), but nothing was wired to read those comments back, so today feedback entered in intervals.icu never reaches the adaptor or the chat.

### Current state

- `IntervalsClient._normalize_activity()` (`src/data/intervals_api.py`) keeps only numeric metadata (distance, time, avg power/HR, trainer, paired event).
- `sync_calendar()` (`src/data/calendar.py`) already calls `list_activities()` for the sync range when app events are paired, but only uses it for activity dates. The snapshot stores the event's `description`, which is the coach's own workout text, not athlete feedback.
- The adaptor's `build_session_log()` (`src/ai/plan_adaptor.py`) and the chat's `_build_session_table()` (`src/ai/chat_session.py`) render the snapshot as date / name / status / paired activity only.
- The `list_recent_activities` and `get_activity_details` tools (`src/ai/tools.py`) expose no subjective fields.

### What intervals.icu offers (verified against the live API, 2026-12-11)

- The activity list (`GET /athlete/{id}/activities`) already returns `description` (free text), `icu_rpe` (1–10), `feel` (1–5) and `session_rpe` for each activity, so reading them costs no extra request.
- Activity notes (the "Notes" panel in the intervals.icu UI) are messages: `GET /activity/{id}/messages` returns a list with `type` (`TEXT`), `content`, `name` (author) and `created`. This takes one request per activity.
- Calendar notes are events with category `NOTE` (not used by this story; see Out of Scope).

## Acceptance Criteria

- [ ] On every calendar sync, each paired session in the snapshot carries the activity's RPE (`icu_rpe`), feel (`feel`) and the text of its intervals.icu activity Notes; a session without a paired activity carries none.
- [ ] The adaptor's session log and the chat's session table show RPE, feel and notes for each completed session, plus a one-line legend explaining the scales, so the coach sees the feedback without calling a tool.
- [ ] `list_recent_activities` shows RPE and feel for every listed activity that has them, including rides not paired with a planned session.
- [ ] A new read-only tool `get_activity_notes(activity_id)` returns the Notes of any activity; it is part of `TOOLS` (so chat, adaptor and planning review all get it) and has a status message.
- [ ] Failing to fetch the Notes of one activity does not break the sync: it is logged as a warning, that session's notes stay empty, and the rest of the sync completes.
- [ ] A snapshot written before this story (sessions without the new fields) still loads and renders; the next sync fills the fields in.
- [ ] Tests, `ruff check .`, `ruff format .` and `mypy ./` pass.

## Technical Decisions

- **Sources: RPE, feel and activity Notes only.** The activity `description` and calendar `NOTE` events were considered and left out (user decision, 2026-12-11). `session_rpe` is ignored: it is just RPE × minutes and adds nothing the coach can't derive.
- **RPE and feel come from the existing list call.** `_normalize_activity()` adds `rpe` (from `icu_rpe`) and `feel` (from `feel`), both `int | None`. `sync_calendar()` already calls `list_activities()` when events are paired. It keeps the whole normalized activity per ID, not just the date, and copies `rpe`/`feel` onto the session. No extra request.
- **Notes via a new client method.** `IntervalsClient.get_activity_notes(activity_id) -> list[str]` calls `GET /activity/{id}/messages` and returns the `content` of messages with `type == "TEXT"` in `created` order, skipping empty ones. The author is dropped (single-athlete app). HTTP or network errors raise `IntervalsClientError`, the same as the other client methods.
- **Notes are fetched for every paired activity on every sync (no cache).** This is the simplest option and always current. It runs inside the existing background sync worker, so the UI stays responsive. A typical plan range means roughly 30–40 requests. If one request fails, `sync_calendar()` catches `IntervalsClientError` for that activity, logs a warning, stores `notes: []` and carries on. Failing the whole sync would throw away the RPE/feel and status of every other session over one missing note.
- **Snapshot schema.** Each session gains `rpe: int | None`, `feel: int | None` and `notes: list[str]`. Readers use `.get()` with defaults, so old snapshots need no migration.
- **Feel scale.** intervals.icu feel is 1 = Strong, 2 = Good, 3 = Normal, 4 = Poor, 5 = Weak (lower is better; confirmed by the user). A `FEEL_LABELS` mapping in `src/data/calendar.py` renders feel as e.g. `feel 2 (Good)`; RPE renders as `RPE 5/10`. All renderers share one formatting helper there.
- **Rendering for the coach.**
  - Adaptor `build_session_log()`: the existing line gets the feedback appended, e.g. `- 2026-12-08 Endurance + Spin-ups: Completed — paired activity i123 on 2026-12-08 — RPE 3/10, feel 2 (Good) — notes: "nothing special, pretty mellow session."`. Several notes are joined with ` / `.
  - Chat `_build_session_table()`: new columns `RPE | Feel | Notes`. Newlines in notes become spaces, and `|` is escaped so the markdown table stays intact.
  - Both start with one legend line under the heading: RPE 1–10 (10 = maximal effort); feel 1–5 (1 = Strong … 5 = Weak); notes are the athlete's own words. The legend sits in the data section, so no system prompt changes are needed.
  - Notes are not truncated: they are short by nature and the coach should see them in full.
- **Tools.** `_list_activities()` appends `| RPE n/10 | feel n (Label)` when present. `get_activity_notes` goes into `TOOLS` with an `activity_id` parameter, gets the description "Read the athlete's own notes on an activity (how it felt, problems, context)", and its `TOOL_STATUS_MESSAGES` entry is "Reading your activity notes…". `_execute_tool()` dispatches to it. With no notes it returns `No notes for activity {id}.`, and on a client error it returns an error string, like the other tools.

## Test Plan

Automated (with mocked HTTP and fake clients, following the existing tests):

- `tests/test_intervals_api.py`: `_normalize_activity` maps `icu_rpe`/`feel` to `rpe`/`feel` (and missing → `None`). `get_activity_notes` returns TEXT contents in `created` order, skips non-TEXT and empty messages, and raises `IntervalsClientError` on a non-200 response.
- `tests/test_calendar.py`: `sync_calendar` stores `rpe`, `feel` and `notes` on paired sessions and none on unpaired ones. A notes failure for one activity logs a warning, leaves that session's `notes` empty and still writes the snapshot with the other sessions' notes.
- `tests/test_ai_plan_adaptor.py`: `build_session_log` renders the legend, `RPE 3/10, feel 2 (Good)` and quoted notes. A session from an old snapshot without the fields renders without errors and without feedback.
- `tests/test_ai_chat_session.py`: the session table has the RPE/Feel/Notes columns, collapses multi-line notes and escapes `|`.
- `tests/test_ai_tools.py`: `list_recent_activities` output includes RPE/feel when present. `get_activity_notes` returns the notes, the "No notes" message and an error string on client failure. The tool appears in `TOOLS` and `TOOL_STATUS_MESSAGES`.

Manual (real intervals.icu reads; step 3 makes Anthropic API calls and needs confirming with a cost estimate first):

1. Start the app (or press Sync) and time the sync. It completes in the background with the UI responsive.
2. Open the calendar snapshot JSON. The 2026-12-08 "Endurance + Spin-ups" session has `rpe: 3`, `feel: 2` and the note "nothing special, pretty mellow session."; missed or planned sessions have no feedback.
3. In the chat, ask how the last session went. The coach cites RPE, feel and the note without calling a tool. Then add a Note to an unpaired ride (e.g. 2026-11-22 "Vienna Road Cycling") in intervals.icu and ask about that ride: the coach calls `get_activity_notes` and quotes it.

## Implementation Notes
