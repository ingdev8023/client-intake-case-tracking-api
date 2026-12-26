
"""Add workflow stage initial and terminal markers."""

from alembic import op
import sqlalchemy as sa


revision = "a125c4e05c01"
down_revision = "a122c4e05b01"
branch_labels = None
depends_on = None


def upgrade():

    op.add_column(
        "workflow_stages",
        sa.Column(
            "is_initial",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    op.add_column(
        "workflow_stages",
        sa.Column(
            "is_terminal",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    op.create_check_constraint(
        "ck_workflow_stages_distinct_markers",
        "workflow_stages",
        "NOT (is_initial AND is_terminal)",
    )


def downgrade():

    op.drop_constraint(
        "ck_workflow_stages_distinct_markers",
        "workflow_stages",
        type_="check",
    )

    op.drop_column(
        "workflow_stages",
        "is_terminal",
    )

    op.drop_column(
        "workflow_stages",
        "is_initial",
    )
