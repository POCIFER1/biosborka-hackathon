"""Freeze reviewed inputs and persist chemical analysis per worker run."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dataset_revisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("match_run_id", sa.Uuid(), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(["project_id", "match_run_id"], ["jobs.project_id", "jobs.id"]),
        sa.UniqueConstraint("project_id", "id", name="uq_dataset_scope"),
        sa.UniqueConstraint("project_id", "input_hash", name="uq_dataset_input"),
    )
    op.create_table(
        "chemical_analyses",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("dataset_revision_id", sa.Uuid(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "id"], ["jobs.project_id", "jobs.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "dataset_revision_id"], ["dataset_revisions.project_id", "dataset_revisions.id"],
        ),
    )
    op.create_index("ix_chemical_analyses_project", "chemical_analyses", ["project_id", "id"])


def downgrade() -> None:
    op.drop_table("chemical_analyses")
    op.drop_table("dataset_revisions")
