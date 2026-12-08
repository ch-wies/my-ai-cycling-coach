---
title: Plan indoor/outdoor by session type and season, not by weekday
status: done   # see tasks/WORKFLOW.md for the lifecycle
release: v6     # see tasks/WORKFLOW.md; can be set before status: ready
---

## Problem / Context

Story 0018 captures availability per weekday as rest, or a maximum duration plus a location (indoor / outdoor / either). In practice, indoor vs. outdoor isn't a property of the weekday:
- It depends on the season and the weather. Over winter, outdoor rides are unrealistic. From spring on, the athlete decides case by case, on the day, whether to ride outdoors.
- What really changes between indoor and outdoor is the kind of session:
  - Structured intervals are best on the trainer (precise power, no traffic, no coasting); outdoors they need suitable terrain but keep the same prescription.
  - Load differs: indoors there's no coasting, so 60 min indoors is roughly 70–80 min outdoors.
  - Long indoor rides are hard to sustain (typically capped at 1.5–2.5 h).
  - Long endurance rides — essential for brevet/ultra preparation (durability, handling, nutrition) — are inherently outdoor and can't be replaced 1:1 indoors.

The plan therefore should know *when* outdoor riding is realistic and *how long* the athlete will ride indoors, and each session should say how to ride it in the other setting, so the athlete can decide on the day.

Found during the combined manual session of stories 0017/0018 (Block A, 2026-12-07), before the first real plan generation. This changes the planning model (0018) and the session format (0017), so it is a new requirement rather than a verification finding of either.

## Acceptance Criteria

<!-- Checklist of concrete, verifiable outcomes. -->

- [x] Availability per weekday is rest or a maximum duration only; the indoor/outdoor setting is gone from the planning window, the store and the rendered context. A stored `location` from 0018 is ignored (dropped on load).
- [x] The Availability step captures "Outdoor riding realistic from" (optional date) and "Longest indoor ride" (minutes, 0 = no limit); both are stored and shown in the rendered planning context.
- [x] The generation prompt states the indoor/outdoor rules (see Technical Decisions); the weekly structure the plan describes says for each session whether it is planned indoors or outdoors.
- [x] Every session in the session list has a `setting` (indoor / outdoor) and an `alternative`: how to ride it in the other setting.
  - The setting sets the intervals.icu event's `indoor` flag and shows as a "Setting" column in the Sessions tab, read back from intervals.icu on sync.
  - The alternative appears in the intervals.icu event description and in the Sessions tab's detail pane.
- [x] `ruff check .`, `ruff format .`, `mypy ./` and `pytest` pass.

## Technical Decisions

<!-- Code-related decisions made during drafting, with rationale. -->

