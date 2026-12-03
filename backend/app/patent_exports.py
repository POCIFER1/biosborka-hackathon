import logging
from io import BytesIO
from time import monotonic
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db import DatasetRevision, Job, PatentAcceptance
from backend.app.domain import Problem, StoragePort
from backend.app.intake import digest, require_project
from backend.app.markush_review import require_approved_markush
from backend.app.patent_docx import assemble_docx
from backend.app.patent_drafts import context_hashes, contexts_for, draft_row, pinned_synthesis
from backend.app.patent_export_types import (
    IMPLEMENTATION, STAGE, ExportAcceptance, ExportRequest, SynthesisExportIssue,
)
from backend.app.patent_final_checks import (
    critical, disclosure_gaps, document_object_report, document_objects, validate_draft,
)
from backend.app.patent_generation import build_draft
from backend.app.patent_synthesis_export import load_synthesis_export
from backend.app.patent_types import TEMPLATE_VERSION, DraftRequest
from backend.app.patent_types import IMPLEMENTATION as DRAFT_IMPLEMENTATION
from backend.app.synthesis_completeness import (
    audit_synthesis, completeness_inputs, completeness_issues, completeness_report,
)
from backend.app.synthesis_routes import stage_dependencies
from backend.app.patent_review_types import filing_criteria_gaps
from backend.app.worker import Worker

logger = logging.getLogger(__name__)


def problem(code: str, message: str, status: int = 409) -> Problem:
    return Problem(code, message, status, stage=STAGE)


def current_inputs(db: Session, project_id: UUID, draft_id: UUID, version: int, *,
                   template_version: str = TEMPLATE_VERSION):
    require_project(db, project_id, lock=True)
    draft = draft_row(db, project_id, draft_id, None)
    if draft.version != version:
        raise problem("STALE_DRAFT_VERSION", "Select the latest draft version")
    approved = require_approved_markush(db, project_id, draft.approval_id)
    revision = db.get(DatasetRevision, draft.dataset_revision_id)
    origin = db.get(Job, draft.id)
    if (revision.id != approved.approval.dataset_revision_id
            or digest(revision.manifest) != revision.input_hash
            or origin.implementation != DRAFT_IMPLEMENTATION
            or digest(origin.config) != origin.config_hash
            or origin.config.get("template_version") != template_version):
        raise problem("DRAFT_INPUT_VERSION_MISMATCH", "Regenerate the draft from current inputs")
    settings = DraftRequest.model_validate(origin.config["request"])
    contexts = contexts_for(db, project_id, settings)
    if context_hashes(contexts) != origin.config["context_hashes"]:
        raise problem("DRAFT_CONTEXT_CHANGED", "Regenerate the draft against current context")
    return draft, approved, revision, settings, contexts, origin.config


def enqueue_export(db: Session, project_id: UUID, draft_id: UUID, request: ExportRequest) -> Job:
    draft, _, revision, _, _, _ = current_inputs(db, project_id, draft_id, request.expected_version)
    input_hash = digest(draft.payload)
    config = {"draft_id": str(draft_id), "draft_version": draft.version, "draft_sha256": input_hash,
              "purpose": request.purpose, "jurisdiction": request.jurisdiction,
              "request_revision": str(request.request_revision) if request.request_revision else None}
    key = dict(project_id=project_id, stage=STAGE, implementation=IMPLEMENTATION,
               input_hash=input_hash, config_hash=digest(config))
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        job = Job(**key, config=config, inputs=revision.manifest["source_versions"])
        db.add(job)
        db.flush()
    return job


def export_job(db: Session, project_id: UUID, draft_id: UUID, validation_id: UUID) -> Job:
    job = db.scalar(select(Job).filter_by(project_id=project_id, id=validation_id, stage=STAGE))
    if job is None or job.config.get("draft_id") != str(draft_id):
        raise problem("EXPORT_NOT_FOUND", "Export validation does not exist", 404)
    return job


