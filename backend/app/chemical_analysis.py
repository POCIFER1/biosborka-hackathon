import logging
from collections import defaultdict
from time import monotonic
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.chemical_types import AnalysisSettings, ChemistryPort, Structure
from backend.app.context_review import latest_version, match_run
from backend.app.db import (
    ChemicalAnalysis, DatasetRevision, ExtractedRecord, Job, MatchDecision, MatchReview,
)
from backend.app.domain import Problem, StoragePort
from backend.app.intake import digest, require_project
from backend.app.rdkit_analysis import RDKitEngine
from backend.app.sar import assay_context, sar_for_series
from backend.app.worker import Worker

STAGE = "chemical_analysis"
IMPLEMENTATION = "chemistry-v9"
CONFIRMED = {"CONFIRMED_ALGORITHMIC", "CONFIRMED_EXPERT"}
logger = logging.getLogger(__name__)


def build_manifest(matched: Job, rows, diagnostics) -> dict:
    links, structures, samples, observations = [], {}, {}, defaultdict(list)
    accepted_results, omitted = [], []
    for decision, current_review, record in rows:
        effective = current_review or decision
        ref = {
            "record_id": str(record.id), "evidence_id": str(record.evidence_id),
            "source_file_id": str(record.source_file_id), "match_decision_id": str(decision.id),
            "review_id": str(current_review.id) if current_review else None,
            "review_version": current_review.version if current_review else None,
            "review_evidence_ids": sorted({c["evidence_id"] for c in current_review.citations})
            if current_review else [],
        }
        if effective.status not in CONFIRMED:
            omitted.append({**ref, "status": effective.status, "relation": effective.relation})
            continue
        target_id = str(effective.target_id)
        relation = effective.relation
        link = {**ref, "target_id": target_id, "relation": relation, "status": effective.status}
        if relation == "SYNTHESIS_OF" and record.record_type == "synthesis_stage":
            link["synthesis_stage"] = record.raw_payload
        links.append(link)
        if relation == "SAME_STRUCTURE":
            if target_id == str(record.id):
                structures.setdefault(target_id, {"sources": []})["graph"] = (
                    decision.details["exact_graph"]
                )
            structures.setdefault(target_id, {"sources": []})["sources"].append(ref)
        fields = record.normalized_payload.get("fields", {})
        if relation == "SAMPLE_OF":
            samples[str(record.id)] = {
                **ref, "compound_id": target_id,
                "batch": fields.get("batch"), "form": fields.get("form"), "purity": fields.get("purity"),
            }
        if relation in {"RESULT_FOR_COMPOUND", "RESULT_FOR_SAMPLE"}:
            accepted_results.append((ref, target_id, relation, record.normalized_payload))

    for ref, target_id, relation, payload in accepted_results:
        fields = payload.get("fields", {})
        sample = samples.get(target_id) if relation == "RESULT_FOR_SAMPLE" else None
        compound_id = sample["compound_id"] if sample else target_id
        if compound_id not in structures:
            omitted.append({**ref, "status": "MISSING", "relation": relation,
                            "code": "CONFIRMED_TARGET_UNAVAILABLE"})
            continue
        observations[compound_id].append({
            **ref, "specificity": "sample" if sample else "compound",
            "sample_id": target_id if sample else None,
            "sample_evidence_id": sample["evidence_id"] if sample else None,
            "batch": sample["batch"] if sample and sample["batch"] is not None else fields.get("batch"),
            "sample_form": (sample or {}).get("form") if sample else fields.get("form"),
            "sample_purity": (sample or {}).get("purity") if sample else None,
            "assay": assay_context(fields), "replicate": fields.get("replicate"),
            "measurement": payload.get("measurement"), "raw_value": fields.get("value"),
            "raw_unit": fields.get("unit"),
            **({"source_reference": fields["source_reference"]} if fields.get("source_reference")
               else {}),
        })
    return {
        "match_run_id": str(matched.id), "parse_run_id": matched.config["parse_run_id"],
        "match_implementation": matched.implementation, "source_versions": matched.inputs,
        "compounds": [{"compound_id": key, **data} for key, data in sorted(structures.items())],
        "links": links, "observations": dict(observations), "excluded_links": omitted,
        "source_diagnostics": [
            {"code": code, "record_id": str(record.id), "evidence_id": str(record.evidence_id)}
            for record in diagnostics for code in record.issues
        ],
    }


