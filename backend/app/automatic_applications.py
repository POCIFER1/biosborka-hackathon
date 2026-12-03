"""Durable upload-to-draft orchestration using the existing processing jobs.

Automatic drafts are candidates. They never create MarkushReview approvals and
cannot pass the expert-controlled filing/export path.
"""
from copy import deepcopy
from uuid import UUID

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import load_only

from backend.app.db import AutomaticApplication, AutomaticDraftVersion, Job, SourceFile
from backend.app.domain import Problem
from backend.app.intake import Intake, digest, require_project

NOTICE = "Automatically generated patent application draft. Expert review is required. This document is not approved for filing."


def published_condition():
    return or_(AutomaticDraftVersion.payload['publication'].as_string() == 'COMPLETE',
        and_(AutomaticDraftVersion.payload['publication'].as_string().is_(None),
             AutomaticApplication.workflow['phase'].as_string() == 'complete',
             AutomaticDraftVersion.version > 1))


def has_published_document():
    return exists(select(AutomaticDraftVersion.application_id).where(
        AutomaticDraftVersion.application_id == AutomaticApplication.id, published_condition()))


def begin_document_version(db, item, payload=None):
    latest = db.scalar(select(AutomaticDraftVersion).filter_by(application_id=item.id)
                       .order_by(AutomaticDraftVersion.version.desc()).limit(1))
    if latest and latest.payload.get('publication') == 'PENDING':
        return latest
    if latest and 'publication' not in latest.payload and item.workflow['phase'] != 'complete':
        # Resume an unfinished run created before final-only publication without
        # exposing its old preliminary payload or requiring another upload.
        latest.payload = {**latest.payload, 'publication': 'PENDING'}
        db.flush()
        return latest
    maximum = db.scalar(select(func.max(AutomaticDraftVersion.version)).join(
        AutomaticApplication, AutomaticApplication.id == AutomaticDraftVersion.application_id)
        .where(AutomaticApplication.project_id == item.project_id, published_condition())) or 0
    value = deepcopy(payload if payload is not None else latest.payload)
    value['publication'] = 'PENDING'
    saved = AutomaticDraftVersion(application_id=item.id, version=maximum + 1, payload=value)
    db.add(saved)
    db.flush()
    return saved


def publish_document(db, item, payload):
    if item.status == 'SUPERSEDED':
        raise Problem('AUTOMATIC_DRAFT_SUPERSEDED', 'Source set changed', 409)
    saved = db.scalar(select(AutomaticDraftVersion).filter_by(application_id=item.id)
                      .order_by(AutomaticDraftVersion.version.desc()).limit(1).with_for_update())
    if saved is None or saved.payload.get('publication') != 'PENDING':
        raise Problem('AUTOMATIC_DOCUMENT_ALREADY_PUBLISHED', 'Start a new document revision', 409)
    saved.payload = {**payload, 'publication': 'COMPLETE'}


def preliminary_payload(sources):
    facts = {f"source:{item.id}": {"kind": "source_document", "source_file_id": str(item.id),
             "source_version": item.version, "original_name": item.original_name,
             "evidence_ids": []} for item in sources}
    keys = list(facts)
    texts = {
        "SUMMARY": "The uploaded source materials are being processed to prepare this patent application draft. Scientific scope has not yet been established.",
        "DETAILED DESCRIPTION": f"The source set contains {len(sources)} documents. Structures, experimental results and candidate formulas will be incorporated only when supported by the processed sources.",
        "EXAMPLES": "Experimental examples will be populated from the available source evidence. No experimental values have been inferred.",
        "CLAIMS": "Proposed claims are pending structural analysis and expert review. No patent scope has been approved.",
        "ABSTRACT": "This preliminary draft records an uploaded set of scientific materials for preparation of a patent application. Its subject matter requires review.",
    }
    sections = [{"name": name, "blocks": [{"id": f"automatic-{index}", "kind": "prose",
                  "text": text, "fact_ids": keys}]} for index, (name, text) in enumerate(texts.items())]
    sections.insert(0, {"name": "DRAFT STATUS", "blocks": [{"id": "automatic-notice", "kind": "prose", "text": NOTICE, "fact_ids": keys}]})
    return {"document_title": "Patent application draft", "sections": sections, "claims": [],
            "fact_map": facts, "evidence": {}, "issues": [{"code": "AUTOMATIC_DRAFT_REVIEW_REQUIRED"}],
            "english_content": [{"kind": "text", "text": "Patent application draft", "style": "Title"},
                *[entry for section in sections for entry in (
                    {"kind": "text", "text": section["name"], "style": "Heading 1"},
                    {"kind": "text", "text": section["blocks"][0]["text"], "style": "Normal"})]],
            "english_translations": {}, "formula_priorities": []}


