# 0001: Explicit release coordinator handoff

- Status: Accepted
- Date: 2026-12-13

## Context

GitHub suppresses workflow cascades caused by `GITHUB_TOKEN` events, except
explicit dispatches. A bot-dispatched successful candidate CI therefore cannot
rely on `workflow_run` to start the release coordinator. Bot merges also need
explicit main CI and coordinator handoffs.

## Options considered

- Continue relying on `workflow_run`: leaves unattended bot updates stalled.
- Introduce a PAT or GitHub App: adds credentials and privileges unnecessarily.
- Explicitly dispatch the coordinator with CI's returned run ID: uses the existing
  token and binds validation to the exact dispatched run.

## Decision

Request `return_run_details: true` when dispatching CI, reject absent or
non-positive integer run IDs, then dispatch `slopo-release.yml` on trusted main
with that ID as a string input. Apply this through the shared dispatch interface
to proposals, post-merge main CI and updater reconciliation. Retain `workflow_run`
for eligible human-triggered CI.

The read-only verification job polls every two minutes for at most 12 minutes,
within a 20-minute job timeout. Terminal status is not approval: `finish` still
validates successful own-repository CI, the expected workflow/path/event, current
immutable branch SHA and metadata. A fresh privileged job repeats validation
before merge or publication. Both jobs check out main without persisted
credentials; neither executes candidate code or artifacts. CI and dependency
installation remain read-only.

## Consequences

No additional credential is needed. A failed second dispatch leaves validated
metadata intact; updater reconciliation can dispatch fresh CI and its coordinator
without rewriting it. A timeout fails closed and can be recovered by the next
updater run. Explicit and human-triggered coordinators may overlap, so existing
writer serialisation, stale-evidence rejection and idempotent publication remain
necessary. Automation enablement and default dry-run behaviour are unchanged.
