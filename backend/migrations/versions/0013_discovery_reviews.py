"""Add immutable interpretation answers without changing legacy scientific facts."""
import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "discovery_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("root_run_id", sa.Uuid(), nullable=False),
        sa.Column("base_run_id", sa.Uuid(), nullable=False),
        sa.Column("next_run_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("reviewer_id", sa.String(200), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("answers", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "root_run_id"], ["jobs.project_id", "jobs.id"]),
        sa.ForeignKeyConstraint(["project_id", "base_run_id"], ["jobs.project_id", "jobs.id"]),
        sa.ForeignKeyConstraint(["project_id", "next_run_id"], ["jobs.project_id", "jobs.id"]),
        sa.UniqueConstraint("root_run_id", "version"),
        sa.UniqueConstraint("next_run_id"),
        sa.CheckConstraint("version > 0"),
    )


def downgrade():
    op.drop_table("discovery_reviews")
