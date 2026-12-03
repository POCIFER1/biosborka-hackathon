"""Render evidence-backed candidate documents without an expert approval."""
from copy import deepcopy
import json
import logging
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update

from backend.app.automatic_applications import NOTICE, preliminary_payload
from backend.app.db import (
    AutomaticApplication, AutomaticDraftVersion, ChemicalAnalysis, DatasetRevision,
    Evidence, ExtractedRecord, Job, MarkushVariant, SourceFile,
)
from backend.app.domain import Problem
from backend.app.intake import digest
from backend.app.markush_risk import assess_formula_risk
from backend.app.markush_types import MarkushModel
from backend.app.patent_generation import (
    CAPTIONS, build_draft, definition_text, depict, formula_definition, formula_picture, selected_synthesis,
)
from backend.app.patent_types import DraftRequest
from backend.app.worker import Worker

STAGE = "automatic_draft"
VERSION = "automatic-draft-v4"
logger = logging.getLogger(__name__)


def enqueue_automatic_render(db, application, state, llm=None, *, llm_version=None):
    pending = db.scalar(select(AutomaticDraftVersion.version).filter_by(application_id=application.id)
                        .order_by(AutomaticDraftVersion.version.desc()).limit(1))
    config = {"application_id": str(application.id), "workflow": state,
              "document_version": pending,
              "llm_version": llm_version or (llm.version if llm else None)}
    key = {"project_id": application.project_id, "stage": STAGE, "implementation": VERSION,
           "input_hash": application.input_hash, "config_hash": digest(config)}
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        intake = db.get(Job, UUID(state["intake_id"]))
        job = Job(**key, config=config, inputs=intake.inputs)
        db.add(job)
        db.flush()
    return job


