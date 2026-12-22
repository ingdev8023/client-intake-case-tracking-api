
"""Create persistent in-app notifications."""

from alembic import op
import sqlalchemy as sa


revision = "a118c4e04b01"
down_revision = "a111c4e03b01"
branch_labels = None
depends_on = None


def upgrade():

    op.create_table(
        "notifications",

        sa.Column(
            "notification_id",
            sa.Integer(),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column(
            "recipient_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "actor_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "case_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "task_id",
            sa.Integer(),
            nullable=True,
        ),
        sa.Column(
            "event_type",
            sa.String(length=50),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
        ),
        sa.Column(
            "read_at",
            sa.DateTime(),
            nullable=True,
        ),

        sa.PrimaryKeyConstraint(
            "notification_id",
        ),

        sa.ForeignKeyConstraint(
            ["recipient_id"],
            ["user.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["user.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.case_id"],
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.task_id"],
        ),

        sa.CheckConstraint(
            """
            (event_type = 'case_assigned'
                AND task_id IS NULL)
            OR
            (event_type IN (
                'task_assigned',
                'task_reassigned'
            ) AND task_id IS NOT NULL)
            """,
            name="ck_notifications_event_reference",
        ),
    )

    op.create_index(
        "ix_notifications_recipient_created_id",
        "notifications",
        [
            "recipient_id",
            "created_at",
            "notification_id",
        ],
        unique=False,
    )

    op.create_index(
        "ix_notifications_recipient_read",
        "notifications",
        ["recipient_id", "read_at"],
        unique=False,
    )


def downgrade():

    op.drop_index(
        "ix_notifications_recipient_read",
        table_name="notifications",
    )

    op.drop_index(
        "ix_notifications_recipient_created_id",
        table_name="notifications",
    )

    op.drop_table("notifications")
