import os
from datetime import datetime
from pathlib import Path
from secrets import compare_digest
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.app import context_review as review
from backend.app.chemical_analysis import enqueue_analysis
from backend.app.chemical_types import AnalysisSettings
from backend.app.db import (
    ChemicalAnalysis, DatasetRevision, ExtractedRecord, Issue, Job, MarkushVariant, MatchDecision,
    Project, SourceFile, AutomaticApplication,
)
from backend.app.domain import Problem
from backend.app.discovery_jobs import enqueue_discovery
from backend.app.discovery_review_types import DiscoveryReviewInput
from backend.app import discovery_reviews
from backend.app.intake import Intake, require_project
from backend.app.knowledge import enqueue_context, published_context
from backend.app.knowledge_types import ContextBundle, ContextRequest, CorpusInput
from backend.app.markush import STAGE as MARKUSH_STAGE
from backend.app.markush import enqueue_markush
from backend.app.markush_review import ReviewInput, ReviewOutput, review_state, save_review
from backend.app.markush_types import MarkushSettings
from backend.app.markush_validation import enqueue_validation
from backend.app.matching import STAGE as MATCH_STAGE
from backend.app.matching import MatchSettings, enqueue_match
from backend.app.matching_rules import Relation, Status
from backend.app.parsing import enqueue_parse, record_output, record_query, require_parse_run
from backend.app.parsing_types import ParseSettings
from backend.app.patent_drafts import edit_draft, enqueue_draft, get_draft, list_drafts
from backend.app.patent_docx import DOCX_MEDIA_TYPE
from backend.app.document_export import DocumentFormat, PDF_MEDIA_TYPE, document_response
from backend.app.patent_export_types import ExportAcceptance, ExportRequest
from backend.app.patent_exports import (
    accept_export, enqueue_export, export_job, read_export, report_output,
)
from backend.app.patent_types import DraftEdit, DraftRequest
from backend.app.storage import LocalStorage
from backend.app.workspace import (
    WorkspaceUpdate, archive_source, archived_ids, project_output, update_workspace,
)


