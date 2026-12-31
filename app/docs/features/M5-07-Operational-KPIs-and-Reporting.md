# M5-07 — Operational KPIs and Reporting API

**Project:** Client Intake & Case Tracking API  
**Issue:** [#134](https://github.com/ingdev8023/client-intake-case-tracking-api/issues/134) · Parent #109  
**Validation date:** 2026-12-31  
**Status:** Functionally complete; isolated PostgreSQL validation passed; documentation commit and merge pending.  
**Schema:** Existing revision `a131c4e05f01`; no new migration.

## 1. Business outcome

Administrators can measure current workload, completion throughput, turnaround time, stage aging and configurable rework for a selected workflow version. Reporting uses existing case state, executable workflow definitions and transactional stage history. The same API can support different business processes without customer-specific SQL or Python changes.

## 2. API contract

All endpoints are read-only and require an active administrator JWT. Published and retired versions are reportable; drafts are not. Reports exclude unlinked legacy cases and cases whose `is_deleted` is not false. Each report is scoped to one explicit workflow version, not all versions or tenants.

| Method | Path | Parameters |
|---|---|---|
| GET | `/reports/workflow-versions/{version_id}/snapshot` | None |
| GET | `/reports/workflow-versions/{version_id}/performance` | `start`, `end` |
| GET | `/reports/workflow-versions/{version_id}/rework` | `start`, `end`, repeated `transition_id` |

Period parameters are UTC calendar dates (`YYYY-MM-DD`), inclusive start and exclusive end, with a range of 1–366 days. Durations are elapsed seconds, not business hours. Stage aging is current inventory aging using the response's `as_of` reference, not a reconstruction of inventory at the selected period end.

Success returns 200. Invalid reporting periods or transition selections return 400 (`invalid_reporting_period`, `invalid_rework_transitions`). Missing authentication returns 401, insufficient authorization 403, missing or out-of-range versions 404 (`workflow_version_not_found` for IDs reaching the service), and draft versions 409 (`workflow_version_not_executable`).

### Snapshot

Example from the synthetic PostgreSQL dataset (assuming published version ID 1):

```json
{
  "workflow_version_id": 1,
  "total_cases": 8,
  "work_in_progress": 3,
  "terminal_cases": 5,
  "stages": [
    {"stage_id": 1, "stage_key": "intake", "stage_name": "Intake", "is_terminal": false, "case_count": 2},
    {"stage_id": 2, "stage_key": "review", "stage_name": "Review", "is_terminal": false, "case_count": 1},
    {"stage_id": 3, "stage_key": "closed", "stage_name": "Closed", "is_terminal": true, "case_count": 5}
  ]
}
```

Every configured stage is included, even with zero cases. `total_cases = work_in_progress + terminal_cases`. WIP is defined by nonterminal stages, independently of the legacy `case_status` field.

### Historical performance

`GET /reports/workflow-versions/1/performance?start=2026-01-03&end=2026-01-08`

Returns `workflow_version_id`, `period` (start/end), `as_of` (UTC ISO timestamp), `throughput`, `turnaround_time` (`average_seconds`, `measured_cases`, `unknown_cases`) and `stage_aging`. Each aging entry includes `stage_id`, `stage_key`, `stage_name`, `case_count`, `known_count`, `unknown_count`, and `average_seconds`.

For the validated period, throughput = 3, average TAT = 259200 seconds, measured = 2, unknown = 1. Current Intake has two cases with unknown age. Review has one measurable case whose latest entry is January 6. Terminal stages are not included in current aging.

### Configurable rework

`GET /reports/workflow-versions/1/rework?start=2026-01-03&end=2026-01-08&transition_id=3`

Returns `workflow_version_id`, `period`, `selected_transition_ids` (sorted, deduplicated), `total_movements`, `rework_movements`, and `rework_rate_percent`. For the example period, selecting Review → Intake yields 1/6 movements (approximately 16.67%). Selecting both Intake/Review directions yields 3/6 (50%). IDs are illustrative; retrieve actual IDs from `GET /workflow-versions/{version_id}/graph`, which now exposes `transition_id` for each edge.

## 3. Metric definitions and data quality

| Metric | Calculation |
|---|---|
| Stage distribution | Count eligible cases by current stage and version. |
| WIP | Sum of counts in nonterminal stages. |
| Terminal inventory | Sum of counts in terminal stages. |
| Throughput | Distinct eligible cases with a recorded noninitial terminal entry in the selected half-open period. |
| TAT | Mean elapsed seconds from genuine initialization to earliest qualifying completion in the period, among measurable cases. Missing or later initialization is excluded from the average, not throughput. |
| Stage aging | Mean elapsed seconds since the latest history event (ordered by history ID) when its destination matches the current nonterminal stage and its timestamp is not after `as_of`. Missing or inconsistent events are unknown. |
| Rework rate | Selected directed-edge movements divided by all eligible noninitial stage movements in the reporting period, multiplied by 100. |

A zero numerator with a positive denominator is a real zero rate; a zero denominator produces `null`. Empty averages also return `null`. No historical timestamps are fabricated for migrated cases. TAT coverage is measurable cases / throughput; stage aging coverage is known count / current stage case count. Coverage matters because missing data may be systematically biased.

Rework is a movement-based measure, not the share of cases with defects or first-pass yield. Customers select which edges represent rework; there is no inference from stage order, no stored custom KPI definitions and no arbitrary formula execution in v1.

## 4. Engineering design

`app/services/operational_reports.py` separates reporting from execution and configuration. Routes in `app/routes/routes.py` reuse `active_jwt_required` and `workflow_admin_required`. `get_workflow_graph()` in `app/services/workflow_configuration.py` exposes transition IDs as an additive API change.

- Snapshot uses a single SQL statement, LEFT JOIN and GROUP BY. The soft-deletion predicate belongs in the JOIN condition so zero-count stages survive. `COUNT(case_id)` counts matched cases, unlike `COUNT(*)` which counts outer-join placeholders.
- Completion metrics use a CTE grouped by case, then LEFT JOIN genuine initialization and conditionally calculate duration. `COUNT(duration)` and `AVG(duration)` ignore NULL. The unique partial initialization index prevents duplicate matches.
- Stage aging uses `ROW_NUMBER() OVER (PARTITION BY case_id ORDER BY history_id DESC)` to locate the latest recorded event for each case. It verifies the destination matches current state before computing age. Re-entry resets stage aging.
- Rework uses a filtered LEFT JOIN to configured transitions, counting history IDs for the denominator and matching transition IDs for the numerator. The existing composite unique edge constraint prevents JOIN fan-out; composite relationships keep stage/version identities aligned.
- PostgreSQL calculates elapsed seconds with `EXTRACT(EPOCH FROM timestamp_difference)`; SQLite uses `julianday` differences multiplied by 86400. Floating point rounding in SQLite is handled with test tolerances.
- No case collections are loaded into Python for counting. Aggregated results are serialized into JSON. Existing indexes are retained; no new caching, materialized views, analytics services or migrations.

## 5. Validation evidence

Windows local tests on 2026-12-31:

| Suite | Result |
|---|---|
| Reporting tests | 27 passed (10.65 s) |
| Reporting + workflow API | 67 passed (30.50 s) |
| Full regression | 538 passed, 9 skipped (178.82 s) |

The nine skips are expected POSIX-specific backup tests and opt-in PostgreSQL concurrency tests. The full suite grew by 27 passing tests in M5-07, from 511 to 538.

Ubuntu experiment: `experiments/validate_m507_operational_reports.py`, isolated database `client_intake_operational_reports_test`. The experiment verifies database identity and emptiness, applies the existing migrations and uses synthetic records and temporary JWTs through Flask's HTTP test client. User-provided execution evidence on 2026-12-31 confirms:

| Objective | Observed result |
|---|---|
| Existing Alembic revision | `a131c4e05f01` applied |
| Deterministic dataset | Seeded successfully |
| Published snapshot | 8 total, 3 WIP, 5 terminal; Intake 2, Review 1, Closed 5 |
| Retired snapshot | 2 total, 1 WIP, 1 terminal; Review count 0 |
| Throughput and TAT | 3 completions; 259200 seconds; 2 measured, 1 unknown |
| Stage aging | Latest re-entry used; missing history remains unknown |
| Rework and graph discovery | 1/6 and 3/6; duplicate selections deduplicated |
| Empty period | Zero counts and null averages/rates |
| Access and version boundaries | Authentication, administrator authorization, draft rejection, cross-version edge rejection passed |

Final experiment output: `PASS: M5-07 PostgreSQL validation completed`.

To reproduce on a fresh isolated database owned by the existing test role, from the repository root on Ubuntu:

```bash
PYTHON="$HOME/apps/client-intake-case-tracking-api/.venv/bin/python"
PYTHONPATH="$PWD" "$PYTHON" experiments/validate_m507_operational_reports.py
```

The experiment prompts for the test role password. Do not run it against the deployed application database; it refuses a nonempty test database. No credentials are stored in this document.

## 6. Limitations and frontend handoff

- Historical period metrics use the currently nondeleted cohort. Later soft deletions can change past results; these are not immutable point-in-time reports.
- Performance calculations use separate SQL statements, so concurrent writes under READ COMMITTED may produce slightly different snapshots. `as_of` is an aging calculation reference, not a database-wide snapshot guarantee.
- Historical durations exclude unknown data rather than approximating it. The UI should show coverage, display `null` as unavailable, and distinguish throughput from terminal inventory.
- The experiment establishes functional PostgreSQL compatibility, not query latency at production scale, security certification or tenant isolation.
- Frontend should allow version selection, UTC date ranges with exclusive end explained, explicit rework edge selections, and display zero-count stages. Use seconds-to-hours/days conversion only for display; do not recalculate KPI denominators in the browser.
- M5-08 covers frontend integration and demo release. M6 security and production readiness (#132) remains pending; real sensitive customer data is outside the demo scope until readiness gates are satisfied.

## 7. Engineering study notes

1. Why does a predicate in the ON clause preserve empty stages while the same predicate in WHERE can eliminate them?
2. Why do `COUNT(*)`, `COUNT(duration)` and `AVG(duration)` answer different business questions?
3. How does a CTE define the completed cohort, and how does a window function rank the latest history record without collapsing it?
4. How can JOIN fan-out inflate aggregate counts, and which unique constraint prevents it in the rework query?
5. Why are half-open date ranges useful for consecutive reporting periods? Why is current stage aging not cumulative residence time?
6. What does a successful SQLite test fail to establish about PostgreSQL timestamp arithmetic, and what evidence does the isolated experiment add?

## 8. Closure

Commit the validated experiment and this document, perform final regression and diff review, then merge the PR with `Closes #134`. No separate deployment. M5-08 is the next milestone.
