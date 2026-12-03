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
from backend.app.markush_hierarchy import compare_formulas
from backend.app.markush_validation import STAGE, generation_run, issue, validation_key
from backend.app.parsing_types import Settings
from backend.app.patent_review_types import FormulaCriteriaReview

Decision = Literal["APPROVE", "REJECT", "REQUEST_CHANGES"]


class ReviewInput(Settings):
    decision: Decision
    expected_version: int = Field(ge=0)
    validation_id: UUID
    reviewer_id: Label
    rationale: Reason
    additional_variant_ids: list[UUID] = Field(default_factory=list, max_length=20)
    formula_uses: dict[UUID, list[Literal["DESCRIPTION", "CLAIMS"]]] = Field(default_factory=dict)
    formula_rationales: dict[UUID, Reason] = Field(default_factory=dict)
    formula_criteria: dict[UUID, FormulaCriteriaReview] = Field(default_factory=dict)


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
    formula_members: list[dict] | None = None
    criteria_reviews: dict | None = None


class ApprovalSetInput(Settings):
    variant_ids: list[UUID] = Field(min_length=1, max_length=20)
    expected_version: int = Field(ge=0)
    validation_id: UUID
    reviewer_id: Label
    rationale: Reason
    formula_uses: dict[UUID, list[Literal["DESCRIPTION", "CLAIMS"]]] = Field(default_factory=dict)
    formula_rationales: dict[UUID, Reason] = Field(default_factory=dict)
    formula_criteria: dict[UUID, FormulaCriteriaReview] = Field(default_factory=dict)


@dataclass(frozen=True)
class ApprovedMarkush:
    approval: ReviewOutput
    model: MarkushModel
    compound_ids: tuple[UUID, ...]
    members: tuple[dict, ...] = ()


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
    from backend.app.discovery_lineage import matching_interpretation_current
    matched = db.get(Job, revision.match_run_id)
    if not matching_interpretation_current(db, matched):
        issues.append(issue("INTERPRETATION_SUPERSEDED", "Rebuild from current interpretation answers."))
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
    from backend.app.markush_risk import prioritize_validation
    run = generation_run(db, project_id, run_id)
    report = report_for(db, run)
    history = [ReviewOutput.model_validate(row) for row in db.scalars(review_history(run))]
    issues = freshness_issues(db, run, input_revision(db, run))
    current = history[0] if history else None
    return prioritize_validation({
        **report.result, "project_id": project_id, "validation_id": report.id,
        "issues": [*report.result["issues"], *issues],
        "status": "STALE" if issues else report.result["status"],
        "review_version": current.version if current else 0,
        "active_approval_id": (
            current.id if current and current.decision == "APPROVE" and not issues else None
        ),
        "reviews": history,
    })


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
    if (variant.id in body.additional_variant_ids
            or len(set(body.additional_variant_ids)) != len(body.additional_variant_ids)):
        raise Problem("INVALID_FORMULA_SET", "Select distinct formulas for review", 422, stage=STAGE)
    additional = [variant_for(db, project_id, key) for key in body.additional_variant_ids]
    if any(item.run_id != run.id for item in additional):
        raise Problem("FORMULA_SET_RUN_MISMATCH", "Select formulas from the same family", 422,
                      stage=STAGE)
    selected_ids = {variant.id, *body.additional_variant_ids}
    if set(body.formula_criteria) - selected_ids:
        raise Problem("INVALID_CRITERIA_SCOPE", "Findings must refer to selected formulas",
                      422, stage=STAGE)
    for key, review in body.formula_criteria.items():
        for finding in review.findings:
            if set(map(str, finding.evidence_ids)) - report.result["evidence"].keys():
                raise Problem("INVALID_CRITERIA_EVIDENCE", "Use evidence in the pinned revision",
                              422, stage=STAGE)
        if (body.decision == "APPROVE"
                and "CLAIMS" in body.formula_uses.get(key, ["DESCRIPTION", "CLAIMS"])
                and not review.supports_claims()):
            raise Problem("CLAIM_SUPPORT_UNRESOLVED", "Resolve support or permit Description only",
                          409, stage=STAGE)
    if body.decision != "APPROVE" and (body.formula_uses or body.formula_rationales):
        raise Problem("INVALID_FORMULA_SET", "Permissions require formula approval", 422, stage=STAGE)
    members = None
    if body.decision == "APPROVE" and (
            body.additional_variant_ids or body.formula_uses or body.formula_rationales):
        selected = [variant, *additional]
        selected_ids = {item.id for item in selected}
        if (set(body.formula_uses) - selected_ids or set(body.formula_rationales) - selected_ids):
            raise Problem("INVALID_FORMULA_SET", "Permissions must refer to selected formulas", 422, stage=STAGE)
        members = []
        for item in selected:
            validated = variant_report(report, item, revision)
            if not validated["passed"]:
                raise Problem("MARKUSH_APPROVAL_BLOCKED", "Resolve formula validation issues", 409, stage=STAGE)
            uses = body.formula_uses.get(item.id, ["DESCRIPTION", "CLAIMS"])
            if "DESCRIPTION" not in uses or len(set(uses)) != len(uses):
                raise Problem("INVALID_FORMULA_USES", "Every formula must be disclosed in Description",
                              422, stage=STAGE)
            members.append({"variant_id": str(item.id), "variant_hash": validated["variant_hash"],
                            "model": item.payload["model"], "uses": uses,
                            "rationale": body.formula_rationales.get(item.id, body.rationale)})
        if not any("CLAIMS" in member["uses"] for member in members):
            raise Problem("NO_CLAIM_FORMULA", "Approve at least one formula for Claims", 422, stage=STAGE)
        for index, child in enumerate(members):
            for parent in members[index + 1:]:
                relation = compare_formulas(MarkushModel.model_validate(child["model"]),
                                            MarkushModel.model_validate(parent["model"]))
                if relation["relation"] in {"UNKNOWN", "EQUIVALENT"}:
                    raise Problem("FORMULA_SET_RELATION_UNPROVEN", "Resolve unknown or equivalent formulas",
                                  409, stage=STAGE)
    review = MarkushReview(
        project_id=project_id, run_id=run.id, variant_id=variant.id, validation_id=report.id,
        dataset_revision_id=revision.id, variant_hash=checked["variant_hash"],
        version=version + 1, decision=body.decision, reviewer_id=body.reviewer_id,
        rationale=body.rationale,
        formula_members=members,
        criteria_reviews={str(key): value.model_dump(mode="json")
                          for key, value in body.formula_criteria.items()} or None,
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
    for member in review.formula_members or []:
        item = variant_for(db, project_id, UUID(member["variant_id"]))
        validated = variant_report(report, item, revision)
        if (item.run_id != run.id or not validated["passed"]
                or member["variant_hash"] != validated["variant_hash"]
                or member["model"] != item.payload["model"]):
            raise Problem("FORMULA_SET_STALE", "Revalidate and approve the formula set", 409, stage=STAGE)
    return ApprovedMarkush(
        approval=ReviewOutput.model_validate(review),
        model=MarkushModel.model_validate(variant.payload["model"]),
        compound_ids=tuple(UUID(key) for key in report.result["compound_ids"]),
        members=tuple(review.formula_members or []),
    )