def start_application(sessions, storage, project_id, source_ids, *, extractor_version=None):
    # Intake has its own short, project-scoped transaction; no processing is performed here.
    intake = Intake(sessions, storage).enqueue(project_id, source_ids)
    ids = sorted(item["id"] for item in intake.inputs)
    key = digest({"sources": intake.inputs, "version": "material-document-final-v5",
                  "extractor_version": extractor_version})
    with sessions.begin() as db:
        require_project(db, project_id, lock=True)
        current = db.scalar(select(AutomaticApplication).filter_by(project_id=project_id, input_hash=key))
        if current is not None and current.status != "SUPERSEDED":
            return application_output(db, current)
        sources = list(db.scalars(select(SourceFile).where(SourceFile.project_id == project_id,
            SourceFile.id.in_([UUID(item) for item in ids])).order_by(SourceFile.original_name)))
        for old in db.scalars(select(AutomaticApplication).where(
            AutomaticApplication.project_id == project_id,
            AutomaticApplication.status.in_(["PROCESSING", "NEEDS_REVIEW", "FAILED", "READY_FOR_REVIEW"]),
        )):
            old.status = "SUPERSEDED"
        if current is not None:
            # Re-selecting a previously processed source set restores its document
            # and edits instead of creating duplicates or losing a completed draft.
            current.status = "READY_FOR_REVIEW" if current.workflow["phase"] == "complete" else "PROCESSING"
            current.issue = None
            return application_output(db, current)
        item = AutomaticApplication(project_id=project_id, input_hash=key, source_ids=ids,
            workflow={"phase": "intake", "intake_id": str(intake.id)}, status="PROCESSING")
        db.add(item)
        db.flush()
        # A 202 response only pins the sources. Parsing and document assembly
        # belong to the resumable worker, outside this project lock/request.
        begin_document_version(db, item, {**preliminary_payload(sources), 'source_document_pending': True})
        db.flush()
        return application_output(db, item)


def application_row(db, project_id, application_id):
    row = db.scalar(select(AutomaticApplication).filter_by(project_id=project_id, id=application_id))
    if row is None:
        raise Problem("AUTOMATIC_APPLICATION_NOT_FOUND", "Automatic application does not exist", 404)
    return row


def application_output(db, row):
    latest = db.execute(select(AutomaticDraftVersion.version,
        AutomaticDraftVersion.payload['publication'].as_string().label('publication'))
        .where(AutomaticDraftVersion.application_id == row.id)
        .order_by(AutomaticDraftVersion.version.desc()).limit(1)).first()
    version = db.scalar(select(func.max(AutomaticDraftVersion.version)).select_from(AutomaticDraftVersion)
        .join(AutomaticApplication, AutomaticApplication.id == AutomaticDraftVersion.application_id)
        .where(AutomaticApplication.id == row.id, published_condition()))
    ready = bool(latest and latest.publication == 'COMPLETE') or bool(
        latest and latest.publication is None and row.workflow['phase'] == 'complete' and latest.version > 1)
    return {"id": row.id, "project_id": row.project_id, "version": version,
            "document_ready": ready,
            "processing": processing_output(db, row) if not ready and row.status != 'SUPERSEDED' else None,
            "status": row.status, "source_ids": row.source_ids,
            "workflow": row.workflow, "issue": row.issue}


