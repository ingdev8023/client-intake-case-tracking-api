
"""Link existing cases to versioned workflows."""

from alembic import op
import sqlalchemy as sa


revision = "a127c4e05d01"
down_revision = "a125c4e05c01"
branch_labels = None
depends_on = None


LEGACY_WORKFLOW_KEY = "legacy_case_workflow"
LEGACY_WORKFLOW_NAME = "Legacy case workflow"


LEGACY_STAGES = (
    ("intake", "Intake", True, False),
    ("document_collection", "Document collection", False, False),
    ("review", "Review", False, False),
    ("edits", "Edits", False, False),
    ("pending_submission", "Pending submission", False, False),
    ("submitted", "Submitted", False, False),
    ("closed", "Closed", False, True),
)


LEGACY_TRANSITIONS = (
    ("intake", "document_collection"),
    ("document_collection", "review"),
    ("review", "edits"),
    ("edits", "pending_submission"),
    ("edits", "review"),
    ("pending_submission", "submitted"),
    ("submitted", "closed"),
)

def _get_connection():

    if op.get_context().as_sql:

        raise RuntimeError(
            "Workflow backfill requires an online migration"
        )

    return op.get_bind()


def _lock_migration_tables(connection):

    connection.execute(
        sa.text("SET LOCAL lock_timeout = '10s'")
    )

    connection.execute(
        sa.text("""
            LOCK TABLE
                cases,
                workflows,
                workflow_versions,
                workflow_stages,
                workflow_transitions
            IN ACCESS EXCLUSIVE MODE
        """)
    )


def _validate_legacy_data(connection):

    expected_keys = {
        stage[0]
        for stage in LEGACY_STAGES
    }

    stored_keys = set(
        connection.execute(
            sa.text("""
                SELECT DISTINCT case_stage
                FROM cases
            """)
        ).scalars()
    )

    unknown_keys = stored_keys - expected_keys

    if unknown_keys:

        raise RuntimeError(
            "Legacy backfill aborted: "
            f"{len(unknown_keys)} unsupported stage value(s)"
        )

    existing_workflow = connection.execute(
        sa.text("""
            SELECT workflow_id
            FROM workflows
            WHERE workflow_key = :key
        """),
        {"key": LEGACY_WORKFLOW_KEY},
    ).scalar_one_or_none()

    if existing_workflow is not None:

        raise RuntimeError(
            "Legacy backfill aborted: "
            "reserved workflow key already exists"
        )

def _expand_case_schema():

    op.add_column(
        "cases",
        sa.Column(
            "workflow_version_id",
            sa.Integer(),
            nullable=True,
        ),
    )

    op.add_column(
        "cases",
        sa.Column(
            "current_stage_id",
            sa.Integer(),
            nullable=True,
        ),
    )

    op.create_foreign_key(
        "fk_cases_workflow_stage",
        "cases",
        "workflow_stages",
        ["workflow_version_id", "current_stage_id"],
        ["workflow_version_id", "stage_id"],
    )

    op.create_check_constraint(
        "ck_cases_workflow_reference_pair",
        "cases",
        """
        (
            workflow_version_id IS NULL
            AND current_stage_id IS NULL
        )
        OR
        (
            workflow_version_id IS NOT NULL
            AND current_stage_id IS NOT NULL
        )
        """,
    )

    op.create_index(
        "ix_cases_workflow_stage",
        "cases",
        ["workflow_version_id", "current_stage_id"],
        unique=False,
    )

