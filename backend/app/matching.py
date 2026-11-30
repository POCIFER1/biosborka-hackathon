from collections import Counter
from time import monotonic
from uuid import UUID

from pydantic import Field, ValidationError
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from backend.app.db import Evidence, ExtractedRecord, Job, MatchDecision, SourceFile
from backend.app.domain import Problem
from backend.app.intake import digest, require_project
from backend.app.match_structures import RDKIT_VERSION, exact_graph
from backend.app.matching_rules import Code, Decision, Entry, RecordRef, Role, match
from backend.app.parsing import require_parse_run
from backend.app.parsing_types import Settings
from backend.app.worker import Worker

STAGE = "match"
IMPLEMENTATION = "match-v2"


class SourceRules(Settings):
    role: Role | None = None
    sheets: dict[str, Role] = Field(default_factory=dict)
    tables: dict[int, Role] = Field(default_factory=dict)
    compound_namespace: str | None = None
    sdf_series_property: str | None = None


class MatchSettings(Settings):
    files: dict[str, SourceRules] = Field(default_factory=dict)


def enqueue_match(db: Session, parse_id: UUID, config: MatchSettings | None) -> Job:
    parsed = require_parse_run(db, parse_id)
    project = require_project(db, parsed.project_id, lock=True)
    if parsed.status != "SUCCEEDED":
        raise Problem("PARSE_NOT_PUBLISHED", "Parse must succeed before matching", 409, stage=STAGE)
    try:
        settings = config if config is not None else MatchSettings.model_validate(
            project.config.get("matching", {}),
        )
    except ValidationError:
        raise Problem("INVALID_MATCH_CONFIG", "Invalid matching settings", stage=STAGE) from None
    payload = {"parse_run_id": str(parse_id), "settings": settings.model_dump(mode="json"),
               "rdkit_version": RDKIT_VERSION}
    automatic = parsed.config.get("automatic") or {}
    if automatic.get("discovery_run_id"):
        from backend.app.discovery_lineage import current_interpretation
        discovery_id = UUID(automatic["discovery_run_id"])
        if not current_interpretation(db, discovery_id):
            raise Problem("INTERPRETATION_SUPERSEDED", "Use the latest interpretation plan", 409, stage=STAGE)
        discovery = db.get(Job, discovery_id)
        payload["interpretation"] = {"discovery_run_id": str(discovery_id),
                                     **discovery.result.get("revision", {})}
    key = dict(project_id=parsed.project_id, stage=STAGE, implementation=IMPLEMENTATION,
               input_hash=digest({"parse_run_id": str(parse_id), "input_hash": parsed.input_hash}),
               config_hash=digest(payload))
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        job = Job(**key, inputs=parsed.inputs, config=payload)
        db.add(job)
        db.flush()
    return job


def text(value: object) -> str | None:
    # Tables may contain integer identifiers. Booleans and floating point cells
    # are unsafe as secondary identifiers because formatting may alter their meaning.
    if isinstance(value, str) or type(value) is int:
        return str(value).strip() or None
    return None


def to_entry(record: ExtractedRecord, locator: dict, rules: SourceRules) -> Entry | None:
    payload = record.normalized_payload
    ref = RecordRef(record.id, record.evidence_id)
    identity = payload.get("identifier") or {}
    namespace, value = text(identity.get("namespace")), text(identity.get("value"))
    code = Code(namespace, value) if namespace and value else None
    if record.record_type == "structure":
        properties = record.raw_payload.get("properties", {})
        series = text(properties.get(rules.sdf_series_property))
        graph = exact_graph(mol_block=record.raw_payload.get("mol_block"),
                            smiles=payload.get("canonical_isomeric_smiles"))
        return Entry(ref, code=code, structure=True, graph=graph, series=series)
    if record.record_type in {"diagnostic", "document_text", "document_image", "document_analysis"}:
        return None
    if record.record_type in {"assay", "characterization"} and record.raw_payload.get("candidate_origin"):
        return None
    if record.record_type == "synthesis_stage":
        return Entry(ref, code=code, role="synthesis", issues=tuple(record.issues))
    if record.record_type not in {"table_row", "sample"}:
        return Entry(ref, issues=("TEXT_RELATION_REQUIRES_REVIEW",))

    role = ("sample" if record.record_type == "sample" else rules.tables.get(
        locator.get("table"), rules.sheets.get(locator.get("sheet"), rules.role)))
    fields = payload.get("fields", {})
    compound_code_value = fields.get("compound_id")
    # Secondary IDs must come from text cells to preserve significant leading zeros.
    compound_id = text(compound_code_value) if isinstance(compound_code_value, str) else None
    compound_ns = text(rules.compound_namespace)
    reference = Code(compound_ns, compound_id) if compound_ns and compound_id else None
    issues = tuple(record.issues)
    if compound_code_value not in (None, "") and reference is None:
        issues += ("INVALID_COMPOUND_REFERENCE",)
    smiles = text(fields.get("smiles"))
    graph = exact_graph(smiles=smiles) if smiles else None
    if fields.get("smiles") not in (None, "") and graph is None:
        issues += ("INVALID_EXPLICIT_SMILES",)
    for field in ("series", "batch"):
        if fields.get(field) not in (None, "") and text(fields[field]) is None:
            issues += ("INVALID_SCOPE",)
    return Entry(ref, code=code, reference=reference, role=role, graph=graph,
                 series=text(fields.get("series")), batch=text(fields.get("batch")), issues=issues)