def processing_output(db, row):
    phase = row.workflow['phase']
    ids = row.workflow.get(f'{phase}_ids', [])
    if row.workflow.get(f'{phase}_id'):
        ids = [row.workflow[f'{phase}_id']]
    if row.workflow.get('fallback_render_id'):
        phase, ids = 'render', [row.workflow['fallback_render_id']]
    elif phase == 'discovery' and ids:
        discovery = db.get(Job, UUID(ids[0]))
        if discovery and discovery.status == 'SUCCEEDED' and (discovery.result or {}).get('parse_run_id'):
            phase, ids = 'parse', [discovery.result['parse_run_id']]
    jobs = list(db.execute(select(Job.status, Job.lease_until, Job.result['progress'].label('progress')).where(
        Job.project_id == row.project_id, Job.id.in_([UUID(value) for value in ids]))))
    now = db.scalar(select(func.clock_timestamp()))
    active = next((job for job in jobs if job.status == 'RUNNING' and job.lease_until > now), None)
    expired = next((job for job in jobs if job.status == 'RUNNING'), None)
    selected = active or expired
    state = 'RUNNING' if active else 'PAUSED' if expired else 'QUEUED' if any(job.status == 'QUEUED' for job in jobs) else 'FINALIZING'
    progress = selected.progress if selected else None
    if not (isinstance(progress, dict) and all(isinstance(progress.get(key), int) for key in ('total', 'processed', 'included'))
            and 0 <= progress['included'] <= progress['processed'] <= progress['total']):
        progress = None
    return {'state': state, 'stage': phase, 'progress': progress}


def automatic_summary(db, row, version=None):
    query = select(AutomaticDraftVersion).join(AutomaticApplication,
        AutomaticApplication.id == AutomaticDraftVersion.application_id).where(
        AutomaticDraftVersion.application_id == row.id, published_condition()).options(load_only(
        AutomaticDraftVersion.application_id, AutomaticDraftVersion.version, AutomaticDraftVersion.created_at))
    if version is not None:
        query = query.where(AutomaticDraftVersion.version == version)
    saved = db.scalar(query.order_by(AutomaticDraftVersion.version.desc()).limit(1))
    if saved is None:
        pending = db.get(AutomaticDraftVersion, (row.id, version)) if version is not None else db.scalar(
            select(AutomaticDraftVersion).filter_by(application_id=row.id).order_by(AutomaticDraftVersion.version.desc()).limit(1))
        if pending and pending.payload.get('publication') == 'PENDING':
            raise Problem("AUTOMATIC_DRAFT_PROCESSING", "The final document is not available until processing completes", 409)
        raise Problem('DRAFT_NOT_FOUND', 'Draft version does not exist', 404)
    return {"id": row.id, "project_id": row.project_id, "version": saved.version,
            "status": "STALE" if row.status == "SUPERSEDED" else "REVIEW_REQUIRED",
            "approval_id": None, "created_at": saved.created_at,
            "stale_reason": "AUTOMATIC_SOURCE_SET_SUPERSEDED" if row.status == "SUPERSEDED" else None,
            "automatic": application_output(db, row)}, saved


def get_automatic_draft(db, row, version=None):
    summary, saved = automatic_summary(db, row, version)
    from backend.app.markush_risk import automatic_formula_priorities
    return {**saved.payload, **summary,
            "formula_priorities": automatic_formula_priorities(db, row, saved.payload)}


