---
title: Deepen intervals.icu integration
status: done   # see tasks/WORKFLOW.md for the lifecycle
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

- [x] Session lists (generation and adaptation) are produced through a forced `submit_sessions` tool call with a validated schema; each session's workout is written in intervals.icu workout-builder syntax.
- [x] After a plan is generated, the previous plan's unpaired future app events are deleted from intervals.icu and all new sessions are uploaded as structured workouts, each with a unique app `external_id`, without a confirmation dialog.
- [x] Plans start on the day after planning: a generated plan's first session date is tomorrow at the earliest, and its week count is measured from tomorrow.
- [x] Adapting requires a plan target: without one, Adapt Plan asks the user to set one in Plan… before any API call, and the session-list prompt fails instead of guessing dates.
- [x] The planning window, Training tab and prompts word the plan target so that it can be a race or a goal date (e.g. "End of winter FTP block").
- [x] After a plan is adapted, the app's unpaired events dated tomorrow or later are replaced by the adapted sessions; today's and past events, events already paired with an activity and events not created by the app are never modified or deleted.
- [x] If the upload fails after a successful generation/adaptation, the plan and the local session files are still saved, the user gets a warning, and a "Sync" action retries the upload (idempotent).
- [x] At startup (in a background worker) and on "Sync", the app fetches its events and their paired activities from intervals.icu and stores them as the calendar snapshot; the UI stays responsive, and a failed sync (e.g. intervals.icu unreachable) keeps the last snapshot and shows a status message instead of breaking the Training tab. *(Narrowed 2026-12-07, see Verification findings: starting the whole app offline is out of scope.)*
- [x] The Sessions table is built from the calendar snapshot and shows, per session: date, week, phase, name, duration, status (completed / missed / today / planned) and the date of the paired activity. Moving or editing a workout in intervals.icu is reflected after the next sync. Selecting a session shows its full description (purpose + workout).
- [x] The Completed/Comment columns, `sessions_log.json` and all code reading/writing it are removed; the adaptor's log section and the chat's session table are built from the calendar snapshot.
- [x] The adaptor syncs before it runs, so it sees the current calendar state.
- [x] `ruff check .`, `ruff format .`, `mypy ./` and `pytest` pass.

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
- **Plans start the day after planning (amendment).** Generation and adaptation never plan or change sessions for the day the planning happens; the plan start is tomorrow. This removes the "already ridden today" corner case entirely, at the cost that adapting in the morning doesn't adjust that day's workout.
  - Generation: plan start = generation date + 1 day. This applies to the plan-dates computation from story 0018 (`plan_dates()`: weeks/days to the target counted from the plan start), the generation prompt ("today's date" plus an explicit plan start of tomorrow; the plan starts tomorrow, not "this week") and the sessions prompt. The plan header keeps recording the generation date (`Generated on …`); adaptation derives the plan start as that date + 1 day.
  - The target event must lie after the plan start; the planning window's validation is adjusted accordingly.
  - Adaptation/upload: only sessions dated tomorrow or later are kept from the model's output and uploaded; replace only touches unpaired app events dated tomorrow or later.