def decision_details(decision: Decision) -> dict:
    def reference(ref: RecordRef | None):
        return {"id": str(ref.id), "evidence_id": str(ref.evidence_id)} if ref else None

    return {
        "record": reference(decision.record),
        "target": reference(decision.target),
        "reasons": list(decision.reasons),
        "exact_graph": decision.graph,
        "candidates": [
            {"source": reference(candidate.source), "target": reference(candidate.target),
             "status": candidate.status, "reasons": list(candidate.reasons),
             "parent_evidence": reference(candidate.parent_evidence)}
            for candidate in decision.candidates
        ],
    }


class MatchWorker(Worker):
    stage = STAGE
    implementation = IMPLEMENTATION

    def run_once(self) -> bool:
        attempt = self.claim()
        if attempt is None:
            return False
        if attempt.config["rdkit_version"] != RDKIT_VERSION:
            self.finish(attempt, None, Problem(
                "MATCH_RDKIT_VERSION_UNAVAILABLE", "Requested RDKit version is unavailable",
                503, stage=STAGE,
            ))
            return True
        parse_id = UUID(attempt.config["parse_run_id"])
        settings = MatchSettings.model_validate(attempt.config["settings"])
        entries = []
        renew_at = monotonic() + self.lease.total_seconds() / 4
        query = select(ExtractedRecord, Evidence.locator, SourceFile.original_name).join(
            Evidence, Evidence.id == ExtractedRecord.evidence_id,
        ).join(SourceFile, SourceFile.id == ExtractedRecord.source_file_id).where(
            ExtractedRecord.project_id == attempt.project_id,
            ExtractedRecord.run_id == parse_id,
            ExtractedRecord.record_type.not_in(("diagnostic", "document_text", "document_image")),
        ).order_by(SourceFile.original_name, SourceFile.version, ExtractedRecord.ordinal)
        defaults = SourceRules()
        try:
            with self.sessions() as db:
                for record, locator, name in db.execute(query.execution_options(yield_per=500)):
                    entry = to_entry(record, locator, settings.files.get(name, defaults))
                    if entry is not None:
                        entries.append(entry)
                    if monotonic() >= renew_at:
                        if not self.renew(attempt):
                            return True
                        renew_at = monotonic() + self.lease.total_seconds() / 4

            rows = []
            counts = Counter()
            for decision in match(entries):
                counts[decision.status] += 1
                rows.append(dict(
                    project_id=attempt.project_id, run_id=attempt.job_id, parse_run_id=parse_id,
                    record_id=decision.record.id, target_id=decision.target.id if decision.target else None,
                    relation=decision.relation, status=decision.status,
                    details=decision_details(decision),
                ))
                if monotonic() >= renew_at:
                    if not self.renew(attempt):
                        return True
                    renew_at = monotonic() + self.lease.total_seconds() / 4
        except Exception:
            self.finish(attempt, None, Problem(
                "MATCHING_FAILURE", "Matching failed", 503, stage=STAGE,
            ))
            return True

        def publish(db):
            if rows:
                db.execute(insert(MatchDecision), rows)

        if self.renew(attempt):
            self.finish(attempt, {"parse_run_id": str(parse_id), "counts": dict(counts)},
                        publish=publish)
        return True
