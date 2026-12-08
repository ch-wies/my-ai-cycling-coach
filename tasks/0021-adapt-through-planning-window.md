---
title: Adapt the plan through the planning window, with an AI review
status: done   # see tasks/WORKFLOW.md for the lifecycle
release: v6     # see tasks/WORKFLOW.md; can be set before status: ready
---

## Problem / Context

Today "Adapt Plan from Activities" starts the adaptation directly. It sees the live planning context (`goals.json`) and the calendar snapshot, but nothing asks the athlete what changed. Edits only reach it if the athlete happened to open "Plan…" and save beforehand.

Adaptations happen for two kinds of reasons:
- **Drift:** sessions were missed, moved or ridden differently, so the calendar is out of sync with the plan.
- **Changed circumstances:** a different weekly schedule, a holiday, travel, illness, a new B/C event.

The second kind needs the same input as a new plan: updated availability or background, and a review round in which the coach asks what changed. Generation already has that flow (story 0018).

There's also a gap in what the adaptation builds on. `adapt_plan()` always adapts the **original** plan (`plan_original.md`). A second adaptation therefore doesn't see the first one, even though the calendar already reflects it.

Found during the manual verification of 0017/0018 (Part 2, 2026-12-08). The athlete runs the adaptation check of both stories once, after this story.

## Acceptance Criteria

- [x] The Training tab's Adapt button opens the planning window in **adapt mode**. Adapting is only possible through that window; there is no direct adaptation path any more. The existing pre-checks stay (a plan exists, a plan target is set).
- [x] Adapt mode has the same steps as plan mode (Athlete, Availability, Season, Background, AI review, Review & adapt), prefilled from `goals.json`. The window title and the final button say "Adapt plan"; no "regenerate" confirmation appears.
- [x] In adapt mode the plan target row is locked: its name, date and target checkbox can't be changed, and the row can't be removed. No other row can become the target. Other events can still be added, edited and removed.
- [x] The AI review in adapt mode works like in plan mode (history summary + at most 5 questions, stored in `goals.json`, replacing the previous ones). In addition it sees the current plan and the session log (completed / missed sessions from a fresh calendar sync), and its questions focus on what changed and why sessions were missed. "Adapt plan" is enabled only after a review in this window session, as in plan mode.
- [x] Adaptation builds on the **current plan**: the latest adapted plan if one exists, otherwise the original plan. Week numbers and the plan start stay anchored to the original plan's generation date (unchanged).
- [x] The adaptation prompt states that the background and the clarification answers describe the athlete's current situation, including periods without training and schedule changes, and that no session is planned in a period the athlete can't train.
- [x] The Background hint mentions periods without training (holidays, travel) and schedule changes, in both modes. The generation prompt also respects such periods.
- [x] Cancel discards edits and Save & close saves them without adapting, in adapt mode as in plan mode.
- [x] `ruff check .`, `ruff format .`, `mypy ./` and `pytest` pass.

## Technical Decisions

