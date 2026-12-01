"""Local workspace settings and recoverable removal of source documents."""
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from backend.app.db import SourceFile
from backend.app.domain import Problem
from backend.app.intake import digest, require_project


class WorkspaceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_config_hash: str
    name: str = Field(min_length=1, max_length=200)
    knowledge_enabled: bool


def archived_ids(config):
    values = config.get("workspace", {})
    ids = values.get("archived_source_ids") if isinstance(values, dict) else None
    return {item for item in ids if isinstance(item, str)} if isinstance(ids, list) else set()


def project_output(project):
    return {"id": project.id, "name": project.name, "status": project.status,
            "config": project.config, "config_hash": workspace_hash(project)}


def workspace_hash(project):
    return digest({"name": project.name, "config": project.config})


def update_workspace(db, project_id, body):
    project = require_project(db, project_id, lock=True)
    if workspace_hash(project) != body.expected_config_hash:
        raise Problem("WORKSPACE_CHANGED", "Reload project settings before saving", 409)
    name = body.name.strip()
    if not name or not name.isprintable():
        raise Problem("INVALID_PROJECT_NAME", "Provide a printable project name")
    project.name = name
    knowledge = project.config.get("knowledge", {})
    project.config = {**project.config, "knowledge": {
        **(knowledge if isinstance(knowledge, dict) else {}), "enabled": body.knowledge_enabled}}
    db.flush()
    return project_output(project)


def archive_source(db, project_id, source_id: UUID, archived):
    project = require_project(db, project_id, lock=True)
    source = db.scalar(select(SourceFile).filter_by(project_id=project_id, id=source_id))
    if source is None:
        raise Problem("SOURCE_NOT_FOUND", "Source does not exist", 404)
    ids = archived_ids(project.config)
    if archived:
        ids.add(str(source_id))
    else:
        ids.discard(str(source_id))
    workspace = project.config.get("workspace", {})
    project.config = {**project.config, "workspace": {
        **(workspace if isinstance(workspace, dict) else {}), "archived_source_ids": sorted(ids)}}
    db.flush()
    return source
