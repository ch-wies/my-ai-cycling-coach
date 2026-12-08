---
title: Fix forced tool_choice rejected by Sonnet 5.5 in session-list generation
status: done   # see tasks/WORKFLOW.md for the lifecycle
release: v6     # see tasks/WORKFLOW.md; can be set before status: ready
---

## Problem / Context

Story 0017 introduced `request_sessions()` (`src/ai/session_list.py`), which calls the model with `tool_choice={"type": "tool", "name": "submit_sessions"}` to force the session list through the `submit_sessions` tool. The app runs on `claude-sonnet-5-5` (`AI_MODEL`), and Sonnet 5.5 rejects forced `tool_choice` (`"any"` / `"tool"`) with a 400 `invalid_request_error`. Story 0014 had recorded this constraint during the migration to Sonnet 5.5.

Consequences in production:
- **Plan generation:** the AI review and the plan are paid for and the plan is saved, then the session-list call fails. Nothing is uploaded to intervals.icu, and the worker reports an error.
- **Plan adaptation:** the adapted plan is saved, then the adapted session list fails ("Session List Not Updated" warning), so the calendar is never updated.

The automated tests did not catch this: each AI test file has its own fake Anthropic client that accepts any request parameters, so a request the real API rejects passes the tests. The bug was found by review before the first real run (combined manual session of stories 0017/0018).

## Acceptance Criteria

<!-- Checklist of concrete, verifiable outcomes. -->

