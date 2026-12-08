---
title: Improve plan mode
status: done   # see tasks/WORKFLOW.md for the lifecycle
release: v6     # see tasks/WORKFLOW.md; can be set before status: ready
---

## Problem / Context

Currently the plan mode is very rudimentary and only lives in a tab. In practice the comments field is very important to give more context. The planning mode should get a more complete window where the user is guided to give more context about the goals.

Furthermore, the AI agent creating the plan might have questions. So there should also be an interactive way of getting more information from the user that can be used to improve the planning stage.

Both parts are deliberately kept in one story: the question round plugs into the planning window, and designing the window without it would leave a UI that goes out of sync as soon as the questions are added.

### Current state

- The goals form lives in the left panel of `TrainingTab` (`src/ui/training_tab.py`), autosaves to `goals.json` (`GOALS_PATH`), and the field set is registered in `GOAL_FIELDS` (`src/goals.py`), which also renders the "Plan parameters" header via `format_goals_table()`.
- `generate_plan()` (`src/ai/plan_generator.py`) is a single streamed call with no tools: the planner sees only the form values and never the athlete's activity history.
- The generation prompt (`src/ai/plan_generator.py`, "FTP tests" rule) always schedules an FTP test at the start of the plan, even when the stored FTP comes from a recent test. The app has no record of when the FTP was last tested.
- In practice most of the useful context ends up in the free-text `additional_notes` field. The live notes contain: recent break/current form, past achievements (ultra, Istria300), indoor/outdoor constraints, per-weekday vs. weekend duration caps, further season events with dates, and the intended horizon of the plan (only until the first event).

## Acceptance Criteria

<!-- Checklist of concrete, verifiable outcomes. -->

- [x] A modal planning window, opened from the Training tab, guides the user through the six steps listed under Technical Decisions; each step can be navigated back and forth, and the window can be saved and closed without generating a plan.
- [x] The Athlete step and the tab's quick-edit subset capture the date of the last FTP test (optional); the shared context renderer shows it next to the FTP together with its age in weeks, computed at render time.
- [x] The generation prompt schedules a baseline FTP test at the start of the plan only if the FTP test date is empty or more than 6 weeks before the plan start; otherwise the first test is at the first phase transition. The existing "no test within 2 weeks of the target event" rule stays.
- [x] Availability is captured per weekday (rest, or max duration in minutes plus indoor / outdoor / either).
- [x] Season is captured as a list of events (name, date, priority A/B/C, description) with exactly one marked as the plan target; generation is blocked with a clear message if no target is set or the target date is not in the future.
- [x] Reaching the AI review step runs the question-round call (with the read-only activity tools) in a background worker; the step shows a busy state, surfaces errors, and then shows an editable, dated recent-training summary and at most 5 questions, each answerable or skippable.
- [x] Generating a plan is only possible after the AI review step has completed in the current planning session.
- [x] The review step shows the rendered planning context exactly as it is sent to the model, and generation keeps the existing confirmation before replacing an existing plan.
- [x] Plan generation remains a single call without tools; its prompt is built from the shared context renderer, and the plan targets the marked event, scheduling events before it into the plan and treating later events as context only.
- [x] The header saved into `plan_original.md`, the adaptor's live profile section and the chat system prompt all use the shared context renderer, so availability, events, background, history summary and answered questions are visible to all three flows.
- [x] The Training tab shows only the quick-edit subset: age, weight, current FTP, FTP test date, max HR (editable); target event name, event date, weeks to event, main goal (read-only). Editing them updates only those fields in the store.
- [x] Editing in the tab never erases fields that only the window edits (partial updates); after the window closes, the tab reflects the stored values.
- [x] An existing `goals.json` in the old format is converted on load: `event_name`/`event_date` become a single event marked as the plan target, `additional_notes` becomes the Background text verbatim; athlete fields keep their keys so the existing activity tools keep working.
- [x] `ruff check .`, `ruff format .`, `mypy ./` and `pytest` pass.

## Technical Decisions

<!-- Code-related decisions made during drafting, with rationale. -->