- **Adapting requires a plan target (amendment).** No plan is generated without a target, so adapting toward a removed target makes no sense. `_on_adapt` checks for a target before starting the worker (no paid call is wasted) and shows "Set a plan target in Plan… first."; the session-list prompt is strict like the generation prompt (raises without a target), replacing the earlier "as stated in the plan" fallback. The shared check `require_plan_dates()` lives in `src/goals.py`.
- **A plan target can be a goal date (amendment).** Periodization needs a horizon, not necessarily a race: a target such as "End of winter FTP block" with the goal in its description works with the existing event model. Only the wording changes: the Season step speaks of "events and goal dates", the tab label is "Plan target", and the prompts describe the target as "a race or a goal date". A true open-ended (rolling) plan without any target is out of scope.
- **Replace = delete then upsert.** Fetch the app's events (prefix `aicoach-`) dated tomorrow or later, delete the unpaired ones via `PUT /athlete/{id}/events/bulk-delete` by `external_id`, then `POST /athlete/{id}/events/bulk?upsert=true` with the new sessions. Today's event is never touched, so there is no special case for a workout already ridden today. The upsert makes a retry after a partial failure safe.
- **Adaptation no longer splices past sessions from the original CSV.** Past events are never touched in intervals.icu, so `adapt_sessions()` only needs future sessions; `_splice_past_sessions()` is removed and only sessions dated tomorrow or later are kept from the model's output.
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
- Session generation/adaptation: forced `submit_sessions` tool call parsed into sessions; schema violations raise; adaptation output keeps only sessions dated tomorrow or later; truncation (`stop_reason`) still raises.
- Event mapping: session → event payload (category, type, date, `moving_time`, description = purpose + workout, `external_id` scheme incl. several sessions per day).
- Replace logic: only `aicoach-` events dated tomorrow or later and unpaired are deleted; today's, paired, past and foreign events are untouched; sessions dated today or earlier are not uploaded; delete happens before upsert.
- Adaptation without a target: `build_sessions_prompt` raises; `require_plan_dates` raises without a valid target. Wording: the Season step text mentions goal dates; the generation prompt describes the target as a race or a goal date.
- Plan start: `plan_dates()` starts tomorrow and counts weeks/days from there; the generation and sessions prompts state tomorrow as the plan start; adaptation anchors to the generation date + 1 day; the planning window rejects a target that isn't after the plan start.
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
6. ~~Start the app offline; check it starts, shows the last snapshot and a status message.~~ Dropped 2026-12-07 (see Verification findings). The failed-sync path is covered by the automated tests (unreachable API keeps the snapshot and reports the error).
7. Ask the chat about recent adherence; check it uses the completion data from intervals.icu.

## Out of Scope

- Starting the app without a network connection (decided during verification, 2026-12-07; see Verification findings).

<!-- Explicit non-goals, to prevent scope creep during implementation. -->

