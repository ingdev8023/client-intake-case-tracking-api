
"""Create workflow configuration audit log."""

from alembic import op
import sqlalchemy as sa


revision = "a131c4e05f01"
down_revision = "a128c4e05e01"
branch_labels = None
depends_on = None


def upgrade():

    op.execute(
        sa.text("SET LOCAL lock_timeout = '10s'")
    )

    op.create_table(
        "workflow_audit_log",

        sa.Column(
            "log_id",
            sa.Integer(),
            primary_key=True,
            autoincrement=True,
        ),

        sa.Column(
            "workflow_id",
            sa.Integer(),
            nullable=True,
        ),

        sa.Column(
            "workflow_version_id",
            sa.Integer(),
            nullable=True,
        ),

        sa.Column(
            "user_id",
            sa.Integer(),
            nullable=False,
        ),

        sa.Column(
            "action",
            sa.String(120),
            nullable=False,
        ),

        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
        ),

        sa.ForeignKeyConstraint(
            ["workflow_id"],
            ["workflows.workflow_id"],
        ),

        sa.ForeignKeyConstraint(
            ["workflow_version_id"],
            ["workflow_versions.workflow_version_id"],
        ),

        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.user_id"],
        ),

        sa.CheckConstraint(
            """
            (
                workflow_id IS NOT NULL
                AND workflow_version_id IS NULL
            )
            OR
            (
                workflow_id IS NULL
                AND workflow_version_id IS NOT NULL
            )
            """,
            name="ck_workflow_audit_target",
        ),
    )


def downgrade():

    if op.get_context().as_sql:

        raise RuntimeError(
            "Workflow audit downgrade requires "
            "an online migration"
        )

    connection = op.get_bind()

    connection.execute(
        sa.text("SET LOCAL lock_timeout = '10s'")
    )

    connection.execute(
        sa.text("""
            LOCK TABLE workflow_audit_log
            IN ACCESS EXCLUSIVE MODE
        """)
    )

    has_audit_records = connection.execute(
        sa.text("""
            SELECT EXISTS (
                SELECT 1
                FROM workflow_audit_log
            )
        """)
    ).scalar_one()

    if has_audit_records:

        raise RuntimeError(
            "Unsafe downgrade: workflow audit log "
            "contains administrative records"
        )

    op.drop_table("workflow_audit_log")
