import logging
from copy import deepcopy
from time import monotonic
from uuid import UUID

from sqlalchemy import func, literal, select, union_all
from sqlalchemy.orm import Session, load_only

from backend.app.db import DatasetRevision, ExtractedRecord, Job, PatentDraft
from backend.app.draft_checkpoints import CheckpointStore
from backend.app.domain import Problem
from backend.app.intake import digest, require_project
from backend.app.knowledge import enabled, published_context
from backend.app.knowledge_types import ContextBundle
from backend.app.llm import LLMPort
from backend.app.markush_review import ApprovedMarkush, require_approved_markush
from backend.app.patent_generation import CAPTIONS, build_draft, require_formula_depiction, selected_synthesis
from backend.app.patent_prose import PROMPT_VERSION, summary_suggestion
from backend.app.patent_types import IMPLEMENTATION, STAGE, TEMPLATE_VERSION, DraftEdit, DraftRequest
from backend.app.worker import Worker

logger = logging.getLogger(__name__)


def problem(code: str, message: str, status: int = 409) -> Problem:
    return Problem(code, message, status, stage=STAGE)


def contexts_for(db: Session, project_id: UUID, settings: DraftRequest) -> dict[str, ContextBundle]:
    requested = {name: settings.external_sections[name] for name in ("TECHNICAL FIELD", "BACKGROUND")
                 if name in settings.external_sections}
    requested.update({str(run_id): run_id for run_id in settings.drafting_context_ids})
    if requested and not enabled(require_project(db, project_id).config):
        raise problem("DRAFT_CONTEXT_DISABLED", "External context is disabled for this project")
    contexts = {}
    for destination, run_id in requested.items():
        context = published_context(db, project_id, run_id)
        if (context.purpose != "PATENT_DRAFT" or context.status != "VERIFIED"
                or context.corpus is None or not context.citations):
            raise problem("DRAFT_CONTEXT_UNVERIFIED", "Select verified drafting context", 422)
        if destination in settings.external_sections and any(
            citation.kind == "REGULATION" for citation in context.citations
        ):
            raise problem("DRAFT_REGULATION_IN_SECTION", "Use drafting_context_ids for regulations", 422)
        contexts[destination] = context
    return contexts


def context_hashes(contexts: dict[str, ContextBundle]) -> dict[str, str]:
    return {key: digest(value.model_dump(mode="json")) for key, value in contexts.items()}


def enqueue_draft(db: Session, project_id: UUID, settings: DraftRequest,
                  *, llm_version: str | None = None) -> Job:
    from backend.app.patent_english import VERSION as ENGLISH_VERSION, require_english
    if settings.language != "en":
        raise problem("ENGLISH_DOCUMENT_REQUIRED", "Patent documents must be generated in English.", 422)
    if settings.title:
        require_english(settings.title)
    resolved = require_approved_markush(db, project_id, settings.approval_id)
    require_formula_depiction(resolved.model)
    for member in resolved.members:
        from backend.app.markush_types import MarkushModel
        require_formula_depiction(MarkushModel.model_validate(member["model"]))
    approval = resolved.approval
    revision = db.get(DatasetRevision, approval.dataset_revision_id)
    config = {
        "request": settings.model_dump(
            mode="json", exclude=None if settings.drafting_context_ids else {"drafting_context_ids"},
        ),
        "template_version": TEMPLATE_VERSION,
        "generation_version": "formula-sets-checkpoints-v1",
        "llm_version": llm_version,
        "english_rendering_version": ENGLISH_VERSION,
        "prompt_version": PROMPT_VERSION if settings.suggest_prose else None,
        "context_hashes": context_hashes(contexts_for(db, project_id, settings)),
    }
    key = dict(project_id=project_id, stage=STAGE, implementation=IMPLEMENTATION,
               input_hash=digest({"revision": revision.input_hash,
                                  "approval_id": str(approval.id), "variant": approval.variant_hash}),
               config_hash=digest(config))
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        job = Job(**key, config=config, inputs=revision.manifest["source_versions"])
        db.add(job)
        db.flush()
    return job