def report_output(db: Session, job: Job) -> dict:
    acceptance = db.get(PatentAcceptance, job.id)
    return {"validation_id": job.id, "job_status": job.status, "error": job.error,
            "report": job.result, "acceptance": None if acceptance is None else {
                "reviewer_id": acceptance.reviewer_id, "rationale": acceptance.rationale,
                "created_at": acceptance.created_at, "docx_sha256": acceptance.docx_sha256,
            }}


def require_validated(db: Session, project_id: UUID, draft_id: UUID, validation_id: UUID,
                      implementations: tuple[str, ...] = (IMPLEMENTATION,)):
    require_project(db, project_id, lock=True)
    job = export_job(db, project_id, draft_id, validation_id)
    if (job.status != "SUCCEEDED" or job.implementation not in implementations
            or not job.result or job.result["status"] != "PASSED"):
        raise problem("EXPORT_NOT_VALIDATED", "Select a successfully validated draft version")
    template_version = ("patent-sections-v1" if job.implementation == "patent-export-v1"
                        else TEMPLATE_VERSION)
    draft, _, revision, _, _, _ = current_inputs(
        db, project_id, draft_id, job.config["draft_version"], template_version=template_version,
    )
    if (digest(draft.payload) != job.input_hash or job.result["draft_sha256"] != job.input_hash
            or revision.manifest["source_versions"] != job.inputs):
        raise problem("EXPORT_INPUT_CHANGED", "Validate the current draft again")
    return job


def accept_export(
    db: Session, storage: StoragePort, project_id: UUID, draft_id: UUID, validation_id: UUID,
    body: ExportAcceptance,
) -> dict:
    job = require_validated(db, project_id, draft_id, validation_id)
    docx = job.result["docx"]
    storage.verify(docx["sha256"], docx["sha256"], docx["size"])
    existing = db.get(PatentAcceptance, job.id)
    if existing is None:
        db.add(PatentAcceptance(validation_id=job.id, project_id=project_id, draft_id=draft_id,
                                draft_version=job.config["draft_version"], docx_sha256=docx["sha256"],
                                reviewer_id=body.reviewer_id, rationale=body.rationale))
        db.flush()
    elif (existing.reviewer_id != body.reviewer_id or existing.rationale != body.rationale
          or existing.docx_sha256 != docx["sha256"]):
        raise problem("EXPORT_ALREADY_ACCEPTED", "The accepted review is immutable")
    return report_output(db, job)


def read_export(
    db: Session, storage: StoragePort, project_id: UUID, draft_id: UUID, validation_id: UUID,
) -> tuple[bytes, int]:
    job = require_validated(db, project_id, draft_id, validation_id,
                            implementations=(IMPLEMENTATION, "patent-export-v6", "patent-export-v5", "patent-export-v4", "patent-export-v3",
                                             "patent-export-v2", "patent-export-v1"))
    accepted = db.get(PatentAcceptance, job.id)
    docx = job.result["docx"]
    if accepted is None or accepted.docx_sha256 != docx["sha256"]:
        raise problem("EXPORT_ACCEPTANCE_REQUIRED", "Accept the validated version before downloading")
    return storage.read(docx["sha256"], docx["sha256"], docx["size"]), job.config["draft_version"]


class LeaseLost(Exception):
    pass