- **Single round of clarifying questions.** One call returns a batch of questions; the user answers or skips each; then generation runs. No follow-up rounds — keeps cost predictable and the UI simple.
- **One shared context renderer for all AI flows.** Plan generation, plan adaptation and chat all render the live planning context (structured fields + Q&A answers) through the same function, consistent with story 0006, so answers given once are visible everywhere.
- **Plan generation stays a single call without tools.** History-awareness comes from a recent-training summary in the planning context, not from generation querying activities itself. Keeps generation cost bounded and makes what the AI concluded from the history visible and correctable.
- **The question round reads the history and writes the summary.** The question-round call has the existing read-only activity tools and returns both the questions and a short, dated recent-training summary, which the user can edit in the window. This call always runs when the user reaches the questions step; "skip" means not answering, so a summary always exists and is always reviewable. The summary is dated, and a new planning session re-runs the call rather than reusing an old summary.
- **Single store, two editors.** The planning context has a single store that both the tab and the window read from and write to. Writes are partial updates (each editor only writes its own fields) — today `_save_goals()` overwrites `goals.json` wholesale from the tab's widgets, which would erase window-only fields. The window is modal; the tab reloads from the store when it closes.
- **The tab keeps a quick-edit subset.** It keeps only what plausibly changes during a season: age, weight, current FTP, FTP test date, max HR (editable); target event name, event date, weeks to event, main goal (read-only). Everything else (gender, experience level, availability, events, background) is edited in the window only.
- **Window steps:** 1. Athlete (age, weight, gender, FTP, FTP test date, max HR, experience level) → 2. Availability → 3. Season → 4. Background → 5. AI review (editable history summary + questions) → 6. Review & generate (rendered full context; the existing "regenerate replaces plan" confirmation lives here).
- **FTP test date is a stored field, not a clarifying question.** `ftp_tested_on` sits next to `current_ftp_watts` because the two change together; the user updates both after a test. It is optional and not set automatically when the FTP is edited, since an FTP can also be an estimate. The renderer shows e.g. "FTP 265 W (tested 2026-11-02, 5 weeks ago)" or "FTP 265 W (test date unknown)". An empty date simply means the information is not available: the question round does not ask about it or try to infer it from the history.
- **Conditional baseline test in the generation prompt.** The "FTP tests" rule in the generation prompt is rewritten: baseline test at the start of the plan if the test date is unknown or older than 6 weeks at plan start (threshold as a module constant), otherwise the first test at the first phase transition; follow-up tests after each major phase transition; none within 2 weeks of the target event. The adaptor and chat need no rule change; they see the date through the shared renderer.
- **Availability is per weekday**, not weekday/weekend aggregates: for each day, either rest or a max duration in minutes plus indoor / outdoor / either. Which days are available shapes the plan (Tue+Wed vs. Tue+Thu), which aggregates can't express. Replaces `available_hours_per_week` and `sessions_per_week`; both can be derived if a prompt needs them.
- **Season is an event list with an explicit plan target.** Each event has name, date, priority (A/B/C) and a short description (distance, climbing). One event is marked as the plan target and defines the plan horizon; events before the target are scheduled into the plan, events after it are context only. This lets the plan run to the main event with intermediate events built in, rather than always to the next event. Main goal stays a free-text field in this step.
- **Mechanical conversion of old `goals.json`, no content restructuring.** On load, `event_name`/`event_date` become one event marked as the plan target and `additional_notes` is copied verbatim into the Background text, so nothing is lost. Splitting the notes into the new structured fields is done by hand by the user.
- **`goals.json` stays the single store and is extended.** `src/goals.py` becomes the store module: `load_goals()` (including the conversion above) plus a partial-update function; the tab and the window persist only through it.
  - Kept keys (unchanged names, since `src/ai/tools.py` reads `current_ftp_watts`, `weight_kg`, `max_hr_bpm` directly): `age_years`, `weight_kg`, `gender`, `current_ftp_watts`, `max_hr_bpm`, `experience_level`, `main_goal`.
  - New keys: `ftp_tested_on` (ISO date or empty), `availability` (per weekday), `events` (list, one flagged as plan target), `background` (free text), `history_summary` (text + creation date), `clarifications` (`[{question, rationale, answer}]`).
  - Dropped keys: `event_name`, `event_date`, `available_hours_per_week`, `sessions_per_week`, `additional_notes`, and the stored derived values `current_date`, `days_until_event`, `weeks_until_event`. The derived values go stale when stored; they are computed from the target event and today's date at render time instead. Prompts that need a plan start date (incl. the session CSV prompts in `plan_generator.py` and `plan_adaptor.py`) get it from the same computation, and the plan header records the generation date.
