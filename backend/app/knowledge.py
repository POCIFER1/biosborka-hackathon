import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db import Job
from backend.app.domain import Problem
from backend.app.intake import digest, require_project
from backend.app.knowledge_corpus import (
    accessible_corpus, checked_citations, corpus_version, embed_texts, rank_fragments,
)
from backend.app.knowledge_types import (
    IMPLEMENTATION, PROMPT_VERSION, STAGE, Citation, ContextBundle, ContextIssue, ContextRequest,
    Guidance, GuidanceSelection, fallback_for,
)
from backend.app.llm import EmbeddingPort, LLMPort
from backend.app.worker import Attempt, Worker


def enabled(config: dict) -> bool:
    settings = config.get("knowledge")
    return isinstance(settings, dict) and settings.get("enabled") is True


def enqueue_context(
    db: Session, project_id: UUID, request: ContextRequest, *,
    llm_version: str | None = None, embedding_version: str | None = None,
) -> Job:
    project = require_project(db, project_id, lock=True)
    use_corpus = enabled(project.config)
    corpus = accessible_corpus(db, project_id, request.corpus_version_id) if use_corpus else None
    inputs = [corpus_version(corpus).model_dump(mode="json")] if corpus is not None else []
    config = {
        "request": request.model_dump(mode="json"),
        "enabled": use_corpus,
        "embedding_version": embedding_version if corpus is not None and request.semantic else None,
        "llm_version": llm_version if corpus is not None and request.extract_guidance else None,
        "prompt_version": PROMPT_VERSION if corpus is not None and request.extract_guidance else None,
    }
    key = dict(project_id=project_id, stage=STAGE, implementation=IMPLEMENTATION,
               input_hash=digest(inputs), config_hash=digest(config))
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        job = Job(**key, config=config, inputs=inputs)
        db.add(job)
        db.flush()
    return job


def published_context(db: Session, project_id: UUID, run_id: UUID) -> ContextBundle:
    job = db.scalar(select(Job).filter_by(id=run_id, project_id=project_id, stage=STAGE))
    if job is None:
        raise Problem("CONTEXT_RUN_NOT_FOUND", "Context run does not exist", 404, stage=STAGE)
    if job.status != "SUCCEEDED":
        raise Problem("CONTEXT_NOT_PUBLISHED", "Context is not published", 409, stage=STAGE)
    return ContextBundle.model_validate(job.result)


def verified_guidance(
    llm: LLMPort, citations: list[Citation],
) -> tuple[list[Guidance], list[ContextIssue]]:
    by_id = {item.fragment_id: item for item in citations}
    text = json.dumps({"excerpts": [
        {"fragment_id": str(item.fragment_id), "quote": item.quote} for item in citations
    ]}, ensure_ascii=False)
    try:
        result = llm.extract(text=text, schema=GuidanceSelection.model_json_schema(),
                             prompt_version=PROMPT_VERSION)
        selection = GuidanceSelection.model_validate_json(result)
    except (OSError, ValueError, TypeError):
        return [], [ContextIssue(code="GUIDANCE_UNAVAILABLE")]
    if not selection.entries:
        return [], [ContextIssue(code="NO_GUIDANCE")]

    guidance, issues = [], []
    seen = set()
    for entry in selection.entries:
        source = by_id.get(entry.fragment_id)
        start = source.quote.find(entry.quote) if source is not None else -1
        if source is None or start < 0 or source.quote.find(entry.quote, start + 1) >= 0:
            issues.append(ContextIssue(code="GUIDANCE_CITATION_UNVERIFIED",
                                       fragment_id=entry.fragment_id))
            continue
        key = (entry.fragment_id, start, len(entry.quote), entry.kind)
        if key not in seen:
            seen.add(key)
            start += source.start
            guidance.append(Guidance(**entry.model_dump(), start=start, end=start + len(entry.quote)))
    return guidance, issues


class ContextWorker(Worker):
    stage = STAGE
    implementation = IMPLEMENTATION

    def __init__(
        self, sessions, storage, *, llm: LLMPort | None = None,
        embeddings: EmbeddingPort | None = None, **options,
    ):
        super().__init__(sessions, storage, **options)
        self.llm = llm
        self.embeddings = embeddings

    def resolve(self, attempt: Attempt) -> ContextBundle:
        request = ContextRequest.model_validate(attempt.config["request"])
        bundle = ContextBundle(project_id=attempt.project_id, run_id=attempt.job_id,
                               purpose=request.purpose, fallback=fallback_for(request.purpose))
        with self.sessions() as db:
            project = require_project(db, attempt.project_id)
            if not attempt.config["enabled"] or not enabled(project.config):
                bundle.issues.append(ContextIssue(code="RAG_DISABLED"))
                return bundle
            corpus = accessible_corpus(db, attempt.project_id, request.corpus_version_id)
            if corpus is None or [corpus_version(corpus).model_dump(mode="json")] != attempt.inputs:
                bundle.issues.append(ContextIssue(code="CORPUS_UNAVAILABLE"))
                return bundle
            bundle.corpus = corpus_version(corpus)

        vector = None
        if request.semantic:
            expected = attempt.config["embedding_version"]
            if (self.embeddings is not None and self.embeddings.version == expected
                    and corpus.embedding_version == expected):
                bundle.embedding_version = expected
                try:
                    vector = embed_texts(self.embeddings, [request.query])[0]
                except (ValueError, TypeError, OSError, OverflowError):
                    pass
            if vector is None:
                bundle.issues.append(ContextIssue(code="SEMANTIC_UNAVAILABLE"))

        with self.sessions() as db:
            ranking, semantic_ok = rank_fragments(db, corpus, request, vector)
            bundle.citations, rejected = checked_citations(db, corpus, ranking, request.limit)
        if not semantic_ok:
            bundle.issues.append(ContextIssue(code="SEMANTIC_INDEX_INCOMPATIBLE"))
        bundle.issues.extend(ContextIssue(code="SOURCE_CITATION_UNVERIFIED", fragment_id=key)
                             for key in rejected)
        if not bundle.citations:
            bundle.issues.append(ContextIssue(code="NO_VERIFIED_CONTEXT"))
            return bundle
        if request.extract_guidance:
            expected = attempt.config["llm_version"]
            if (self.llm is None or self.llm.version != expected
                    or attempt.config["prompt_version"] != PROMPT_VERSION):
                bundle.issues.append(ContextIssue(code="GUIDANCE_UNAVAILABLE"))
            else:
                bundle.llm_version = expected
                bundle.prompt_version = PROMPT_VERSION
                bundle.guidance, issues = verified_guidance(self.llm, bundle.citations)
                bundle.issues.extend(issues)
        bundle.status = "LIMITED" if bundle.issues else "VERIFIED"
        return bundle

    def run_once(self) -> bool:
        attempt = self.claim()
        if attempt is None:
            return False
        try:
            bundle = self.resolve(attempt)
        except Problem as error:
            self.finish(attempt, None, error)
        else:
            self.finish(attempt, bundle.model_dump(mode="json"))
        return True
