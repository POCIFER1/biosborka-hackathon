from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.context_review import match_run
from backend.app.db import (
    DatasetRevision, Job, MarkushReview, MarkushSeriesHead, MarkushVariant,
    MatchReview, SourceFile,
)
from backend.app.domain import Problem
from backend.app.intake import digest, require_project
from backend.app.markush_types import Label, MarkushModel, Reason
from backend.app.markush_validation import STAGE, generation_run, issue, validation_key
from backend.app.parsing_types import Settings

Decision = Literal["APPROVE", "REJECT", "REQUEST_CHANGES"]


class ReviewInput(Settings):
    decision: Decision
    expected_version: int = Field(ge=0)
    validation_id: UUID
    reviewer_id: Label
    rationale: Reason


class ReviewOutput(Settings):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    project_id: UUID
    run_id: UUID
    variant_id: UUID
    variant_hash: str
    validation_id: UUID
    dataset_revision_id: UUID
    version: int
    decision: Decision
    reviewer_id: str
    rationale: str
    created_at: datetime


@dataclass(frozen=True)
class ApprovedMarkush:
    approval: ReviewOutput
    model: MarkushModel
    compound_ids: tuple[UUID, ...]


def review_history(run: Job):
    return select(MarkushReview).filter_by(project_id=run.project_id, run_id=run.id).order_by(
        MarkushReview.version.desc(),
    )


def report_for(db: Session, run: Job) -> Job:
    report = db.scalar(select(Job).filter_by(**validation_key(run)))
    if report is None or report.status != "SUCCEEDED":
        raise Problem("MARKUSH_VALIDATION_REQUIRED", "A published validation report is required",
                      409, stage=STAGE)
    return report


def input_revision(db: Session, run: Job) -> DatasetRevision:
    return db.get(DatasetRevision, UUID(run.config["dataset_revision_id"]))


def freshness_issues(db: Session, run: Job, revision: DatasetRevision) -> list[dict]:
    issues = []
    head = db.get(MarkushSeriesHead, (run.project_id, run.config["rules"]["series_name"]))
    if head is None or head.run_id != run.id:
        issues.append(issue("MARKUSH_RUN_SUPERSEDED", "Validate the active version of this series."))

    pinned = {row["match_decision_id"]: row["review_version"]
              for row in [*revision.manifest["links"], *revision.manifest["excluded_links"]]
              if row["review_version"] is not None}
    latest = {str(key): version for key, version in db.execute(
        select(MatchReview.decision_id, func.max(MatchReview.version)).where(
            MatchReview.project_id == run.project_id, MatchReview.run_id == revision.match_run_id,
        ).group_by(MatchReview.decision_id)
    )}
    if pinned != latest:
        issues.append(issue("DATASET_REVIEW_CHANGED", "Build a new revision from current matching decisions."))

    pinned_versions = select(
        SourceFile.original_name, func.max(SourceFile.version).label("version"),
    ).where(
        SourceFile.project_id == run.project_id,
        SourceFile.id.in_([UUID(item["id"]) for item in run.inputs]),
    ).group_by(SourceFile.original_name).subquery()
    newer = list(db.scalars(select(SourceFile.id).join(
        pinned_versions, SourceFile.original_name == pinned_versions.c.original_name,
    ).where(
        SourceFile.project_id == run.project_id, SourceFile.version > pinned_versions.c.version,
    ).order_by(SourceFile.id)))
    if newer:
        issues.append(issue("SOURCE_VERSION_CHANGED", "Process the newer source versions.",
                            source_file_ids=[str(key) for key in newer]))
    return issues


def review_state(db: Session, project_id: UUID, run_id: UUID) -> dict:
    run = generation_run(db, project_id, run_id)
    report = report_for(db, run)
    history = [ReviewOutput.model_validate(row) for row in db.scalars(review_history(run))]
    issues = freshness_issues(db, run, input_revision(db, run))
    current = history[0] if history else None
    return {
        **report.result, "project_id": project_id, "validation_id": report.id,
        "issues": [*report.result["issues"], *issues],
        "status": "STALE" if issues else report.result["status"],
        "review_version": current.version if current else 0,
        "active_approval_id": (
            current.id if current and current.decision == "APPROVE" and not issues else None
        ),
        "reviews": history,
    }