class ExportWorker(Worker):
    stage = STAGE
    implementation = IMPLEMENTATION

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

        draft_id = UUID(attempt.config["draft_id"])
        version = attempt.config["draft_version"]
        report = {"status": "BLOCKED", "draft_id": str(draft_id), "draft_version": version,
                  "draft_sha256": None, "implementation": IMPLEMENTATION, "issues": []}
        trace = []

        def load(db):
            resolved = current_inputs(db, attempt.project_id, draft_id, version)
            if (resolved[2].manifest["source_versions"] != attempt.inputs
                    or digest(resolved[0].payload) != attempt.config["draft_sha256"]):
                raise problem("EXPORT_INPUT_CHANGED", "Validate the current draft again")
            return resolved

        try:
            with self.sessions.begin() as db:
                draft, approved, revision, settings, contexts, draft_config = load(db)
                ids = tuple(map(str, approved.compound_ids))
                approval = approved.approval
                validation = db.get(Job, approval.validation_id).result
                checked = next(item for item in validation["variants"]
                               if item["variant_id"] == str(approval.variant_id))
                manifest = revision.manifest
                inputs = completeness_inputs(db, revision)
                payload = draft.payload
                report.update(draft_sha256=digest(payload), dataset_revision_id=str(revision.id),
                              dataset_sha256=revision.input_hash, project_id=str(attempt.project_id),
                              markush_approval_id=str(approval.id), variant_id=str(approval.variant_id),
                              variant_sha256=approval.variant_hash,
                              markush_validation_id=str(approval.validation_id),
                              draft_config=draft_config, source_versions=attempt.inputs)
            if inputs:
                trace = audit_synthesis(inputs, manifest, payload, set(ids), self.storage, checkpoint)
                report["synthesis_completeness"] = completeness_report(trace)
                report["issues"].extend(completeness_issues(trace))
                if report["issues"]:
                    self.finish(attempt, report, problem("EXPORT_BLOCKED", "Synthesis completeness failed"))
                    return True
            with self.sessions.begin() as db:
                _, _, revision, _, _, _ = load(db)
                synthesis = pinned_synthesis(db, revision, set(ids))
            expected = build_draft(approved.model, ids, str(approval.id), manifest, checked["coverage"],
                                   validation["evidence"], synthesis, settings, contexts, checkpoint,
                                   formula_members=approved.members)
            if draft_config.get("generation_version"):
                from backend.app.draft_checkpoints import disclosure_plan
                expected["disclosure_plan"] = disclosure_plan(expected)
            report.update(numbering_map=expected["numbering_map"], fact_map=expected["fact_map"],
                          evidence=expected["evidence"])
            if "drafting_references" in expected:
                report["drafting_references"] = expected["drafting_references"]
            report["issues"].extend(validate_draft(payload, expected))
            if (payload.get("config") != draft_config
                    or payload.get("generator_version") != DRAFT_IMPLEMENTATION
                    or payload.get("approved_variant_id") != str(approval.variant_id)
                    or payload.get("variant_hash") != approval.variant_hash
                    or payload.get("validation_id") != str(approval.validation_id)):
                report["issues"].append(critical("DRAFT_METADATA_MISMATCH", "patent_draft",
                                                 "Regenerate the draft from approved inputs."))
            objects = document_objects(expected, payload)
            report["document_completeness"] = document_object_report(objects)
            for item in objects:
                if item["status"] != "READY_FOR_DOCX":
                    report["issues"].append(critical(
                        "DOCUMENT_OBJECT_COUNT_MISMATCH", "patent_draft",
                        "Restore exactly one required object in its canonical block.", **item,
                    ))
            if report["issues"]:
                self.finish(attempt, report, problem("EXPORT_BLOCKED", "Draft validation found issues"))
                return True
            report["fact_usage"] = {block["id"]: block["fact_ids"]
                                    for section in payload["sections"] for block in section["blocks"]}
            report["issues"].extend({**item, "severity": "WARNING"} for item in expected["issues"])
            gaps = disclosure_gaps(payload)
            claim_formula_ids = [item["variant_id"] for item in approved.members
                                 if "CLAIMS" in item["uses"]] or [str(approval.variant_id)]
            criteria_gaps = filing_criteria_gaps(approval.criteria_reviews or {}, claim_formula_ids,
                                                attempt.config.get("jurisdiction", "PCT"))
            report["patent_criteria_reviews"] = approval.criteria_reviews or {}
            report["purpose"] = attempt.config.get("purpose", "STRUCTURAL_DRAFT")
            report["jurisdiction"] = attempt.config.get("jurisdiction", "PCT")
            report["legal_compliance"] = "NOT_DETERMINED"
            report["filing_criteria_gaps"] = criteria_gaps
            report["filing_review"] = {"status": "GAPS_FOUND" if gaps else "EXPERT_REVIEW_REQUIRED",
                                       "gaps": gaps}
            if report["purpose"] == "FILING_REVIEW" and (gaps or criteria_gaps):
                report["issues"].extend(critical(
                    item["code"], "expert_review", "Resolve the pinned disclosure/support gap.",
                    details=item,
                ) for item in [*gaps, *criteria_gaps])
                self.finish(attempt, report, problem("EXPORT_BLOCKED", "Filing review has unresolved gaps"))
                return True
            stages = load_synthesis_export(manifest, set(ids), self.storage, checkpoint)
            dependencies = stage_dependencies(stages)
            for source in attempt.inputs:
                checkpoint()
                self.storage.verify(source["storage_key"], source["sha256"], source["size"])
            from backend.app.patent_english import stored_transform
            transform = stored_transform(payload) if settings.language == "en" else None
            content = assemble_docx(payload, settings.language, stages=stages,
                                    dependencies=dependencies, text_transform=transform)
            for item in objects:
                item["status"] = "RENDERED"
            report["document_completeness"] = document_object_report(objects)
            if dependencies:
                report["verified_synthesis_links"] = [
                    {"record_id": consumer, "material_id": material, "producer_record_id": producer}
                    for consumer, refs in dependencies.items() for material, producer in refs
                ]
            if inputs:
                for entry in trace:
                    if entry["status"] == "PENDING":
                        entry.update(status="RENDERED", reason="DOCX_VERIFIED")
                report["synthesis_completeness"] = completeness_report(trace)
            if stages:
                report["verified_synthesis"] = [
                    {**origin, "schemes": [location for location, _ in schemes]}
                    for _, origin, schemes in stages.values()
                ]
            if not self.renew(attempt):
                return True
            with self.storage.stage(BytesIO(content)) as staged:
                self.storage.publish(staged)
                artifact = {"sha256": staged.sha256, "size": staged.size}

            def publish(db):
                # Serialize publication with edits and upstream decisions.
                load(db)

            self.finish(attempt, {**report, "status": "PASSED", "docx": artifact}, publish=publish)
        except LeaseLost:
            return True
        except SynthesisExportIssue as exc:
            first_stage = ("docx" if exc.code.startswith("DOCX_")
                           else "synthesis_graph" if exc.code.startswith((
                               "SYNTHESIS_MATERIAL_", "SYNTHESIS_INTERMEDIATE_", "SYNTHESIS_ROUTE_",
                           ))
                           else "patent_draft" if exc.code.startswith("SYNTHESIS_STAGE_")
                           else "scheme_source" if "SOURCE_UNAVAILABLE" in exc.code
                           or "CHECKSUM_MISMATCH" in exc.code else "docx")
            for entry in trace:
                if (entry["status"] == "PENDING" and entry["record_id"] == exc.source["record_id"]
                        and (entry["kind"] == "stage"
                             or entry["source_locator"] == exc.source["source_locator"])):
                    entry.update(status="UNRESOLVED" if first_stage == "synthesis_graph" else "DROPPED",
                                 first_stage=first_stage, reason=exc.code)
            if trace:
                report["synthesis_completeness"] = completeness_report(trace)
            report["issues"].append(critical(exc.code, exc.stage, str(exc),
                                             first_stage=first_stage, **exc.source))
            self.finish(attempt, report, exc)
        except Problem as exc:
            report["issues"].append(critical(exc.code, exc.stage, str(exc)))
            self.finish(attempt, report, exc)
        except Exception as exc:
            logger.error("Patent export failed (%s)", type(exc).__name__)
            self.finish(attempt, None, problem("EXPORT_FAILED", "Export generation failed", 500))
        return True
