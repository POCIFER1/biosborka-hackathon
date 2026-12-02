"""Persist automatic preliminary drafts without manufacturing expert approvals."""
import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "automatic_applications",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("source_ids", sa.JSON(), nullable=False),
        sa.Column("workflow", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("issue", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("project_id", "input_hash"),
    )
    op.create_index("ix_automatic_applications_project_id", "automatic_applications", ["project_id"])
    op.create_table(
        "automatic_draft_versions",
        sa.Column("application_id", sa.Uuid(), sa.ForeignKey("automatic_applications.id"), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("automatic_draft_versions")
    op.drop_index("ix_automatic_applications_project_id", "automatic_applications")
    op.drop_table("automatic_applications")
