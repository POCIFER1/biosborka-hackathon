"""Store matching decisions for a specific parse revision."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_extract_run_record", "extracted_records", ["project_id", "run_id", "id"],
    )
    op.create_table(
        "match_decisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("parse_run_id", sa.Uuid(), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("target_id", sa.Uuid()),
        sa.Column("relation", sa.String(30)),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "parse_run_id", "record_id"],
            ["extracted_records.project_id", "extracted_records.run_id", "extracted_records.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "parse_run_id", "target_id"],
            ["extracted_records.project_id", "extracted_records.run_id", "extracted_records.id"],
        ),
        sa.UniqueConstraint("run_id", "record_id"),
        sa.CheckConstraint("status IN ('CONFIRMED_ALGORITHMIC', 'AMBIGUOUS', 'CONFLICT', 'MISSING')"),
        sa.CheckConstraint("(status = 'CONFIRMED_ALGORITHMIC') = (target_id IS NOT NULL)"),
    )
    op.create_index(
        "ix_match_project_run_status", "match_decisions", ["project_id", "run_id", "status"],
    )


def downgrade() -> None:
    op.drop_table("match_decisions")
    op.drop_constraint("uq_extract_run_record", "extracted_records", type_="unique")
