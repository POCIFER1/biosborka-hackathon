import hashlib
import json
from pathlib import PurePosixPath
from typing import BinaryIO
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.db import Issue, Job, Project, SourceFile
from backend.app.domain import Problem, StoragePort
from backend.app.formats import validate_format

STAGE = "intake"
IMPLEMENTATION = "intake-v1"


def digest(value: dict | list) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def require_project(db: Session, project_id: UUID, *, lock: bool = False) -> Project:
    project = db.get(Project, project_id, with_for_update=lock)
    if project is None:
        raise Problem("PROJECT_NOT_FOUND", "Project does not exist", 404)
    return project


class Intake:
    def __init__(self, sessions: sessionmaker, storage: StoragePort):
        self.sessions = sessions
        self.storage = storage

    def register(
        self, project_id: UUID, filename: str, stream: BinaryIO
    ) -> tuple[SourceFile, bool]:
        with self.sessions() as db:
            require_project(db, project_id)
        name = PurePosixPath(filename.replace("\\", "/")).name
        try:
            if not name or len(name) > 255 or name in {".", ".."} or not name.isprintable():
                name = None
                raise Problem("INVALID_FILENAME", "Invalid original name")
            with self.storage.stage(stream) as staged:
                media_type = validate_format(name, staged.path)
                storage_key = self.storage.publish(staged)
                with self.sessions.begin() as db:
                    project = require_project(db, project_id, lock=True)
                    existing = db.scalar(select(SourceFile).filter_by(
                        project_id=project_id, sha256=staged.sha256
                    ))
                    if existing is not None:
                        from backend.app.workspace import archived_ids
                        if str(existing.id) in archived_ids(project.config):
                            project.config = {**project.config, "workspace": {
                                **project.config["workspace"], "archived_source_ids": sorted(
                                    archived_ids(project.config) - {str(existing.id)})}}
                        return existing, False
                    previous = db.scalar(select(func.max(SourceFile.version)).where(
                        SourceFile.project_id == project_id, SourceFile.original_name == name
                    ))
                    source = SourceFile(
                        project_id=project_id, original_name=name, media_type=media_type,
                        version=(previous or 0) + 1, storage_key=storage_key,
                        sha256=staged.sha256, size=staged.size,
                    )
                    db.add(source)
                    db.flush()
                    return source, True
        except OSError:
            problem = Problem("STORAGE_UNAVAILABLE", "Upload storage is unavailable", 503)
        except Problem as exc:
            problem = exc
        with self.sessions.begin() as db:
            db.add(Issue(
                project_id=project_id, code=problem.code, message=str(problem), original_name=name
            ))
        raise problem

    def enqueue(self, project_id: UUID, source_ids: list[UUID] | None) -> Job:
        with self.sessions.begin() as db:
            project = require_project(db, project_id, lock=True)
            files = select(SourceFile).where(SourceFile.project_id == project_id)
            if source_ids is not None:
                files = files.where(SourceFile.id.in_(source_ids))
            ordered = files.order_by(SourceFile.original_name, SourceFile.version.desc())
            from backend.app.workspace import archived_ids
            archived = archived_ids(project.config)
            sources = [item for item in db.scalars(ordered) if str(item.id) not in archived]
            if source_ids is not None:
                if len(sources) != len(set(source_ids)):
                    raise Problem("UNKNOWN_SOURCE", "At least one source is unavailable")
            else:
                latest = {}
                for source in sources:
                    latest.setdefault(source.original_name, source)
                sources = list(latest.values())
            if not sources:
                raise Problem("NO_SOURCES", "Register at least one file before starting a run")
            inputs = [
                {"id": str(source.id), "version": source.version, "sha256": source.sha256,
                 "size": source.size, "storage_key": source.storage_key}
                for source in sorted(sources, key=lambda item: item.id)
            ]
            key = dict(
                project_id=project_id, stage=STAGE, implementation=IMPLEMENTATION,
                input_hash=digest(inputs), config_hash=digest(project.config),
            )
            job = db.scalar(select(Job).filter_by(**key))
            if job is None:
                job = Job(**key, config=project.config, inputs=inputs)
                db.add(job)
                db.flush()
            return job