def edit_automatic_draft(db, row, edit):
    from backend.app.patent_english import require_english, update_english_block
    require_project(db, row.project_id, lock=True)
    row = db.get(AutomaticApplication, row.id, with_for_update=True)
    if row.status != "READY_FOR_REVIEW":
        raise Problem("AUTOMATIC_DRAFT_PROCESSING", "Wait for processing or resolve the source questions before editing", 409)
    summary, saved = automatic_summary(db, row)
    if summary["version"] != edit.expected_version:
        raise Problem("STALE_DRAFT_VERSION", "Reload the latest draft version before editing", 409)
    payload = deepcopy(saved.payload)
    blocks = {block["id"]: block for section in payload["sections"] for block in section["blocks"] if block.get("editable")}
    for key, replacement in edit.blocks.items():
        if key not in blocks or not set(replacement.fact_ids) <= set(blocks[key]["allowed_fact_ids"]):
            raise Problem("DRAFT_INVALID_FACT_REFS", "Select an editable block and its supported facts", 422)
        require_english(replacement.text)
        blocks[key].update(replacement.model_dump(), review_status="REVIEW_REQUIRED")
        update_english_block(payload, blocks[key])
    payload["edit"] = {"editor_id": edit.editor_id, "rationale": edit.rationale, "changed_block_ids": sorted(edit.blocks)}
    begin_document_version(db, row, payload)
    publish_document(db, row, payload)
    db.flush()
    return get_automatic_draft(db, row)