- **Availability without location.** `availability` keeps `{rest, max_minutes}` per weekday. `load_goals()` drops a stored `location` (the athlete's Block A test data contains it). `LOCATIONS` and the location combo boxes are removed.
- **New planning fields**, both in the Availability step:
  - `outdoor_from`: ISO date or absent, entered with the optional date widget from 0018 (`make_optional_date_edit`, without a maximum date, since it is usually in the future);
  - `max_indoor_minutes`: int; 0 / absent = no limit.

  The renderer adds them below the availability table, e.g. "Outdoor riding realistic from 2027-04-01 (until then indoor only)" and "Longest indoor ride: 120 min". An unknown outdoor date renders as "not set (plan indoors)".
- **Rules in the generation prompt:**
  - Before the outdoor date (or without one): every session is planned indoors and stays within the longest indoor ride.
  - From the outdoor date on:
    - structured sessions are still written for the trainer;
    - long endurance rides are planned outdoors on days whose maximum duration allows them;
    - a day's maximum duration sizes the work as trainer time: ridden outdoors, the same session keeps its main set and just takes longer. The coach never reduces the work to make room for transfer or coasting, and gives no estimate of the outdoor time;
    - a long ride planned outdoors fits the day's maximum as riding time.
    (Revised during verification, see Verification findings; this replaced a "+15–25 % outdoors" rule.)
  - The athlete decides on the day; the `alternative` makes the switch possible.
- **The `alternative` is placed before the workout in the description.** The intervals.icu event description becomes `purpose`, then `alternative`, then the `workout`. Free-text lines before the workout sections are proven to parse (the old scratch upload had them, e.g. FTP-test pacing notes). Text after the workout could be misread as steps, so the prompt tells the model to write the alternative as one or two plain sentences, never as lines starting with "-".
- **Session schema:** `submit_sessions` items get two required fields:
  - `setting`: enum `indoor` / `outdoor`; `validate_sessions()` rejects other values;
  - `alternative`: string; `validate_sessions()` accepts an empty string, e.g. for a recovery spin where it doesn't matter. Rendering omits it when empty.
- **The setting in intervals.icu and the app:**
  - `session_to_event()` sets the event's `indoor` field (`true` for indoor); the probe showed events carry `indoor`.
  - `sync_calendar()` stores `setting` in the snapshot from the event's `indoor` field, so a setting changed in intervals.icu shows after the next sync.
  - The Sessions table gets a "Setting" column.
- **The indoor/outdoor rules are prompt rules, not enforced in code.** `validate_sessions()` checks types and enums only; it does not reject an indoor session longer than the indoor cap or an outdoor session before the outdoor date. The plan text is what the athlete reviews, and adaptation corrects course.

## Test Plan

<!-- How to verify the implementation once done: manual steps and/or
     specific automated tests to add/run. -->

Automated (API mocked):
- Store: a stored `location` is dropped on load; the new fields round-trip.
- Renderer: availability rows show only rest / max duration; outdoor date and longest indoor ride are rendered, and omitted when empty.
- Generation prompt contains the indoor/outdoor rules and the rendered new fields.
- Session schema: `setting` and `alternative` required (the strict schema includes them); invalid `setting` rejected; empty `alternative` allowed; the prompt explains both and forbids `-` lines in the alternative.
- `session_to_event`: description order purpose → alternative → workout, no alternative block when empty; `indoor` flag set from `setting`.
- Sync: the snapshot's `setting` comes from the event's `indoor` field; the Sessions table shows it.
- Planning window (offscreen): no location widgets; the new fields load and save, with "unknown" and 0 meaning not set; the window still fits (minimum width test from 0018).

Manual (part of the combined 0017/0018 session, Block C/D):
- Generate with the outdoor date set to spring and an indoor cap:
  - winter sessions are indoor and within the cap;
  - long rides after the outdoor date are outdoor;
  - each event in intervals.icu shows the alternative between purpose and workout, the workout still parses (power graph), and the indoor flag matches the Setting column after a sync.

## Out of Scope

<!-- Explicit non-goals, to prevent scope creep during implementation. -->

- Weather data or automatic indoor/outdoor switching.
- Changing a planned session's setting from the app. It can be changed in intervals.icu (shown after sync); otherwise the athlete rides the alternative, and adaptation picks up what was actually done.
- Enforcing the indoor/outdoor rules in code (see Technical Decisions).
- Separate indoor/outdoor workout files.

## Implementation Notes

<!-- Filled in during/after implementation, not during drafting. What was
     actually built, especially where it deviates from Technical
     Decisions and why, plus any concrete results worth recording. -->

Implemented as drafted. The manual part is pending (see Status), so the story stays `in-progress` per the workflow.

**What was built**
- `src/goals.py`:
  - `LOCATIONS` removed.
  - `load_goals()` now also runs `_drop_availability_location()`, which removes `location` from every weekday entry. This applies to new-format files too, e.g. the athlete's Block A data.
  - The availability section renders "Rest" or "max N min" per day, followed by "- Outdoor riding realistic from YYYY-MM-DD (until then indoor only)" or "- Outdoor riding: not set (plan indoors)", plus "- Longest indoor ride: N min" when set. It also renders when only the new fields are set.
- `src/ui/planning_window.py` (Availability step):
  - each weekday has only Rest + minutes;
  - new fields "Outdoor riding realistic from" (`make_optional_date_edit(max_today=False)`, "unknown" = not stored) and "Longest indoor ride" (0–600 min, step 15, 0 = not stored);
  - the hint text explains that indoor/outdoor is planned per session.
- `src/ai/plan_generator.py`:
  - The "respect the indoor/outdoor setting" clause is replaced by an "Indoor and outdoor" block: indoor before the outdoor date (or without one) and within the indoor cap; from the date on, structured sessions are still written for the trainer and long endurance rides go outdoors on long enough days; +15–25 % time outdoors for the same load; the athlete decides on the day.
  - The weekly structure table gets a "Setting (indoor/outdoor)" column.
- `src/ai/session_list.py`:
  - Session items get the required `setting` (`enum: indoor/outdoor`, constant `SETTINGS`) and `alternative` (string).
  - `validate_sessions()` checks both and rejects other settings; an empty alternative is allowed.
  - The sessions prompt explains both (outdoor note for trainer sessions, indoor fallback for outdoor rides) and forbids lines starting with "-".
- `src/data/calendar.py`:
  - `session_to_event()`: the description is purpose → alternative (if not blank) → workout, and the event gets `indoor` from `setting`. Sessions saved before this story (no `setting`) map to indoor with no alternative, so a pending old `sessions_current.json` still uploads.
  - The snapshot stores `setting` from the event's `indoor` flag.
- `src/ui/training_tab.py`: a "Setting" column after "Session".
- `scripts/smoke_session_list.py`: the dummy plan marks its sessions indoor/outdoor, and the script prints `setting` and `alternative`.

**Decisions not in the Technical Decisions:** none beyond what the plan listed. These details were chosen during implementation:
- `max_indoor_minutes` ranges 0–600 min in steps of 15;
- the "not set (plan indoors)" line appears whenever the availability section is rendered without an outdoor date;
- old sessions default to indoor.

**Verification**
- `ruff check .`, `ruff format .`, `mypy ./`, `pytest`: all pass (456 tests).
- Tests updated for the new format: the session helpers in `tests/test_ai_session_list.py`, `tests/test_ai_plan_adaptor.py` and `tests/test_calendar.py` carry `setting` / `alternative`, and availability assertions no longer mention a location.
- New tests:
  - store: location dropped on load;
  - renderer: outdoor date and cap; unknown date / no cap; only the new fields;
  - generation prompt: rules, Setting column, rendered fields, old clause gone;
  - schema: `setting` enum and `alternative` in the strict schema's `required`; invalid setting raises; empty alternative and outdoor accepted; the prompt explains both and the "-" rule;
  - calendar: description with alternative, `indoor` flag, outdoor + blank alternative, old session → indoor; snapshot `setting` from `indoor`;
  - planning window: no combo box in the Availability step; the new fields round-trip; unknown/0 are not stored; location dropped on save. The minimum-width tests from 0018 still pass.
- Headless UI check: the Sessions table shows Date, Week, Phase, Session, **Setting**, Duration, Status, Activity date. The detail pane shows purpose → alternative → workout.
- **Smoke check against the real API** (2026-12-07, with the user's OK): HTTP 200, `stop_reason=tool_use`, 1,878 input / 2,453 output tokens (≈ $0.03).
  - All 6 sessions parsed; settings match the plan: 4 indoor, and the Saturday long rides outdoor.
  - Every alternative is a plain sentence, e.g. "Ride outdoors on a steady climb … adding about 10 minutes for coasting", and for the long rides "Ride indoors for about 90 minutes at a steady 65% FTP …".

### Verification findings
- **Weekday maximum vs. outdoor time** (manual session, Block A, 2026-12-07, before the first real generation). The prompt told the coach to plan 15–25 % more time outdoors for the same load. With a fixed weekday maximum, that invites a summer session with less work than the winter version of the same day: 60 min on a Tuesday could be 3 × 15 min sweet spot indoors but 2 × 15 min outdoors, to leave room for coasting and getting to suitable terrain. The athlete's rule: the maximum sizes the work as trainer time; outdoors, the same session takes longer. How much longer depends on where the athlete lives, so the coach doesn't estimate it.
  - Fix (wording only, no new fields):
    - generation prompt (`src/ai/plan_generator.py`, "Indoor and outdoor"): the 15–25 % rule is replaced by "a day's maximum duration sizes the work as trainer time … keeps its main set and simply takes longer … never reduce the work … do not estimate how long it takes outdoors", and a long outdoor ride fits the maximum as riding time;
    - sessions prompt (`src/ai/session_list.py`): the outdoor alternative keeps the same main set, says it takes longer, gives no time estimate and never reduces the work (it previously mentioned "extra time for coasting");
    - rendered context (`src/goals.py`): under the availability table, "Maximum durations are trainer time; an outdoor ride of the same session takes longer.";
    - Availability hint (`src/ui/planning_window.py`): "the longest session you can do on the trainer. This sizes the work of the session; ridden outdoors, the same session takes longer …".
  - Guards:
    - `test_indoor_outdoor_rules` (generation prompt: new rule present, "15–25 %" absent);
    - `test_prompt_explains_setting_and_alternative` (sessions prompt: same main set, no estimate, no "extra time for coasting");
    - `TestRenderIndoorOutdoor` (the trainer-time line appears with the table and not without one);
    - `TestAvailabilityStep.test_hint_says_trainer_time`.
  - `ruff`, `mypy`, `pytest` pass (457 tests).

**Manual verification** (combined 0017/0018 session, Part 1, 2026-12-07; checks run and reported by the athlete): a real 19-week generation with the outdoor date and the indoor cap set. Results:
- the winter sessions are indoor and within the cap;
- long rides after the outdoor date are outdoor;
- in intervals.icu, every event shows the alternative between purpose and workout, and the workout still parses (power graph);
- the indoor flag matches the Setting column after a sync.

The Availability step's trainer-time hint and the date-picker fixes (see 0018) were in place.

**Status:** done. All acceptance criteria are met, and the automated and manual Test Plan are verified.
