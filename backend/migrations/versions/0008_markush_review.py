"""Track active Markush series versions and keep append-only expert decisions."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_markush_variant_scope", "markush_variants", ["project_id", "run_id", "id"],
    )
    op.create_table(
        "markush_series_heads",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("series_name", sa.String(200), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
    )
    op.execute("""
        INSERT INTO markush_series_heads (project_id, series_name, run_id)
        SELECT DISTINCT ON (project_id, config->'rules'->>'series_name')
            project_id, config->'rules'->>'series_name', id
        FROM jobs
        WHERE stage = 'markush' AND config->'rules'->>'series_name' IS NOT NULL
        ORDER BY project_id, config->'rules'->>'series_name', created_at DESC, id DESC
    """)
    op.create_table(
        "markush_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("variant_id", sa.Uuid(), nullable=False),
        sa.Column("validation_id", sa.Uuid(), nullable=False),
        sa.Column("dataset_revision_id", sa.Uuid(), nullable=False),
        sa.Column("variant_hash", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("reviewer_id", sa.String(200), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id", "variant_id"],
            ["markush_variants.project_id", "markush_variants.run_id", "markush_variants.id"],
        ),
        sa.ForeignKeyConstraint(["project_id", "validation_id"], ["jobs.project_id", "jobs.id"]),
        sa.ForeignKeyConstraint(
            ["project_id", "dataset_revision_id"], ["dataset_revisions.project_id", "dataset_revisions.id"],
        ),
        sa.UniqueConstraint("run_id", "version", name="uq_markush_review_version"),
        sa.CheckConstraint("version > 0"),
        sa.CheckConstraint("decision IN ('APPROVE', 'REJECT', 'REQUEST_CHANGES')"),
    )


def downgrade() -> None:
    op.drop_table("markush_reviews")
    op.drop_table("markush_series_heads")
    op.drop_constraint("uq_markush_variant_scope", "markush_variants", type_="unique")
