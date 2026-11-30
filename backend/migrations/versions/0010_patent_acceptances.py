"""Persist acceptance of a validated document and its exact draft version."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_patent_draft_scope", "patent_drafts",
                                ["project_id", "id", "version"])
    op.create_table(
        "patent_acceptances",
        sa.Column("validation_id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("draft_version", sa.Integer(), nullable=False),
        sa.Column("docx_sha256", sa.String(64), nullable=False),
        sa.Column("reviewer_id", sa.String(200), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(["project_id", "validation_id"], ["jobs.project_id", "jobs.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "draft_id", "draft_version"],
            ["patent_drafts.project_id", "patent_drafts.id", "patent_drafts.version"],
        ),
    )


def downgrade() -> None:
    op.drop_table("patent_acceptances")
    op.drop_constraint("uq_patent_draft_scope", "patent_drafts", type_="unique")