def generic_candidate(sources, manifest, candidates, reports, synthesis=None):
    """Keep every observed structure and candidate family when unity is unresolved."""
    payload = preliminary_payload(sources)
    payload["numbering_map"] = {}
    detail = next(section["blocks"] for section in payload["sections"] if section["name"] == "DETAILED DESCRIPTION")
    examples = next(section["blocks"] for section in payload["sections"] if section["name"] == "EXAMPLES")
    for number, compound in enumerate(manifest["compounds"], 1):
        key = f"structure:{compound['compound_id']}"
        refs = [row["evidence_id"] for row in compound["sources"]]
        payload["numbering_map"][compound["compound_id"]] = number
        payload["fact_map"][key] = {"kind": "structure", "compound_id": compound["compound_id"],
                                   "evidence_ids": refs, "graph": compound["graph"]}
        examples.append({"id": key, "kind": "compound", "fact_ids": [key],
            "compound_id": compound["compound_id"], "patent_number": number, "caption": f"Compound {number}",
            "smiles": compound["graph"],
            "image_png": depict(compound["graph"]), "records": []})
        for link in selected_synthesis(manifest, {compound['compound_id']}) if manifest.get('links') else []:
            record_id = link['record_id']
            fields = (synthesis or {}).get(record_id)
            if fields:
                fact_id = f'synthesis:{record_id}'
                payload['fact_map'][fact_id] = {'kind': 'synthesis', 'fields': fields, 'evidence_ids': [link['evidence_id']]}
                examples[-1]['fact_ids'].append(fact_id)
                examples[-1]['records'].append(fields)
        observations = []
        for observation in manifest["observations"].get(compound["compound_id"], []):
            fact_id = f"activity:{observation['record_id']}"
            result = {**observation, "patent_number": number, "compound_id": compound["compound_id"],
                      "category": {"status": "NO_PROFILE", "label": None}}
            payload["fact_map"][fact_id] = {"kind": "assay_result", "observation": result,
                                            "evidence_ids": [observation["evidence_id"]]}
            observations.append({**result, "fact_id": fact_id})
        if observations:
            examples.append({"id": f"activity:{compound['compound_id']}", "kind": "activity_table",
                "fact_ids": [row["fact_id"] for row in observations], "caption": f"Experimental results for Compound {number}", "rows": observations})
    for number, candidate in enumerate(candidates, 1):
        model = MarkushModel.model_validate(candidate.payload["model"])
        key = f"formula:{number}"
        definition = formula_definition(model, CAPTIONS["en"])
        definition["caption"] = f"Candidate formula {number}"
        report = reports[str(candidate.id)]
        refs = report.get("support", {}).get("evidence_ids", [])
        payload["fact_map"][key] = {"kind": "candidate_markush", "variant_id": str(candidate.id),
                                   "model": model.model_dump(mode="json", exclude_none=True), "evidence_ids": refs}
        try:
            picture = formula_picture(model, depict)
        except Problem:
            payload["issues"].append({"code": "CANDIDATE_DEPICTION_REVIEW_REQUIRED", "variant_id": str(candidate.id)})
            continue
        detail.append({"id": key, "kind": "formula", "fact_ids": [key], "definition": definition,
                       "text": definition_text(definition, CAPTIONS["en"]), "image_png": picture})
        payload["formula_priorities"].append({"fact_id": key, "variant_id": str(candidate.id),
            "evidence_ids": refs, "uses": ["DESCRIPTION", "CLAIMS"], "risk": assess_formula_risk(report, {"reviews": []})})
    payload["issues"].append({"code": "COMMON_CLAIM_SCOPE_REVIEW_REQUIRED"})
    count = len(manifest['compounds'])
    for section in payload['sections']:
        if section['name'] == 'SUMMARY':
            section['blocks'][0]['text'] = f'The disclosure presents {count} source structures and their available experimental results.'
        elif section['name'] == 'DETAILED DESCRIPTION':
            section['blocks'][0]['text'] = 'The disclosed structures are reproduced below. Source passages and available experimental data support the described examples.'
        elif section['name'] == 'EXAMPLES':
            section['blocks'][0]['text'] = 'The following examples reproduce the observed structures and available source results. Missing experimental conditions require source review.'
        elif section['name'] == 'ABSTRACT':
            section['blocks'][0]['text'] = f'This disclosure presents {count} chemical structures, available experimental results and the supporting source materials.'
        elif section['name'] == 'CLAIMS' and count:
            section['blocks'] = []
            for formula in detail:
                if formula['kind'] != 'formula':
                    continue
                number = len(payload['claims']) + 1
                claim = {'id': f'claim-{number}', 'number': number, 'kind': 'MARKUSH', 'dependency_ids': [],
                    'fact_ids': formula['fact_ids'], 'definition': formula['definition'],
                    'text': f"A compound of {formula['definition']['caption']}, as defined below.\n{formula['text']}"}
                payload['claims'].append(claim)
                section['blocks'].append({'id': claim['id'], 'kind': 'claim', 'claim_id': claim['id'], 'fact_ids': claim['fact_ids']})
            for number, compound in enumerate(manifest['compounds'], 1):
                key = f"structure:{compound['compound_id']}"
                claim_number = len(payload['claims']) + 1
                claim = {'id': f'claim-{claim_number}', 'number': claim_number, 'kind': 'SPECIES', 'dependency_ids': [],
                    'fact_ids': [key], 'text': f"A compound having the structure of Compound {number}, identified by {compound['graph']}."}
                payload['claims'].append(claim)
                section['blocks'].append({'id': claim['id'], 'kind': 'claim', 'claim_id': claim['id'], 'fact_ids': [key]})
    for section in payload["sections"]:
        for block in section["blocks"]:
            if block["kind"] == "prose" and block["id"] != "automatic-notice":
                block.update(editable=True, allowed_fact_ids=block["fact_ids"])
    return payload


