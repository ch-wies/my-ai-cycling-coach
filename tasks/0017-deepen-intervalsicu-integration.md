---
title: Deepen intervals.icu integration
status: ready   # see tasks/WORKFLOW.md for the lifecycle
release: v6       # see tasks/WORKFLOW.md; can be set before status: ready
---

## Problem / Context

intervals.icu offers a good interface for planning and tracking sessions, and it already knows which planned workouts were completed and when. Currently the app keeps its own parallel bookkeeping: the user enters a completed date (and comment) for every session by hand in the Sessions table, and the plan never reaches the intervals.icu calendar unless it is converted and uploaded by hand.

This story makes intervals.icu the place where the plan lives: every generated or adapted plan is uploaded to the intervals.icu calendar automatically, each session with a unique identifier, and the Sessions table, completion status, adaptor and chat all read the session state back from intervals.icu. Manual completion tracking is removed.

Pull (session state) and push (plan upload) are kept in one story on purpose: the state read back is that of the uploaded events, so the two parts depend on each other.

### Current state

- intervals.icu is already the app's sole activity data source (`src/data/intervals_api.py`), read-only: `list_activities()` and `download_activity()`, auth via the personal API key (HTTP Basic, user `API_KEY`).
- Session lists are produced by a separate LLM call as CSV (`generate_sessions()` in `src/ai/plan_generator.py`, `adapt_sessions()` in `src/ai/plan_adaptor.py`) with free-text `warmup`/`main_set`/`cooldown` columns, written to `sessions_original.csv` / `sessions_adapted.csv`. Adaptation takes past rows verbatim from the original CSV and drops malformed CSV rows (story 0010).
- Completion is tracked manually in `sessions_log.json` (keyed by plan date: `completed_date`, `comment`), edited in the Sessions table (`training_tab.py`) and consumed by the adaptor (`_build_log_section()`) and the chat (`_build_session_table()`, rebuilt into the system prompt on every chat turn inside `ChatWorker`).
- A manual proof of concept exists: `scratch/upload_to_intervals.py` uploaded `scratch/events.json` (the current plan, 70 sessions 2026-11-17 to 2027-04-25, converted from `sessions_original.csv`) via `POST /athlete/{id}/events/bulk?upsert=true`. Each event has `category: WORKOUT`, `start_date_local`, `type: Ride`, `name`, `moving_time`, `external_id` (`plan-YYYY-MM-DD`) and a `description` that holds a purpose sentence plus a structured workout in intervals.icu workout-builder syntax (`Warmup` / `Main Set` / `Cooldown` sections, `- 10m 50%`, `- 10m ramp 50-65%`, `3x` repeat blocks, cadence targets like `55-65rpm`). This upload worked fine.

## Acceptance Criteria

<!-- Checklist of concrete, verifiable outcomes. -->

- [ ] Session lists (generation and adaptation) are produced through a forced `submit_sessions` tool call with a validated schema; each session's workout is written in intervals.icu workout-builder syntax.
- [ ] After a plan is generated, the previous plan's unpaired future app events are deleted from intervals.icu and all new sessions are uploaded as structured workouts, each with a unique app `external_id`, without a confirmation dialog.
- [ ] After a plan is adapted, the app's unpaired events dated today or later are replaced by the adapted sessions; past events, events already paired with an activity and events not created by the app are never modified or deleted.
- [ ] If the upload fails after a successful generation/adaptation, the plan and the local session files are still saved, the user gets a warning, and a "Sync" action retries the upload (idempotent).
- [ ] At startup (in a background worker) and on "Sync", the app fetches its events and their paired activities from intervals.icu and stores them as the calendar snapshot; the UI stays responsive and the app still starts when intervals.icu is unreachable (last snapshot shown, with a status message).
- [ ] The Sessions table is built from the calendar snapshot and shows, per session: date, week, phase, name, duration, status (completed / missed / today / planned) and the date of the paired activity. Moving or editing a workout in intervals.icu is reflected after the next sync. Selecting a session shows its full description (purpose + workout).
- [ ] The Completed/Comment columns, `sessions_log.json` and all code reading/writing it are removed; the adaptor's log section and the chat's session table are built from the calendar snapshot.
- [ ] The adaptor syncs before it runs, so it sees the current calendar state.
- [ ] `ruff check .`, `ruff format .`, `mypy ./` and `pytest` pass.

