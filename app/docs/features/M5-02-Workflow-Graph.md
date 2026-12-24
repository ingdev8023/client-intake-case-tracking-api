
# M5-02 — Workflow Stages and Directed Transitions

## Objective

Introduce configurable, version-scoped workflow graphs
that represent business processes without requiring
customer-specific source code.

## Domain models

- WorkflowStage
- WorkflowTransition

Stages belong to individual workflow versions.
Transitions represent directed edges between stages.

## Database invariants

- Every stage references an existing workflow version.
- Stage keys are unique within a workflow version.
- Different versions can reuse stage keys.
- Both transition endpoints belong to the same version.
- Duplicate directed transitions are prohibited.
- Self-transitions are prohibited.
- Reverse transitions and legitimate cycles are permitted.
- Required fields cannot be NULL.

## Architectural decisions

Composite foreign keys enforce version consistency
at the database level.

The composite unique constraint on workflow stages
provides a valid reference target for transitions
and future case integration.

Business workflows are stored as configuration data,
not hard-coded application logic.

## Migration

Previous revision: a120c4e05a01
Target revision: a122c4e05b01

New tables:

- workflow_stages
- workflow_transitions

The migration is additive and does not modify
existing case behavior.

## Validation

Windows regression suite:

- 311 passed
- 9 expected skips
- 0 failures

PostgreSQL isolated experiment:

- Upgrade, downgrade and re-upgrade passed.
- Existing workflow definitions preserved.
- Composite constraints independently verified.
- Two distinct synthetic workflows persisted.
- Three workflow versions persisted.
- Seven stages persisted.
- Six directed transitions persisted.
- Reverse transitions and rework cycles verified.
- Cross-version and cross-workflow transitions rejected.
- SQLSTATE and named constraint diagnostics verified.
- Previously committed records preserved after rollback.

The first repeated execution was safely rejected
because the test database was not empty.

A subsequent execution against a fresh isolated
database completed successfully.

Validation script:

experiments/validate_m502_workflow_graph.py

## Limitations

- Initial and terminal stage semantics are deferred.
- Workflow publication validation is not implemented.
- Cases are not yet linked to workflow versions.
- Transition execution and CaseStageHistory are pending.
- No customer-facing configuration API exists yet.
- No production deployment performed.
- Downgrading after graph data exists would destroy
  the stage and transition records.

## Related issues

- #109 — Configurable workflow engine
- #122 — Workflow stages and directed transitions
- #123 — Business configuration and onboarding