def snapshot(db: Session, matched: Job) -> DatasetRevision:
    # The caller holds the same match-run lock used for append-only expert reviews.
    rows = db.execute(select(MatchDecision, MatchReview, ExtractedRecord).join(
        ExtractedRecord, ExtractedRecord.id == MatchDecision.record_id,
    ).outerjoin(
        MatchReview,
        (MatchReview.decision_id == MatchDecision.id) & (MatchReview.version == latest_version()),
    ).where(
        MatchDecision.project_id == matched.project_id, MatchDecision.run_id == matched.id,
    ).order_by(MatchDecision.record_id))
    diagnostics = db.scalars(select(ExtractedRecord).filter_by(
        project_id=matched.project_id, run_id=UUID(matched.config["parse_run_id"]),
        record_type="diagnostic",
    ).order_by(ExtractedRecord.id))
    manifest = build_manifest(matched, rows, diagnostics)
    if matched.config.get("interpretation"):
        manifest["interpretation"] = matched.config["interpretation"]
    input_hash = digest(manifest)
    revision = db.scalar(select(DatasetRevision).filter_by(
        project_id=matched.project_id, input_hash=input_hash,
    ))
    if revision is None:
        revision = DatasetRevision(
            project_id=matched.project_id, match_run_id=matched.id,
            input_hash=input_hash, config_hash=matched.config_hash, manifest=manifest,
        )
        db.add(revision)
        db.flush()
    return revision


def enqueue_analysis(
    db: Session, project_id: UUID, match_run_id: UUID, settings: AnalysisSettings | None,
) -> Job:
    matched = match_run(db, project_id, match_run_id, lock=True)
    project = require_project(db, project_id)
    try:
        settings = settings if settings is not None else AnalysisSettings.model_validate(
            project.config.get(STAGE, {}),
        )
    except ValidationError:
        raise Problem("INVALID_ANALYSIS_CONFIG", "Invalid chemical analysis settings",
                      stage=STAGE) from None
    revision = snapshot(db, matched)
    compounds = {item["compound_id"] for item in revision.manifest["compounds"]}
    names = set()
    for series in settings.series:
        ids = list(map(str, series.compound_ids))
        if (not set(ids) <= compounds or len(ids) != len(set(ids)) or series.name in names
                or not series.reviewer_id.strip() or not series.rationale.strip()):
            raise Problem("INVALID_EXPERT_SERIES", "Select unique confirmed compounds and provide "
                          "a series name, reviewer and rationale", stage=STAGE)
        names.add(series.name)
    config = {
        "dataset_revision_id": str(revision.id), "rdkit_version": RDKitEngine.version,
        "parameters": settings.model_dump(mode="json"),
    }
    key = dict(project_id=project_id, stage=STAGE, implementation=IMPLEMENTATION,
               input_hash=revision.input_hash, config_hash=digest(config))
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        job = Job(**key, config=config, inputs=matched.inputs)
        db.add(job)
        db.flush()
    return job


class LeaseLost(Exception):
    pass


class AnalysisWorker(Worker):
    stage = STAGE
    implementation = IMPLEMENTATION

    def __init__(self, sessions, storage: StoragePort, *, engine: ChemistryPort | None = None,
                 **kwargs):
        super().__init__(sessions, storage, **kwargs)
        self.engine = engine if engine is not None else RDKitEngine()

    def run_once(self) -> bool:
        attempt = self.claim()
        if attempt is None:
            return False
        revision_id = UUID(attempt.config["dataset_revision_id"])
        renew_at = monotonic() + self.lease.total_seconds() / 8

        def checkpoint():
            nonlocal renew_at
            if monotonic() >= renew_at:
                if not self.renew(attempt):
                    raise LeaseLost
                renew_at = monotonic() + self.lease.total_seconds() / 8

        try:
            if attempt.config["rdkit_version"] != self.engine.version:
                raise Problem("ANALYSIS_RDKIT_VERSION_UNAVAILABLE",
                              "Requested RDKit version is unavailable", 503, stage=STAGE)
            with self.sessions() as db:
                revision = db.scalar(select(DatasetRevision).filter_by(
                    id=revision_id, project_id=attempt.project_id,
                ))
                manifest = revision.manifest
            settings = AnalysisSettings.model_validate(attempt.config["parameters"])
            structures = [Structure(**item) for item in manifest["compounds"]]
            payload = self.engine.analyze(structures, settings, checkpoint)
            for series in payload["series"]:
                checkpoint()
                series["sar"] = sar_for_series(series, manifest["observations"])
            payload["warnings"].extend(manifest["source_diagnostics"])
            if not structures:
                payload["warnings"].append({"code": "NO_CONFIRMED_STRUCTURES"})
            payload.update({"rdkit_version": self.engine.version,
                            "parameters": attempt.config["parameters"], "rule_version": self.implementation})
        except LeaseLost:
            return True
        except Problem as exc:
            self.finish(attempt, None, exc)
            return True
        except Exception as exc:
            logger.error("Chemical analysis failed (%s)", type(exc).__name__)
            self.finish(attempt, None, Problem(
                "CHEMICAL_ANALYSIS_FAILURE", "Chemical analysis failed", 503, stage=STAGE,
            ))
            return True

        def publish(db):
            db.add(ChemicalAnalysis(id=attempt.job_id, project_id=attempt.project_id,
                                    dataset_revision_id=revision_id, payload=payload))

        if self.renew(attempt):
            self.finish(attempt, {"dataset_revision_id": str(revision_id),
                                 "series_count": len(payload["series"])}, publish=publish)
        return True
