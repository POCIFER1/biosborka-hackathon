"""Read-only freshness checks for downstream uses of interpreted inputs."""
from uuid import UUID

from sqlalchemy import func, select

from backend.app.db import DiscoveryReview, Job, SourceFile
from backend.app.domain import Problem


def root_id(job):
    return UUID(job.config["review"]["root_run_id"]) if job.config.get("review") else job.id


def latest_review(db, root_run_id):
    return db.scalar(select(DiscoveryReview).where(
        DiscoveryReview.root_run_id == root_run_id,
    ).order_by(DiscoveryReview.version.desc()).limit(1))


def current_interpretation(db, discovery_id):
    job = db.get(Job, UUID(str(discovery_id)))
    if job is None or job.stage != "source_discovery":
        return False
    review = latest_review(db, root_id(job))
    if review and review.next_run_id != job.id:
        return False
    pinned = dict(db.execute(select(SourceFile.original_name, SourceFile.version).where(
        SourceFile.project_id == job.project_id,
        SourceFile.id.in_([UUID(item["id"]) for item in job.inputs]),
    )).all())
    newest = db.execute(select(SourceFile.original_name, func.max(SourceFile.version)).where(
        SourceFile.project_id == job.project_id, SourceFile.original_name.in_(pinned),
    ).group_by(SourceFile.original_name)).all()
    return len(pinned) == len(job.inputs) and all(version == pinned[name] for name, version in newest)


def matching_interpretation_current(db, matched):
    ref = matched.config.get("interpretation", {}).get("discovery_run_id")
    if ref is None:
        parsed = db.get(Job, UUID(matched.config["parse_run_id"]))
        ref = (parsed.config.get("automatic") or {}).get("discovery_run_id") if parsed else None
    return ref is None or current_interpretation(db, ref)


def require_current_matching(db, matched):
    if not matching_interpretation_current(db, matched):
        raise Problem("INTERPRETATION_SUPERSEDED", "Use matching from the latest interpretation plan",
                      409, stage="source_discovery")
