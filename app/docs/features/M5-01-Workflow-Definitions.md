# M5-01 — Workflow Definitions and Versioning

## Objective

Introduce the foundational domain models required
for configurable and versioned business workflows.

## Domain models

- Workflow
- WorkflowVersion

## Database invariants

- Workflow keys must be unique.
- Version numbers must be unique within a workflow.
- Version numbers must be positive.
- Lifecycle status must be draft, published or retired.
- Every version must reference an existing workflow.
- Required attributes cannot be NULL.

## Migration

Previous revision: a118c4e04b01
Target revision: a120c4e05a01

The migration creates the workflows and
workflow_versions tables.

Existing case behavior remains unchanged.

## Validation

Windows regression suite:

- 302 passed
- 9 expected skips
- 0 failures

PostgreSQL isolated validation:

- Upgrade, downgrade and re-upgrade passed.
- Schema and constraints verified.
- Multiple workflow versions persisted.
- Duplicate records rejected.
- Invalid statuses and version numbers rejected.
- Foreign-key and NOT NULL enforcement verified.
- Previously committed records preserved after rollback.

Validation script:
tests/validate_m501_workflows.py

## Limitations

- No configurable stages yet.
- No transition execution engine.
- No workflow management endpoints.
- No workflow assignment to existing cases.
- Publication and retirement business rules
  are not implemented yet.
- Downgrading after workflow data exists
  would destroy that data.