def variant_for(db: Session, project_id: UUID, variant_id: UUID) -> MarkushVariant:
    variant = db.scalar(select(MarkushVariant).filter_by(project_id=project_id, id=variant_id))
    if variant is None:
        raise Problem("MARKUSH_VARIANT_NOT_FOUND", "Markush variant does not exist", 404, stage=STAGE)
    return variant


def require_fresh(db: Session, run: Job, revision: DatasetRevision) -> None:
    # The project lock serializes head changes and source uploads. The match-run lock
    # serializes expert fact updates with both Markush approval and downstream consumption.
    match_run(db, run.project_id, revision.match_run_id, lock=True)
    if problems := freshness_issues(db, run, revision):
        raise Problem(problems[0]["code"], problems[0]["remediation"], 409, stage=STAGE)


def variant_report(report: Job, variant: MarkushVariant, revision: DatasetRevision) -> dict:
    checked = next((row for row in report.result["variants"]
                    if row["variant_id"] == str(variant.id)), None)
    if (checked is None or checked["variant_hash"] != digest(variant.payload)
            or report.result["dataset_revision_id"] != str(revision.id)
            or report.result["dataset_hash"] != revision.input_hash):
        raise Problem("MARKUSH_VERSION_CHANGED", "This variant version has no matching report",
                      409, stage=STAGE)
    return checked


def save_review(
    db: Session, project_id: UUID, variant_id: UUID, body: ReviewInput,
) -> ReviewOutput:
    require_project(db, project_id, lock=True)
    variant = variant_for(db, project_id, variant_id)
    run = generation_run(db, project_id, variant.run_id)
    report = report_for(db, run)
    revision = input_revision(db, run)
    require_fresh(db, run, revision)
    latest = db.scalar(review_history(run).limit(1))
    version = latest.version if latest else 0
    if body.expected_version != version or body.validation_id != report.id:
        raise Problem("STALE_MARKUSH_REVIEW", "Reload the validation report before reviewing",
                      409, stage=STAGE)
    checked = variant_report(report, variant, revision)
    if body.decision == "APPROVE" and not checked["passed"]:
        raise Problem("MARKUSH_APPROVAL_BLOCKED", "Resolve critical validation issues before approval",
                      409, stage=STAGE)
    review = MarkushReview(
        project_id=project_id, run_id=run.id, variant_id=variant.id, validation_id=report.id,
        dataset_revision_id=revision.id, variant_hash=checked["variant_hash"],
        version=version + 1, decision=body.decision, reviewer_id=body.reviewer_id,
        rationale=body.rationale,
    )
    db.add(review)
    db.flush()
    return ReviewOutput.model_validate(review)


def require_approved_markush(db: Session, project_id: UUID, approval_id: UUID) -> ApprovedMarkush:
    """Resolve an active approval within the transaction that consumes it."""
    require_project(db, project_id, lock=True)
    review = db.scalar(select(MarkushReview).filter_by(project_id=project_id, id=approval_id))
    if review is None:
        raise Problem("MARKUSH_APPROVAL_NOT_FOUND", "Markush approval does not exist", 404, stage=STAGE)
    run = generation_run(db, project_id, review.run_id)
    revision = input_revision(db, run)
    require_fresh(db, run, revision)
    latest = db.scalar(review_history(run).limit(1))
    report = report_for(db, run)
    variant = variant_for(db, project_id, review.variant_id)
    checked = variant_report(report, variant, revision)
    if (review.decision != "APPROVE" or review.id != latest.id or not checked["passed"]
            or review.validation_id != report.id or review.dataset_revision_id != revision.id
            or review.variant_hash != checked["variant_hash"]):
        raise Problem("MARKUSH_APPROVAL_INACTIVE", "Select a current approved variant",
                      409, stage=STAGE)
    return ApprovedMarkush(
        approval=ReviewOutput.model_validate(review),
        model=MarkushModel.model_validate(variant.payload["model"]),
        compound_ids=tuple(UUID(key) for key in report.result["compound_ids"]),
    )
