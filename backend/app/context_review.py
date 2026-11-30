from collections.abc import Mapping
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import func, literal_column, or_, select
from sqlalchemy.orm import Session

from backend.app.db import Evidence, ExtractedRecord, Job, MatchDecision, MatchReview, SourceFile
from backend.app.domain import Problem
from backend.app.match_structures import RDKIT_VERSION
from backend.app.matching import STAGE as MATCH_STAGE
from backend.app.matching import MatchSettings, SourceRules, to_entry
from backend.app.matching_rules import Relation, compatible_scope
from backend.app.parsing import record_output, record_query
from backend.app.parsing_types import Settings

VERSION = "context-review-v1"
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ReviewStatus = Literal["CONFIRMED_EXPERT", "REJECTED", "AMBIGUOUS"]


class Citation(Settings):
    evidence_id: UUID
    start: int = Field(ge=0)
    quote: str = Field(min_length=1, max_length=2000)


class Suggestion(Settings):
    candidate_id: UUID | None = None
    relation_type: Relation | None = None
    quoted_spans: list[Citation] = Field(default_factory=list, max_length=10)
    conflicts: list[Label] = Field(default_factory=list, max_length=10)


class SuggestionPort(Protocol):
    def suggest(self, *, context: dict, schema: dict, version: str) -> str: ...


class DisabledSuggestion:
    """Offline placeholder for a future configured provider."""

    def suggest(self, *, context: dict, schema: dict, version: str) -> str:
        return "{}"


class ReviewInput(Settings):
    expected_version: int = Field(ge=0)
    reviewer_id: Label
    rationale: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                                 max_length=4000)]
    status: ReviewStatus
    target_id: UUID | None = None
    relation_type: Relation | None = None
    citations: list[Citation] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def check_decision(self):
        if self.status == "CONFIRMED_EXPERT":
            if not (self.target_id and self.relation_type and self.citations):
                raise ValueError("Confirmation requires a target, relation and citations")
        elif self.target_id or self.relation_type:
            raise ValueError("Only a confirmation sets a target and relation")
        return self


def problem(code: str, message: str, status: int = 422) -> Problem:
    return Problem(code, message, status, stage="context_review")


def match_run(db: Session, project_id: UUID, run_id: UUID, *, lock: bool = False) -> Job:
    query = select(Job).filter_by(id=run_id, project_id=project_id, stage=MATCH_STAGE)
    job = db.scalar(query.with_for_update() if lock else query)
    if job is None:
        raise problem("MATCH_RUN_NOT_FOUND", "Match run does not exist", 404)
    if job.status != "SUCCEEDED":
        raise problem("MATCH_NOT_PUBLISHED", "Match results are unavailable", 409)
    from backend.app.discovery_lineage import require_current_matching
    require_current_matching(db, job)
    return job


def decisions(job: Job):
    return select(MatchDecision).filter_by(project_id=job.project_id, run_id=job.id)


def decision_for(db: Session, job: Job, decision_id: UUID) -> MatchDecision:
    decision = db.scalar(decisions(job).where(MatchDecision.id == decision_id))
    if decision is None or decision.status == "CONFIRMED_ALGORITHMIC":
        raise problem("REVIEW_CASE_NOT_FOUND", "Review case does not exist", 404)
    return decision


def review_output(review: MatchReview) -> dict:
    return {
        "id": review.id, "version": review.version, "status": review.status,
        "relation_type": review.relation, "target_id": review.target_id,
        "reviewer_id": review.reviewer_id, "rationale": review.rationale,
        "rule_version": review.rule_version,
        "citations": review.citations, "created_at": review.created_at,
    }


def case_output(decision: MatchDecision, review: MatchReview | None) -> dict:
    return {
        "id": decision.id, "record_id": decision.record_id, "parse_run_id": decision.parse_run_id,
        "status": review.status if review else decision.status,
        "relation_type": review.relation if review and review.target_id else decision.relation,
        "target_id": review.target_id if review else None,
        "version": review.version if review else 0, "review_id": review.id if review else None,
        "algorithmic_status": decision.status, "reasons": decision.details["reasons"],
    }


def latest_version():
    return select(func.max(MatchReview.version)).where(
        MatchReview.decision_id == MatchDecision.id,
    ).correlate(MatchDecision).scalar_subquery()