class AutomaticDraftWorker(Worker):
    stage = STAGE
    implementation = VERSION

    def __init__(self, sessions, storage, *, llm=None, **options):
        super().__init__(sessions, storage, **options)
        self.llm = llm

    def report_progress(self, attempt, progress):
        if not self.renew(attempt):
            raise Problem('AUTOMATIC_DRAFT_LEASE_LOST', 'Draft processing was interrupted', 409)
        with self.sessions.begin() as db:
            changed = db.execute(update(Job).where(*self.active(attempt)).values(result={
                'progress': {**progress, 'updated_at': datetime.now(timezone.utc).isoformat()}}))
            if changed.rowcount != 1:
                raise Problem('AUTOMATIC_DRAFT_LEASE_LOST', 'Draft processing was interrupted', 409)

    def run_once(self):
        attempt = self.claim()
        if attempt is None:
            return False
        def checkpoint():
            if not self.renew(attempt):
                raise Problem("AUTOMATIC_DRAFT_LEASE_LOST", "Draft generation lease expired", 409)
        try:
            if attempt.config['workflow'].get('fallback'):
                self.render_sources(attempt, checkpoint)
                return True
            with self.sessions() as db:
                application = db.get(AutomaticApplication, UUID(attempt.config["application_id"]))
                state = attempt.config["workflow"]
                analysis = db.get(ChemicalAnalysis, UUID(state["analysis_id"]))
                revision = db.get(DatasetRevision, analysis.dataset_revision_id)
                manifest = deepcopy(revision.manifest)
                sources = list(db.scalars(select(SourceFile).where(SourceFile.project_id == attempt.project_id,
                    SourceFile.id.in_([UUID(key) for key in application.source_ids])).order_by(SourceFile.original_name)))
                source_order = {str(source.id): source.original_name for source in sources}
                record_order = {str(record.id): (source_order[str(record.source_file_id)], record.ordinal)
                    for record in db.scalars(select(ExtractedRecord).where(
                        ExtractedRecord.project_id == attempt.project_id,
                        ExtractedRecord.run_id == UUID(manifest['parse_run_id']),
                        ExtractedRecord.record_type == 'structure'))}
                manifest['compounds'].sort(key=lambda compound: min(
                    (record_order.get(ref.get('record_id'), ('', 0)) for ref in compound['sources']), default=('', 0)))
                candidates = list(db.scalars(select(MarkushVariant).where(MarkushVariant.project_id == attempt.project_id,
                    MarkushVariant.run_id.in_([UUID(key) for key in state["markush_ids"]])).order_by(MarkushVariant.level)))
                excerpts = list(db.execute(select(ExtractedRecord, Evidence).join(Evidence, Evidence.id == ExtractedRecord.evidence_id).where(
                    ExtractedRecord.project_id == attempt.project_id,
                    ExtractedRecord.run_id == UUID(manifest["parse_run_id"]),
                    ExtractedRecord.record_type.in_(["document_text", "table_row"]),
                ).order_by(ExtractedRecord.source_file_id, ExtractedRecord.ordinal)))
                validations = [db.get(Job, UUID(key)).result for key in state["validation_ids"]]
                reports = {row["variant_id"]: row for result in validations for row in result["variants"]}
                evidence = {key: value for result in validations for key, value in result["evidence"].items()}
                valid = [item for item in candidates if reports[str(item.id)]["passed"]]
                issues = [*(issue for validation in validations for issue in validation["issues"]),
                          *({"code": "CANDIDATE_FORMULA_BLOCKED", "variant_id": str(item.id)}
                            for item in candidates if not reports[str(item.id)]["passed"])]
                from backend.app.patent_drafts import pinned_synthesis
                synthesis = pinned_synthesis(db, revision, {item['compound_id'] for item in manifest['compounds']})
            for source in attempt.inputs:
                checkpoint()
                self.storage.verify(source["storage_key"], source["sha256"], source["size"])
            if (len(validations) == 1 and valid and set(validations[0]['compound_ids']) ==
                    {item['compound_id'] for item in manifest['compounds']}):
                primary = valid[0]
                members = tuple({"variant_id": str(item.id), "variant_hash": reports[str(item.id)]["variant_hash"],
                    "model": item.payload["model"], "uses": ["DESCRIPTION", "CLAIMS"] if item.id == primary.id else ["DESCRIPTION"]}
                    for item in valid)
                try:
                    payload = build_draft(MarkushModel.model_validate(primary.payload["model"]),
                        tuple(validations[0]["compound_ids"]), str(application.id), manifest,
                        reports[str(primary.id)]["coverage"], evidence, synthesis,
                        DraftRequest(approval_id=application.id, title="Patent application draft",
                            compound_order=[item["compound_id"] for item in manifest["compounds"]]), {}, checkpoint,
                        formula_members=members)
                except Problem as error:
                    issues.append({"code": error.code})
                    payload = generic_candidate(sources, manifest, valid, reports, synthesis)
                else:
                    payload["formula_priorities"] = []
                    for key, fact in payload["fact_map"].items():
                        if fact["kind"] == "approved_markush":
                            fact["kind"] = "candidate_markush"
                            fact.pop("approval_id", None)
                            report = reports[fact["variant_id"]]
                            payload["formula_priorities"].append({"fact_id": key, "variant_id": fact["variant_id"],
                                "uses": fact["permitted_uses"], "evidence_ids": fact["evidence_ids"],
                                "risk": assess_formula_risk(report, {"reviews": []})})
                    for section in payload["sections"]:
                        for block in section["blocks"]:
                            if "text" in block:
                                block["text"] = block["text"].replace("Additional approved formulas:", "Additional candidate formulas:")
                    payload["sections"].insert(0, {"name": "DRAFT STATUS", "blocks": [{"id": "automatic-notice", "kind": "prose", "text": NOTICE, "fact_ids": []}]})
            else:
                payload = generic_candidate(sources, manifest, valid, reports, synthesis)
            payload["evidence"] = evidence
            source_numbers = {str(source.id): index for index, source in enumerate(sources, 1)}
            source_blocks = []
            docx_ids = {str(source.id) for source in sources if source.original_name.lower().endswith('.docx')}
            for record, ref in excerpts:
                if str(record.source_file_id) in docx_ids:
                    continue
                text = record.raw_payload.get("text") if record.record_type == "document_text" else json.dumps(record.normalized_payload.get("fields", {}), ensure_ascii=False)
                if not text:
                    text = ref.raw_excerpt
                if not text:
                    continue
                fact_id = f"source-record:{record.id}"
                evidence_id = str(ref.id)
                payload["evidence"][evidence_id] = {"source_file_id": str(ref.source_file_id), "locator": ref.locator}
                payload["fact_map"][fact_id] = {"kind": "source_passage", "record_id": str(record.id), "evidence_ids": [evidence_id]}
                number = source_numbers[str(record.source_file_id)]
                source_blocks.append({"id": fact_id, "kind": "source_disclosure", "fact_ids": [fact_id],
                    "caption": f"Source document {number}", "source_name": f"Source document {number}",
                    "items": [{"kind": "text", "text": text, "locator": ref.locator}]})
            from backend.app.full_disclosure import source_sections
            for source in sources:
                if str(source.id) not in docx_ids:
                    continue
                blob = self.storage.read(source.storage_key, source.sha256, source.size)
                for section in source_sections(blob, source.original_name):
                    number = source_numbers[str(source.id)]
                    source_blocks.append({'id': f'source-{source.id}-{len(source_blocks)}', 'kind': 'source_disclosure',
                        'fact_ids': [], 'caption': f'Source document {number}', 'source_name': f'Source document {number}', 'items': section['items']})
            if source_blocks:
                next(section['blocks'] for section in payload['sections'] if section['name'] == 'EXAMPLES').extend(source_blocks)
            payload["issues"].extend(issues)
            payload["issues"].append({"code": "AUTOMATIC_DRAFT_REVIEW_REQUIRED"})
            payload["issues"] = [issue for index, issue in enumerate(payload["issues"]) if issue not in payload["issues"][:index]]
            payload["automatic_application_id"] = str(application.id)
            payload["dataset_revision_id"] = str(revision.id)
            payload["numbering_map"] = payload.get("numbering_map", {})
            llm = self.llm if self.llm and self.llm.version == attempt.config["llm_version"] else None
            from backend.app.material_document import render_available
            from backend.app.draft_checkpoints import CheckpointStore
            cache = CheckpointStore(self, attempt)
            payload = render_available(payload, llm, checkpoint, artifact_store=cache.translation,
                                       on_status=lambda value: self.report_progress(attempt, value))
            def publish(db):
                from backend.app.automatic_applications import publish_document
                app = db.get(AutomaticApplication, application.id, with_for_update=True)
                if app.workflow.get('render_id') != str(attempt.job_id):
                    raise Problem('AUTOMATIC_DRAFT_SUPERSEDED', 'A newer document run is active', 409)
                publish_document(db, app, payload)
            self.finish(attempt, {"draft_id": str(application.id)}, publish=publish)
        except Problem as error:
            self.finish(attempt, None, error)
        except Exception:
            logger.exception("Automatic draft rendering failed")
            self.finish(attempt, None, Problem("AUTOMATIC_DRAFT_FAILED", "Automatic draft generation failed. Review processing diagnostics.", 500))
        return True

    def render_sources(self, attempt, checkpoint):
        """Finish the best source-backed document even if analysis needs corrections."""
        from backend.app.draft_checkpoints import CheckpointStore
        from backend.app.material_document import render_available
        from backend.app.automatic_applications import publish_document
        with self.sessions() as db:
            application = db.get(AutomaticApplication, UUID(attempt.config['application_id']))
            saved = db.scalar(select(AutomaticDraftVersion).filter_by(application_id=application.id)
                              .order_by(AutomaticDraftVersion.version.desc()).limit(1))
            payload = deepcopy(saved.payload)
            sources = list(db.scalars(select(SourceFile).where(SourceFile.project_id == attempt.project_id,
                SourceFile.id.in_([UUID(key) for key in application.source_ids])).order_by(SourceFile.original_name)))
        cache = CheckpointStore(self, attempt)
        if payload.get('source_document_pending'):
            from backend.app.material_document import from_sources
            payload = cache.artifact('$sources', {'sources': attempt.inputs},
                                     lambda: from_sources(sources, self.storage, checkpoint=checkpoint))
            with self.sessions.begin() as db:
                checkpoint_row = db.scalar(select(AutomaticDraftVersion).filter_by(
                    application_id=application.id).order_by(AutomaticDraftVersion.version.desc()).limit(1)
                    .with_for_update())
                if checkpoint_row.payload.get('publication') != 'PENDING' or not self.renew(attempt):
                    raise Problem('AUTOMATIC_DRAFT_SUPERSEDED', 'Source preparation was interrupted', 409)
                checkpoint_row.payload = {**payload, 'publication': 'PENDING'}
        with self.sessions() as db:
            application = db.get(AutomaticApplication, UUID(attempt.config['application_id']))
            payload['issues'] = [issue for issue in payload['issues'] if issue['code'] not in {
                'SOURCE_TRANSLATION_REQUIRED', 'SOURCE_TRANSLATION_REVIEW_REQUIRED'}]
            if application.issue:
                payload['issues'].append(deepcopy(application.issue))
        llm = self.llm if self.llm and self.llm.version == attempt.config['llm_version'] else None
        payload = render_available(payload, llm, checkpoint, artifact_store=cache.translation,
                                   on_status=lambda value: self.report_progress(attempt, value))
        def publish(db):
            app = db.get(AutomaticApplication, UUID(attempt.config['application_id']), with_for_update=True)
            if app.workflow.get('fallback_render_id') != str(attempt.job_id):
                raise Problem('AUTOMATIC_DRAFT_SUPERSEDED', 'Source interpretation changed', 409)
            publish_document(db, app, payload)
        self.finish(attempt, {'draft_id': attempt.config['application_id']}, publish=publish)
