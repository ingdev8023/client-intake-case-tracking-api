
# M5-03 — Workflow Lifecycle and Graph Validation

## Objective

Implement workflow publication, retirement, graph
validation and application-level configuration protection.

## Domain rules

- Exactly one initial stage.
- Exactly one terminal stage.
- Initial and terminal stages must be distinct.
- Terminal stages cannot have outgoing transitions.
- Every stage must be reachable from the initial stage.
- Every stage must have a path to the terminal stage.
- Legitimate intermediate rework cycles are permitted.
- Incomplete draft configurations are permitted.
- Published and retired configurations are protected.

## Architecture

Components:

- workflow_validation.py
- workflow_lifecycle.py
- workflow_configuration.py

The graph validator is independent of Flask,
SQLAlchemy and PostgreSQL.

Forward and reverse BFS provide graph validation
with O(V + E) time and space complexity.

## Lifecycle

draft -> published -> retired

Publication requires successful graph validation.
Retirement preserves the original graph.

Published and retired graphs cannot be modified
through supported configuration services.

## Concurrency control

Publication, retirement and configuration mutations
share a workflow-version row-locking protocol.

Implemented using:

- SELECT FOR UPDATE
- populate_existing=True
- Status validation after lock acquisition
- Explicit transaction boundaries
- Rollback and exception propagation

## Migration

Previous revision: a122c4e05b01
Target revision: a125c4e05c01

Added columns to workflow_stages:

- is_initial: BOOLEAN NOT NULL DEFAULT FALSE
- is_terminal: BOOLEAN NOT NULL DEFAULT FALSE

Added constraint:

ck_workflow_stages_distinct_markers

Existing stages and transitions are preserved.

## Validation

Windows regression suite:

- 358 passed
- 9 expected skips
- 65 workflow-specific tests passed
- 0 failures

PostgreSQL isolated experiment:

- Upgrade, downgrade and re-upgrade passed.
- Existing graph records preserved.
- Server-side Boolean defaults verified.
- Marker CHECK constraint enforced.
- READ COMMITTED concurrency experiment completed.
- Actual blocking verified using pg_blocking_pids().
- Publication-first scenario passed.
- Configuration-first scenario passed.
- Published and retired graph protection verified.
- Transaction cleanup verified.
- Independent final-state queries passed.

Final experiment state:

- Version 1: retired, 3 stages, 2 transitions.
- Version 2: draft, 4 stages, 2 transitions.

Validation script:

experiments/validate_m503_workflow_lifecycle.py

## Limitations and deployment considerations

- Immutability is enforced by supported services.
- Arbitrary direct SQL can bypass lifecycle rules.
- Future configuration mutations must follow
  the same shared locking protocol.
- Authorization and configuration auditing are pending.
- Case integration and stage history are pending.
- Workflow configuration API is pending.
- Existing non-draft versions require explicit
  migration preflight and semantic reconciliation.
- Downgrading discards stage marker configuration.
- Continuous circular process semantics are outside V1.
- No production deployment performed.

## Related issues

- #109 — Configurable workflow engine
- #122 — Workflow stages and transitions
- #123 — Business configuration and onboarding
- #125 — Workflow lifecycle and graph validation