def pinned_synthesis(db: Session, revision: DatasetRevision, compound_ids: set[str]) -> dict:
    links = selected_synthesis(revision.manifest, compound_ids)
    records = {}
    for start in range(0, len(links), 500):
        ids = [UUID(link["record_id"]) for link in links[start:start + 500]]
        records.update({str(record.id): record for record in db.scalars(
            select(ExtractedRecord).where(ExtractedRecord.project_id == revision.project_id,
                                         ExtractedRecord.run_id == UUID(revision.manifest["parse_run_id"]),
                                         ExtractedRecord.id.in_(ids)),
        )})
    result = {}
    for link in links:
        key = link["record_id"]
        record = records.get(key)
        if (record is None or str(record.evidence_id) != link["evidence_id"]
                or str(record.source_file_id) != link["source_file_id"]
                or record.record_type not in {"synthesis", "synthesis_stage", "table_row"}):
            raise problem("DRAFT_SYNTHESIS_MISMATCH", "A confirmed record is unavailable in the revision")
        result[key] = record.normalized_payload.get("fields", {})
    return result


def draft_status(db: Session, draft: PatentDraft) -> dict:
    try:
        require_approved_markush(db, draft.project_id, draft.approval_id)
        return {"status": "REVIEW_REQUIRED", "stale_reason": None}
    except Problem as exc:
        if exc.status not in {404, 409}:
            raise
        return {"status": "STALE", "stale_reason": exc.code}


def draft_row(db: Session, project_id: UUID, draft_id: UUID, version: int | None) -> PatentDraft:
    query = select(PatentDraft).filter_by(project_id=project_id, id=draft_id)
    if version is not None:
        query = query.filter_by(version=version)
    row = db.scalar(query.order_by(PatentDraft.version.desc()).limit(1))
    if row is None:
        raise problem("DRAFT_NOT_FOUND", "Draft version does not exist", 404)
    return row


def draft_output(row: PatentDraft, status: dict) -> dict:
    return {"id": row.id, "run_id": row.id, "version": row.version, "project_id": row.project_id,
            "approval_id": row.approval_id, "dataset_revision_id": row.dataset_revision_id,
            "created_at": row.created_at, **status}


def list_drafts(db: Session, project_id: UUID, limit: int, offset: int) -> list[dict]:
    from backend.app.db import AutomaticApplication
    from backend.app.automatic_applications import automatic_summary, has_published_document
    require_project(db, project_id, lock=True)
    latest = select(PatentDraft.id, func.max(PatentDraft.version).label("version")).where(
        PatentDraft.project_id == project_id,
    ).group_by(PatentDraft.id).subquery()
    manual = select(PatentDraft.id.label("id"), PatentDraft.created_at.label("created_at"), literal(False).label("automatic")).join(
        latest, (latest.c.id == PatentDraft.id) & (latest.c.version == PatentDraft.version),
    )
    automatic = select(AutomaticApplication.id.label("id"), AutomaticApplication.created_at.label("created_at"), literal(True).label("automatic")).where(AutomaticApplication.project_id == project_id, has_published_document())
    combined = union_all(manual, automatic).subquery()
    selected = db.execute(select(combined).order_by(combined.c.created_at.desc(), combined.c.id).limit(limit).offset(offset))
    result, statuses = [], {}
    for key, _, auto in selected:
        if auto:
            result.append(automatic_summary(db, db.get(AutomaticApplication, key))[0])
        else:
            row = db.scalar(select(PatentDraft).filter_by(project_id=project_id, id=key)
                .options(load_only(PatentDraft.project_id, PatentDraft.approval_id,
                                   PatentDraft.dataset_revision_id, PatentDraft.created_at))
                .order_by(PatentDraft.version.desc()).limit(1))
            if row.approval_id not in statuses:
                statuses[row.approval_id] = draft_status(db, row)
            result.append(draft_output(row, statuses[row.approval_id]))
    return result


def get_draft(db: Session, project_id: UUID, draft_id: UUID, version: int | None) -> dict:
    from backend.app.db import AutomaticApplication
    from backend.app.automatic_applications import get_automatic_draft
    automatic = db.get(AutomaticApplication, draft_id)
    if automatic and automatic.project_id == project_id:
        return get_automatic_draft(db, automatic, version)
    from backend.app.markush_risk import draft_formula_priorities
    row = draft_row(db, project_id, draft_id, version)
    status = draft_status(db, row)
    return {**row.payload, **draft_output(row, status),
            "formula_priorities": draft_formula_priorities(db, row, status)}


