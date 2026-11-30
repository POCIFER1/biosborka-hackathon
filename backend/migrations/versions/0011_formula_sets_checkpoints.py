"""Add explicit formula set members and resumable generation artifacts."""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("markush_reviews", sa.Column("formula_members", sa.JSON(), nullable=True))
    op.create_table(
        "draft_checkpoints",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("block_id", sa.String(200), primary_key=True),
        sa.Column("context_hash", sa.String(64), nullable=False),
        sa.Column("output_hash", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
    )


def downgrade():
    op.drop_table("draft_checkpoints")
    op.drop_column("markush_reviews", "formula_members")
