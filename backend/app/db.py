from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON, BigInteger, CheckConstraint, Computed, Date, DateTime, ForeignKey, ForeignKeyConstraint,
    Index, Integer, String, Text, UniqueConstraint, Uuid, func,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(200))
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(30), default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SourceFile(Base):
    __tablename__ = "source_files"
    __table_args__ = (
        UniqueConstraint("project_id", "sha256"),
        UniqueConstraint("project_id", "original_name", "version"),
        UniqueConstraint("project_id", "id"),
        CheckConstraint("size > 0 AND version > 0"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    storage_key: Mapped[str] = mapped_column(String(64))
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(BigInteger)
    original_name: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer)
    parse_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Evidence(Base):
    __tablename__ = "evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "source_file_id"], ["source_files.project_id", "source_files.id"]
        ),
        UniqueConstraint("project_id", "source_file_id", "id", name="uq_evidence_scope"),
        Index("ix_evidence_project_source", "project_id", "source_file_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    source_file_id: Mapped[UUID] = mapped_column(Uuid)
    locator: Mapped[dict] = mapped_column(JSON)
    raw_excerpt: Mapped[str | None] = mapped_column(Text)
    extractor_version: Mapped[str] = mapped_column(String(50))


class Issue(Base):
    __tablename__ = "intake_issues"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    code: Mapped[str] = mapped_column(String(50))
    message: Mapped[str] = mapped_column(Text)
    original_name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("project_id", "stage", "input_hash", "config_hash", "implementation"),
        UniqueConstraint("project_id", "id", name="uq_jobs_scope"),
        CheckConstraint("attempts >= 0"),
        CheckConstraint("status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')"),
        CheckConstraint("(status = 'RUNNING') = (lease_until IS NOT NULL)"),
        Index("ix_jobs_claim", "stage", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    stage: Mapped[str] = mapped_column(String(40))
    implementation: Mapped[str] = mapped_column(String(40))
    input_hash: Mapped[str] = mapped_column(String(64))
    config_hash: Mapped[str] = mapped_column(String(64))
    config: Mapped[dict] = mapped_column(JSON)
    inputs: Mapped[list[dict]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(30), default="QUEUED")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    error: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DiscoveryReview(Base):
    __tablename__ = "discovery_reviews"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "root_run_id"], ["jobs.project_id", "jobs.id"]),
        ForeignKeyConstraint(["project_id", "base_run_id"], ["jobs.project_id", "jobs.id"]),
        ForeignKeyConstraint(["project_id", "next_run_id"], ["jobs.project_id", "jobs.id"]),
        UniqueConstraint("root_run_id", "version"),
        UniqueConstraint("next_run_id"),
        CheckConstraint("version > 0"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    root_run_id: Mapped[UUID] = mapped_column(Uuid)
    base_run_id: Mapped[UUID] = mapped_column(Uuid)
    next_run_id: Mapped[UUID] = mapped_column(Uuid)
    version: Mapped[int] = mapped_column(Integer)
    reviewer_id: Mapped[str] = mapped_column(String(200))
    rationale: Mapped[str] = mapped_column(Text)
    answers: Mapped[list[dict]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExtractedRecord(Base):
    __tablename__ = "extracted_records"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
        ForeignKeyConstraint(
            ["project_id", "source_file_id", "evidence_id"],
            ["evidence.project_id", "evidence.source_file_id", "evidence.id"],
        ),
        UniqueConstraint("run_id", "source_file_id", "ordinal"),
        UniqueConstraint("project_id", "run_id", "id", name="uq_extract_run_record"),
        CheckConstraint("ordinal > 0"),
        CheckConstraint("status IN ('EXTRACTED', 'AMBIGUOUS', 'MISSING')"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    source_file_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    evidence_id: Mapped[UUID] = mapped_column(Uuid)
    ordinal: Mapped[int] = mapped_column(Integer)
    record_type: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(30))
    issues: Mapped[list[str]] = mapped_column(JSON)
    raw_payload: Mapped[dict] = mapped_column(JSON)
    normalized_payload: Mapped[dict] = mapped_column(JSON)


class MatchDecision(Base):
    __tablename__ = "match_decisions"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
        ForeignKeyConstraint(
            ["project_id", "parse_run_id", "record_id"],
            ["extracted_records.project_id", "extracted_records.run_id", "extracted_records.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "parse_run_id", "target_id"],
            ["extracted_records.project_id", "extracted_records.run_id", "extracted_records.id"],
        ),
        UniqueConstraint("run_id", "record_id"),
        UniqueConstraint("project_id", "run_id", "parse_run_id", "id", name="uq_match_scope"),
        CheckConstraint(
            "status IN ('CONFIRMED_ALGORITHMIC', 'AMBIGUOUS', 'CONFLICT', 'MISSING')"
        ),
        CheckConstraint("(status = 'CONFIRMED_ALGORITHMIC') = (target_id IS NOT NULL)"),
        Index("ix_match_project_run_status", "project_id", "run_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    parse_run_id: Mapped[UUID] = mapped_column(Uuid)
    record_id: Mapped[UUID] = mapped_column(Uuid)
    target_id: Mapped[UUID | None] = mapped_column(Uuid)
    relation: Mapped[str | None] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(30))
    details: Mapped[dict] = mapped_column(JSON)


class MatchReview(Base):
    __tablename__ = "match_reviews"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "run_id", "parse_run_id", "decision_id"],
            ["match_decisions.project_id", "match_decisions.run_id",
             "match_decisions.parse_run_id", "match_decisions.id"],
        ),
        ForeignKeyConstraint(
            ["project_id", "parse_run_id", "target_id"],
            ["extracted_records.project_id", "extracted_records.run_id", "extracted_records.id"],
        ),
        UniqueConstraint("decision_id", "version"),
        CheckConstraint("version > 0"),
        CheckConstraint("status IN ('CONFIRMED_EXPERT', 'REJECTED', 'AMBIGUOUS')"),
        CheckConstraint("(status = 'CONFIRMED_EXPERT') = (target_id IS NOT NULL)"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    parse_run_id: Mapped[UUID] = mapped_column(Uuid)
    decision_id: Mapped[UUID] = mapped_column(Uuid)
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30))
    relation: Mapped[str | None] = mapped_column(String(30))
    target_id: Mapped[UUID | None] = mapped_column(Uuid)
    reviewer_id: Mapped[str] = mapped_column(String(200))
    rule_version: Mapped[str] = mapped_column(String(40))
    rationale: Mapped[str] = mapped_column(Text)
    citations: Mapped[list[dict]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DatasetRevision(Base):
    __tablename__ = "dataset_revisions"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "match_run_id"], ["jobs.project_id", "jobs.id"]),
        UniqueConstraint("project_id", "id", name="uq_dataset_scope"),
        UniqueConstraint("project_id", "input_hash", name="uq_dataset_input"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    match_run_id: Mapped[UUID] = mapped_column(Uuid)
    input_hash: Mapped[str] = mapped_column(String(64))
    config_hash: Mapped[str] = mapped_column(String(64))
    manifest: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChemicalAnalysis(Base):
    __tablename__ = "chemical_analyses"
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_chemical_analysis_scope"),
        ForeignKeyConstraint(["project_id", "id"], ["jobs.project_id", "jobs.id"]),
        ForeignKeyConstraint(
            ["project_id", "dataset_revision_id"], ["dataset_revisions.project_id", "dataset_revisions.id"],
        ),
        Index("ix_chemical_analyses_project", "project_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    dataset_revision_id: Mapped[UUID] = mapped_column(Uuid)
    payload: Mapped[dict] = mapped_column(JSON)


class MarkushVariant(Base):
    __tablename__ = "markush_variants"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
        ForeignKeyConstraint(
            ["project_id", "analysis_id"], ["chemical_analyses.project_id", "chemical_analyses.id"],
        ),
        UniqueConstraint("project_id", "run_id", "level", name="uq_markush_run_level"),
        UniqueConstraint("project_id", "run_id", "id", name="uq_markush_variant_scope"),
        CheckConstraint("level IN ('A', 'B', 'C')", name="ck_markush_level"),
        Index("ix_markush_project_analysis", "project_id", "analysis_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    analysis_id: Mapped[UUID] = mapped_column(Uuid)
    level: Mapped[str] = mapped_column(String(1))
    payload: Mapped[dict] = mapped_column(JSON)


class MarkushSeriesHead(Base):
    __tablename__ = "markush_series_heads"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
    )

    project_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    series_name: Mapped[str] = mapped_column(String(200), primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid)


class MarkushReview(Base):
    __tablename__ = "markush_reviews"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "run_id", "variant_id"],
            ["markush_variants.project_id", "markush_variants.run_id", "markush_variants.id"],
        ),
        ForeignKeyConstraint(["project_id", "validation_id"], ["jobs.project_id", "jobs.id"]),
        ForeignKeyConstraint(
            ["project_id", "dataset_revision_id"], ["dataset_revisions.project_id", "dataset_revisions.id"],
        ),
        UniqueConstraint("run_id", "version", name="uq_markush_review_version"),
        UniqueConstraint("project_id", "id", "dataset_revision_id", name="uq_markush_approval_scope"),
        CheckConstraint("version > 0"),
        CheckConstraint("decision IN ('APPROVE', 'REJECT', 'REQUEST_CHANGES')"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    variant_id: Mapped[UUID] = mapped_column(Uuid)
    validation_id: Mapped[UUID] = mapped_column(Uuid)
    dataset_revision_id: Mapped[UUID] = mapped_column(Uuid)
    variant_hash: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    decision: Mapped[str] = mapped_column(String(20))
    reviewer_id: Mapped[str] = mapped_column(String(200))
    rationale: Mapped[str] = mapped_column(Text)
    formula_members: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    criteria_reviews: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PatentDraft(Base):
    __tablename__ = "patent_drafts"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "id"], ["jobs.project_id", "jobs.id"]),
        ForeignKeyConstraint(
            ["project_id", "approval_id", "dataset_revision_id"],
            ["markush_reviews.project_id", "markush_reviews.id", "markush_reviews.dataset_revision_id"],
        ),
        CheckConstraint("version > 0", name="ck_patent_draft_version"),
        UniqueConstraint("project_id", "id", "version", name="uq_patent_draft_scope"),
        Index("ix_patent_drafts_project", "project_id", "id", "version"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    approval_id: Mapped[UUID] = mapped_column(Uuid)
    dataset_revision_id: Mapped[UUID] = mapped_column(Uuid)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AutomaticApplication(Base):
    __tablename__ = "automatic_applications"
    __table_args__ = (UniqueConstraint("project_id", "input_hash"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    input_hash: Mapped[str] = mapped_column(String(64))
    source_ids: Mapped[list] = mapped_column(JSON)
    workflow: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(30), default="PROCESSING")
    issue: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AutomaticDraftVersion(Base):
    __tablename__ = "automatic_draft_versions"

    application_id: Mapped[UUID] = mapped_column(ForeignKey("automatic_applications.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DraftCheckpoint(Base):
    __tablename__ = "draft_checkpoints"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "run_id"], ["jobs.project_id", "jobs.id"]),
    )
    project_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    block_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    context_hash: Mapped[str] = mapped_column(String(64))
    output_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)