def edit_draft(db: Session, project_id: UUID, draft_id: UUID, edit: DraftEdit) -> dict:
    from backend.app.db import AutomaticApplication
    from backend.app.automatic_applications import edit_automatic_draft
    automatic = db.get(AutomaticApplication, draft_id)
    if automatic and automatic.project_id == project_id:
        return edit_automatic_draft(db, automatic, edit)
    require_project(db, project_id, lock=True)
    current = draft_row(db, project_id, draft_id, None)
    require_approved_markush(db, project_id, current.approval_id)
    if current.version != edit.expected_version:
        raise problem("STALE_DRAFT_VERSION", "Reload the latest draft version before editing")
    payload = deepcopy(current.payload)
    editable = {block["id"]: block for section in payload["sections"] for block in section["blocks"]
                if block.get("editable")}
    for key, replacement in edit.blocks.items():
        if key not in editable:
            raise problem("DRAFT_BLOCK_READ_ONLY", "Select an editable prose block", 422)
        block = editable[key]
        if (len(set(replacement.fact_ids)) != len(replacement.fact_ids)
                or not set(replacement.fact_ids) <= set(block["allowed_fact_ids"])):
            raise problem("DRAFT_INVALID_FACT_REFS", "Use the allowed facts for this block", 422)
        from backend.app.patent_english import require_english
        require_english(replacement.text)
        block.update(replacement.model_dump(), review_status="REVIEW_REQUIRED")
    from backend.app.patent_english import update_english_block
    for key in edit.blocks:
        update_english_block(payload, editable[key])
    payload["edit"] = {"based_on_version": current.version, "editor_id": edit.editor_id,
                       "rationale": edit.rationale, "changed_block_ids": sorted(edit.blocks)}
    row = PatentDraft(id=current.id, version=current.version + 1, project_id=project_id,
                      approval_id=current.approval_id, dataset_revision_id=current.dataset_revision_id,
                      payload=payload)
    db.add(row)
    db.flush()
    return {**payload, **draft_output(row, {"status": "REVIEW_REQUIRED", "stale_reason": None})}


class LeaseLost(Exception):
    pass


def regenerate_block(db, project_id, draft_id, block_id, request):
    from backend.app.db import DraftCheckpoint
    from backend.app.patent_exports import current_inputs
    current, _, _, _, _, _ = current_inputs(db, project_id, draft_id, request.expected_version)
    saved = db.get(DraftCheckpoint, (draft_id, "block:" + block_id))
    if saved is None or saved.project_id != project_id:
        raise problem("BLOCK_CHECKPOINT_UNAVAILABLE", "No original checkpoint exists for this block")
    if digest(saved.payload) != saved.output_hash:
        raise problem("CHECKPOINT_CORRUPT", "Checkpoint checksum mismatch")
    payload = deepcopy(current.payload)
    found = False
    for section in payload["sections"]:
        for index, item in enumerate(section["blocks"]):
            if item["id"] == block_id:
                section["blocks"][index] = deepcopy(saved.payload)
                from backend.app.patent_english import update_english_block
                update_english_block(payload, section["blocks"][index])
                found = True
    if not found:
        raise problem("DRAFT_BLOCK_NOT_FOUND", "Select a block from the current plan", 404)
    payload["edit"] = {"based_on_version": current.version, "changed_block_ids": [block_id],
                       "editor_id": request.editor_id, "rationale": request.rationale}
    row = PatentDraft(id=current.id, version=current.version + 1, project_id=project_id,
                      approval_id=current.approval_id, dataset_revision_id=current.dataset_revision_id,
                      payload=payload)
    db.add(row)
    db.flush()
    return {**payload, **draft_output(row, {"status": "REVIEW_REQUIRED", "stale_reason": None})}


