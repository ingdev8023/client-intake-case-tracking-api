
"""Enforce task invariants and add operational indexes."""

from alembic import op
import sqlalchemy as sa


revision = "a108c4e02b01"
down_revision = "a105c4e01b01"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column(
        "tasks",
        "created_at",
        existing_type=sa.DateTime(),
        nullable=False,
    )

    op.alter_column(
        "tasks",
        "updated_at",
        existing_type=sa.DateTime(),
        nullable=False,
    )

    op.create_check_constraint(
        "ck_tasks_priority",
        "tasks",
        "task_priority IN ('low', 'normal', 'high')",
    )

    op.create_check_constraint(
        "ck_tasks_status",
        "tasks",
        "task_status IN "
        "('pending', 'in_progress', 'completed', 'cancelled')",
    )

    op.create_index(
        "ix_tasks_case_created_id",
        "tasks",
        ["case_id", "created_at", "task_id"],
    )

    op.create_index(
        "ix_tasks_assignee_created_id",
        "tasks",
        ["assigned_to", "created_at", "task_id"],
    )


def downgrade():
    op.drop_index(
        "ix_tasks_assignee_created_id",
        table_name="tasks",
    )

    op.drop_index(
        "ix_tasks_case_created_id",
        table_name="tasks",
    )

    op.drop_constraint(
        "ck_tasks_status",
        "tasks",
        type_="check",
    )

    op.drop_constraint(
        "ck_tasks_priority",
        "tasks",
        type_="check",
    )

    op.alter_column(
        "tasks",
        "updated_at",
        existing_type=sa.DateTime(),
        nullable=True,
    )

    op.alter_column(
        "tasks",
        "created_at",
        existing_type=sa.DateTime(),
        nullable=True,
    )
