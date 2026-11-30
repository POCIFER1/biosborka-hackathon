import logging
from collections.abc import Callable
from time import monotonic
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.chemical_analysis import LeaseLost
from backend.app.db import ChemicalAnalysis, DatasetRevision, Evidence, Job, MarkushVariant
from backend.app.domain import Problem
from backend.app.intake import digest, require_project
from backend.app.markush import STAGE as GENERATION_STAGE
from backend.app.markush_engine import RDKitMarkushEngine
from backend.app.markush_support import evidence_ids
from backend.app.markush_types import MarkushPort, MarkushSettings
from backend.app.sar import sar_for_series
from backend.app.patent_criteria import assess_patent_criteria
from backend.app.worker import Worker

STAGE = "markush_validation"
IMPLEMENTATION = "markush-validation-v3"
logger = logging.getLogger(__name__)
STRUCTURAL_ERRORS = {
    "AMBIGUOUS_CORE_MAPPING", "MULTIPOINT_SUBSTITUENT", "ROUNDTRIP_MISMATCH",
    "DECOMPOSITION_TIMEOUT", "DECOMPOSITION_FAILED", "UNVERIFIED_DECOMPOSITION",
    "MARKUSH_ROUNDTRIP_MISMATCH", "INCOMPATIBLE_ATTACHMENT_SITES", "UNSUPPORTED_SUBSTITUENT",
}


def generation_run(db: Session, project_id: UUID, run_id: UUID) -> Job:
    run = db.scalar(select(Job).filter_by(id=run_id, project_id=project_id, stage=GENERATION_STAGE))
    if run is None:
        raise Problem("MARKUSH_RUN_NOT_FOUND", "Markush run does not exist", 404, stage=STAGE)
    if run.status != "SUCCEEDED":
        raise Problem("MARKUSH_NOT_PUBLISHED", "Markush generation is unavailable", 409, stage=STAGE)
    return run


def variants_for(db: Session, run: Job) -> list[MarkushVariant]:
    return list(db.scalars(select(MarkushVariant).filter_by(
        project_id=run.project_id, run_id=run.id,
    ).order_by(MarkushVariant.level)))


def validation_key(run: Job) -> dict:
    return {
        "project_id": run.project_id, "stage": STAGE, "implementation": IMPLEMENTATION,
        "input_hash": digest({"run_id": str(run.id), "input_hash": run.input_hash}),
        "config_hash": digest({"config_hash": run.config_hash, "rdkit_version": RDKitMarkushEngine.version}),
    }


def enqueue_validation(db: Session, project_id: UUID, run_id: UUID) -> Job:
    require_project(db, project_id, lock=True)
    run = generation_run(db, project_id, run_id)
    key = validation_key(run)
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        job = Job(**key, inputs=run.inputs, config={"run_id": str(run.id)})
        db.add(job)
        db.flush()
    return job


def issue(code: str, remediation: str, *, severity: str = "CRITICAL", **details) -> dict:
    return {
        "stage": STAGE, "code": code, "severity": severity,
        "evidence_ids": details.pop("evidence_ids", []), "remediation": remediation, **details,
    }


def fact_refs(series: dict, manifest: dict) -> list[dict]:
    targets = set(series["compound_ids"])
    return [
        *(ref for row in manifest["compounds"] if row["compound_id"] in targets
          for ref in row["sources"]),
        *(row for key in series["compound_ids"] for row in manifest["observations"].get(key, [])),
        *(row for row in manifest["links"] if row["target_id"] in targets
          and row["relation"] == "SYNTHESIS_OF"),
    ]


def provenance_issues(refs: list[dict], sources: dict[str, dict]) -> list[dict]:
    issues = []
    for ref in refs:
        primary = ref.get("evidence_id")
        expected = ref.get("source_file_id")
        ids = evidence_ids([ref])
        invalid = [key for key in ids if key not in sources]
        if (not primary or invalid
                or (expected is not None and sources[primary]["source_file_id"] != expected)):
            issues.append(issue(
                "INVALID_FACT_EVIDENCE", "Repair the source links and rebuild the dataset revision.",
                record_id=ref.get("record_id"), evidence_ids=ids,
            ))
    return issues