class DraftWorker(Worker):
    stage = STAGE
    implementation = IMPLEMENTATION

    def __init__(self, sessions, storage, *, llm: LLMPort | None = None, **kwargs):
        super().__init__(sessions, storage, **kwargs)
        self.llm = llm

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

        def require_inputs(db: Session) -> tuple[ApprovedMarkush, dict[str, ContextBundle]]:
            approved = require_approved_markush(db, attempt.project_id, settings.approval_id)
            contexts = contexts_for(db, attempt.project_id, settings)
            if context_hashes(contexts) != attempt.config["context_hashes"]:
                raise problem("DRAFT_CONTEXT_CHANGED", "Queue generation against current context")
            return approved, contexts

        try:
            settings = DraftRequest.model_validate(attempt.config["request"])
            with self.sessions.begin() as db:
                approved, contexts = require_inputs(db)
                approval = approved.approval
                revision = db.get(DatasetRevision, approval.dataset_revision_id)
                manifest = revision.manifest
                if (digest(manifest) != revision.input_hash or manifest["source_versions"] != attempt.inputs
                        or attempt.config["template_version"] != TEMPLATE_VERSION):
                    raise problem("DRAFT_INPUT_VERSION_MISMATCH", "Queue generation with current inputs")
                validation = db.get(Job, approval.validation_id).result
                checked = next(item for item in validation["variants"]
                               if item["variant_id"] == str(approval.variant_id))
                ids = tuple(map(str, approved.compound_ids))
                synthesis = pinned_synthesis(db, revision, set(ids))
            for source in attempt.inputs:
                checkpoint()
                self.storage.verify(source["storage_key"], source["sha256"], source["size"])
            saved = CheckpointStore(self, attempt)
            payload = build_draft(approved.model, ids, str(approval.id), manifest, checked["coverage"],
                                  validation["evidence"], synthesis, settings, contexts, checkpoint,
                                  formula_members=approved.members, artifact_cache=saved.artifact)
            if attempt.config.get("english_rendering_version"):
                from hashlib import sha256
                from backend.app.patent_english import english_content, translate_text
                from backend.app.patent_synthesis_export import load_synthesis_export
                from backend.app.synthesis_routes import stage_dependencies
                translations = {}
                translator = self.llm if (self.llm and self.llm.version == attempt.config["llm_version"]) else None

                def transform(text):
                    checkpoint()
                    translated = translate_text(text, translator, saved.translation, checkpoint)
                    if translated != text:
                        translations[sha256(text.encode()).hexdigest()] = {
                            "source": text, "english": translated, "status": "REQUIRES_EXPERT_REVIEW"}
                    return translated

                stages = load_synthesis_export(manifest, set(ids), self.storage, checkpoint)
                from backend.app.patent_export_types import SynthesisExportIssue
                try:
                    dependencies = stage_dependencies(stages)
                except SynthesisExportIssue as exc:
                    # Preserve a readable draft while final export reports unresolved links.
                    dependencies = {}
                    payload["issues"].append({"code": exc.code, "source": exc.source})
                payload["english_content"] = english_content(
                    payload, transform, stages, dependencies)
                # Also cover standalone claims/prose displayed in the editor.
                for section in payload["sections"]:
                    for item in section["blocks"]:
                        if item.get("text"):
                            transform(item["text"])
                for claim in payload["claims"]:
                    transform(claim["text"])
                payload["english_translations"] = translations
            payload = saved.materialize(payload)
            requested_model = attempt.config["llm_version"]
            if settings.suggest_prose:
                suggestion = None
                if self.llm is not None and self.llm.version == requested_model:
                    suggestion = saved.artifact("$summary-suggestion",
                        {"provider": requested_model, "language": settings.language,
                         "prompt_version": PROMPT_VERSION}, lambda: {"suggestion": summary_suggestion(
                             self.llm, settings.language, CAPTIONS[settings.language]["formula"])
                         })["suggestion"]
                if suggestion is None:
                    payload["issues"].append({"code": "DRAFT_PROSE_SUGGESTION_UNAVAILABLE"})
                else:
                    payload["prose_suggestions"] = [suggestion]
            payload.update(config=attempt.config, generator_version=self.implementation,
                           approved_variant_id=str(approval.variant_id), variant_hash=approval.variant_hash,
                           validation_id=str(approval.validation_id))

            def publish(db):
                require_inputs(db)
                db.add(PatentDraft(id=attempt.job_id, version=1, project_id=attempt.project_id,
                                   approval_id=approval.id, dataset_revision_id=approval.dataset_revision_id,
                                   payload=payload))

            if self.renew(attempt):
                self.finish(attempt, {"draft_id": str(attempt.job_id), "version": 1,
                                      "dataset_revision_id": str(approval.dataset_revision_id)},
                            publish=publish)
        except LeaseLost:
            return True
        except Problem as exc:
            self.finish(attempt, None, exc)
        except Exception as exc:
            logger.error("Patent draft generation failed (%s)", type(exc).__name__)
            self.finish(attempt, None, problem("DRAFT_GENERATION_FAILED", "Draft generation failed", 500))
        return True
