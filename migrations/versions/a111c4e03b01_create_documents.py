
"""Create the case documents table."""

from alembic import op
import sqlalchemy as sa


revision = "a111c4e03b01"
down_revision = "a108c4e02b01"
branch_labels = None
depends_on = None


def upgrade():

    op.create_table(
        "documents",

        sa.Column(
            "document_id",
            sa.Integer(),
            autoincrement=True,
            nullable=False,
        ),

        sa.Column(
            "case_id",
            sa.Integer(),
            nullable=False,
        ),

        sa.Column(
            "uploaded_by",
            sa.Integer(),
            nullable=False,
        ),

        sa.Column(
            "original_filename",
            sa.String(length=255),
            nullable=False,
        ),

        sa.Column(
            "content_type",
            sa.String(length=120),
            nullable=False,
        ),

        sa.Column(
            "size_bytes",
            sa.Integer(),
            nullable=False,
        ),

        sa.Column(
            "sha256",
            sa.String(length=64),
            nullable=False,
        ),

        sa.Column(
            "content",
            sa.LargeBinary(),
            nullable=False,
        ),

        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
        ),

        sa.PrimaryKeyConstraint("document_id"),

        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.case_id"],
        ),

        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["user.user_id"],
        ),

        sa.CheckConstraint(
            "size_bytes BETWEEN 1 AND 5242880",
            name="ck_documents_size",
        ),
    )

    op.create_index(
        "ix_documents_case_created_id",
        "documents",
        ["case_id", "created_at", "document_id"],
    )


def downgrade():

    op.drop_index(
        "ix_documents_case_created_id",
        table_name="documents",
    )

    op.drop_table("documents")