def list_cases(db: Session, job: Job, status: str | None, offset: int, limit: int) -> list[dict]:
    query = select(MatchDecision, MatchReview).outerjoin(
        MatchReview,
        (MatchReview.decision_id == MatchDecision.id) & (MatchReview.version == latest_version()),
    ).where(
        MatchDecision.project_id == job.project_id, MatchDecision.run_id == job.id,
        MatchDecision.status != "CONFIRMED_ALGORITHMIC",
    )
    if status is not None:
        query = query.where(func.coalesce(MatchReview.status, MatchDecision.status) == status)
    return [case_output(*row) for row in db.execute(
        query.order_by(MatchDecision.record_id).offset(offset).limit(limit),
    )]


def records_in(case: MatchDecision):
    return record_query().add_columns(SourceFile.original_name).join(
        SourceFile, SourceFile.id == ExtractedRecord.source_file_id,
    ).where(
        ExtractedRecord.project_id == case.project_id,
        ExtractedRecord.run_id == case.parse_run_id,
    )


def reference_ids(case: MatchDecision) -> set[UUID]:
    return {
        UUID(reference["id"])
        for candidate in case.details["candidates"]
        for key in ("source", "target", "parent_evidence")
        if (reference := candidate.get(key))
    }


def fragment(row) -> dict:
    result = record_output(row[0], row[1])
    result["original_name"] = row[2]
    return result


def history(case: MatchDecision):
    return select(MatchReview).filter_by(decision_id=case.id).order_by(MatchReview.version.desc())


def context(db: Session, job: Job, case: MatchDecision, query: str | None, limit: int) -> dict:
    scoped = records_in(case)
    rows = {row[0].id: row for row in db.execute(
        scoped.where(ExtractedRecord.id.in_(reference_ids(case) | {case.record_id})),
    )}
    source = rows.pop(case.record_id)
    identity = source[0].normalized_payload.get("identifier") or {}
    terms = {term for term in (query, identity.get("value")) if term}
    fields = source[0].normalized_payload.get("fields", {})
    terms.update(fields[key] for key in ("compound_id", "sample_id", "reference")
                 if isinstance(fields.get(key), str) and fields[key].strip())
    excerpts = []
    if terms:
        # The simple configuration preserves codes and works for mixed-language sources.
        config = literal_column("'simple'")
        vector = func.to_tsvector(config, Evidence.raw_excerpt)
        hits = or_(*(vector.op("@@")(func.plainto_tsquery(config, term))
                     for term in sorted(terms)))
        excerpts = [fragment(row) for row in db.execute(
            scoped.where(ExtractedRecord.record_type == "document_text", hits)
            .order_by(ExtractedRecord.source_file_id, ExtractedRecord.ordinal).limit(limit),
        )]
    lookup = []
    identifier = ExtractedRecord.normalized_payload["identifier"]
    exact = []
    if identity.get("namespace") and identity.get("value"):
        exact.append((identifier["namespace"].as_string() == identity["namespace"])
                     & (identifier["value"].as_string() == identity["value"]))
    if query:
        exact.append(identifier["value"].as_string() == query)
    if exact:
        lookup = [fragment(row) for row in db.execute(
            scoped.join(MatchDecision, MatchDecision.record_id == ExtractedRecord.id).where(
                MatchDecision.run_id == job.id, MatchDecision.project_id == job.project_id,
                MatchDecision.status == "CONFIRMED_ALGORITHMIC",
                MatchDecision.relation.in_(("SAME_STRUCTURE", "SAMPLE_OF", "ALIAS_OF")),
                or_(*exact),
            ).order_by(ExtractedRecord.id).limit(limit),
        )]
    reviews = list(db.scalars(history(case).limit(limit)))
    reviewed_targets = {item.target_id for item in reviews if item.target_id}
    reviewed_evidence = {UUID(c["evidence_id"]) for item in reviews for c in item.citations}
    review_records = []
    if reviewed_targets or reviewed_evidence:
        review_records = [fragment(row) for row in db.execute(scoped.where(or_(
            ExtractedRecord.id.in_(reviewed_targets), Evidence.id.in_(reviewed_evidence),
        )).order_by(ExtractedRecord.id))]
    return {
        **case_output(case, reviews[0] if reviews else None),
        "source": fragment(source), "candidates": case.details["candidates"],
        "candidate_records": [fragment(rows[key]) for key in sorted(rows)],
        "identifier_hits": lookup, "document_hits": excerpts,
        "review_records": review_records,
        "history": [review_output(review) for review in reviews], "rule_version": VERSION,
    }