def _seed_legacy_workflow(connection):

    workflow_id = connection.execute(
        sa.text("""
            INSERT INTO workflows (
                workflow_key,
                workflow_name,
                created_at
            )
            VALUES (
                :key,
                :name,
                CURRENT_TIMESTAMP AT TIME ZONE 'UTC'
            )
            RETURNING workflow_id
        """),
        {
            "key": LEGACY_WORKFLOW_KEY,
            "name": LEGACY_WORKFLOW_NAME,
        },
    ).scalar_one()

    version_id = connection.execute(
        sa.text("""
            INSERT INTO workflow_versions (
                workflow_id,
                version_number,
                status,
                created_at
            )
            VALUES (
                :workflow_id,
                1,
                'draft',
                CURRENT_TIMESTAMP AT TIME ZONE 'UTC'
            )
            RETURNING workflow_version_id
        """),
        {"workflow_id": workflow_id},
    ).scalar_one()

    stage_ids = {}

    for key, name, initial, terminal in LEGACY_STAGES:

        stage_id = connection.execute(
            sa.text("""
                INSERT INTO workflow_stages (
                    workflow_version_id,
                    stage_key,
                    stage_name,
                    is_initial,
                    is_terminal
                )
                VALUES (
                    :version_id,
                    :key,
                    :name,
                    :initial,
                    :terminal
                )
                RETURNING stage_id
            """),
            {
                "version_id": version_id,
                "key": key,
                "name": name,
                "initial": initial,
                "terminal": terminal,
            },
        ).scalar_one()

        stage_ids[key] = stage_id

    for source, target in LEGACY_TRANSITIONS:

        connection.execute(
            sa.text("""
                INSERT INTO workflow_transitions (
                    workflow_version_id,
                    from_stage_id,
                    to_stage_id
                )
                VALUES (
                    :version_id,
                    :source,
                    :target
                )
            """),
            {
                "version_id": version_id,
                "source": stage_ids[source],
                "target": stage_ids[target],
            },
        )

    return version_id

def _verify_legacy_graph(connection, version_id):

    actual_stages = {
        tuple(row)
        for row in connection.execute(
            sa.text("""
                SELECT
                    stage_key,
                    stage_name,
                    is_initial,
                    is_terminal
                FROM workflow_stages
                WHERE workflow_version_id = :version_id
            """),
            {"version_id": version_id},
        )
    }

    actual_transitions = {
        tuple(row)
        for row in connection.execute(
            sa.text("""
                SELECT
                    src.stage_key,
                    dst.stage_key
                FROM workflow_transitions AS t
                JOIN workflow_stages AS src
                    ON src.stage_id = t.from_stage_id
                    AND src.workflow_version_id =
                        t.workflow_version_id
                JOIN workflow_stages AS dst
                    ON dst.stage_id = t.to_stage_id
                    AND dst.workflow_version_id =
                        t.workflow_version_id
                WHERE t.workflow_version_id = :version_id
            """),
            {"version_id": version_id},
        )
    }

    if actual_stages != set(LEGACY_STAGES):

        raise RuntimeError(
            "Unexpected legacy stage configuration"
        )

    if actual_transitions != set(LEGACY_TRANSITIONS):

        raise RuntimeError(
            "Unexpected legacy transition configuration"
        )

def _backfill_cases(connection, version_id):

    connection.execute(
        sa.text("""
            UPDATE cases AS c
            SET
                workflow_version_id = :version_id,
                current_stage_id = s.stage_id
            FROM workflow_stages AS s
            WHERE
                s.workflow_version_id = :version_id
                AND s.stage_key = c.case_stage
        """),
        {"version_id": version_id},
    )


def _verify_backfill(connection, version_id):

    invalid_count = connection.execute(
        sa.text("""
            SELECT COUNT(*)
            FROM cases AS c
            LEFT JOIN workflow_stages AS s
                ON s.stage_id = c.current_stage_id
                AND s.workflow_version_id =
                    c.workflow_version_id
            WHERE
                c.workflow_version_id
                    IS DISTINCT FROM :version_id
                OR s.stage_id IS NULL
                OR c.case_stage
                    IS DISTINCT FROM s.stage_key
        """),
        {"version_id": version_id},
    ).scalar_one()

    if invalid_count != 0:

        raise RuntimeError(
            "Legacy backfill verification failed: "
            f"{invalid_count} inconsistent case(s)"
        )