- **Question round = adaptor-style tool loop plus a terminal tool.** Same streamed tool-use loop pattern as `adapt_plan()` (cache breakpoint handling, `stop_reason` checks), with the read-only activity tools plus one extra tool `submit_planning_review(history_summary, questions[])`; the loop ends when the model calls it. Gives a structured, validated result without parsing free text. Max 5 questions.
- **Shared context renderer replaces `format_goals_table()`.** One function renders the full planning context as Markdown: athlete, availability (table), season (target highlighted), background, history summary, Q&A. Used by the generation prompt, the `plan_original.md` header, adaptor and chat live context, and the review step.
- **Planning session semantics.** Each opening of the window is a planning session working on a copy of the stored context; "Save & close" or generating persists it, "Cancel" discards it. The question-round call runs the first time step 5 is reached in a session and is not re-run on back/forth navigation; a "Re-run" button in step 5 lets the user refresh it after changing earlier steps. A new run replaces the previous summary and clarifications.

## Test Plan

<!-- How to verify the implementation once done: manual steps and/or
     specific automated tests to add/run. -->

Automated (new/updated tests, API client mocked — no real API calls):
- `tests/test_goals.py`: partial update leaves other keys untouched; old-format files load with no `ftp_tested_on`; conversion of an old-format `goals.json` (event → target event, notes → background, athlete keys unchanged); derived values (weeks/days to event, plan start) computed from the target event.
- Renderer tests: FTP rendered with test date and age in weeks, and as "test date unknown" when empty; each section rendered; empty/missing sections omitted; target event highlighted; Q&A with skipped answers rendered sensibly.
- Question round (`tests/test_ai_*`): loop executes activity tools, ends on `submit_planning_review`, returns summary + questions; more than 5 questions is rejected/truncated; unexpected `stop_reason` raises.
- `tests/test_ai_plan_generator.py`: the FTP test rule states the 6-week threshold and the prompt contains the rendered test date.
- `tests/test_ai_plan_generator.py`, `test_ai_plan_adaptor.py`, `test_ai_chat_session.py`: prompts/system contain the rendered context (availability, events, history summary, answers) and no longer depend on the dropped keys.
- `tests/test_ui_workers.py`: the new question-round worker emits result/error signals.

Manual (requires real API calls — confirm with the user first, with a cost estimate). Deferred to one combined session with story 0017's manual tests, once both stories are implemented:
1. Start the app with the existing old-format `goals.json`; check the tab shows the quick-edit subset with the converted target event and the window's Background contains the old notes.
2. Edit FTP in the tab, open the window, change availability, Save & close; check `goals.json` contains both changes.
3. Fill the window with the real season (brevet as target, later events as context), reach step 5, check the summary reflects actual recent training and the questions are relevant; answer some, skip some.
4. Check step 6 shows the full context; generate; check the plan respects per-weekday availability, ends at the target event, schedules a baseline FTP test at the start only if the test date entered in step 1 is empty or older than 6 weeks, and `plan_original.md` has the new header.
5. Run plan adaptation and ask the chat a question that depends on an answered clarification; check both see the context.
6. Cancel the window after edits; check nothing was persisted.

## Out of Scope

<!-- Explicit non-goals, to prevent scope creep during implementation. -->

- Giving plan generation itself tool access (history comes via the summary instead).
- Follow-up question rounds or a free-form chat with the planner.
- Restructuring the existing notes content automatically (user does this by hand).
- intervals.icu session sync and plan upload (story 0017).
- A history of FTP values over time or inferring the FTP test date from activities (story 0003 covers FTP tracking).
- Changes to how the adaptor decides on adaptations beyond consuming the new context.