- **One window, two modes.** `PlanningWindow(activity_client, mode=...)` with `mode` either plan (default, today's behavior) or adapt.
  - The final button's text and the window title depend on the mode.
  - `generate_requested` becomes a mode-neutral flag (e.g. `run_requested`); the Training tab checks it after `exec()` and starts `PlanGeneratorWorker` or `PlanAdaptorWorker`.
  - Plan mode keeps the "regenerate replaces the current plan" confirmation; adapt mode has none.
  - Both modes validate the target with `_validate_target()` (exactly one target, dated after tomorrow).
- **Locking the target row** (adapt mode): when the Season table is built, the target row's name item, date edit and target checkbox are made read-only, and the target checkbox of every other row is disabled. "Remove selected" ignores the target row and says why. The target is identified by `target: true` in `goals.json`.
- **Training tab:** `_on_adapt()` keeps its pre-checks, then opens the window in adapt mode instead of starting `PlanAdaptorWorker`. The button text changes from "Adapt Plan from Activities" to "Adapt plan…". `PlanAdaptorWorker` itself stays: it syncs, adapts, generates the session list and uploads, as today.
- **Review in adapt mode:**
  - `PlanningReviewWorker` gets the mode. In adapt mode it first runs `sync_calendar()` so the session log is current. A failed sync surfaces as a review error; Re-run retries.
  - `run_planning_review()` gets an optional adapt context: the current plan text and the session log. The user prompt then adds both and tells the coach the plan is already running; questions should focus on what changed (schedule, holidays, illness, motivation) and on the reasons for missed sessions. The FTP-timing rule and the 5-question cap stay.
  - The session log is the one the adaptor already builds (`_build_log_section()` in `plan_adaptor.py`). It becomes a public helper so the review and the adaptor render it the same way.
  - The tool loop, `submit_planning_review`, the storage in `goals.json` (`history_summary`, `clarifications`) and the window's review step are reused unchanged.
- **Current plan:** a helper returns `plan_adapted.md` if it exists, otherwise `plan_original.md`. `adapt_plan()` and the adapt-mode review use it. The prompt calls it "the current training plan" and notes that it may already be an adaptation. `adapt_sessions()` keeps reading the plan start from the original plan's "Generated on" line. A new plan (`clear_derived_plan_data()`) still deletes the adapted plan, so the helper falls back to the new original.
- **Prompts:**
  - Adaptation: one rule that the background and clarification answers describe the current situation, including periods without training and schedule changes, and that no session goes into such a period.
  - Generation: the same rule about periods without training, next to the existing "treat … the clarification answers as the athlete's current situation".
  - The live planning context already renders background, history summary and clarifications, so no renderer change is needed.
- **Background hint** (both modes): "Anything else the coach should know: past achievements, injuries, recent breaks, constraints, preferences — and periods without training (holidays, travel) or changes to your schedule."

## Test Plan

Automated (API mocked, offscreen Qt):
- Planning window, adapt mode:
  - title and final button say "Adapt plan";
  - the target row's name, date and checkbox are read-only, other rows' target checkbox is disabled, removing the target row is refused, other events can be added and removed;
  - "Adapt plan" stays disabled until a review finished;
  - the final step sets the run flag without the regenerate confirmation;
  - plan mode is unchanged (existing tests).
- Background hint mentions periods without training and schedule changes; the window still fits the width limit.
- Review:
  - in adapt mode the user prompt contains the current plan and the session log and the adapt instructions;
  - in plan mode it doesn't;
  - the adapt-mode worker syncs before the review, and a failed sync emits the error.
- Current plan: adapted plan used when present, original otherwise; `adapt_plan()` sends the current plan; `adapt_sessions()` still anchors to the original's generation date.
- Prompts: adaptation and generation prompts contain the periods-without-training rule.
- Training tab: the Adapt button's pre-checks still apply and it opens the window in adapt mode (headless check).

Manual (real API calls, ≈ $0.45–0.80; together with the pending adaptation checks of 0017 step 5 and 0018 step 5):
1. In intervals.icu, add a manual note or event in the future.
2. Click "Adapt plan…".
   - The window opens prefilled. The target row is locked.
   - In Background, enter a holiday period in the coming weeks and, optionally, a schedule change.
3. AI review:
   - the summary reflects recent training;
   - the questions relate to the plan in progress (missed sessions, what changed), not to things already answered.
   - Answer some, skip some.
4. Click "Adapt plan".
   - The adapted plan has no sessions in the holiday period and reflects the schedule change.
   - In intervals.icu, unpaired app workouts from tomorrow on are replaced. Today's, past and paired workouts and the manual entry are untouched.
   - The chat knows the new answers.
5. Optional, about $0.35–0.65 more: a second adaptation builds on the first one (its "Adaptation Notes" refer to the previous adapted plan, and the holiday stays free).

## Out of Scope

- A dedicated input for periods without training; they go into Background.
- Changing the plan target in adapt mode; a new target means a new plan via "Plan…".
- Retrying only the session list after a failed adaptation.
- A quick adaptation without the review.
- Starting the app offline (see 0017).

## Implementation Notes

Implemented as drafted. The manual part is pending (see Status), so the story stays `in-progress`.

**What was built**
- `src/ui/planning_window.py`:
  - `PlanningWindow(activity_client, parent=None, *, adapt_mode=False)`. In adapt mode the window title is "Adapt Plan", the last step is "Review & adapt" and the final button is "Adapt plan".
  - `generate_requested` → `run_requested`, `btn_generate` → `btn_run`, `_on_generate` → `_on_run`. Plan mode keeps the regenerate confirmation; adapt mode skips it. Both validate the target, save and set the flag.
  - Locking in adapt mode, in `_add_event_row`:
    - the target row's name loses `ItemIsEditable` and its date edit is disabled;
    - no row's target item is user-checkable, so the target can't move, also for newly added rows;
    - `_remove_event_row` refuses the target row with an information box.
  - The Background hint now names periods without training and schedule changes (both modes).
  - The review worker gets the mode.
- `src/ui/workers.py`: `PlanningReviewWorker(goals, client, adapt_mode=False)`. In adapt mode it syncs the calendar, then passes `AdaptContext(current_plan_text(), build_session_log(today))` to the review. Any failure, including the sync, emits `error_occurred`.
- `src/ai/planning_review.py`: `AdaptContext(plan_text, session_log)`; `run_planning_review(goals, client, adapt=None)`.
  - With `adapt`, the context gets a "Current training plan (in progress)" section, the session log ("(no sessions logged yet)" when empty) and the instruction to focus on what changed and on why sessions were missed.
  - Without it, the prompt is unchanged.
- `src/ai/plan_adaptor.py`:
  - `_build_log_section` → public `build_session_log`;
  - new `current_plan_text()`: the adapted plan if present, else the original, else `FileNotFoundError` with the old message;
  - `adapt_plan()` uses it;
  - prompt: "Here is the current training plan (it may already be an adaptation of the original plan)"; the parameters note is generalized ("generated or last adapted"); new rule on periods without training and schedule changes;
  - `adapt_sessions()` is unchanged (anchored to the original's "Generated on").
- `src/ai/plan_generator.py`: the same rule about periods without training, after the "current situation" sentence.
- `src/ui/training_tab.py`: the button reads "Adapt plan…". `_on_adapt()` keeps both pre-checks, opens the window in adapt mode, reloads the goals and the chat's plans, and calls the new `_start_adaptation()` (the former worker code) only if `run_requested`.

**Deviations from the Technical Decisions**
- The mode is a keyword-only `adapt_mode: bool` rather than a `mode=` value: there are only two modes, and a bool keeps the call sites and the worker simple.
- The flag is named `run_requested`, as suggested. The button and handler were renamed accordingly (`btn_run`, `_on_run`).

**Decisions not in the Technical Decisions**
- In adapt mode the target checkbox is non-checkable on every row, the target row included, and shows its state. This is simpler than disabling individual items and matches "no other row can become the target".
- `tests/test_ai_plan_adaptor.py`'s autouse fixture now also patches `PLAN_ADAPTED_PATH`. Otherwise `current_plan_text()` could read the athlete's real adapted plan during tests.

**Verification**
- `ruff check .`, `ruff format .`, `mypy ./`, `pytest`: all pass (493 tests).
- Automated Test Plan items, all covered:
  - window, adapt mode (`TestAdaptMode`): titles and button; target row locked; other rows not checkable, new rows included; target row can't be removed, other rows can; run disabled until a review; run saves without the regenerate question;
  - plan mode unchanged (`TestPlanModeUnchanged`): checkboxes checkable, regenerate question asked;
  - Background hint (`TestBackgroundHint`), and the width limit in adapt mode;
  - review (`TestAdaptPrompt`): adapt prompt has plan, log and instructions; empty log named; plan-mode prompt identical without `adapt`; the context reaches the request;
  - worker (`TestPlanningReviewWorker`): plan mode doesn't sync; adapt mode syncs before the review and passes the plan and log; a failed sync emits the error and skips the review;
  - current plan (`TestCurrentPlanText`): adapted preferred, original fallback, error without either; `adapt_plan()` sends the adapted text. The original-date anchoring is covered by the existing `TestAdaptSessionsPlanStart`;
  - prompts: `TestAdaptPromptRules`, `test_periods_without_training_are_binding`.
- Headless check of the Training tab:
  - the button reads "Adapt plan…";
  - without a plan the old warning appears and no window opens;
  - with a plan the window opens in adapt mode ("Adapt Plan" / "Adapt plan");
  - closing without running starts nothing; with `run_requested` the `PlanAdaptorWorker` is created and started.
- No billed API calls were made.

**Manual verification** (2026-12-08; checks run and reported by the athlete, numbers from `app.log`):
- Adapt opened the window in adapt mode with the right labels.
- The review's questions related to the plan in progress.
- The adapted plan has no sessions in the fictive holiday week entered in Background.
- The sessions were synced to intervals.icu: the upload deleted 59 unpaired future app events, kept 1 and uploaded 56.
- Cost:
  - review: 2 turns, 1,229 output tokens, ≈ $0.05;
  - adaptation: 2 turns, ~10,800 output tokens, ≈ $0.15;
  - session list: 11,853 input / 25,464 output tokens, ≈ $0.28;
  - total ≈ $0.48.
- Confirmed afterwards by the athlete: the target row was locked; the manual intervals.icu entry is untouched; the chat knows the new answers. The optional step 5 (second adaptation) was not run. `current_plan_text()` covers building on an adapted plan in the automated tests.

**Status:** done. All acceptance criteria are met, and the automated and manual Test Plan are verified (the optional step 5 was skipped).