def upgrade():

    connection = _get_connection()

    _lock_migration_tables(connection)

    _validate_legacy_data(connection)

    _expand_case_schema()

    version_id = _seed_legacy_workflow(
        connection
    )

    _verify_legacy_graph(
        connection,
        version_id,
    )

    connection.execute(
        sa.text("""
            UPDATE workflow_versions
            SET status = 'published'
            WHERE workflow_version_id = :version_id
        """),
        {"version_id": version_id},
    )

    _backfill_cases(
        connection,
        version_id,
    )

    _verify_backfill(
        connection,
        version_id,
    )

def _validate_downgrade(connection):

    versions = connection.execute(
        sa.text("""
            SELECT
                w.workflow_id,
                w.workflow_name,
                v.workflow_version_id,
                v.version_number,
                v.status
            FROM workflows AS w
            JOIN workflow_versions AS v
                ON v.workflow_id = w.workflow_id
            WHERE w.workflow_key = :key
        """),
        {"key": LEGACY_WORKFLOW_KEY},
    ).mappings().all()

    if len(versions) != 1:

        raise RuntimeError(
            "Unsafe downgrade: "
            "unexpected legacy version count"
        )

    version = versions[0]

    if (
        version["version_number"] != 1
        or version["status"] != "published"
        or version["workflow_name"] != LEGACY_WORKFLOW_NAME
    ):

        raise RuntimeError(
            "Unsafe downgrade: "
            "legacy workflow has changed"
        )

    version_id = version["workflow_version_id"]

    _verify_legacy_graph(
        connection,
        version_id,
    )

    incompatible_cases = connection.execute(
        sa.text("""
            SELECT COUNT(*)
            FROM cases AS c
            LEFT JOIN workflow_stages AS s
                ON s.stage_id = c.current_stage_id
                AND s.workflow_version_id =
                    c.workflow_version_id
            WHERE
                c.workflow_version_id IS NOT NULL
                AND (
                    c.workflow_version_id != :version_id
                    OR s.stage_id IS NULL
                    OR c.case_stage
                        IS DISTINCT FROM s.stage_key
                )
        """),
        {"version_id": version_id},
    ).scalar_one()

    if incompatible_cases != 0:

        raise RuntimeError(
            "Unsafe downgrade: "
            f"{incompatible_cases} incompatible case(s)"
        )

    expected_keys = {
        stage[0]
        for stage in LEGACY_STAGES
    }

    stored_keys = set(
        connection.execute(
            sa.text("""
                SELECT DISTINCT case_stage
                FROM cases
            """)
        ).scalars()
    )

    if stored_keys - expected_keys:

        raise RuntimeError(
            "Unsafe downgrade: "
            "unsupported legacy stage values"
        )

    return (
        version["workflow_id"],
        version_id,
    )

def downgrade():

    connection = _get_connection()

    _lock_migration_tables(connection)

    workflow_id, version_id = _validate_downgrade(
        connection
    )

    op.drop_index(
        "ix_cases_workflow_stage",
        table_name="cases",
    )

    op.drop_constraint(
        "fk_cases_workflow_stage",
        "cases",
        type_="foreignkey",
    )

    op.drop_constraint(
        "ck_cases_workflow_reference_pair",
        "cases",
        type_="check",
    )

    op.drop_column(
        "cases",
        "current_stage_id",
    )

    op.drop_column(
        "cases",
        "workflow_version_id",
    )

    connection.execute(
        sa.text("""
            DELETE FROM workflow_transitions
            WHERE workflow_version_id = :version_id
        """),
        {"version_id": version_id},
    )

    connection.execute(
        sa.text("""
            DELETE FROM workflow_stages
            WHERE workflow_version_id = :version_id
        """),
        {"version_id": version_id},
    )

    connection.execute(
        sa.text("""
            DELETE FROM workflow_versions
            WHERE workflow_version_id = :version_id
        """),
        {"version_id": version_id},
    )

    connection.execute(
        sa.text("""
            DELETE FROM workflows
            WHERE workflow_id = :workflow_id
        """),
        {"workflow_id": workflow_id},
    )