- A side-by-side comparison view of the original vs. actual plan (the frozen `sessions_original.json` keeps this possible later).
- Matching activities to sessions in the app (intervals.icu does the pairing).
- Migrating the existing `plan-*` events, `sessions_*.csv` or `sessions_log.json`.
- Uploading events that are not training sessions (races, notes, goals from story 0018's season list).
- Sports other than cycling.
- Open-ended (rolling) plans without any plan target.

## Implementation Notes

<!-- Filled in during/after implementation, not during drafting. What was
     actually built, especially where it deviates from Technical
     Decisions and why, plus any concrete results worth recording. -->

Implemented as drafted, built on the probe results below. Every decision the story did not spell out is listed under "Decisions not in the Technical Decisions" or "Deviations".

**Probe results** (`python -m scripts.probe_intervals_events`, run against the real account on 2026-12-06, with your approval)
- Events (`GET /athlete/{id}/events`) carry `external_id` and **`paired_activity_id` directly**. Pairing is therefore read from the event listing itself.
- Activities carry `paired_event_id` (the reverse link); it is only used indirectly (see below).
- `POST /events/bulk?upsert=true` works with the personal API key.
- `PUT /events/bulk-delete` with `[{"external_id": …}]` works and returns `{"eventsDeleted": n}`.
- A test event on 2030-01-01 (`aicoach-probe-1`) was created, listed back and deleted.
- The existing `plan-*` events show real moves (e.g. `plan-2026-11-17` now sits on 2026-11-16). This confirmed the need for the collision guard below.

**What was built**
- `src/constants.py`:
  - `SESSIONS_ORIGINAL_PATH` → `sessions_original.json`.
  - New: `SESSIONS_CURRENT_PATH`, `CALENDAR_SNAPSHOT_PATH`, `EXTERNAL_ID_PREFIX = "aicoach-"`.
  - Removed: `SESSIONS_ADAPTED_PATH`, `SESSIONS_LOG_PATH`.
- `src/data/intervals_api.py`:
  - `list_events`, `upsert_events`, `delete_events` (by `external_id`), sharing a `_request` helper that raises `IntervalsClientError` on network errors and non-2xx responses. An empty upsert or delete makes no request.
  - `_normalize_activity` keeps `paired_event_id`.
- `src/ai/session_list.py` (new):
  - The `submit_sessions` tool schema and `build_sessions_prompt()`, which replaces the CSV prompt and teaches the workout syntax with one example.
  - `validate_sessions()`: type and ISO-date checks, positive duration, bool rejected as int; violations raise `ValueError`. The result is sorted by date.
  - `request_sessions()`: forced `tool_choice`, and any stop_reason other than `tool_use` raises.
- Generation and adaptation:
  - `generate_sessions()` writes `sessions_original.json` and `sessions_current.json` (`uploaded: false`).
  - `adapt_sessions()` keeps only sessions dated ≥ today and writes `sessions_current.json` (`uploaded: false`); its plan start still comes from `plan_generated_on()` (story 0018).
  - `_extract_csv`, `_splice_past_sessions` and `_drop_malformed_rows` are removed.
- `src/data/calendar.py` (new):
  - Session file I/O.
  - `assign_external_ids`, `session_to_event`, `replace_future_events`, `upload_current_sessions`.
  - `sync_calendar`, `load_snapshot`, `session_status`.
- Consumers:
  - The adaptor's `_build_log_section(today)` and the chat's `_build_session_table()` read the snapshot.
  - The adaptor prompt now refers to paired activities instead of completion dates.
- Workers:
  - New `CalendarSyncWorker`.
  - `PlanGeneratorWorker` takes the activity client and uploads, then syncs, after generation.
  - `PlanAdaptorWorker` syncs first, then adapts, then uploads and syncs.
  - New `upload_failed(str)` signal on both.
  - `sessions_incomplete` is removed (schema validation replaces the dropped-row handling).
- Training tab:
  - The Sessions table comes from the snapshot: Date, Week, Phase, Session, Duration, Status, Activity date. It is read-only, rows are coloured by status, and the detail pane shows the description (purpose + workout).
  - A "Sync with intervals.icu" button and a sync status label.
  - Sync runs at startup.
  - Completed/Comment columns, log load/save, prefill and row-colour refresh are removed.
- `scripts/probe_intervals_events.py` (new). README updated.

**Decisions not in the Technical Decisions**
- **Pending-upload flag, single Sync button** (discussed with you):
  - `sessions_current.json` is `{"uploaded": bool, "sessions": […]}`. Generation and adaptation write it with `false`; a successful upload flips it to `true`. The flag survives restarts.
  - Sync uploads first only while `uploaded` is false, then always pulls.
  - If every Sync re-uploaded, it would reset workouts you moved in intervals.icu.
- **Sync window** (discussed with you): from the first session date in `sessions_original.json` to the last session date in `sessions_current.json` + 60 days (`SYNC_MARGIN_DAYS`).
  - It falls back to whichever file exists.
  - With no local sessions, the snapshot is empty and no request is made.
  - After a regeneration, the previous plan's sessions fall outside the window and leave the table; their events stay untouched in intervals.icu.
- **Week/phase are not intervals.icu fields.** The snapshot joins them from the local files by `external_id` (current wins over original).
  - After an upload, `sessions_current.json` stores the `external_id` actually used, so the join stays correct even when the collision guard renumbers a session.
  - A workout moved in intervals.icu shows its new date and keeps its week.
- **Paired-activity date:** activities are listed from the window start only when at least one event is paired, and matched by the event's `paired_activity_id`.
- **Replace step and the replace window:** the replace step lists app events from today − 60 days to the last new session + 60 days.
  - "Kept" means past or paired; "replaceable" means unpaired and dated ≥ today.
  - Sessions dated before today are never uploaded.
- **After an upload, `sessions_current.json` holds only the uploaded sessions**: those dated ≥ today, minus today's when today's app event is already paired.
  - If a failed upload is only retried days later, sessions dated before the retry day are not uploaded. In that case they were missed while offline anyway.
- **An adaptor sync failure aborts the adaptation** with an error. Without intervals.icu there are no activities to analyse and the upload would fail too.
- **Ordering in the workers:** `finished` is emitted before `upload_failed` / `sessions_failed`, so the plan is on screen before the modal warning. A failed session list skips the upload, so intervals.icu keeps the previous sessions.
- `clear_derived_plan_data()` also deletes the old calendar snapshot, so the previous plan's state isn't shown before the first sync of the new plan.
- **Concurrency:** while a sync runs, Plan…, Adapt and Sync are disabled (via a `_syncing` flag, not `QThread.isRunning()`, which can still be true when the finished signal arrives). Sync is refused while generation or adaptation is busy.
- **Layering:** the session-file I/O lives in `src/data/calendar.py` (the AI module imports it), not in `src/ai/`, so the data layer doesn't depend on the AI layer.
- **Truncation check:** `_raise_if_truncated` stays as it was for plan generation (expects `end_turn`). `request_sessions()` has its own check, which expects `tool_use` from the forced call.

**Deviations**
- **`external_id` collision guard.** The story assumed past or paired events "never collide with future dates". That doesn't hold once workouts are moved: an event planned for a future date, moved to a past day and ridden, keeps the id of its original date, and a new session on that date would upsert over it.
  - `assign_external_ids()` therefore takes the ids of kept events as `taken` and uses the next free `<n>` (e.g. `aicoach-2026-12-08-2`).
  - This is also why the replace step lists 60 days back, not just from today.

**Verification**
- `ruff check .`, `ruff format .`, `mypy ./`, `pytest`: all pass (419 tests).
- New test files:
  - `tests/test_calendar.py`: mapping, ids per day and skipping taken ids, the replace rules (incl. delete before upsert, paired today, moved kept event), the sync snapshot (pairing, activity date, week join, range, pending upload retried or not, unreachable API keeps the snapshot), statuses.
  - `tests/test_ai_session_list.py`: prompt, schema validation, forced call, truncation.
- Rewritten tests:
  - Adaptor tests (snapshot log section, tool-call sessions keep ≥ today and mark the upload pending, truncation, plan start anchoring).
  - Chat tests (session table from the snapshot).
  - Generator tests (`generate_sessions` files, `clear_derived_plan_data`).
  - `tests/test_intervals_api.py` (event request shapes and errors).
  - `tests/test_ui_workers.py` (sync worker, sync before adapting, upload failure keeps the plan, sync failure aborts).
- Headless UI smoke test (offscreen Qt, temporary files, intervals.icu faked):
  - Table statuses, activity date and the description pane are correct.
  - A moved event shows its new date and keeps its week.
  - Buttons are locked during the sync and re-enabled after it.
  - An offline sync keeps the snapshot and shows the error.
  - The chat session table is built from the snapshot.
- `MainWindow` builds with `--test`. There are no new-format session files there yet, so the startup sync makes no request.
- Manual Test Plan step 1 (the probe) is done (see above). Steps 2–7 (generation and real calendar writes) are **not yet run**; they are deferred to the combined session with story 0018, as the Test Plan says.
- The old `plan-*` events are still in your intervals.icu calendar. Per the story, you delete them by hand before the first generation (manual step 2).

**Amendment: plans start the day after planning; target required for adapting; goal-date wording** (implemented on top of commit `600642b`)
- **What was built:**
  - **Plan start:** `plan_dates(goals, planning_date)` in `src/goals.py` now sets `start = planning_date + 1 day` and counts days/weeks to the target from there. It is the single place that defines the plan start. Generation passes today; adaptation passes the plan's `Generated on` date (unchanged), so both get the day after automatically. The header still records the actual generation date.
  - **`require_plan_dates()`** moved from `plan_generator._require_plan_dates` to `src/goals.py` and is used by both prompts. Without a valid target it raises `ValueError("No plan target with a valid date is set.")`.
  - **Generation prompt:** lists today's date and an explicit "Plan start: <tomorrow> — never schedule anything for today or earlier". The plan spans the weeks "starting on <tomorrow>" instead of "this week". The target is described as "a race or a goal date (see its description and the main goal)". Season *entries* before/after the plan target, and the FTP rule says "within 2 weeks of the plan target".
  - **Sessions prompt:** strict. It shows the plan start (planning date + 1), "no session before that date" and "Plan target date". The "as stated in the plan" fallback is removed.
  - **Adaptation:** `adapt_sessions()` keeps only sessions dated ≥ tomorrow. The adaptor prompt now says "Only modify sessions scheduled for <tomorrow> or later. Sessions on or before today (<today>) are history". This wording change wasn't spelled out in the amendment, but follows from it.
  - **Upload:** `replace_future_events()` uses `first = today + 1`. It uploads only sessions ≥ first and deletes only unpaired app events ≥ first. Today's events (paired or not) are kept and their ids count as taken. The paired-today special case is removed. The renumbering (collision guard) is unchanged.
  - **UI:**
    - `_on_adapt` refuses without a plan target ("Set a plan target in Plan… first …") before the worker starts, so no paid call runs.
    - The planning window rejects a target that isn't after the plan start (i.e. today or tomorrow), with the message "must be dated after the plan start (tomorrow)".
    - The Season step text speaks of "events and goal dates" with an example ("End of winter FTP block").
    - The tab label is "Plan target:".
  - The renderer's season line reads "Plan target in N weeks (D days from the plan start YYYY-MM-DD)".
  - README updated.
- **Decisions not in the Technical Decisions:** the legacy-conversion placeholder name for an unnamed event stays "Target event". It only appears for old files without an event name.
- **Verification:**
  - `ruff check .`, `ruff format .`, `mypy ./`, `pytest`: all pass (425 tests).
  - New and updated tests:
    - `plan_dates` (start = tomorrow, 90 days / 12 weeks); `require_plan_dates` (returns name and dates; raises without a target).
    - Season line; generation prompt (plan start, target wording, horizon and FTP wording).
    - Sessions prompt (start = planning date + 1, raises without a target).
    - Adaptor (anchoring 2026-11-29 → start 2026-11-30, today's session dropped).
    - Calendar (today's sessions not uploaded, today's paired and unpaired events never deleted).
    - New `tests/test_ui_planning_window.py` (offscreen): no target and a target tomorrow are rejected, the day after is accepted, and the Season text mentions goal dates.
  - Manual Test Plan steps 2–7 remain deferred to the combined session with story 0018.

**Status after the workflow change (2026-12-07):** reopened to `in-progress`. Under the updated WORKFLOW.md, `done` requires the manual Test Plan steps to be verified as well. The code is complete and committed; manual steps 2–7 are pending (Part 1 of the combined manual session with story 0018 started 2026-12-07; the calendar sync at startup works with no sessions uploaded yet).

### Verification findings
- **Forced `tool_choice` rejected by Sonnet 5.5** (found by review before the first real run): `request_sessions()` forced the `submit_sessions` tool, which Sonnet 5.5 answers with a 400. This was fixed in separate story 0019 (before the workflow change): `tool_choice` `auto` + `strict: true` + a prompt instruction, guarded by the shared validating fake in `tests/fake_anthropic.py`, and verified with one real smoke call.
- **The app does not start offline** (manual session, Block E, 2026-12-07). Cause:
  - The calendar sync from this story behaves as designed offline. The background worker caught the `IntervalsClientError` and logged "calendar sync failed".
  - The app still exits, because of the activity viewer's code, not this story's: `MainWindow.__init__` calls `_load_recent_activities()`, which calls `list_activities()` directly and doesn't catch the error ([src/ui/main_window.py](../src/ui/main_window.py)). The window is never built.
  - The exception doesn't reach `app.log`, because unhandled exceptions are not logged.

  **Decision (athlete, 2026-12-07):** the app doesn't need to work offline for now, so no fix.
  - The acceptance criterion is narrowed to what this story owns: a failed sync keeps the last snapshot and shows a status message.
  - Manual step 6 is dropped.
  - Offline start is listed under Out of Scope. If it's wanted later, it is a story of its own (activity viewer start-up, plus logging of unhandled exceptions).
- **An adapted session list was rejected for an invalid date** (manual session, Part 2, 2026-12-08). Adapt Plan succeeded: 2 turns, ~8,700 output tokens, and the adapted plan was saved. The following session-list call (10,528 input / 17,553 output tokens) returned session 5 with `date: "2further"`. `validate_sessions()` rejected the whole list, so nothing was uploaded and the calendar stayed unchanged, as designed. Cost of the attempt: about $0.33.
  - Cause: the strict schema typed `date` only as a string, with "ISO date YYYY-MM-DD" in the description. Strict mode enforces the schema, not the description.
  - Fix: `"format": "date"` on the `date` property in `SUBMIT_SESSIONS_TOOL` (`src/ai/session_list.py`). Strict tool use supports this string format, so decoding is constrained to valid dates. `validate_sessions()` keeps its date check as a backstop.
  - Guard: `test_date_format_enforced_by_schema` (`tests/test_ai_session_list.py`).
  - Real API check (2026-12-08, `python -m scripts.smoke_session_list`): HTTP 200, `stop_reason=tool_use`, 1,911 input / 3,274 output tokens (≈ $0.04). All 6 sessions parsed with valid dates.

**Manual verification, Part 1** (2026-12-07; checks run and reported by the athlete):
- Verified:
  - step 1 (probe, earlier);
  - step 2: old events deleted, then a real generation uploaded 60 events from tomorrow on as structured workouts with correct dates, durations and names;
  - the Sessions tab lists them as planned with week, phase and setting;
  - the plan-target and plan-start amendment;
  - the calendar sync at startup.
- Step 6 was dropped (see Verification findings).
- **Pending (Part 2, after some rides):** step 3 (completed/missed after a sync), step 4 (moved workout), step 5 (Adapt replaces only future unpaired app events), step 7 (chat adherence). Until then the story stays `in-progress`.

**Part 2 status (2026-12-08):** steps 3/4 are open, after the first ride. Step 5 (Adapt) is postponed by the athlete's decision: Adapt will be reworked in a new v6 story (Adapt runs through the planning window with an AI review). The adaptation is then run once for both stories' checks. Step 7 (chat adherence) is open.

**Part 2, step 5 (2026-12-08):** the adaptation ran through story 0021's flow. Unpaired future app events were replaced (59 deleted, 1 kept, 56 uploaded), and the sessions match the adapted plan in intervals.icu. The athlete confirmed that the manual intervals.icu entry is untouched, so step 5 is verified. Steps 3, 4 and 7 remain open.

**Part 2, steps 3, 4 and 7 (checks run and reported by the athlete):**
- step 3: a paired ride shows as completed with its activity date after Sync, and a skipped past session as missed;
- step 4: a workout moved in intervals.icu shows its new date with the same week after Sync;
- step 7: the chat answers adherence questions from the completed/missed data.

**Status:** done. All acceptance criteria are met (the offline-start criterion was narrowed on 2026-12-07, see Verification findings). The whole Test Plan is verified, except step 6, which was dropped.
