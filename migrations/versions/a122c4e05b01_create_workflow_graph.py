
"""Create versioned workflow stages and transitions."""

from alembic import op
import sqlalchemy as sa


revision = "a122c4e05b01"
down_revision = "a120c4e05a01"
branch_labels = None
depends_on = None


def upgrade():

    op.create_table(
        "workflow_stages",
        sa.Column(
            "stage_id",
            sa.Integer(),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column(
            "workflow_version_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.Column(
            "stage_key",
            sa.String(length=80),
            nullable=False,
        ),
        sa.Column(
            "stage_name",
            sa.String(length=120),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("stage_id"),
        sa.ForeignKeyConstraint(
            ["workflow_version_id"],
            ["workflow_versions.workflow_version_id"],
        ),
        sa.UniqueConstraint(
            "workflow_version_id",
            "stage_key",
            name="uq_workflow_stages_key",
        ),
        sa.UniqueConstraint(
            "workflow_version_id",
            "stage_id",
            name="uq_workflow_stages_version_stage",
        ),
    )

    op.create_table(
        "workflow_transitions",
        sa.Column(
            "transition_id",
            sa.Integer(),
            autoincrement=True,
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
            nullable=False,
        ),
        sa.Column(
            "to_stage_id",
            sa.Integer(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("transition_id"),
        sa.ForeignKeyConstraint(
            ["workflow_version_id"],
            ["workflow_versions.workflow_version_id"],
        ),
        sa.ForeignKeyConstraint(
            ["workflow_version_id", "from_stage_id"],
            [
                "workflow_stages.workflow_version_id",
                "workflow_stages.stage_id",
            ],
            name="fk_workflow_transitions_source",
        ),
        sa.ForeignKeyConstraint(
            ["workflow_version_id", "to_stage_id"],
            [
                "workflow_stages.workflow_version_id",
                "workflow_stages.stage_id",
            ],
            name="fk_workflow_transitions_target",
        ),
        sa.UniqueConstraint(
            "workflow_version_id",
            "from_stage_id",
            "to_stage_id",
            name="uq_workflow_transitions_edge",
        ),
        sa.CheckConstraint(
            "from_stage_id != to_stage_id",
            name="ck_workflow_transitions_no_self_loop",
        ),
    )


def downgrade():

    op.drop_table("workflow_transitions")
    op.drop_table("workflow_stages")
