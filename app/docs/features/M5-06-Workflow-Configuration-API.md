# M5-06 — Workflow Configuration and Discovery API

**Project:** Client Intake & Case Tracking API  
**Issue:** [#131](https://github.com/ingdev8023/client-intake-case-tracking-api/issues/131) · Parent #109  
**Validation date:** 2026-12-30  
**Status:** Functionally complete and validated on isolated PostgreSQL; final documentation commit and merge pending.  
**Migration:** `a128c4e05e01` → `a131c4e05f01`.

## 1. Business outcome

An administrator can create a workflow identity, allocate draft versions, configure a directed graph, publish it and retire it through HTTP. Authorized employees can discover published workflows and execute permitted movements on their assigned cases. Cases remain pinned to their original workflow versions. The same backend supports different operational processes without customer-specific Python changes.

## 2. API contract

| Method | Path | Access | Purpose |
|---|---|---|---|
| POST | `/workflows` | Active admin | Create definition |
| POST | `/workflows/{workflow_id}/versions` | Active admin | Create automatically numbered draft |
| PUT | `/workflow-versions/{version_id}/graph` | Active admin | Replace complete draft graph |
| POST | `/workflow-versions/{version_id}/publish` | Active admin | Validate and publish draft |
| POST | `/workflow-versions/{version_id}/retire` | Active admin | Retire published version |
| GET | `/workflows` | Active admin/staff | Discover permitted workflow versions |
| GET | `/workflow-versions/{version_id}/graph` | Active admin/staff | Read permitted graph |
| GET | `/cases/{case_id}/allowed-transitions` | Active admin/assigned staff | Read current state, history token and destinations |

Existing case execution uses `PATCH /cases/{case_id}/transition`, with `expected_stage_id`, `expected_history_id`, and `to_stage_id`. Discovery does not authorize or commit a movement; the write service independently validates the request.

Creation example:

```json
{"workflow_key":"software_delivery","workflow_name":"Software Delivery"}
```

Version creation, publication and retirement accept an empty JSON object (`{}`). Version numbers and lifecycle states are controlled by the server. Graph replacement accepts `stages` and `transitions` arrays. Stage definitions include `stage_key`, `stage_name`, `is_initial`, and `is_terminal`; edges use `from_stage_key` and `to_stage_key`.

Successful creation returns 201; graph replacement, publication, retirement and discovery return 200. Invalid input returns 400, unauthorized access 401/403 as applicable, missing or hidden resources 404, and domain conflicts 409. Existing cases on retired versions can continue executing their pinned graph.

## 3. Architecture and invariants

- Configuration services validate structure, resolve stage keys to generated IDs and replace the draft graph atomically. Transitions are deleted before stages; stages are inserted and flushed before transitions.
- Drafts may be incomplete. Publication requires one initial stage and one distinct terminal stage, no outgoing terminal transitions, and reachability from the initial stage and to the terminal stage. Rework cycles are allowed where completion remains possible.
- Draft changes and publication reuse the shared version row-lock protocol. Published and retired graphs are immutable through supported configuration services.
- Version allocation locks the parent workflow row before calculating `MAX(version_number) + 1`. Under PostgreSQL READ COMMITTED, cooperating requests allocate successive numbers. The composite unique constraint remains a database safeguard.
- The catalog uses an outer join to include workflows with no versions for admins. Staff discovery is restricted to published versions. Graph discovery uses one SQL statement; case stage and history token are captured in one statement, then outgoing edges are read from the immutable executable graph.
- Full draft replacement uses last-successful-save semantics. Draft IDs can change; keys are the configuration identifiers. No cross-version case migration is implemented.

## 4. Administrative auditing

`workflow_audit_log` records `log_id`, `workflow_id`, `workflow_version_id`, `user_id`, `action` and `created_at`. Exactly one target is populated, enforced by `ck_workflow_audit_target`. Foreign keys reference the relevant workflow, version and user. UTC timestamps follow the existing application convention.

Audited HTTP operations:

| Action | Target |
|---|---|
| `workflow_created` | Workflow |
| `workflow_version_created` | Version |
| `workflow_graph_replaced` | Version |
| `workflow_version_published` | Version |
| `workflow_version_retired` | Version |

`add_workflow_audit()` adds the record to the existing session without committing. The originating service commits or rolls back the configuration change and audit record together. Actor identity is derived from the authenticated JWT. Direct internal lifecycle calls without an actor remain unaudited for compatibility with previous experiments; all supported administrative HTTP calls pass an actor.

This is a successful-operation audit trail, not an immutable security event store or a complete graph revision history. Rejected security-attempt logging and wider security hardening remain M6 work.

## 5. Migration and rollback

Migration `a131c4e05f01_create_workflow_audit_log.py` adds the audit table, foreign keys and exclusive-target check. No existing business records are rewritten and no historical audit events are fabricated. The PostgreSQL migration uses a ten-second lock timeout. The online downgrade locks the audit table and rejects removal when records exist; an empty-table downgrade is supported. A populated-table rollback needs an explicit data-preservation plan, not a forced downgrade.

## 6. Validation evidence

Local Windows regression: **511 passed, 9 skipped** (209.14 seconds); the 40 workflow API tests passed as part of the completed functional validation. Skips concern POSIX-specific backup tests and opt-in PostgreSQL case concurrency tests.

Ubuntu isolated PostgreSQL database: `client_intake_workflow_api_test`. Experiment: `experiments/validate_m506_workflow_api.py`. User-provided execution results and independent SQL verification dated 2026-12-30 establish:

| Objective | Observed result |
|---|---|
| Upgrade | Audit migration applied |
| Data preservation | Existing operational records retained |
| Empty-table downgrade/re-upgrade | Passed |
| Two synthetic businesses | Immigration and Software Delivery configured and completed through Flask HTTP test client |
| Audit persistence | Five actions per business and two additional version-creation events |
| Audit target check | Both invalid combinations rejected |
| Version allocation concurrency | PID 3087 blocked by PID 3084; distinct drafts V2 and V3 committed with audit records |
| Populated downgrade | Rejected; records preserved |

Independent audit query returned 12 rows: 2 workflow creations, 4 version creations, 2 graph replacements, 2 publications, 2 retirements. Audit IDs were 1–10, 13 and 14, consistent with sequence allocations consumed by rejected inserts. `demo_software` returned V1 retired, V2 draft, V3 draft. Final Alembic revision: `a131c4e05f01`.

The experiment uses synthetic records and a controlled race, not production traffic or capacity testing. The regular API tests exercise audit failure rollback; the PostgreSQL experiment does not establish exhaustive fault tolerance.

## 7. Engineering study notes

**Transaction ownership:** A helper should not commit when its caller owns a larger unit of work. `flush()` sends pending SQL and obtains generated IDs, but rollback still undoes those writes before commit.

**Locking and business intent:** M5-05 rejects a stale stage movement after acquiring the case lock. M5-06 instead recalculates the next version number after acquiring the workflow lock, allowing both creation requests to succeed. The locking primitive is similar; the domain semantics differ.

**Read versus write authority:** A read endpoint can return a consistent state and token without locking the row. It cannot guarantee the state remains unchanged until the subsequent write. The write endpoint rechecks permission, token, stage and allowed edge.

**Referential integrity:** Composite foreign keys prevent cross-version stage references. An XOR CHECK constraint guarantees exactly one audit target. Sequence gaps are normal and should not be interpreted as missing committed events.

**Questions for review:** Why is the parent row a useful serialization point even when no version exists? Why must `MAX` be calculated after the lock? Why should audit failure abort publication? Why does an outer join preserve workflows without versions? Why are draft graphs allowed to be incomplete?

## 8. Closure and next milestone

Commit the validated experiment and this documentation, perform the agreed final regression/diff review, and merge the PR closing #131. Do not deploy separately. M5-07 will use existing case state for current workload and recorded stage history for time-based metrics, with explicit definitions of exclusions, denominators and historical coverage. M5-08 integrates the frontend and demo release; M6 security and production readiness is tracked in #132. Real sensitive customer data remains outside the demo release until applicable readiness gates are satisfied.
