"""Persistent source discovery and automatic handoff to existing parse/match jobs."""
from uuid import UUID

from sqlalchemy import select

from backend.app.db import Job, SourceFile
from backend.app.domain import Problem
from backend.app.intake import STAGE as INTAKE_STAGE, digest, require_project
from backend.app.parsing import enqueue_parse
from backend.app.parsing_types import ParseSettings
from backend.app.source_discovery import VERSION, infer_plan
from backend.app.worker import Worker

STAGE = "source_discovery"


def enqueue_discovery(db, intake_id, *, review=None, extractor_version=None):
    intake = db.get(Job, intake_id)
    if intake is None or intake.stage != INTAKE_STAGE:
        raise Problem("INTAKE_RUN_NOT_FOUND", "Intake run does not exist", 404, stage=STAGE)
    require_project(db, intake.project_id, lock=True)
    if intake.status != "SUCCEEDED":
        raise Problem("INTAKE_NOT_VERIFIED", "Intake must succeed before discovery", 409, stage=STAGE)
    config = {"intake_id": str(intake_id), "rules_version": VERSION, "extractor_version": extractor_version}
    if review is not None:
        config["review"] = review
    key = dict(project_id=intake.project_id, stage=STAGE, implementation=VERSION,
               input_hash=intake.input_hash, config_hash=digest(config))
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        job = Job(**key, inputs=intake.inputs, config=config)
        db.add(job)
        db.flush()
    return job


class DiscoveryWorker(Worker):
    stage = STAGE
    implementation = VERSION

    def __init__(self, sessions, storage, *, llm=None, **options):
        super().__init__(sessions, storage, **options)
        self.llm = llm

    def run_once(self):
        attempt = self.claim()
        if attempt is None:
            return False
        try:
            with self.sessions() as db:
                names = dict(db.execute(select(SourceFile.id, SourceFile.original_name).where(
                    SourceFile.project_id == attempt.project_id,
                    SourceFile.id.in_([UUID(source["id"]) for source in attempt.inputs]),
                )).all())

            def checkpoint():
                if not self.renew(attempt):
                    raise Problem("DISCOVERY_LEASE_LOST", "Discovery attempt expired", 409, stage=STAGE)

            sources = [(names[UUID(source["id"])], self.storage.read(
                source["storage_key"], source["sha256"], source["size"])) for source in attempt.inputs]
            review = attempt.config.get("review") or {}
            plan = infer_plan(sources, checkpoint, answers=review.get("answers"))
            plan["revision"] = {"root_run_id": review.get("root_run_id", str(attempt.job_id)),
                                "version": review.get("version", 0),
                                "review_id": review.get("review_id")}

            def publish(db):
                automatic = {"discovery_run_id": str(attempt.job_id),
                             "matching": plan["matching"] if plan["status"] == "READY_FOR_EXTRACTION"
                             else None}
                parsed = enqueue_parse(db, UUID(attempt.config["intake_id"]),
                                       ParseSettings.model_validate(plan["parsing"]), attempt.config.get("extractor_version"),
                                       automatic=automatic)
                # Job.finish writes its result before this callback; publish the handoff atomically.
                row = db.get(Job, attempt.job_id)
                row.result = {**plan, "parse_run_id": str(parsed.id)}

            self.finish(attempt, plan, publish=publish)
        except Problem as exc:
            self.finish(attempt, None, exc)
        except Exception:
            self.finish(attempt, None, Problem("DISCOVERY_FAILED", "Source discovery failed", 503,
                                               stage=STAGE))
        return True
