"""Persist versioned patent drafts tied to their approved scientific revision."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_markush_approval_scope", "markush_reviews", ["project_id", "id", "dataset_revision_id"],
    )
    op.create_table(
        "patent_drafts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=False),
        sa.Column("dataset_revision_id", sa.Uuid(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(["project_id", "id"], ["jobs.project_id", "jobs.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "approval_id", "dataset_revision_id"],
            ["markush_reviews.project_id", "markush_reviews.id", "markush_reviews.dataset_revision_id"],
        ),
        sa.CheckConstraint("version > 0", name="ck_patent_draft_version"),
    )
    op.create_index("ix_patent_drafts_project", "patent_drafts", ["project_id", "id", "version"])


def downgrade() -> None:
    op.drop_table("patent_drafts")
    op.drop_constraint("uq_markush_approval_scope", "markush_reviews", type_="unique")