class ProjectInput(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    config: dict[str, JsonValue] = Field(default_factory=dict)


class ProjectOutput(ProjectInput):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: str
    created_at: datetime


class ProjectSummary(BaseModel):
    id: UUID
    name: str
    status: str
    created_at: datetime
    automatic_application_id: UUID | None


class SourceOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    project_id: UUID
    original_name: str
    version: int
    size: int
    sha256: str
    media_type: str
    parse_status: str
    archived: bool = False


class RunInput(BaseModel):
    source_ids: Annotated[list[UUID], Field(min_length=1, max_length=1000)] | None = None


class RunOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    project_id: UUID
    stage: str
    implementation: str
    status: str
    attempts: int
    input_hash: str
    config_hash: str
    result: dict | None
    error: dict | None


class BodyLimit:
    def __init__(self, app: ASGIApp, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        limit = self.max_bytes + 64 * 1024 if scope["path"].endswith("/files") else 128 * 1024
        detail = Problem("REQUEST_TOO_LARGE", "Request exceeds the size limit", 413).detail()
        length = Request(scope).headers.get("content-length", "")
        if length.isdecimal() and (len(length) > 20 or int(length) > limit):
            await JSONResponse({"detail": detail}, status_code=413)(scope, receive, send)
            return
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(status_code=413, detail=detail)
            return message

        await self.app(scope, limited_receive, send)


def create_app(
    sessions: sessionmaker, storage: LocalStorage, token: str, *,
    extractor_version: str | None = None,
    suggestion_port: review.SuggestionPort | None = None,
    embedding_version: str | None = None,
) -> FastAPI:
    if not token or not token.isascii():
        raise ValueError("CHIMRAR_API_TOKEN must be a nonempty ASCII token")

    def auth(credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ]):
        if credentials is None or not compare_digest(credentials.credentials.encode(), token.encode()):
            raise Problem("FORBIDDEN", "Valid local API token required", 403)

    app = FastAPI(title="ХимРар", version="0.1.0", dependencies=[Depends(auth)])
    app.add_middleware(BodyLimit, max_bytes=storage.max_bytes)
    review_ui = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @review_ui.get("/")
    def discovery_review_page():
        return FileResponse(Path(__file__).with_name("discovery_review.html"), media_type="text/html")

    app.mount("/discovery-review", review_ui)
    intake = Intake(sessions, storage)
    suggestion_port = suggestion_port if suggestion_port is not None else review.DisabledSuggestion()

    @app.exception_handler(Problem)
    async def handle_problem(request: Request, exc: Problem):
        return JSONResponse({"detail": exc.detail()}, status_code=exc.status)

    @app.post("/projects", status_code=201, response_model=ProjectOutput)
    def create_project(body: ProjectInput):
        if not body.name.isprintable():
            raise Problem("INVALID_PROJECT_NAME", "Project name contains invalid characters")
        with sessions.begin() as db:
            project = Project(name=body.name, config=body.model_dump(mode="json")["config"])
            db.add(project)
            db.flush()
            return project

    @app.get("/projects", response_model=list[ProjectSummary])
    def list_projects(offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=100)):
        latest = select(AutomaticApplication.id).where(AutomaticApplication.project_id == Project.id).order_by(
            AutomaticApplication.created_at.desc(), AutomaticApplication.id.desc()).limit(1).correlate(Project).scalar_subquery()
        with sessions() as db:
            rows = db.execute(select(Project, latest).order_by(Project.created_at, Project.id).offset(offset).limit(limit))
            return [{"id": row.id, "name": row.name, "status": row.status, "created_at": row.created_at,
                     "automatic_application_id": automatic_id} for row, automatic_id in rows]

    @app.post("/projects/{project_id}/files", status_code=201, response_model=SourceOutput)
    def upload(project_id: UUID, file: Annotated[UploadFile, File()], response: Response):
        source, created = intake.register(project_id, file.filename or "", file.file)
        if not created:
            response.status_code = 200
        return source

    @app.get("/projects/{project_id}")
    def project_details(project_id: UUID):
        with sessions() as db:
            return project_output(require_project(db, project_id))

    @app.patch("/projects/{project_id}")
    def project_settings(project_id: UUID, body: WorkspaceUpdate):
        with sessions.begin() as db:
            return update_workspace(db, project_id, body)

    @app.delete("/projects/{project_id}/files/{source_id}", response_model=SourceOutput)
    def remove_file(project_id: UUID, source_id: UUID):
        with sessions.begin() as db:
            source = archive_source(db, project_id, source_id, True)
            return SourceOutput.model_validate(source).model_copy(update={"archived": True})

    @app.post("/projects/{project_id}/files/{source_id}/restore", response_model=SourceOutput)
    def restore_file(project_id: UUID, source_id: UUID):
        with sessions.begin() as db:
            return archive_source(db, project_id, source_id, False)

    @app.get("/projects/{project_id}/files", response_model=list[SourceOutput])
    def files(project_id: UUID, include_archived: bool = False):
        with sessions() as db:
            hidden = archived_ids(require_project(db, project_id).config)
            rows = db.scalars(select(SourceFile).filter_by(
                project_id=project_id
            ).order_by(SourceFile.original_name, SourceFile.version))
            return [SourceOutput.model_validate(row).model_copy(update={"archived": str(row.id) in hidden})
                    for row in rows if include_archived or str(row.id) not in hidden]

    @app.get("/projects/{project_id}/runs", response_model=list[RunOutput])
    def project_runs(project_id: UUID, stage: str | None = None,
                     offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=100)):
        with sessions() as db:
            require_project(db, project_id)
            query = select(Job).filter_by(project_id=project_id)
            if stage:
                query = query.filter_by(stage=stage)
            return list(db.scalars(query.order_by(Job.created_at.desc(), Job.id).offset(offset).limit(limit)))

    @app.get("/projects/{project_id}/knowledge-corpora")
    def knowledge_corpora(project_id: UUID):
        from backend.app.db import KnowledgeCorpus
        from backend.app.knowledge_corpus import corpus_version
        with sessions() as db:
            require_project(db, project_id)
            rows = db.scalars(select(KnowledgeCorpus).where(
                (KnowledgeCorpus.project_id == project_id) | KnowledgeCorpus.project_id.is_(None),
            ).order_by(KnowledgeCorpus.name, KnowledgeCorpus.version))
            return [corpus_version(row) for row in rows]

    @app.post("/projects/{project_id}/knowledge-corpora", status_code=201)
    def add_knowledge_corpus(project_id: UUID, body: CorpusInput):
        from backend.app.knowledge_corpus import import_corpus
        if body.project_id != project_id:
            raise Problem("CORPUS_PROJECT_MISMATCH", "Import into the selected project", 422)
        with sessions.begin() as db:
            require_project(db, project_id, lock=True)
            return import_corpus(db, body)

    @app.post("/projects/{project_id}/runs", status_code=202, response_model=RunOutput)
    def enqueue(project_id: UUID, body: RunInput, response: Response):
        job = intake.enqueue(project_id, body.source_ids)
        if job.status in {"SUCCEEDED", "FAILED"}:
            response.status_code = 200
        return job

    @app.get("/runs/{run_id}", response_model=RunOutput)
    def run(run_id: UUID):
        with sessions() as db:
            job = db.get(Job, run_id)
            if job is None:
                raise Problem("RUN_NOT_FOUND", "Run does not exist", 404)
            return job

    @app.post("/projects/{project_id}/automatic-applications", status_code=202)
    def automatic_application(project_id: UUID, body: RunInput):
        from backend.app.automatic_applications import start_application
        return start_application(sessions, storage, project_id, body.source_ids,
                                 extractor_version=extractor_version)

    @app.get("/projects/{project_id}/automatic-applications/{application_id}")
    def automatic_application_state(project_id: UUID, application_id: UUID):
        from backend.app.automatic_applications import application_row, application_output
        with sessions() as db:
            return application_output(db, application_row(db, project_id, application_id))

    @app.post("/projects/{project_id}/automatic-applications/{application_id}/retry")
    def retry_automatic_application(project_id: UUID, application_id: UUID):
        from backend.app.automatic_applications import application_row, application_output, begin_document_version
        with sessions.begin() as db:
            require_project(db, project_id, lock=True)
            item = application_row(db, project_id, application_id)
            if item.status not in {"FAILED", "NEEDS_REVIEW"}:
                raise Problem("AUTOMATIC_RETRY_UNAVAILABLE", "This draft is not awaiting retry", 409)
            begin_document_version(db, item)
            item.workflow = {key: value for key, value in item.workflow.items() if key != 'fallback_render_id'}
            phase = item.workflow["phase"]
            if phase == "render":
                from backend.app.automatic_draft import enqueue_automatic_render
                state = {key: value for key, value in item.workflow.items() if key != "render_id"}
                state["phase"] = "validation"
                job = enqueue_automatic_render(db, item, state, llm_version=extractor_version)
                item.workflow = {**item.workflow, "render_id": str(job.id)}
            job_ids = item.workflow.get(f"{phase}_ids", [])
            if item.workflow.get(f"{phase}_id"):
                job_ids = [item.workflow[f"{phase}_id"]]
            for job_id in job_ids:
                job = db.get(Job, UUID(job_id), with_for_update=True)
                if job.status == "FAILED":
                    job.status, job.attempts, job.error, job.lease_until = "QUEUED", 0, None, None
            item.status, item.issue = "PROCESSING", None
            return application_output(db, item)

    @app.post("/runs/{run_id}/parse", status_code=202, response_model=RunOutput)
    def parse(run_id: UUID, response: Response, body: ParseSettings | None = None):
        with sessions.begin() as db:
            job = enqueue_parse(db, run_id, body, extractor_version)
            if job.status in {"SUCCEEDED", "FAILED"}:
                response.status_code = 200
            return job

    @app.post("/runs/{run_id}/prepare", status_code=202, response_model=RunOutput)
    def prepare(run_id: UUID, response: Response):
        with sessions.begin() as db:
            job = enqueue_discovery(db, run_id, extractor_version=extractor_version)
            if job.status in {"SUCCEEDED", "FAILED"}:
                response.status_code = 200
            return job

    discovery_path = "/projects/{project_id}/discovery-runs/{run_id}"

    @app.get(discovery_path + "/questions")
    def discovery_questions(project_id: UUID, run_id: UUID):
        with sessions() as db:
            return discovery_reviews.review_state(db, project_id, run_id)

    @app.post(discovery_path + "/answers", status_code=201)
    def discovery_answers(project_id: UUID, run_id: UUID, body: DiscoveryReviewInput):
        with sessions.begin() as db:
            return discovery_reviews.save_review(db, project_id, run_id, body)

    @app.get("/runs/{run_id}/records")
    def records(
        run_id: UUID,
        source_id: UUID | None = None,
        issues_only: bool = False,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        with sessions() as db:
            job = require_parse_run(db, run_id)
            if job.status != "SUCCEEDED":
                raise Problem("PARSE_NOT_PUBLISHED", "Parse results are unavailable", 409,
                              stage="parse")
            query = record_query().where(
                ExtractedRecord.run_id == run_id, ExtractedRecord.project_id == job.project_id,
            )
            if source_id is not None:
                query = query.where(ExtractedRecord.source_file_id == source_id)
            if issues_only:
                query = query.where(ExtractedRecord.status != "EXTRACTED")
            query = query.order_by(ExtractedRecord.source_file_id, ExtractedRecord.ordinal)
            return [record_output(*row) for row in db.execute(query.offset(offset).limit(limit))]

    @app.post("/runs/{run_id}/match", status_code=202, response_model=RunOutput)
    def match_run(run_id: UUID, response: Response, body: MatchSettings | None = None):
        with sessions.begin() as db:
            job = enqueue_match(db, run_id, body)
            if job.status in {"SUCCEEDED", "FAILED"}:
                response.status_code = 200
            return job

    @app.get("/projects/{project_id}/matches")
    def matches(
        project_id: UUID,
        run_id: UUID,
        status: Status | None = None,
        relation: Relation | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        with sessions() as db:
            job = db.get(Job, run_id)
            if job is None or job.project_id != project_id or job.stage != MATCH_STAGE:
                raise Problem("MATCH_RUN_NOT_FOUND", "Match run does not exist", 404,
                              stage=MATCH_STAGE)
            if job.status != "SUCCEEDED":
                raise Problem("MATCH_NOT_PUBLISHED", "Match results are unavailable", 409,
                              stage=MATCH_STAGE)
            query = select(MatchDecision).where(
                MatchDecision.project_id == project_id, MatchDecision.run_id == run_id,
            )
            if status is not None:
                query = query.where(MatchDecision.status == status)
            if relation is not None:
                query = query.where(MatchDecision.relation == relation)
            query = query.order_by(MatchDecision.record_id)
            return [
                {"id": item.id, "parse_run_id": item.parse_run_id, "relation": item.relation,
                 "status": item.status, "rule_version": job.implementation, **item.details}
                for item in db.scalars(query.offset(offset).limit(limit))
            ]

    review_path = "/projects/{project_id}/match-runs/{run_id}/reviews"

    @app.get(review_path)
    def review_cases(
        project_id: UUID, run_id: UUID,
        status: review.ReviewStatus | Literal["CONFLICT", "MISSING"] | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ):
        with sessions() as db:
            return review.list_cases(db, review.match_run(db, project_id, run_id),
                                     status, offset, limit)

    @app.get(review_path + "/{decision_id}")
    def review_case(
        project_id: UUID, run_id: UUID, decision_id: UUID,
        query: Annotated[review.Label, Query()] | None = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        suggest: bool = False,
    ):
        with sessions() as db:
            job = review.match_run(db, project_id, run_id)
            case = review.decision_for(db, job, decision_id)
            data = review.context(db, job, case, query, limit)
            if suggest:
                data["suggestion"] = review.suggestions(db, job, case, data, suggestion_port)
            return data

    @app.post(review_path + "/{decision_id}", status_code=201)
    def review_decision(project_id: UUID, run_id: UUID, decision_id: UUID, body: review.ReviewInput):
        with sessions.begin() as db:
            job = review.match_run(db, project_id, run_id, lock=True)
            case = review.decision_for(db, job, decision_id)
            entry = review.save_review(db, job, case, body)
            return review.review_output(entry)

    @app.post("/projects/{project_id}/match-runs/{run_id}/analyze",
              status_code=202, response_model=RunOutput)
    def analyze(project_id: UUID, run_id: UUID, response: Response,
                body: AnalysisSettings | None = None):
        with sessions.begin() as db:
            job = enqueue_analysis(db, project_id, run_id, body)
            if job.status in {"SUCCEEDED", "FAILED"}:
                response.status_code = 200
            return job

    @app.get("/projects/{project_id}/analyses")
    def analyses(
        project_id: UUID,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ):
        with sessions() as db:
            require_project(db, project_id)
            rows = db.execute(select(Job.id, Job.result, Job.created_at).join(
                ChemicalAnalysis, ChemicalAnalysis.id == Job.id,
            ).where(Job.project_id == project_id).order_by(
                Job.created_at.desc(), Job.id,
            ).offset(offset).limit(limit))
            return [{"id": key, "created_at": created, **result} for key, result, created in rows]

    @app.get("/projects/{project_id}/analyses/{analysis_id}")
    def analysis(project_id: UUID, analysis_id: UUID):
        with sessions() as db:
            item = db.scalar(select(ChemicalAnalysis).filter_by(id=analysis_id, project_id=project_id))
            if item is None:
                raise Problem("ANALYSIS_NOT_FOUND", "Published chemical analysis does not exist", 404)
            return {"id": item.id, "dataset_revision_id": item.dataset_revision_id, **item.payload}

    @app.get("/projects/{project_id}/dataset-revisions/{revision_id}")
    def dataset_revision(project_id: UUID, revision_id: UUID):
        with sessions() as db:
            item = db.scalar(select(DatasetRevision).filter_by(id=revision_id, project_id=project_id))
            if item is None:
                raise Problem("DATASET_NOT_FOUND", "Dataset revision does not exist", 404)
            return {"id": item.id, "input_hash": item.input_hash,
                    "config_hash": item.config_hash, "manifest": item.manifest}

    @app.post("/projects/{project_id}/analyses/{analysis_id}/markush",
              status_code=202, response_model=RunOutput)
    def markush(project_id: UUID, analysis_id: UUID, body: MarkushSettings, response: Response):
        with sessions.begin() as db:
            job = enqueue_markush(db, project_id, analysis_id, body)
            if job.status in {"SUCCEEDED", "FAILED"}:
                response.status_code = 200
            return job

    @app.get("/projects/{project_id}/markush-variants")
    def markush_variants(
        project_id: UUID, run_id: UUID,
    ):
        with sessions() as db:
            job = db.scalar(select(Job).filter_by(project_id=project_id, id=run_id, stage=MARKUSH_STAGE))
            if job is None:
                raise Problem("MARKUSH_RUN_NOT_FOUND", "Markush run does not exist", 404,
                              stage=MARKUSH_STAGE)
            if job.status != "SUCCEEDED":
                raise Problem("MARKUSH_NOT_PUBLISHED", "Markush results are unavailable", 409,
                              stage=MARKUSH_STAGE)
            rows = db.scalars(select(MarkushVariant).filter_by(
                project_id=project_id, run_id=run_id,
            ).order_by(MarkushVariant.level))
            return {"run_id": run_id, "project_id": project_id, "config_hash": job.config_hash,
                    **job.result, "variants": [{"id": item.id, **item.payload} for item in rows]}

    validation_path = "/projects/{project_id}/markush-runs/{run_id}/validation"

    @app.post(validation_path, status_code=202, response_model=RunOutput)
    def validate_markush(project_id: UUID, run_id: UUID, response: Response):
        with sessions.begin() as db:
            job = enqueue_validation(db, project_id, run_id)
            if job.status in {"SUCCEEDED", "FAILED"}:
                response.status_code = 200
            return job

    @app.get(validation_path)
    def markush_validation(project_id: UUID, run_id: UUID):
        with sessions() as db:
            return review_state(db, project_id, run_id)

    @app.post("/projects/{project_id}/markush-variants/{variant_id}/decision",
              status_code=201, response_model=ReviewOutput)
    def markush_decision(project_id: UUID, variant_id: UUID, body: ReviewInput):
        with sessions.begin() as db:
            return save_review(db, project_id, variant_id, body)

    from backend.app.markush_review import ApprovalSetInput

    @app.post("/projects/{project_id}/markush-runs/{run_id}/approval-sets", status_code=201)
    def approve_formula_set(project_id: UUID, run_id: UUID, body: ApprovalSetInput):
        from backend.app.markush_review import variant_for
        with sessions.begin() as db:
            primary = variant_for(db, project_id, body.variant_ids[0])
            if primary.run_id != run_id:
                raise Problem("FORMULA_SET_RUN_MISMATCH", "Select formulas from this run", 422)
            return save_review(db, project_id, primary.id, ReviewInput(
                decision="APPROVE", expected_version=body.expected_version,
                validation_id=body.validation_id, reviewer_id=body.reviewer_id,
                rationale=body.rationale, additional_variant_ids=body.variant_ids[1:],
                formula_uses=body.formula_uses, formula_rationales=body.formula_rationales,
                formula_criteria=body.formula_criteria))

    drafts_path = "/projects/{project_id}/drafts"

    from backend.app.patent_types import BlockRegenerate

    @app.post(drafts_path + "/{draft_id}/blocks/{block_id}/regenerate", status_code=201)
    def regenerate_draft_block(project_id: UUID, draft_id: UUID, block_id: str, body: BlockRegenerate):
        from backend.app.patent_drafts import regenerate_block
        with sessions.begin() as db:
            return regenerate_block(db, project_id, draft_id, block_id, body)

    @app.get(drafts_path + "/{draft_id}/plan")
    def draft_plan(project_id: UUID, draft_id: UUID):
        from backend.app.db import DraftCheckpoint
        with sessions() as db:
            job = db.scalar(select(Job).filter_by(project_id=project_id, id=draft_id,
                                                stage="patent_draft"))
            if job is None:
                raise Problem("DRAFT_NOT_FOUND", "Draft job does not exist", 404)
            rows = list(db.scalars(select(DraftCheckpoint).filter_by(project_id=project_id,
                                                                    run_id=draft_id)))
            plan = next((row.payload for row in rows if row.block_id == "$plan"), None)
            ready = {row.block_id.removeprefix("block:") for row in rows
                     if row.block_id.startswith("block:")}
            return {"run_id": draft_id, "status": job.status, "plan": plan,
                    "completed_block_ids": sorted(ready)}

    @app.post(drafts_path + "/{draft_id}/resume", status_code=202)
    def resume_draft(project_id: UUID, draft_id: UUID):
        from backend.app.markush_review import require_approved_markush
        with sessions.begin() as db:
            require_project(db, project_id, lock=True)
            job = db.scalar(select(Job).filter_by(project_id=project_id, id=draft_id,
                                                stage="patent_draft").with_for_update())
            if job is None:
                raise Problem("DRAFT_NOT_FOUND", "Draft job does not exist", 404)
            require_approved_markush(db, project_id, UUID(job.config["request"]["approval_id"]))
            if job.status != "FAILED":
                raise Problem("DRAFT_NOT_FAILED", "Only a failed draft can be resumed", 409)
            job.status, job.attempts, job.error, job.lease_until = "QUEUED", 0, None, None
            return {"run_id": job.id, "status": job.status}

    @app.post(drafts_path, status_code=202, response_model=RunOutput)
    def create_draft(project_id: UUID, body: DraftRequest, response: Response):
        with sessions.begin() as db:
            job = enqueue_draft(db, project_id, body, llm_version=extractor_version)
            if job.status in {"SUCCEEDED", "FAILED"}:
                response.status_code = 200
            return job

    @app.get(drafts_path)
    def drafts(project_id: UUID, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        with sessions() as db:
            return list_drafts(db, project_id, limit, offset)

    @app.get(drafts_path + "/{draft_id}")
    def draft(project_id: UUID, draft_id: UUID, version: int | None = Query(None, ge=1)):
        with sessions() as db:
            return get_draft(db, project_id, draft_id, version)

    @app.get(drafts_path + "/{draft_id}/preview-document", response_class=Response,
             responses={200: {"content": {DOCX_MEDIA_TYPE: {}, PDF_MEDIA_TYPE: {}}}})
    def automatic_preview_document(project_id: UUID, draft_id: UUID, version: int = Query(ge=1),
                                   format: DocumentFormat = "docx"):
        from backend.app.automatic_applications import application_row, get_automatic_draft
        from backend.app.patent_docx import assemble_docx
        from backend.app.patent_english import stored_transform
        with sessions() as db:
            item = application_row(db, project_id, draft_id)
            payload = get_automatic_draft(db, item, version)
        if payload.get('material_document'):
            from backend.app.material_document import assemble_available
            content = assemble_available(payload)
        else:
            content = assemble_docx(payload, "en", text_transform=stored_transform(payload))
        return document_response(content, f"automatic-draft-{draft_id}-v{version}", format)

    @app.patch(drafts_path + "/{draft_id}", status_code=201)
    def revise_draft(project_id: UUID, draft_id: UUID, body: DraftEdit):
        with sessions.begin() as db:
            return edit_draft(db, project_id, draft_id, body)

    exports_path = drafts_path + "/{draft_id}/exports"
    export_path = exports_path + "/{validation_id}"

    @app.post(exports_path, status_code=202, response_model=RunOutput)
    def validate_export(project_id: UUID, draft_id: UUID, body: ExportRequest, response: Response):
        with sessions.begin() as db:
            job = enqueue_export(db, project_id, draft_id, body)
            if job.status in {"SUCCEEDED", "FAILED"}:
                response.status_code = 200
            return job

    @app.get(export_path)
    def export_report(project_id: UUID, draft_id: UUID, validation_id: UUID):
        with sessions() as db:
            return report_output(db, export_job(db, project_id, draft_id, validation_id))

    @app.post(export_path + "/acceptance")
    def finalize_export(project_id: UUID, draft_id: UUID, validation_id: UUID,
                        body: ExportAcceptance):
        with sessions.begin() as db:
            return accept_export(db, storage, project_id, draft_id, validation_id, body)

    @app.get(export_path + "/document", response_class=Response,
             responses={200: {"content": {DOCX_MEDIA_TYPE: {}, PDF_MEDIA_TYPE: {}}}})
    def download_document(project_id: UUID, draft_id: UUID, validation_id: UUID,
                          format: DocumentFormat = "docx"):
        with sessions() as db:
            content, version = read_export(db, storage, project_id, draft_id, validation_id)
        return document_response(content, f"patent-{draft_id}-v{version}", format)

    @app.get("/projects/{project_id}/issues")
    def issues(project_id: UUID):
        with sessions() as db:
            require_project(db, project_id)
            uploads = db.scalars(select(Issue).filter_by(project_id=project_id).order_by(
                Issue.created_at, Issue.id,
            ))
            result = [
                {"id": item.id, "stage": "intake", "code": item.code,
                 "message": item.message, "original_name": item.original_name}
                for item in uploads
            ]
            failures = db.scalars(select(Job).filter_by(
                project_id=project_id, status="FAILED"
            ).order_by(Job.created_at, Job.id))
            result.extend({"run_id": job.id, **job.error} for job in failures)
            return result

    @app.post("/projects/{project_id}/context-runs", status_code=202, response_model=RunOutput)
    def context_run(project_id: UUID, body: ContextRequest, response: Response):
        with sessions.begin() as db:
            job = enqueue_context(db, project_id, body, llm_version=extractor_version,
                                  embedding_version=embedding_version)
            if job.status in {"SUCCEEDED", "FAILED"}:
                response.status_code = 200
            return job

    @app.get("/projects/{project_id}/context-runs/{run_id}", response_model=ContextBundle)
    def context_result(project_id: UUID, run_id: UUID):
        with sessions() as db:
            return published_context(db, project_id, run_id)

    return app


def app_factory() -> FastAPI:
    from backend.app.local_llm import configured_embeddings, configured_extractor
    from backend.app.runtime import runtime

    sessions, storage = runtime()
    extractor = configured_extractor()
    embeddings = configured_embeddings()
    return create_app(sessions, storage, os.environ["CHIMRAR_API_TOKEN"],
                      extractor_version=extractor.version if extractor else None,
                      embedding_version=embeddings.version if embeddings else None)
