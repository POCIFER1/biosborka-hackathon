import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.app.db import Job
from backend.app.domain import Problem, StoragePort
from backend.app.intake import IMPLEMENTATION, STAGE

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Attempt:
    job_id: UUID
    number: int
    inputs: list[dict]
    project_id: UUID
    config: dict


class Worker:
    stage = STAGE
    implementation = IMPLEMENTATION

    def __init__(
        self, sessions: sessionmaker, storage: StoragePort, *,
        lease: timedelta = timedelta(minutes=2), max_attempts: int = 3,
    ):
        self.sessions = sessions
        self.storage = storage
        self.lease = lease
        self.max_attempts = max_attempts

    def claim(self) -> Attempt | None:
        with self.sessions.begin() as db:
            eligible = or_(
                Job.status == "QUEUED",
                and_(Job.status == "RUNNING", Job.lease_until <= func.clock_timestamp()),
            )
            job = db.scalar(select(Job).where(
                Job.stage == self.stage, Job.implementation == self.implementation, eligible
            ).order_by(Job.created_at, Job.id).limit(1).with_for_update(skip_locked=True))
            if job is None:
                return None
            if job.attempts >= self.max_attempts:
                job.status = "FAILED"
                job.lease_until = None
                job.error = Problem(
                    "ATTEMPTS_EXHAUSTED", "Worker lease expired", stage=self.stage,
                ).detail()
                return None
            job.status = "RUNNING"
            job.attempts += 1
            job.lease_until = db.scalar(select(func.clock_timestamp())) + self.lease
            return Attempt(job.id, job.attempts, job.inputs, job.project_id, job.config)

    def active(self, attempt: Attempt):
        return (
            Job.id == attempt.job_id, Job.status == "RUNNING", Job.attempts == attempt.number,
            Job.lease_until > func.clock_timestamp(),
        )

    def renew(self, attempt: Attempt) -> bool:
        with self.sessions.begin() as db:
            updated = db.execute(update(Job).where(*self.active(attempt)).values(
                lease_until=func.clock_timestamp() + self.lease,
            ))
            return updated.rowcount == 1

    def finish(
        self, attempt: Attempt, result: dict | None, error: Problem | None = None,
        *, publish: Callable[[Session], None] | None = None,
    ) -> bool:
        status = "SUCCEEDED"
        if error is not None:
            status = "QUEUED" if error.status == 503 and attempt.number < self.max_attempts else "FAILED"
        with self.sessions.begin() as db:
            updated = db.execute(update(Job).where(*self.active(attempt)).values(
                status=status, result=result, error=error.detail() if error else None, lease_until=None,
            ))
            if updated.rowcount != 1:
                return False
            if publish is not None:
                publish(db)
            return True

    def run_once(self) -> bool:
        attempt = self.claim()
        if attempt is None:
            return False
        try:
            for source in attempt.inputs:
                if not self.renew(attempt):
                    return True
                self.storage.verify(source["storage_key"], source["sha256"], source["size"])
        except Problem as exc:
            self.finish(attempt, None, exc)
            return True
        self.finish(attempt, {"verified_sources": [
            {key: source[key] for key in ("id", "version", "sha256")}
            for source in attempt.inputs
        ]})
        return True


def main() -> None:
    from backend.app.automatic_applications import AutomaticApplicationCoordinator
    from backend.app.automatic_draft import AutomaticDraftWorker
    from backend.app.chemical_analysis import AnalysisWorker
    from backend.app.discovery_jobs import DiscoveryWorker
    from backend.app.knowledge import ContextWorker
    from backend.app.local_llm import configured_embeddings, configured_extractor
    from backend.app.markush import MarkushWorker
    from backend.app.markush_validation import MarkushValidationWorker
    from backend.app.matching import MatchWorker
    from backend.app.parsing import ParseWorker
    from backend.app.patent_drafts import DraftWorker
    from backend.app.patent_exports import ExportWorker
    from backend.app.runtime import runtime

    logging.basicConfig(level=logging.INFO)
    sessions, storage = runtime()
    extractor = configured_extractor()
    coordinator = AutomaticApplicationCoordinator(sessions, storage, llm=extractor)
    workers = (
        Worker(sessions, storage),
        DiscoveryWorker(sessions, storage, llm=extractor),
        ParseWorker(sessions, storage, llm=extractor),
        MatchWorker(sessions, storage),
        AnalysisWorker(sessions, storage),
        ContextWorker(sessions, storage, llm=extractor, embeddings=configured_embeddings()),
        MarkushWorker(sessions, storage),
        MarkushValidationWorker(sessions, storage),
        DraftWorker(sessions, storage, llm=extractor),
        AutomaticDraftWorker(sessions, storage, llm=extractor),
        ExportWorker(sessions, storage),
    )
    while True:
        try:
            worked = coordinator.run_once()
            for worker in workers:
                if worker.run_once():
                    worked = True
                    # Publish stage handoffs before the next, potentially slow
                    # worker starts. Polling must reflect the actual active job.
                    coordinator.run_once()
            if worked:
                continue
        except Exception:
            logger.error("Worker iteration failed")
        time.sleep(float(os.environ.get("CHIMRAR_POLL_SECONDS", "1")))


if __name__ == "__main__":
    main()
