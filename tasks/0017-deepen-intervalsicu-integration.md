---
title: Deepen intervals.icu integration
status: draft   # see tasks/WORKFLOW.md for the lifecycle
release:        # see tasks/WORKFLOW.md; can be set before status: ready
---

## Problem / Context

Intervals.icu does give a nice interface for planning and keeping track of sessions. Currently the workflow is that the user manually enters a completed workout with the date in the sessions table. It should be checked what intervals.icu allows to automatically sync all past exercises from there.

When a new plan is created or adapted, the plan should automatically be uploaded to intervals.icu.

TODO: Decide whether the sessions table should be adapted and whether the original table should be kept. This would allow a comparison between the original and the actual progress.

## Acceptance Criteria

- [ ] At startup, all past sessions from the plan time are pulled from intervals.icu
- [ ] On plan creation, all future events from intervals.icu are deleted and replaced by the new plan after asking the user whether the export should happen

## Technical Decisions

<!-- Code-related decisions made during drafting, with rationale. -->

## Test Plan

<!-- How to verify the implementation once done: manual steps and/or
     specific automated tests to add/run. -->

## Out of Scope

<!-- Explicit non-goals, to prevent scope creep during implementation. -->

## Implementation Notes

<!-- Filled in during/after implementation, not during drafting. What was
     actually built, especially where it deviates from Technical
     Decisions and why, plus any concrete results worth recording. -->