## Technical Decisions

<!-- Code-related decisions made during drafting, with rationale. -->

- **One story for push and pull.** Both go into v6 anyway, and the pull side reads back exactly what the push side uploaded.
- **Upload is unconditional.** intervals.icu is already a hard requirement (sole activity source), so there is no "without intervals.icu" path and no confirmation dialog: one code path only.
- **intervals.icu is the source of truth for the current sessions.** The app does no activity-to-session matching; intervals.icu pairs completed activities with planned events, and the app reads that pairing back. Workouts moved or edited in the intervals.icu calendar are therefore reflected in the app.
- **Manual completion tracking is dropped.** `sessions_log.json`, `SESSIONS_LOG_PATH`, the Completed/Comment columns and their autosave/prefill/row-colour code go away. Comments live in intervals.icu (activity notes). One bookkeeping path instead of two.
- **Session list via a forced tool call.** `generate_sessions()` and `adapt_sessions()` call the model with a single tool `submit_sessions(sessions[])` and `tool_choice` forcing it (same "terminal tool" idea as `submit_planning_review` in story 0018). Per-session schema: `date` (ISO), `week` (int), `phase`, `name`, `duration_min` (int), `purpose` (one sentence), `workout` (workout-builder text). Multi-line workout text needs no CSV quoting, and schema validation replaces `_extract_csv()` / `_drop_malformed_rows()`. Output token volume is roughly the same as today's CSV (the free-text warmup/main_set/cooldown are replaced by the workout text; intensity/target-%FTP columns are dropped because the workout carries them).
- **Workout syntax is taught in the sessions prompt.** A compact reference of the subset used in `scratch/events.json` (section headers, `- <duration> <%FTP or range>`, `ramp`, `Nx` repeat blocks with blank lines around them, optional `rpm`) plus one full example. Power targets always as % of FTP, so FTP updates in intervals.icu rescale the workouts automatically.
- **Event mapping is deterministic code, not the model's job.** `category: WORKOUT`, `type: Ride`, `start_date_local: <date>T00:00:00`, `name`, `moving_time: duration_min * 60`, `description: purpose + "\n\n" + workout`, `external_id` as below.
- **`external_id` scheme: `aicoach-<date>-<n>`** (n = 1-based index of the session on that day). The `aicoach-` prefix identifies app-created events. Uniqueness across plans is guaranteed because a new upload always deletes the app's unpaired future events first; past/paired events keep their ids and never collide with future dates.
- **Replace = delete then upsert.** Fetch the app's events (prefix `aicoach-`) dated today or later, delete the unpaired ones via `PUT /athlete/{id}/events/bulk-delete` by `external_id`, then `POST /athlete/{id}/events/bulk?upsert=true` with the new sessions. Only corner case is today: if today's app event is already paired (ridden before adapting), it is kept and adapted sessions dated today are not uploaded. The upsert makes a retry after a partial failure safe.
- **Adaptation no longer splices past sessions from the original CSV.** Past events are never touched in intervals.icu, so `adapt_sessions()` only needs future sessions; `_splice_past_sessions()` is removed and only sessions dated today or later are kept from the model's output.
- **The calendar snapshot is the app's single read model.** A sync function in `src/data/` fetches the app's events (whole plan date range) and the activities paired with them, and writes `calendar_snapshot.json` in `APP_DIR` (sessions with planned fields, intervals.icu event id, paired activity id/date). The Sessions table, the chat's session table and the adaptor's log section all read the snapshot. This keeps network calls out of `ChatWorker`'s per-turn `build_system()` and gives the offline fallback for free.
- **Sync runs in a QThread worker** at startup, on the "Sync" button, after each generation/adaptation upload, and at the start of `PlanAdaptorWorker.run()`.
- **Local files:** `sessions_original.json` (frozen snapshot of the generated plan's sessions, kept for later comparison) and `sessions_current.json` (the last uploaded session set, used by the Sync retry). Both replace the CSVs; `SESSIONS_ADAPTED_PATH`/`SESSIONS_LOG_PATH` are removed. `clear_derived_plan_data()` keeps deleting the adapted plan.
- **API details are verified first.** Before building on them, a dev script `scripts/probe_intervals_events.py` checks against the real account: that the personal API key can write events, that `GET /athlete/{id}/events` returns `external_id`, and which field links a planned event and its activity (e.g. `paired_event_id` on the activity). The read/write functions follow whatever the probe shows.
- **Fresh start, no migration.** The events uploaded by the scratch script (`plan-YYYY-MM-DD`) are not recognised as app events; the user deletes them by hand and regenerates the plan after v6. Existing `sessions_*.csv` and `sessions_log.json` are left on disk but ignored.
- **Ordering with story 0018:** 0018 rewrites the generation/adaptor prompts and the plan start-date computation in the same files. Implement 0017 after 0018 on `release/v6`.

## Test Plan

<!-- How to verify the implementation once done: manual steps and/or
     specific automated tests to add/run. -->

Automated (API client and HTTP mocked, no real API calls):
- Session generation/adaptation: forced `submit_sessions` tool call parsed into sessions; schema violations raise; adaptation output keeps only sessions dated today or later; truncation (`stop_reason`) still raises.
- Event mapping: session → event payload (category, type, date, `moving_time`, description = purpose + workout, `external_id` scheme incl. several sessions per day).
- Replace logic: only `aicoach-` events dated today or later and unpaired are deleted; paired, past and foreign events are untouched; if today's app event is paired, adapted sessions for today are skipped; delete happens before upsert.
- intervals client: bulk upsert / bulk-delete / event listing request shapes and error handling (`IntervalsClientError`).
- Sync: snapshot built from events + paired activities; unreachable API keeps the previous snapshot and reports an error.
- Sessions table status derivation (completed / missed / today / planned) from the snapshot.
- Adaptor log section and chat session table built from the snapshot; tests referencing `sessions_log.json` / the CSV files are removed or rewritten.
- Workers: sync worker emits result/error; generator/adaptor workers report upload failure without losing the plan.

Manual (real intervals.icu writes, and API calls for generation/adaptation, which need confirming with a cost estimate first). Run in one combined session together with story 0018's manual tests, once both stories are implemented: the plan generated in 0018's flow is the one uploaded here, so one generation covers both. Implementation of each story verifies its automated tests; the manual steps are deferred to that combined session. Note: `--test` mode uses a separate `APP_DIR` but the same intervals.icu account, so these steps write to the real calendar.
1. Run `python -m scripts.probe_intervals_events`; confirm write access, `external_id` in listings and the pairing field.
2. Delete the old `plan-*` events by hand. Generate a plan; check the events appear in the intervals.icu calendar as structured workouts (power graph) with correct dates, durations and names.
3. Complete or pair a ride; press Sync; check the session shows as completed with the activity date, and an unpaired past session shows as missed.
4. Move a future workout to another day in intervals.icu; Sync; check the table reflects the move.
5. Add a manual note/event in intervals.icu; run Adapt Plan; check future unpaired app events are replaced, while past/paired app events and the manual entry are untouched.
6. Start the app offline; check it starts, shows the last snapshot and a status message.
7. Ask the chat about recent adherence; check it uses the completion data from intervals.icu.

## Out of Scope

<!-- Explicit non-goals, to prevent scope creep during implementation. -->

- A side-by-side comparison view of the original vs. actual plan (the frozen `sessions_original.json` keeps this possible later).
- Matching activities to sessions in the app (intervals.icu does the pairing).
- Migrating the existing `plan-*` events, `sessions_*.csv` or `sessions_log.json`.
- Uploading events that are not training sessions (races, notes, goals from story 0018's season list).
- Sports other than cycling.

## Implementation Notes

<!-- Filled in during/after implementation, not during drafting. What was
     actually built, especially where it deviates from Technical
     Decisions and why, plus any concrete results worth recording. -->