def validate_variants(
    variants: list[MarkushVariant], series: dict, manifest: dict, settings: MarkushSettings,
    sources: dict[str, dict], engine: MarkushPort, checkpoint: Callable[[], None],
    *, input_issues: list[dict] | None = None,
) -> dict:
    # Rebuild scope from confirmed structures, mappings and rules without using the stored
    # coverage matrix or support report as inputs. SAR likewise comes from the pinned facts.
    series = {**series, "sar": sar_for_series(series, manifest["observations"])}
    fresh = engine.generate(series, manifest, settings, checkpoint)
    by_level = {candidate["level"]: candidate for candidate in fresh["variants"]}
    common = [*(input_issues or []), *provenance_issues(fact_refs(series, manifest), sources)]
    structure_evidence = {row["compound_id"]: evidence_ids(row["sources"])
                          for row in manifest["compounds"]}
    for warning in fresh["issues"]:
        if warning["code"] in STRUCTURAL_ERRORS:
            compound_id = warning.get("compound_id")
            common.append(issue(
                warning["code"], "Resolve the structural decomposition in the chemical analysis.",
                compound_id=compound_id, evidence_ids=structure_evidence.get(compound_id, []),
            ))
    if not variants:
        common.append(issue("NO_MARKUSH_VARIANTS", "Review the core, series and generation rules."))
    reports = []
    for variant in variants:
        computed = by_level.get(variant.level)
        issues = list(common)
        if computed is None:
            issues.append(issue("MODEL_NOT_REPRODUCIBLE", "Regenerate the structural model and rules."))
        else:
            for field in computed:
                if variant.payload.get(field) != computed[field]:
                    issues.append(issue(
                        "VARIANT_CONTENT_MISMATCH", "Regenerate the variant from the pinned inputs.",
                        field=field,
                    ))
            for row in computed["coverage"]:
                context = {"compound_id": row["compound_id"], "evidence_ids": row["evidence_ids"]}
                if row["status"] != "MATCH":
                    issues.append(issue(
                        f"COVERAGE_{row['status']}", "Review the core, mappings or scope restrictions.",
                        **context,
                    ))
                if not row["evidence_ids"]:
                    issues.append(issue(
                        "MISSING_STRUCTURE_EVIDENCE", "Link the confirmed structure to its source.",
                        **context,
                    ))
            if not computed["coverage"] or computed["space"]["exact_distinct_structures"] is None:
                issues.append(issue(
                    "SCOPE_INCOMPLETE", "Resolve mapping uncertainty or reduce the enumeration space.",
                ))
            if computed["support"]["verified_unobserved_structures"]:
                issues.append(issue(
                    "UNOBSERVED_COMBINATIONS", "Assess the scientific basis for the proposed extension.",
                    severity="WARNING",
                ))
        comparison = {
            key: computed[key] for key in ("coverage", "space", "support", "comparison", "rationale")
        } if computed is not None else {"coverage": []}
        reports.append({
            "patent_criteria": assess_patent_criteria(computed or {}),
            "variant_id": str(variant.id), "level": variant.level,
            "variant_hash": digest(variant.payload), "issues": issues,
            "passed": not any(item["severity"] == "CRITICAL" for item in issues), **comparison,
        })
    return {
        "series_name": series["name"], "compound_ids": series["compound_ids"],
        "status": "REVIEW_READY" if any(item["passed"] for item in reports) else "BLOCKED",
        "issues": common, "generation_issues": fresh["issues"], "variants": reports,
    }


def verified_evidence(db: Session, run: Job, refs: list[dict]) -> dict[str, dict]:
    evidence = [UUID(key) for key in evidence_ids(refs)]
    result = {}
    for start in range(0, len(evidence), 500):
        rows = db.execute(select(Evidence.id, Evidence.source_file_id, Evidence.locator).where(
            Evidence.project_id == run.project_id, Evidence.id.in_(evidence[start:start + 500]),
        ))
        result.update({
            str(key): {"source_file_id": str(source), "locator": locator}
            for key, source, locator in rows if locator
        })
    manifests = {item["id"]: item for item in run.inputs}
    return {
        key: {**value, "source_version": manifests[value["source_file_id"]]["version"]}
        for key, value in result.items() if value["source_file_id"] in manifests
    }


class MarkushValidationWorker(Worker):
    stage = STAGE
    implementation = IMPLEMENTATION

    def __init__(self, sessions, storage, *, engine: MarkushPort | None = None, **kwargs):
        super().__init__(sessions, storage, **kwargs)
        self.engine = engine if engine is not None else RDKitMarkushEngine()

    def run_once(self) -> bool:
        attempt = self.claim()
        if attempt is None:
            return False
        renew_at = monotonic() + self.lease.total_seconds() / 8

        def checkpoint():
            nonlocal renew_at
            if monotonic() >= renew_at:
                if not self.renew(attempt):
                    raise LeaseLost
                renew_at = monotonic() + self.lease.total_seconds() / 8

        try:
            with self.sessions() as db:
                run = generation_run(db, attempt.project_id, UUID(attempt.config["run_id"]))
                analysis = db.get(ChemicalAnalysis, UUID(run.config["analysis_id"]))
                revision = db.get(DatasetRevision, analysis.dataset_revision_id)
                settings = MarkushSettings.model_validate(run.config["rules"])
                series = next(row for row in analysis.payload["series"]
                              if row["name"] == settings.series_name)
                variants = variants_for(db, run)
                manifest = revision.manifest
                sources = verified_evidence(db, run, fact_refs(series, manifest))

            issues = []
            if any(version != self.engine.version for version in
                   (run.config["rdkit_version"], analysis.payload["rdkit_version"])):
                issues.append(issue("RDKIT_VERSION_CHANGED", "Regenerate the analysis and variants."))
            if (digest(manifest) != revision.input_hash or digest(run.config) != run.config_hash
                    or manifest["source_versions"] != run.inputs
                    or run.config["dataset_revision_id"] != str(revision.id)
                    or any(row.analysis_id != analysis.id for row in variants)):
                issues.append(issue("INPUT_VERSION_MISMATCH", "Rebuild the analysis and variants."))
            for source in run.inputs:
                checkpoint()
                try:
                    self.storage.verify(source["storage_key"], source["sha256"], source["size"])
                except Problem as exc:
                    if exc.status == 503:
                        raise
                    issues.append(issue(
                        "SOURCE_VERIFICATION_FAILED", "Restore the pinned source and revalidate.",
                        source_file_id=source["id"], source_error=exc.code,
                    ))
            result = validate_variants(
                variants, series, manifest, settings, sources, self.engine, checkpoint,
                input_issues=issues,
            )
        except LeaseLost:
            return True
        except Problem as exc:
            self.finish(attempt, None, exc)
            return True
        except Exception as exc:
            logger.error("Markush validation failed (%s)", type(exc).__name__)
            self.finish(attempt, None, Problem(
                "MARKUSH_VALIDATION_FAILED", "Markush validation failed", 500, stage=STAGE,
            ))
            return True
        self.finish(attempt, {
            **result, "run_id": str(run.id), "dataset_revision_id": str(revision.id),
            "dataset_hash": revision.input_hash, "analysis_id": str(analysis.id),
            "rdkit_version": self.engine.version, "rule_version": settings.rule_version,
            "evidence": sources,
        })
        return True
