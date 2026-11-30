import logging
from time import monotonic
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.chemical_analysis import LeaseLost
from backend.app.db import ChemicalAnalysis, DatasetRevision, Job, MarkushSeriesHead, MarkushVariant
from backend.app.domain import Problem, StoragePort
from backend.app.intake import digest, require_project
from backend.app.markush_engine import RDKitMarkushEngine
from backend.app.markush_hierarchy import compare_formulas
from backend.app.markush_types import MarkushModel, MarkushPort, MarkushSettings
from backend.app.worker import Worker

STAGE = "markush"
IMPLEMENTATION = "markush-v5"
logger = logging.getLogger(__name__)


def enqueue_markush(
    db: Session, project_id: UUID, analysis_id: UUID, settings: MarkushSettings,
) -> Job:
    require_project(db, project_id, lock=True)
    source = db.scalar(select(Job).filter_by(
        project_id=project_id, id=analysis_id, stage="chemical_analysis",
    ).with_for_update())
    if source is None:
        raise Problem("ANALYSIS_NOT_FOUND", "Chemical analysis run does not exist", 404, stage=STAGE)
    analysis = db.get(ChemicalAnalysis, analysis_id)
    if source.status != "SUCCEEDED" or analysis is None:
        raise Problem("ANALYSIS_NOT_PUBLISHED", "Chemical analysis is unavailable", 409, stage=STAGE)
    if not any(item["name"] == settings.series_name for item in analysis.payload["series"]):
        raise Problem("MARKUSH_SERIES_NOT_FOUND", "Select a series from the analysis", stage=STAGE)
    if analysis.payload["rdkit_version"] != RDKitMarkushEngine.version:
        raise Problem("MARKUSH_RDKIT_VERSION_MISMATCH",
                      "Regenerate the analysis with the current RDKit version", 409, stage=STAGE)

    config = {
        "analysis_id": str(analysis_id), "dataset_revision_id": str(analysis.dataset_revision_id),
        "rdkit_version": RDKitMarkushEngine.version, "rules": settings.model_dump(mode="json"),
    }
    key = dict(project_id=project_id, stage=STAGE, implementation=IMPLEMENTATION,
               input_hash=digest({"analysis_id": str(analysis_id), "config_hash": source.config_hash}),
               config_hash=digest(config))
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        job = Job(**key, inputs=source.inputs, config=config)
        db.add(job)
        db.flush()
        head = db.get(MarkushSeriesHead, (project_id, settings.series_name))
        if head is None:
            db.add(MarkushSeriesHead(project_id=project_id, series_name=settings.series_name,
                                    run_id=job.id))
        else:
            head.run_id = job.id
    return job


class MarkushWorker(Worker):
    stage = STAGE
    implementation = IMPLEMENTATION

    def __init__(self, sessions, storage: StoragePort, *, engine: MarkushPort | None = None,
                 **kwargs):
        super().__init__(sessions, storage, **kwargs)
        self.engine = engine if engine is not None else RDKitMarkushEngine()

    def run_once(self) -> bool:
        attempt = self.claim()
        if attempt is None:
            return False
        analysis_id = UUID(attempt.config["analysis_id"])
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
                raise Problem("MARKUSH_RDKIT_VERSION_UNAVAILABLE",
                              "Requested RDKit version is unavailable", 503, stage=STAGE)
            try:
                settings = MarkushSettings.model_validate(attempt.config["rules"])
            except ValidationError:
                raise Problem("INVALID_MARKUSH_CONFIG", "Invalid Markush rules", stage=STAGE) from None
            with self.sessions() as db:
                analysis = db.scalar(select(ChemicalAnalysis).filter_by(
                    project_id=attempt.project_id, id=analysis_id, dataset_revision_id=revision_id,
                ))
                revision = db.scalar(select(DatasetRevision).filter_by(
                    project_id=attempt.project_id, id=revision_id,
                ))
                series = next(item for item in analysis.payload["series"]
                              if item["name"] == settings.series_name)
                manifest = revision.manifest
            result = self.engine.generate(series, manifest, settings, checkpoint)
            result["formula_relations"] = []
            for index, child in enumerate(result["variants"]):
                for parent in result["variants"][index + 1:]:
                    checkpoint()
                    result["formula_relations"].append({
                        "child_model_hash": digest(child["model"]),
                        "parent_model_hash": digest(parent["model"]),
                        **compare_formulas(MarkushModel.model_validate(child["model"]),
                                           MarkushModel.model_validate(parent["model"]),
                                           limit=settings.enumeration_limit),
                    })
        except LeaseLost:
            return True
        except Problem as exc:
            self.finish(attempt, None, exc)
            return True
        except Exception as exc:
            logger.error("Markush generation failed (%s)", type(exc).__name__)
            self.finish(attempt, None, Problem(
                "MARKUSH_GENERATION_FAILURE", "Markush generation failed", 503, stage=STAGE,
            ))
            return True

        variants = result.pop("variants")

        def publish(db):
            db.add_all([
                MarkushVariant(project_id=attempt.project_id, run_id=attempt.job_id,
                               analysis_id=analysis_id, level=variant["level"], payload=variant)
                for variant in variants
            ])

        if self.renew(attempt):
            self.finish(attempt, {
                **result, "analysis_id": str(analysis_id), "dataset_revision_id": str(revision_id),
                "rdkit_version": self.engine.version, "rule_version": settings.rule_version,
                "variant_count": len(variants),
            }, publish=publish)
        return True