class AutomaticApplicationCoordinator:
    def __init__(self, sessions, storage, *, llm=None):
        self.sessions, self.storage, self.llm = sessions, storage, llm

    def run_once(self):
        changed = False
        # Inspect a bounded batch, including parked interpretation questions. Each step
        # only queues/reads jobs. Expensive chemistry and rendering use leased workers.
        with self.sessions() as db:
            ids = list(db.execute(select(AutomaticApplication.id, AutomaticApplication.project_id).where(
                or_(AutomaticApplication.status.in_(["PROCESSING", "NEEDS_REVIEW"]),
                    and_(AutomaticApplication.status == 'FAILED', ~has_published_document()))
            ).order_by(AutomaticApplication.created_at).limit(100)))
        for key, project_id in ids:
            with self.sessions.begin() as db:
                require_project(db, project_id, lock=True)
                item = db.scalar(select(AutomaticApplication).filter_by(id=key).with_for_update(skip_locked=True))
                if item is None or item.status not in {"PROCESSING", "NEEDS_REVIEW", "FAILED"}:
                    continue
                before = (deepcopy(item.workflow), item.status, deepcopy(item.issue))
                try:
                    self.advance(db, item)
                except Problem as error:
                    item.status, item.issue = "NEEDS_REVIEW", error.detail()
                if item.status in {'NEEDS_REVIEW', 'FAILED'} and not application_output(db, item)['document_ready']:
                    from backend.app.automatic_draft import enqueue_automatic_render
                    state = dict(item.workflow)
                    fallback_id = state.get('fallback_render_id')
                    fallback = db.get(Job, UUID(fallback_id)) if fallback_id else None
                    if fallback is None:
                        fallback = enqueue_automatic_render(db, item, {**state, 'fallback': True}, self.llm)
                        item.workflow = {**state, 'fallback_render_id': str(fallback.id)}
                    elif fallback.status == 'FAILED':
                        saved = db.scalar(select(AutomaticDraftVersion).filter_by(application_id=item.id)
                            .order_by(AutomaticDraftVersion.version.desc()).limit(1))
                        value = deepcopy(saved.payload)
                        value['issues'].append({'code': 'DOCUMENT_PROCESSING_FAILED', **(fallback.error or {})})
                        publish_document(db, item, value)
                changed |= before != (item.workflow, item.status, item.issue)
        return changed

    def advance(self, db, item):
        from backend.app.chemical_analysis import enqueue_analysis
        from backend.app.db import ChemicalAnalysis, DiscoveryReview
        from backend.app.discovery_jobs import enqueue_discovery
        from backend.app.markush import enqueue_markush
        from backend.app.markush_types import MarkushSettings
        from backend.app.markush_validation import enqueue_validation
        from backend.app.automatic_draft import enqueue_automatic_render

        state = dict(item.workflow)
        phase = state["phase"]
        latest_document = db.scalar(select(AutomaticDraftVersion).filter_by(application_id=item.id)
            .order_by(AutomaticDraftVersion.version.desc()).limit(1))
        if latest_document and 'publication' not in latest_document.payload and phase != 'complete':
            begin_document_version(db, item)
        if phase in {"intake", "discovery", "parse", "match", "analysis", "render"}:
            job = db.get(Job, UUID(state[f"{phase}_id"]))
            if phase == 'render':
                from backend.app.automatic_draft import VERSION
                if job.implementation != VERSION:
                    state.pop('render_id')
                    replacement = enqueue_automatic_render(db, item, state, self.llm)
                    item.workflow = {**state, 'render_id': str(replacement.id)}
                    item.status, item.issue = 'PROCESSING', None
                    return
            if job.project_id != item.project_id:
                raise Problem("AUTOMATIC_INPUT_MISMATCH", "Processing input belongs to another project", 409)
            if phase == "discovery":
                root = (job.config.get("review") or {}).get("root_run_id", str(job.id))
                latest = db.scalar(select(DiscoveryReview).filter_by(project_id=item.project_id, root_run_id=UUID(root)).order_by(DiscoveryReview.version.desc()).limit(1))
                if latest is not None and latest.next_run_id != job.id:
                    begin_document_version(db, item)
                    state.pop('fallback_render_id', None)
                    state.update(discovery_id=str(latest.next_run_id))
                    item.workflow = state
                    item.status, item.issue = "PROCESSING", None
                    return
            if job.status in {"QUEUED", "RUNNING"}:
                return
            if job.status == "FAILED":
                item.status, item.issue = "FAILED", job.error
                return
            result = job.result or {}
            if phase == "intake":
                next_job = enqueue_discovery(db, job.id, extractor_version=self.llm.version if self.llm else None)
                state.update(phase="discovery", discovery_id=str(next_job.id))
            elif phase == "discovery":
                state["parse_id"] = result["parse_run_id"]
                if result["status"] == "NEEDS_REVIEW":
                    item.workflow = state
                    item.status = "NEEDS_REVIEW"
                    item.issue = ({"code": "SOURCE_STRUCTURES_REQUIRED", "message": "Upload source documents containing chemical structures to continue."}
                        if any(issue["code"] == "NO_STRUCTURES" for issue in result["issues"])
                        else {"code": "SOURCE_INTERPRETATION_REQUIRED", "message": "Review the source interpretation questions to continue."})
                    return
                state["phase"] = "parse"
            elif phase == "parse":
                if not result.get("match_run_id"):
                    raise Problem("AUTOMATIC_MATCH_UNAVAILABLE", "Resolve source interpretation before matching", 409)
                state.update(phase="match", match_id=result["match_run_id"])
            elif phase == "match":
                next_job = enqueue_analysis(db, item.project_id, job.id, None)
                state.update(phase="analysis", analysis_id=str(next_job.id))
            elif phase == "analysis":
                analysis = db.get(ChemicalAnalysis, job.id)
                runs = [enqueue_markush(db, item.project_id, job.id, MarkushSettings(series_name=series["name"]))
                        for series in analysis.payload["series"]]
                state.update(phase="markush", markush_ids=[str(run.id) for run in runs])
            elif phase == "render":
                item.status, item.issue = "READY_FOR_REVIEW", None
                state["phase"] = "complete"
        elif phase in {"markush", "validation"}:
            runs = [db.get(Job, UUID(key)) for key in state[f"{phase}_ids"]]
            failed = next((job for job in runs if job.status == "FAILED"), None)
            if failed is not None:
                item.status, item.issue = "FAILED", failed.error
                return
            if any(job.status != "SUCCEEDED" for job in runs):
                return
            if phase == "markush":
                checks = [enqueue_validation(db, item.project_id, job.id) for job in runs]
                state.update(phase="validation", validation_ids=[str(job.id) for job in checks])
            else:
                job = enqueue_automatic_render(db, item, state, self.llm)
                state.update(phase="render", render_id=str(job.id))
        item.workflow = state
        item.status, item.issue = "PROCESSING" if state["phase"] != "complete" else "READY_FOR_REVIEW", None
