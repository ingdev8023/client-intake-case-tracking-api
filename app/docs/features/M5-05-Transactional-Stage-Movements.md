# M5-05 — Transactional stage movements and CaseStageHistory

**Project:** Client Intake & Case Tracking API | **Issue:** #128 | **Validation date:** 2026-12-29

**Status:** PostgreSQL validation passed; final regression confirmation, documentation commit and PR merge pending. Not deployed.

## Purpose

Execute customer-configured workflow transitions while preserving accurate operational history. The case row remains authoritative for current state; CaseStageHistory records successful changes. This is not full event sourcing.

## Domain and persistence

`case_stage_history` stores `history_id`, `case_id`, `workflow_version_id`, nullable `from_stage_id`, `to_stage_id`, `changed_by` and `changed_at`. Timestamps use the application's UTC-naive convention. A null source means genuine initialization, not an unknown previous stage.

- `uq_cases_id_workflow_version`: supporting unique constraint for the composite case/version reference.
- `fk_case_stage_history_case_version`: history references the case's pinned version.
- `fk_case_stage_history_source` and `fk_case_stage_history_target`: source (when present) and destination belong to the same version.
- Actor FK references `user.user_id`; required fields are NOT NULL except source.
- `ck_case_stage_history_no_self_loop`: source and destination differ for movements.
- `uq_case_stage_history_initialization`: partial unique index on case_id where from_stage_id IS NULL.
- `ix_case_stage_history_chronological`: (case_id, changed_at, history_id).

Repeated movements are valid events. The partial index limits initialization count but does not independently guarantee the correct initial stage, event order or historical truth. Supported services enforce those rules. History is append-only through supported application operations, not protected against arbitrary privileged SQL.

## Transaction contracts

### Creation

Workflow-managed creation locks the workflow version, validates published status, resolves its initial stage and persists case, assignments, notifications (where applicable) and initialization history in one transaction. The history actor is the authenticated creating user. Failure rolls back the entire operation. Legacy unlinked creation remains supported during development and produces no workflow history.

### Movement

`transition_case_stage(case_id, user_id, expected_stage_id, expected_history_id, to_stage_id)` validates identifiers and actor, locks and refreshes the case, checks administrator-or-assigned-staff authorization, checks workflow eligibility, compares expected stage and latest history ID, checks the legacy stage mirror and validates the configured edge. Published and retired versions are executable for existing cases; drafts are not.

The case's relational stage, legacy stage string, updated actor, history event and audit record are persisted atomically. Case status is independent and is not implicitly changed. No successful response is returned before commit. Rejections after database access release the transaction through rollback.

History IDs are opaque tokens. Latest ID is retrieved under the case lock, assuming the existing increasing sequence configuration and cooperating writers. Gaps are permitted. Expected history ID must explicitly be null for cases without history.

## HTTP contract

`GET /cases/{id}` returns the existing case representation plus `latest_history_id`. A correlated scalar subquery retrieves the current stage and token from one SQL statement snapshot under READ COMMITTED.

`PATCH /cases/{id}/transition` requires authentication and exactly these fields:

```json
{"expected_stage_id": 10, "expected_history_id": 21, "to_stage_id": 11}
```

For a migrated case with no history, send `"expected_history_id": null`. The actor is derived from JWT, not accepted in the body. A successful response (200) includes the updated case and new token. The client should refresh on a stale-state conflict; do not silently resubmit with a new token.

| Status | Representative error |
|---|---|
| 400 | invalid_transition_input |
| 401 | Authentication required (existing JWT handling) |
| 403 | user_not_active / case_transition_forbidden |
| 404 | user_not_found / case_not_found |
| 409 | stale_case_stage / workflow_transition_not_allowed / case_workflow_not_assigned / workflow_version_not_executable / case_stage_inconsistent |
| 500 | Database error |

Existing legacy stage mutations remain supported for unlinked cases and reject linked cases. Linked cases use the new endpoint. Frontend cutover is a release gate. Existing read authorization remains unchanged.

## Migration

Revision `a128c4e05e01`, parent `a127c4e05d01`.

Upgrade adds the supporting case unique constraint, creates the history table and indexes, and does not backfill history. PostgreSQL-specific migration; transaction-local lock timeout is ten seconds. Downgrade requires an online connection, locks the cases and history tables, and refuses to drop populated history. Empty-table downgrade removes history before the supporting case constraint. Use a controlled maintenance window for release migrations.

## Validation evidence

Local Windows baseline: 462 passed and 9 skipped before API integration; 9/9 focused HTTP tests and 106 combined history/creation tests passed afterward. Final full-suite target is 471 passed, 9 expected skips; the final total was cropped in the supplied screenshot and requires confirmation. Local tests include late flush failure injection and ABA rejection.

Ubuntu isolated PostgreSQL database: `client_intake_stage_history_test`. Experiment: `experiments/validate_m505_stage_history.py` (transfer actual executed file into repository).

| Objective | Observed result |
|---|---|
| Upgrade | PASS, target revision confirmed |
| Existing records | PASS, snapshots and case links preserved; no fabricated events |
| Empty-table downgrade and re-upgrade | PASS |
| Initialization | PASS |
| Movement and audit | PASS, exactly one committed movement |
| Database constraints | PASS, duplicate initialization and cross-version target rejected |
| Concurrent stale request | PASS, PID 37017 blocked by PID 37013; stale movement rejected |
| Populated downgrade | PASS, operational history preserved |

Independent SQL inspection confirmed seven columns, four foreign keys, CHECK, primary key, partial unique index and chronological index. Synthetic case 9 had history ID 1 (NULL → discovery, 2026-12-29 07:12:11.457907 UTC) and ID 4 (discovery → delivered, 07:12:11.511541 UTC), both actor 1. Recorded elapsed time: 53.634 ms, not a performance benchmark. Sequence gaps are consistent with rejected inserts.

## Reporting semantics and release gates

Existing migrated cases receive no invented stage-entry timestamps. Before their first observed movement, stage duration is unknown; subsequent recorded intervals can be measured. Full lifecycle TAT requires reliable start and completion observations. KPI definitions and aggregation belong to M5-07.

Pending: final regression, reviewed PR and merge; M5-06 configuration API; M5-07 reporting; M5-08 frontend compatibility and release. Legacy creation cutover remains a release decision. Production scale, arbitrary SQL writers, advanced permissions, cross-version case migration and speculative optimization are outside this checkpoint. No deployment authorization is implied by these results.
