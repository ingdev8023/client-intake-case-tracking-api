"""Create workflow definitions and versions."""

from alembic import op
import sqlalchemy as sa


revision = "a120c4e05a01"
down_revision = "a118c4e04b01"
branch_labels = None
depends_on = None


def upgrade():

    op.create_table(
        "workflows",
        sa.Column(
            "workflow_id",
            sa.Integer(),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column(
            "workflow_key",
            sa.String(length=80),
            nullable=False,
        ),
        sa.Column(
            "workflow_name",
            sa.String(length=120),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("workflow_id"),
        sa.UniqueConstraint(
            "workflow_key",
            name="uq_workflows_key",
        ),
    )

    op.create_table(
        "workflow_versions",
        sa.Column(
            "workflow_version_id",
            sa.Integer(),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column(
            "workflow_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "version_number",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint(
            "workflow_version_id",
        ),
        sa.ForeignKeyConstraint(
            ["workflow_id"],
            ["workflows.workflow_id"],
        ),
        sa.UniqueConstraint(
            "workflow_id",
            "version_number",
            name="uq_workflow_versions_number",
        ),
        sa.CheckConstraint(
            "version_number > 0",
            name="ck_workflow_versions_positive_number",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'retired')",
            name="ck_workflow_versions_status",
        ),
    )


def downgrade():

    op.drop_table("workflow_versions")
    op.drop_table("workflows")