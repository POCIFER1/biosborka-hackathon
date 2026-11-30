"""Persist draft Markush variants and scope them to their analysis and run."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_chemical_analysis_scope", "chemical_analyses", ["project_id", "id"],
    )
    op.create_table(
        "markush_variants",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("level", sa.String(1), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "analysis_id"], ["chemical_analyses.project_id", "chemical_analyses.id"],
        ),
        sa.UniqueConstraint("project_id", "run_id", "level", name="uq_markush_run_level"),
        sa.CheckConstraint("level IN ('A', 'B', 'C')", name="ck_markush_level"),
    )
    op.create_index("ix_markush_project_analysis", "markush_variants", ["project_id", "analysis_id"])


def downgrade() -> None:
    op.drop_table("markush_variants")
    op.drop_constraint("uq_chemical_analysis_scope", "chemical_analyses", type_="unique")
