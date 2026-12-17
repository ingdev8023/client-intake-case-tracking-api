
"""Enforce note domain invariants and add history index."""

from alembic import op
import sqlalchemy as sa


revision = "a105c4e01b01"
down_revision = "d82bbba225d9"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column(
        "notes",
        "case_id",
        existing_type=sa.Integer(),
        nullable=False,
    )

    op.alter_column(
        "notes",
        "created_by",
        existing_type=sa.Integer(),
        nullable=False,
    )

    op.alter_column(
        "notes",
        "created_at",
        existing_type=sa.DateTime(),
        nullable=False,
    )

    op.create_index(
        "ix_notes_case_created_id",
        "notes",
        ["case_id", "created_at", "note_id"],
        unique=False,
    )


def downgrade():
    op.drop_index(
        "ix_notes_case_created_id",
        table_name="notes",
    )

    op.alter_column(
        "notes",
        "created_at",
        existing_type=sa.DateTime(),
        nullable=True,
    )

    op.alter_column(
        "notes",
        "created_by",
        existing_type=sa.Integer(),
        nullable=True,
    )

    op.alter_column(
        "notes",
        "case_id",
        existing_type=sa.Integer(),
        nullable=True,
    )
