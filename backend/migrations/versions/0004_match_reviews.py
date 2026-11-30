"""Store append-only expert reviews of matching decisions."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_match_scope", "match_decisions", ["project_id", "run_id", "parse_run_id", "id"],
    )
    op.create_table(
        "match_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("parse_run_id", sa.Uuid(), nullable=False),
        sa.Column("decision_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("relation", sa.String(30)),
        sa.Column("target_id", sa.Uuid()),
        sa.Column("reviewer_id", sa.String(200), nullable=False),
        sa.Column("rule_version", sa.String(40), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("citations", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id", "parse_run_id", "decision_id"],
            ["match_decisions.project_id", "match_decisions.run_id",
             "match_decisions.parse_run_id", "match_decisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "parse_run_id", "target_id"],
            ["extracted_records.project_id", "extracted_records.run_id", "extracted_records.id"],
        ),
        sa.UniqueConstraint("decision_id", "version"),
        sa.CheckConstraint("version > 0"),
        sa.CheckConstraint("status IN ('CONFIRMED_EXPERT', 'REJECTED', 'AMBIGUOUS')"),
        sa.CheckConstraint("(status = 'CONFIRMED_EXPERT') = (target_id IS NOT NULL)"),
    )


def downgrade() -> None:
    op.drop_table("match_reviews")
    op.drop_constraint("uq_match_scope", "match_decisions", type_="unique")