- [ ] A shared fake Anthropic client in `tests/` replaces the per-file copies in the session-list, planning-review and adaptor tests, and rejects request parameters Sonnet 5.5 rejects. Run against the current code, before the fix, the session-list tests fail because of the forced `tool_choice`.
- [ ] `request_sessions()` no longer forces the tool: `tool_choice` is `auto`, the `submit_sessions` tool is declared with `strict: true`, and the prompt tells the model to submit the sessions only via `submit_sessions`.
- [ ] A response that ends without calling `submit_sessions` (`end_turn` with only text) raises a clear "did not call submit_sessions" error, not the "truncated" message; `max_tokens` still raises the truncation error.
- [ ] A smoke script `python -m scripts.smoke_session_list` sends a short dummy plan through the real `request_sessions()` and reports the parsed sessions and token usage; run once after the fix (with the user's OK) it succeeds.
- [ ] `ruff check .`, `ruff format .`, `mypy ./` and `pytest` pass.

## Technical Decisions

<!-- Code-related decisions made during drafting, with rationale. -->

- **Tests first.** The first implementation step builds the shared validating fake and moves the three test files onto it. The session-list tests must fail against the unfixed code; only then is `request_sessions()` changed. This proves the guard catches the bug.
- **Shared validating fake: `tests/fake_anthropic.py`.** It provides one fake client (with response, stream and usage stand-ins) that records every `messages.stream(...)` call and returns the scripted responses. Before returning, it checks the request against what the real API rejects for `AI_MODEL` (`claude-sonnet-5-5`) and raises a `FakeAPIRejection` naming the parameter:
  - forced `tool_choice` (`type` `any` or `tool`);
  - `thinking` with `type` `disabled` or `enabled` / `budget_tokens`;
  - the sampling parameters `temperature`, `top_p`, `top_k`;
  - an assistant message as the last entry in `messages` (prefill).
  The list mirrors the constraints recorded in story 0014 and the Sonnet 5.5 migration notes. It replaces the duplicated `_FakeUsage`, `_FakeResponse`, `_FakeStream`, `_FakeMessages` and `_FakeClient` classes in `tests/test_ai_session_list.py`, `tests/test_ai_planning_review.py` and `tests/test_ai_plan_adaptor.py`. Test-specific stand-in blocks (text, thinking blocks) may stay local where only one file uses them.
- **Smoke script: `scripts/smoke_session_list.py`.** It runs the production path (`build_sessions_prompt()` + `request_sessions()`) with in-memory goals (a target about 3 weeks out) and a short dummy two-week plan. It writes no files: it calls `request_sessions()` directly, not `generate_sessions()`. It prints the number of sessions, the first session and the token usage. It makes one billed call (estimated $0.01–0.03), so it is run only after the user confirms.
- **Replacement for the forced call: `auto` + `strict: true` + prompt instruction.** This is the documented alternative for Sonnet 5.5. `strict: true` guarantees schema-valid tool input when the tool is called; the system prompt and user prompt say to submit all sessions in one `submit_sessions` call and not to answer in text. `validate_sessions()` stays as a second line of defence.
  - `strict: true` requires `additionalProperties: false` and a `required` list on every object in the schema: the top-level input and each session item.
  - Structured outputs (`output_config.format`) would also work, but would replace the tool-based shape that 0017 and the tests are built on. Not chosen.
- **Stop-reason handling in `request_sessions()`:**
  - `tool_use` with a `submit_sessions` block: parse and validate, as today.
  - `end_turn` (the model answered in text): raise "the model did not call submit_sessions".
  - Anything else (e.g. `max_tokens`): raise the existing truncation error.

## Test Plan

<!-- How to verify the implementation once done: manual steps and/or
     specific automated tests to add/run. -->

Automated (API mocked, no real calls):
- Step 1, before the fix: the fake client raises on a forced `tool_choice`; run `pytest tests/test_ai_session_list.py tests/test_ai_plan_adaptor.py` and record that the session-list tests fail with that error.
- After the fix:
  - The `submit_sessions` request uses `tool_choice` `auto` (or omits it); the tool has `strict: true` and `additionalProperties: false` at both levels.
  - Text-only `end_turn` raises "did not call submit_sessions"; `max_tokens` raises the truncation error.
  - The existing parse, validation and adaptation tests pass unchanged.
- Shared fake: one test per rejected parameter (forced `tool_choice` any/tool, disabled thinking, `budget_tokens`, a sampling parameter, assistant prefill) and one that an accepted request passes through.

Manual (one billed call, confirm first, estimated $0.01–0.03):
- `python -m scripts.smoke_session_list` succeeds against the real API: sessions parsed, dates from the plan start on, workouts in builder syntax; usage printed.

## Out of Scope

<!-- Explicit non-goals, to prevent scope creep during implementation. -->

- Changing the model or other request parameters (thinking, effort).
- Other Sonnet 5.5 API changes beyond the rejected parameters the shared fake checks; story 0014 reviewed those.
- Mocked tests for flows that don't yet use a fake client (`generate_plan()`, `ChatWorker`).

## Implementation Notes

<!-- Filled in during/after implementation, not during drafting. What was
     actually built, especially where it deviates from Technical
     Decisions and why, plus any concrete results worth recording. -->

Implemented as drafted, tests first.

**What was built**
- `tests/fake_anthropic.py` (new): `FakeClient` / `FakeMessages` / `FakeStream` / `FakeResponse` / `FakeUsage`, plus `check_request()`.
  - `check_request()` raises `FakeAPIRejection` for a forced `tool_choice` (`any` / `tool`), `thinking` of type `disabled` / `enabled` or with `budget_tokens`, `temperature` / `top_p` / `top_k`, and a trailing assistant message (prefill).
  - A rejected request is not recorded in `stream_calls`.
- `tests/test_ai_session_list.py`, `tests/test_ai_planning_review.py` and `tests/test_ai_plan_adaptor.py` now use the shared fake. Their local fake-client copies are removed; local block stand-ins (text, thinking, tool-use blocks) stay.
- `tests/test_fake_anthropic.py` (new): 8 rejection cases (parametrized), one test that a rejected request is not recorded, and one accepted request that passes through.
- `src/ai/session_list.py`:
  - `SUBMIT_SESSIONS_TOOL` gets `"strict": True` and `additionalProperties: False` on the input schema and on the session items. The installed SDK's (0.122.0) `ToolParam` has `strict`, so no cast was needed.
  - `request_sessions()` no longer sends `tool_choice` (defaults to `auto`).
  - System prompt and Requirements: "Submit all sessions in exactly one `submit_sessions` call; do not answer in text."
  - Stop reasons: `tool_use` with a submit block → validate; `tool_use` without one, or `end_turn` → "the model did not call submit_sessions — try again."; anything else → the truncation error.
- `scripts/smoke_session_list.py` (new): in-memory goals (target in 21 days) and a fixed two-week plan, run through `build_sessions_prompt()` + `request_sessions()`. Writes no files; prints the sessions and logs usage via `logging.basicConfig(INFO)`.

**Guard proven on the unfixed code** (`pytest tests/test_ai_session_list.py tests/test_ai_plan_adaptor.py`, after the fakes were shared and before the fix): 7 failed, 36 passed. All 7 failures were `FakeAPIRejection: forced tool_choice {'type': 'tool', 'name': 'submit_sessions'} is not supported for this model`:
- 4 in `TestRequestSessions`: parse, truncation, schema violation, missing tool call;
- 3 adaptor `adapt_sessions` tests.

**Verification**
- `ruff check .`, `ruff format .`, `mypy ./`, `pytest`: all pass (438 tests).
- New and changed session-list tests:
  - the request has no forced `tool_choice`, and the tool is strict with `additionalProperties: false` at both levels;
  - the system prompt instructs to use the tool;
  - text-only `end_turn` and `tool_use` without the submit block raise "did not call";
  - `max_tokens` still raises truncation.
  - The adaptor anchoring test now asserts that no `tool_choice` is sent.
- **Smoke check against the real API** (2026-12-07, run with the user's OK): HTTP 200, `stop_reason=tool_use`, 1,572 input / 1,679 output tokens (≈ $0.02 at $2 / $10 per million).
  - All 6 sessions of the dummy plan were parsed.
  - Dates run 2026-12-08 to 2026-12-19, starting the day after planning, on the plan's weekdays, with weeks 1/2 and phase Base.
  - Workouts are in builder syntax, e.g. `Warmup / - 10m ramp 50-65%`, `Main Set / - 40m 65%`, `Cooldown / - 10m 55%`.
- Not done (Out of Scope): mocked tests for `generate_plan()` and `ChatWorker`, which still have no fake client.