## Implementation Notes

<!-- Filled in during/after implementation, not during drafting. What was
     actually built, especially where it deviates from Technical
     Decisions and why, plus any concrete results worth recording. -->

Implemented as drafted. The deviations and the decisions the story left open are listed below.

**What was built**
- `src/goals.py` is now the store and the renderer:
  - `load_goals()` with in-memory legacy conversion (it reaches disk on the next save), `save_goals()`, `update_goals()` (partial; `None` removes a key).
  - `target_event()`, and `plan_dates()` (start = today, weeks = max(days // 7, 1)).
  - `render_planning_context(goals, title, today)`.
  - `GOAL_FIELDS` / `format_goals_table` are removed.
- Stored shapes:
  - `availability`: `{mon..sun: {rest, max_minutes, location}}`
  - `events`: `[{name, date, priority, description, target}]`
  - `history_summary`: `{text, created_on}`
  - `clarifications`: `[{question, rationale, answer}]`; an empty answer means skipped and renders as "(skipped — no answer given)".
  - `ftp_tested_on`: an ISO date, or the key is absent.
- `src/ai/plan_generator.py`:
  - `FTP_TEST_MAX_AGE_WEEKS = 6`.
  - The plan prompt is built from the renderer, plus a planning frame (target, dates, before/after-target event rules, binding availability) and the conditional FTP-test rule.
  - The header is the renderer titled "Plan parameters", followed by `Generated on YYYY-MM-DD.`
- `src/ai/planning_review.py` (new): `run_planning_review()`.
  - The loop works like the adaptor's, with `TOOLS` + `submit_planning_review`, `max_tokens=8192`, and the moving cache breakpoint.
  - The prompt leaves out the previous summary and clarifications, and tells the model not to ask about FTP test timing.
  - More than 5 questions are truncated with a warning instead of failing, so a paid call isn't wasted.
  - `end_turn` without a submission, or any other stop_reason, raises.
- Adaptor and chat use the renderer, titled "Current planning context (live)"; the adaptor's "authoritative" wording now refers to that title.
- UI:
  - `src/ui/planning_window.py` (new modal `PlanningWindow`, 6 steps).
  - `src/ui/common.py` (shared markdown HTML and an optional-date `QDateEdit` that shows "unknown").
  - `PlanningReviewWorker` in `src/ui/workers.py`.
  - In the Training tab, the left panel is reduced to the quick-edit subset and "Generate Plan" is replaced by **Plan…**.
- README usage step updated.

**Decisions not in the Technical Decisions**
- Generation is only reachable from step 6. The window closes with `generate_requested`, and the tab runs the existing `PlanGeneratorWorker`, so busy state, plan display and chat reload are unchanged. The old "main goal required" check is replaced by the target-event check (exactly one target, date in the future).
- The window cannot be cancelled or closed while the review call is running, because destroying a running QThread aborts the process.
- Without stored availability, the window's availability step starts at "60 min, either" for every day. These defaults are visible and get saved with the window.

**Deviations**
- **Sessions-prompt plan start when adapting:** the story drops the stored `current_date`, but `adapt_sessions()` needs the *original* plan start for week numbers, not the adaptation date. It now reads it from the `Generated on …` line in `plan_original.md` (`plan_generated_on()`), falling back to today.
- `_build_sessions_prompt` is lenient when no target is set, writing "as stated in the plan" instead of raising, so that removing the target in the window later can't break the sessions step of an adaptation. `_build_plan_prompt` stays strict.
- `scratch/compare_plan_models.py` (gitignored) got a one-line signature fix so that `mypy ./` passes.

**Verification**
- `ruff check .`, `ruff format .`, `mypy ./`, `pytest`: all pass (392 tests).
- New and updated test files:
  - `tests/test_goals.py`: rewritten (conversion, partial update, plan dates, renderer incl. FTP date/unknown and skipped answers).
  - `tests/test_ai_planning_review.py`: new.
  - `tests/test_ai_plan_generator.py`: new goals shape, 6-week rule, `plan_generated_on`.
  - `tests/test_ai_plan_adaptor.py`: window fields reach the prompt, sessions anchored to the generation date, and an autouse fixture that keeps tests away from the real `plan_original.md`.
  - `tests/test_ai_chat_session.py`: window fields reach the live context.
  - `tests/test_ui_workers.py`: `PlanningReviewWorker` signals.
- Headless UI smoke test (offscreen Qt, temporary `goals.json`, review worker faked, no API calls). It covered:
  - Legacy file converted; the tab shows the target and loading does not write.
  - Tab edits are partial updates.
  - Generate is disabled until the review has run.
  - Target checkbox is exclusive.
  - Answers and skipped questions are persisted.
  - Step 6 shows the rendered context.
  - Cancel persists nothing.
  - `MainWindow` builds with `--test`.
- Manual Test Plan steps 1–6 (real API calls) are **not yet run**. They are deferred to the combined session with story 0017, as the Test Plan says.

**Status after the workflow change (2026-12-07):** reopened to `in-progress`. Under the updated WORKFLOW.md, `done` requires the manual Test Plan steps to be verified as well. The code is complete and committed; manual steps 2–6 are pending (combined session with story 0017, Part 1 started 2026-12-07). Step 1 (converting an old `goals.json`) can't be done manually any more, because the production folder was reset to a clean state; the automated conversion tests cover it.

### Verification findings
- **Planning window too wide for a Full HD screen** (manual session, Block A, 2026-12-07): the window could not be made narrower than about 1600 px. Cause: the explanatory labels of the Availability, Season and Background steps had no word wrap, so each forced its full text width as the minimum. The Season hint alone forced 1555 px; it became that long with the goal-date wording from the 0017 amendment.
  - Fix: a `_hint()` helper in `src/ui/planning_window.py` creates these labels with word wrap. The window's minimum width dropped from 1595 px to 364 px; the widest step is now 330 px.
  - Guard: `TestWindowFitsScreen` in `tests/test_ui_planning_window.py` asserts the window's and every step's minimum width stays ≤ 900 px, also with five long questions, a long summary and a long error message in the review step. Against the old code, both tests fail with `assert 1595 <= 900`.
- **Optional date pickers opened in January 2000** (manual session, Block A, 2026-12-07). Affected: "Last FTP test" in the planning window and the Training tab, and "Outdoor riding realistic from" from story 0020. `make_optional_date_edit` stores "unknown" as the minimum date 2000-01-01, so the calendar popup opened there.
  - Fix: `src/ui/common.py` installs an event filter on the picker's calendar widget. When the popup is shown while the value is unset, it moves the calendar page to the current month. The value stays "unknown" until a date is clicked, so cancelling the popup stores nothing. Setting the value itself to today was rejected: an untouched FTP test date would then be stored as "tested today", and the coach would skip the baseline test. The Season table's event dates keep their default of today + 3 months, since a plan target must lie after tomorrow anyway.
  - Guard: `tests/test_ui_common.py` opens the popup by mouse click (offscreen). An unset picker, with and without the today maximum, shows the current month and still reads as `None` / "unknown"; a set picker opens on its own month. Against the old code, the unset cases fail with `assert (2000, 1) == (2026, 12)`.
- **An optional date could not be reset to "unknown"** (manual session, Block A, 2026-12-07). A `QDateEdit` can't be empty, and "unknown" is the minimum date 2000-01-01, so the only way back was to scroll the date down to 1 January 2000.
  - Fix in `src/ui/common.py`:
    - `make_optional_date_edit` now returns an `OptionalDateEdit` (a `QDateEdit` subclass) with `reset_to_unknown()`. Pressing Delete in the field resets it. Backspace is left alone, because it is the normal key for editing a date section.
    - `with_clear_button(edit)` puts a "×" tool button next to the field that resets it. The three optional date fields (Last FTP test in the planning window and the Training tab, Outdoor riding realistic from) are added to their forms through it.
    - The reset emits `dateChanged`, so the Training tab's autosave removes `ftp_tested_on` from `goals.json`, like any other edit.
  - Guards:
    - `TestResetToUnknown` in `tests/test_ui_common.py`: the button and the Delete key reset the field; Backspace doesn't; the reset emits `dateChanged`.
    - `tests/test_ui_planning_window.py` saves after `reset_to_unknown()` and checks that the key is not stored.
    - Headless check: in the Training tab, "×" on Last FTP test removed `ftp_tested_on` from `goals.json` and kept the other keys. The planning window's minimum width is still 364 px.
- **The first real generation hit the output cap** (manual session, 2026-12-07, a 19-week plan). The request streamed for about 4 minutes (21:59:20 → 22:03:10) and ended with `stop_reason=max_tokens`. `_raise_if_truncated` raised before anything was saved, so no plan existed afterwards. The athlete's inputs were safe in `goals.json`. Cost of the failed call: roughly $0.35.
  - Cause: `generate_plan` used `max_tokens=32768`. Sonnet 5.5 runs adaptive thinking by default, and thinking counts toward `max_tokens`. The generator logged no usage at the time. The successful retry with the fix logged 37,920 output tokens for the plan, which confirms that 32,768 was too low. The session list would have failed next: at ~400 output tokens per session (smoke runs, thinking included), the ~90+ sessions of a 19-week plan need ~35–40k tokens, also above its 32,768 cap.
  - Fix:
    - The caps become module constants: `PLAN_MAX_TOKENS = 64000` (`src/ai/plan_generator.py`), `SESSIONS_MAX_TOKENS = 128000` (`src/ai/session_list.py`, the model's maximum, since the list grows with the plan length) and `ADAPT_MAX_TOKENS = 64000` (`src/ai/plan_adaptor.py`). All three calls already stream, so a large cap causes no timeout. Unused headroom costs nothing; the worst case per call rises to about $0.65 (plan) and $1.30 (session list).
    - `generate_plan` now logs `stop_reason`, input and output tokens before the truncation check, like the session list and the adaptor already did.
    - Effort stays at the default (`high`).
  - Guards:
    - `TestGeneratePlan` in `tests/test_ai_plan_generator.py` (shared fake client): the request uses `PLAN_MAX_TOKENS`; usage is logged; on success the plan is saved; on `max_tokens` the error names it, usage is logged and no file is written.
    - `test_output_cap_is_model_maximum` (`tests/test_ai_session_list.py`) and `test_output_cap` (`tests/test_ai_plan_adaptor.py`) pin the caps sent in the requests.
  - `ruff`, `mypy`, `pytest` pass (469 tests).   - Real check (2026-12-07, retry): plan generation `end_turn` with 2,989 input / 37,920 output tokens; session list `tool_use` with 12,100 input / 26,683 output tokens; 60 events uploaded.

**Manual verification, Part 1** (combined session with 0017, 2026-12-07; checks run and reported by the athlete):
- Verified: step 2 (quick-edit and window edits both in `goals.json`), step 3 (AI review summary and questions), step 4 (full context in step 6; the plan respects availability, ends at the target, follows the FTP test rule; header with "Generated on"), step 6 (Cancel discards), and the chat part of step 5.
- The findings above (window width, date pickers, reset to unknown, output caps) were fixed during the session.
- Real-API cost of Part 1 from `app.log`, roughly $1.10:
  - about $0.05 per review, run twice;
  - about $0.35 for the failed generation;
  - about $0.39 for the successful generation;
  - about $0.29 for the session list;
  - a few cents of chat.
- **Pending (Part 2):** the adaptation part of step 5 (run Adapt and check it sees the context). This needs a few days of riding, so the story stays `in-progress`.

**Part 2 status (2026-12-08):** the adaptation check (step 5) waits for the new v6 story that runs Adapt through the planning window with an AI review. The athlete runs the adaptation once for both stories' checks.

**Manual verification, Part 2** (2026-12-08; checks run and reported by the athlete): the adaptation, run through the new adapt flow of story 0021, respected the planning context. A fictive holiday week entered in Background got no sessions, and the review questions related to the plan in progress. With the chat part of step 5 verified in Part 1, the whole Test Plan is verified, except step 1 (old `goals.json` conversion, covered by automated tests; see the Status note above).

**Status:** done.
