"""Create transactional case stage history."""

from alembic import op
import sqlalchemy as sa


revision = "a128c4e05e01"
down_revision = "a127c4e05d01"
branch_labels = None
depends_on = None


def upgrade():

    op.execute(
        sa.text("SET LOCAL lock_timeout = '10s'")
    )

    op.create_unique_constraint(
        "uq_cases_id_workflow_version",
        "cases",
        ["case_id", "workflow_version_id"],
    )

    op.create_table(
        "case_stage_history",

        sa.Column(
            "history_id",
            sa.Integer(),
            primary_key=True,
            autoincrement=True,
        ),

        sa.Column(
            "case_id",
            sa.Integer(),
            nullable=False,
        ),

        sa.Column(
            "workflow_version_id",
            sa.Integer(),
            nullable=False,
        ),

        sa.Column(
            "from_stage_id",
            sa.Integer(),
            nullable=True,
        ),

        sa.Column(
            "to_stage_id",
            sa.Integer(),
            nullable=False,
        ),

        sa.Column(
            "changed_by",
            sa.Integer(),
            nullable=False,
        ),

        sa.Column(
            "changed_at",
            sa.DateTime(),
            nullable=False,
        ),

        sa.ForeignKeyConstraint(
            ["case_id", "workflow_version_id"],
            [
                "cases.case_id",
                "cases.workflow_version_id",
            ],
            name="fk_case_stage_history_case_version",
        ),

        sa.ForeignKeyConstraint(
            ["workflow_version_id", "from_stage_id"],
            [
                "workflow_stages.workflow_version_id",
                "workflow_stages.stage_id",
            ],
            name="fk_case_stage_history_source",
        ),

        sa.ForeignKeyConstraint(
            ["workflow_version_id", "to_stage_id"],
            [
                "workflow_stages.workflow_version_id",
                "workflow_stages.stage_id",
            ],
            name="fk_case_stage_history_target",
        ),

        sa.ForeignKeyConstraint(
            ["changed_by"],
            ["user.user_id"],
        ),

        sa.CheckConstraint(
            """
            from_stage_id IS NULL
            OR from_stage_id != to_stage_id
            """,
            name="ck_case_stage_history_no_self_loop",
        ),
    )

    op.create_index(
        "uq_case_stage_history_initialization",
        "case_stage_history",
        ["case_id"],
        unique=True,
        postgresql_where=sa.text(
            "from_stage_id IS NULL"
        ),
    )

    op.create_index(
        "ix_case_stage_history_chronological",
        "case_stage_history",
        [
            "case_id",
            "changed_at",
            "history_id",
        ],
        unique=False,
    )

def downgrade():

    if op.get_context().as_sql:

        raise RuntimeError(
            "History downgrade requires an online migration"
        )

    connection = op.get_bind()

    connection.execute(
        sa.text("SET LOCAL lock_timeout = '10s'")
    )

    connection.execute(
        sa.text("""
            LOCK TABLE cases, case_stage_history
            IN ACCESS EXCLUSIVE MODE
        """)
    )

    has_history = connection.execute(
        sa.text("""
            SELECT EXISTS (
                SELECT 1
                FROM case_stage_history
            )
        """)
    ).scalar_one()

    if has_history:

        raise RuntimeError(
            "Unsafe downgrade: "
            "case stage history contains operational records"
        )

    op.drop_index(
        "ix_case_stage_history_chronological",
        table_name="case_stage_history",
    )

    op.drop_index(
        "uq_case_stage_history_initialization",
        table_name="case_stage_history",
    )

    op.drop_table("case_stage_history")

    op.drop_constraint(
        "uq_cases_id_workflow_version",
        "cases",
        type_="unique",
    )