def verified_citations(citations: list[Citation], excerpts: Mapping[UUID, str | None]) -> bool:
    return all(citation.quote.strip() and (excerpts.get(citation.evidence_id) or "").startswith(
        citation.quote, citation.start,
    ) for citation in citations)


def suggestion_for(port: SuggestionPort, data: dict, allowed: set[UUID]) -> Suggestion:
    if data["algorithmic_status"] == "CONFLICT":
        return Suggestion()
    excerpts = {
        UUID(item["evidence"]["id"]): item["evidence"]["raw_excerpt"]
        for item in [data["source"], *data["candidate_records"],
                     *data["identifier_hits"], *data["document_hits"]]
    }
    try:
        suggestion = Suggestion.model_validate_json(port.suggest(
            context=data, schema=Suggestion.model_json_schema(), version=VERSION,
        ))
    except (ValidationError, ValueError, TimeoutError, ConnectionError):
        return Suggestion()
    if (suggestion.candidate_id not in allowed or suggestion.relation_type is None
            or not suggestion.quoted_spans or not verified_citations(suggestion.quoted_spans, excerpts)):
        return Suggestion(conflicts=suggestion.conflicts)
    return suggestion


def _entry(row, settings: MatchSettings):
    return to_entry(row[0], row[1].locator, settings.files.get(row[2], SourceRules()))


def _registry(db: Session, job: Job, record_id: UUID, relation: Relation):
    expected = "SAMPLE_OF" if relation == "RESULT_FOR_SAMPLE" else "SAME_STRUCTURE"
    return db.scalar(decisions(job).where(
        MatchDecision.record_id == record_id, MatchDecision.relation == expected,
        MatchDecision.status == "CONFIRMED_ALGORITHMIC",
    ))


def _check_registry_collision(db, job, case, source, target_id, relation, settings):
    if source.code is None or relation not in {"SAMPLE_OF", "ALIAS_OF"}:
        return
    relations = ("SAMPLE_OF",) if relation == "SAMPLE_OF" else ("SAME_STRUCTURE", "ALIAS_OF")
    identifier = ExtractedRecord.normalized_payload["identifier"]
    query = records_in(case).add_columns(
        func.coalesce(MatchReview.target_id, MatchDecision.target_id),
    ).join(MatchDecision, MatchDecision.record_id == ExtractedRecord.id).outerjoin(
        MatchReview,
        (MatchReview.decision_id == MatchDecision.id) & (MatchReview.version == latest_version()),
    ).where(
        MatchDecision.run_id == job.id, MatchDecision.project_id == job.project_id,
        MatchDecision.id != case.id,
        func.coalesce(MatchReview.status, MatchDecision.status).in_(
            ("CONFIRMED_ALGORITHMIC", "CONFIRMED_EXPERT"),
        ),
        func.coalesce(MatchReview.relation, MatchDecision.relation).in_(relations),
        identifier["namespace"].as_string() == source.code.namespace,
        identifier["value"].as_string() == source.code.value,
    )
    for row in db.execute(query):
        competing = _entry(row, settings)
        if (row[3] != target_id and compatible_scope(source.series, competing.series)
                and (relation != "SAMPLE_OF" or compatible_scope(source.batch, competing.batch))):
            raise problem("REGISTRY_COLLISION", "Code already resolves to a different structure", 409)


