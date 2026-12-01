"""Add a dedicated immutable external knowledge corpus and text index."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import TSVECTOR

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_corpora",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id")),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("version", sa.String(200), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("embedding_version", sa.Text()),
        sa.UniqueConstraint(
            "project_id", "name", "version", name="uq_knowledge_corpus_version",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_table(
        "knowledge_originals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("corpus_id", sa.Uuid(), sa.ForeignKey("knowledge_corpora.id"), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("document", sa.String(200), nullable=False),
        sa.Column("version", sa.String(200), nullable=False),
        sa.Column("published_on", sa.Date(), nullable=False),
        sa.Column("jurisdiction", sa.String(200), nullable=False),
        sa.Column("area", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("locator", sa.String(200), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
    )
    op.create_index("ix_knowledge_originals_corpus_id", "knowledge_originals", ["corpus_id"])
    op.create_table(
        "knowledge_fragments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("original_id", sa.Uuid(), sa.ForeignKey("knowledge_originals.id"), nullable=False),
        sa.Column("start", sa.Integer(), nullable=False),
        sa.Column("end", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", sa.JSON(none_as_null=True)),
        sa.Column("search_vector", TSVECTOR(),
                  sa.Computed("to_tsvector('simple'::regconfig, text)", persisted=True),
                  nullable=False),
        sa.UniqueConstraint("original_id", "start", name="uq_knowledge_fragment_start"),
        sa.CheckConstraint('"start" >= 0 AND "end" > "start"', name="ck_knowledge_fragment_span"),
    )
    op.create_index("ix_knowledge_fragment_search", "knowledge_fragments", ["search_vector"],
                    postgresql_using="gin")


def downgrade() -> None:
    op.drop_table("knowledge_fragments")
    op.drop_table("knowledge_originals")
    op.drop_table("knowledge_corpora")
