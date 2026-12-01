"""Persist extraction records and scoped evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_jobs_scope", "jobs", ["project_id", "id"])
    op.create_unique_constraint(
        "uq_evidence_scope", "evidence", ["project_id", "source_file_id", "id"],
    )
    op.create_table(
        "extracted_records",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("source_file_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("record_type", sa.String(40), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("issues", sa.JSON(), nullable=False),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.Column("normalized_payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "source_file_id", "evidence_id"],
            ["evidence.project_id", "evidence.source_file_id", "evidence.id"],
        ),
        sa.UniqueConstraint("run_id", "source_file_id", "ordinal"),
        sa.CheckConstraint("ordinal > 0"),
        sa.CheckConstraint("status IN ('EXTRACTED', 'AMBIGUOUS', 'MISSING')"),
    )


def downgrade() -> None:
    op.drop_table("extracted_records")
    op.drop_constraint("uq_evidence_scope", "evidence", type_="unique")
    op.drop_constraint("uq_jobs_scope", "jobs", type_="unique")