def verified_target(
    db: Session, job: Job, case: MatchDecision, target_id: UUID, relation: Relation,
) -> UUID:
    if job.config["rdkit_version"] != RDKIT_VERSION:
        raise problem("REVIEW_RDKIT_VERSION_UNAVAILABLE", "Re-run matching with current RDKit", 409)
    if case.status == "CONFLICT" or any(
        item["status"] == "CONFLICT" for item in case.details["candidates"]
    ):
        raise problem("HARD_MATCH_CONFLICT", "Resolve the conflict in a new input revision", 409)
    if relation == "SAME_STRUCTURE" or (case.relation and case.relation != relation):
        raise problem("INCOMPATIBLE_RELATION", "Relation does not match the source record")
    scoped = records_in(case)
    source_row = db.execute(scoped.where(ExtractedRecord.id == case.record_id)).one()
    source_record = source_row[0]
    if source_record.record_type != "table_row" and (
        source_record.record_type, relation
    ) not in {("synthesis", "SYNTHESIS_OF"), ("synthesis_stage", "SYNTHESIS_OF"),
              ("cross_reference", "ALIAS_OF")}:
        raise problem("INCOMPATIBLE_RELATION", "Relation does not match the source record type")
    target = _registry(db, job, target_id, relation)
    if target is None or target_id == case.record_id:
        raise problem("INVALID_REVIEW_TARGET", "Select a confirmed registry entry from this run")
    if any(item["status"] == "REJECTED" and item.get("target")
           and item["target"]["id"] == str(target_id)
           for item in case.details["candidates"]):
        # Check the selected record's scope below. Different series may share one graph anchor.
        rejected = {item["source"]["id"] for item in case.details["candidates"]
                    if item["status"] == "REJECTED"}
        if str(target_id) in rejected:
            raise problem("TARGET_SCOPE_CONFLICT", "Selected target conflicts with source scope", 409)
    settings = MatchSettings.model_validate(job.config["settings"])
    source = _entry(source_row, settings)
    target_row = db.execute(scoped.where(ExtractedRecord.id == target_id)).one()
    selected = _entry(target_row, settings)
    compound = db.scalar(decisions(job).where(MatchDecision.record_id == target.target_id))
    if source_record.record_type == "table_row":
        if source.issues or "UNRESOLVED_COMPOUND_REFERENCE" in case.details["reasons"]:
            raise problem("UNVERIFIED_SOURCE", "Source constraints require a corrected revision", 409)
        if source.graph and source.graph != compound.details["exact_graph"]:
            raise problem("HARD_MATCH_CONFLICT", "Selected target has a different exact graph", 409)
        if (source.series and selected.series and source.series != selected.series
                or source.batch and selected.batch and source.batch != selected.batch):
            raise problem("TARGET_SCOPE_CONFLICT", "Selected target conflicts with source scope", 409)
        if source.reference:
            # The prior matcher must have checked an explicit compound assertion against
            # the selected candidate. A text quote alone cannot replace that check.
            if not any(
                item["status"] == "AMBIGUOUS" and item.get("target")
                and item["target"]["id"] == str(
                    target_id if relation == "RESULT_FOR_SAMPLE" else target.target_id,
                )
                and "EXACT_NAMESPACED_REFERENCE" in item["reasons"]
                for item in case.details["candidates"]
            ):
                raise problem(
                    "UNVERIFIED_COMPOUND_REFERENCE", "Explicit compound ID is unverified", 409,
                )
        _check_registry_collision(db, job, case, source, target.target_id, relation, settings)
    return target_id if relation == "RESULT_FOR_SAMPLE" else target.target_id


def suggestions(db: Session, job: Job, case: MatchDecision, data: dict, port: SuggestionPort):
    ids = reference_ids(case)
    ids.update(UUID(item["id"]) for item in data["identifier_hits"])
    proposal = suggestion_for(port, data, ids)
    if proposal.candidate_id is not None:
        try:
            verified_target(db, job, case, proposal.candidate_id, proposal.relation_type)
        except Problem:
            return Suggestion()
    return proposal


def save_review(db: Session, job: Job, case: MatchDecision, body: ReviewInput) -> MatchReview:
    previous = db.scalar(history(case).limit(1))
    current = previous.version if previous else 0
    if current != body.expected_version:
        raise problem("STALE_REVIEW_VERSION", "Reload the review case before editing", 409)
    ids = {citation.evidence_id for citation in body.citations}
    excerpts = {row[1].id: row[1].raw_excerpt for row in db.execute(
        records_in(case).where(Evidence.id.in_(ids)),
    )} if ids else {}
    if not verified_citations(body.citations, excerpts):
        raise problem("INVALID_REVIEW_CITATION", "Citation must match a span in this parse run")
    target_id = None
    if body.status == "CONFIRMED_EXPERT":
        target_id = verified_target(db, job, case, body.target_id, body.relation_type)
    review = MatchReview(
        project_id=case.project_id, run_id=case.run_id, parse_run_id=case.parse_run_id,
        decision_id=case.id, version=current + 1, status=body.status, relation=body.relation_type,
        target_id=target_id, reviewer_id=body.reviewer_id, rationale=body.rationale,
        rule_version=VERSION,
        citations=[item.model_dump(mode="json") for item in body.citations],
    )
    db.add(review)
    db.flush()
    return review