class PatentAcceptance(Base):
    __tablename__ = "patent_acceptances"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "validation_id"], ["jobs.project_id", "jobs.id"]),
        ForeignKeyConstraint(
            ["project_id", "draft_id", "draft_version"],
            ["patent_drafts.project_id", "patent_drafts.id", "patent_drafts.version"],
        ),
    )

    validation_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    draft_id: Mapped[UUID] = mapped_column(Uuid)
    draft_version: Mapped[int] = mapped_column(Integer)
    docx_sha256: Mapped[str] = mapped_column(String(64))
    reviewer_id: Mapped[str] = mapped_column(String(200))
    rationale: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeCorpus(Base):
    __tablename__ = "knowledge_corpora"
    __table_args__ = (
        UniqueConstraint("project_id", "name", "version", name="uq_knowledge_corpus_version",
                         postgresql_nulls_not_distinct=True),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(200))
    sha256: Mapped[str] = mapped_column(String(64))
    embedding_version: Mapped[str | None] = mapped_column(Text)


class KnowledgeOriginal(Base):
    __tablename__ = "knowledge_originals"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    corpus_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_corpora.id"), index=True)
    source: Mapped[str] = mapped_column(Text)
    document: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(200))
    published_on: Mapped[date] = mapped_column(Date)
    jurisdiction: Mapped[str] = mapped_column(String(200))
    area: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))
    locator: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))


class KnowledgeFragment(Base):
    __tablename__ = "knowledge_fragments"
    __table_args__ = (
        UniqueConstraint("original_id", "start", name="uq_knowledge_fragment_start"),
        CheckConstraint('"start" >= 0 AND "end" > "start"', name="ck_knowledge_fragment_span"),
        Index("ix_knowledge_fragment_search", "search_vector", postgresql_using="gin"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    original_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_originals.id"))
    start: Mapped[int] = mapped_column(Integer)
    end: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(JSON(none_as_null=True))
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple'::regconfig, text)", persisted=True),
    )
