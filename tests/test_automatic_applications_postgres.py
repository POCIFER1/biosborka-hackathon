from concurrent.futures import ThreadPoolExecutor
from io import BytesIO, StringIO
from uuid import UUID

from docx import Document
import pytest
from rdkit import Chem
from sqlalchemy import func, select

from backend.app.automatic_applications import AutomaticApplicationCoordinator
from backend.app.automatic_draft import AutomaticDraftWorker
from backend.app.chemical_analysis import AnalysisWorker
from backend.app.db import AutomaticApplication, MarkushReview, PatentDraft
from backend.app.discovery_jobs import DiscoveryWorker
from backend.app.markush import MarkushWorker
from backend.app.markush_validation import MarkushValidationWorker
from backend.app.matching import MatchWorker
from backend.app.parsing import ParseWorker
from backend.app.worker import Worker
from test_discovery_reviews import ambiguous_sources, question
from test_intake_postgres import project, upload

pytest_plugins = ["test_intake_postgres"]
pytestmark = pytest.mark.parametrize("setup", [1048576], indirect=True)


def structures():
    stream = StringIO()
    writer = Chem.SDWriter(stream)
    for index, smiles in enumerate(("CCCOc1ncc(C(=O)NCCO)cc1F", "CCCOc1ncc(C(=O)NCCO)cc1Cl"), 1):
        mol = Chem.MolFromSmiles(smiles)
        mol.SetProp("Compound_ID", f"LAB-{index}")
        writer.write(mol)
    writer.flush()
    return stream.getvalue().encode()


def drain(setup, pid, application_id):
    client, sessions, storage = setup
    workers = [AutomaticApplicationCoordinator(sessions, storage), Worker(sessions, storage),
        DiscoveryWorker(sessions, storage), ParseWorker(sessions, storage), MatchWorker(sessions, storage),
        AnalysisWorker(sessions, storage), MarkushWorker(sessions, storage),
        MarkushValidationWorker(sessions, storage), AutomaticDraftWorker(sessions, storage)]
    for _ in range(40):
        for worker in workers:
            worker.run_once()
        state = client.get(f"/projects/{pid}/automatic-applications/{application_id}").json()
        if state["status"] in {"READY_FOR_REVIEW", "FAILED", "NEEDS_REVIEW"} and state['document_ready']:
            return state
    raise AssertionError(state)


def start(setup, sources=None):
    client, _, _ = setup
    pid = project(client)
    for name, blob in sources or [("compounds.sdf", structures())]:
        assert upload(client, pid, name, blob).status_code == 201
    result = client.post(f"/projects/{pid}/automatic-applications", json={})
    assert result.status_code == 202, result.text
    return pid, result.json()


def test_processing_batch_is_private_until_the_final_document_is_published(setup):
    client, sessions, _ = setup
    pid, started = start(setup)
    detail = f"/projects/{pid}/drafts/{started['id']}"
    assert started['version'] is None and not started['document_ready']
    assert client.get(detail).status_code == 409
    assert client.get(f"/projects/{pid}/drafts").json() == []
    again = client.post(f"/projects/{pid}/automatic-applications", json={}).json()
    assert again["id"] == started["id"]
    download = client.get(detail + '/preview-document', params={"version": 1})
    assert download.status_code == 409
    state = drain(setup, pid, started['id'])
    assert state['document_ready'] and state['version'] == 1
    draft = client.get(detail).json()
    assert draft['english_content'] and draft['approval_id'] is None
    assert client.get(detail + '/preview-document?version=1').status_code == 200
    assert len(client.get(f'/projects/{pid}/drafts').json()) == 1
    other = project(client)
    assert client.get(detail.replace(pid, other)).status_code == 404
    assert client.get(detail.replace(pid, other) + '/preview-document?version=1').status_code == 404
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(MarkushReview)) == 0
        assert db.scalar(select(func.count()).select_from(PatentDraft)) == 0


def test_start_queues_work_without_parsing_sources_in_the_request(setup, monkeypatch):
    from backend.app import material_document
    def forbidden(*args, **kwargs):
        raise AssertionError('Document assembly must run in the background worker')
    with monkeypatch.context() as patch:
        patch.setattr(material_document, 'from_sources', forbidden)
        pid, started = start(setup)
    state = drain(setup, pid, started['id'])
    assert state['document_ready']


def test_pdf_download_keeps_version_and_project_gates(setup, monkeypatch):
    from backend.app import document_export

    client, _, _ = setup
    pid, started = start(setup)
    path = f"/projects/{pid}/drafts/{started['id']}/preview-document"
    received = []
    original_convert = document_export.convert_pdf

    def convert(content):
        received.append(Document(BytesIO(content)))
        return b"%PDF-test-conversion"

    monkeypatch.setattr(document_export, "convert_pdf", convert)
    assert client.get(path, params={"version": 1, "format": "pdf"}).status_code == 409
    assert not received
    drain(setup, pid, started['id'])
    docx = client.get(path, params={"version": 1})
    pdf = client.get(path, params={"version": 1, "format": "pdf"})
    assert pdf.status_code == 200
    assert pdf.content == b"%PDF-test-conversion"
    assert pdf.headers['content-type'] == 'application/pdf'
    assert pdf.headers['cache-control'] == 'no-store'
    assert pdf.headers['content-disposition'].endswith('-v1.pdf"')
    assert [p.text for p in received[0].paragraphs] == [
        p.text for p in Document(BytesIO(docx.content)).paragraphs]
    assert client.get(path, params={"version": 999, "format": "pdf"}).status_code == 404
    other = project(client)
    assert client.get(path.replace(pid, other), params={"version": 1, "format": "pdf"}).status_code == 404
    assert client.get(path, params={"version": 1, "format": "html"}).status_code == 422
    assert len(received) == 1
    monkeypatch.setattr(document_export, "convert_pdf", original_convert)
    monkeypatch.setenv("CHIMRAR_LIBREOFFICE_PATH", "/missing/patentflow-soffice")
    unavailable = client.get(path, params={"version": 1, "format": "pdf"})
    assert unavailable.status_code == 503
    assert unavailable.json()['detail']['code'] == 'PDF_CONVERTER_UNAVAILABLE'
    assert client.get(path, params={"version": 1, "format": "docx"}).status_code == 200


def test_configuring_model_starts_new_source_processing_instead_of_reusing_unassisted_draft(setup):
    from backend.app.api import create_app
    from fastapi.testclient import TestClient
    from test_intake_postgres import AUTH

    client, sessions, storage = setup
    pid, started = start(setup)
    drain(setup, pid, started['id'])
    with TestClient(create_app(sessions, storage, 'integration-test', extractor_version='fixture-extractor-v1')) as configured:
        configured.headers.update(AUTH)
        result = configured.post(f"/projects/{pid}/automatic-applications", json={"source_ids": started["source_ids"]})
        assert result.status_code == 202, result.text
        fresh = result.json()
        assert fresh["id"] != started["id"] and fresh["workflow"]["phase"] == "intake"
        assert fresh["source_ids"] == started["source_ids"]
        repeat = configured.post(f"/projects/{pid}/automatic-applications", json={}).json()
        assert repeat["id"] == fresh["id"]
    assert client.get(f"/projects/{pid}/drafts/{started['id']}").json()["status"] == "STALE"
    assert client.get(f"/projects/{pid}/drafts/{started['id']}?version=1").status_code == 200


def test_complete_automatic_route_does_not_create_expert_approvals_and_keeps_versions(setup):
    client, sessions, _ = setup
    pid, started = start(setup)
    state = drain(setup, pid, started["id"])
    assert state["status"] == "READY_FOR_REVIEW", state
    path = f"/projects/{pid}/drafts/{started['id']}"
    draft = client.get(path).json()
    assert draft["version"] == 1 and draft["automatic"]["workflow"]["phase"] == "complete"
    assert draft["formula_priorities"], draft["issues"]
    assert all(item["risk"]["level"] != "LOW" for item in draft["formula_priorities"])
    assert any(block["kind"] == "compound" for section in draft["sections"] for block in section["blocks"])
    assert client.post(path + '/exports', json={"expected_version": 1}).status_code == 404
    original = client.get(path, params={"version": 1}).json()
    assert original["version"] == 1 and original['formula_priorities']
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(MarkushReview)) == 0
    editable = next(block for section in draft["sections"] for block in section["blocks"] if block.get("editable"))
    edit = {"expected_version": 1, "editor_id": "chemist", "rationale": "Reviewed source-grounded wording",
            "blocks": {editable["id"]: {"text": "The uploaded compounds are disclosed for expert review.", "fact_ids": editable["allowed_fact_ids"]}}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.patch(path, json=edit), range(2)))
    assert sorted(result.status_code for result in results) == [201, 409]
    assert client.get(path).json()["version"] == 2
    assert client.get(path, params={"version": 1}).json()["sections"] == draft["sections"]


def test_interpretation_questions_keep_the_draft_available_and_continue_after_answer(setup):
    client, _, _ = setup
    pid, started = start(setup, ambiguous_sources()[:1])
    state = drain(setup, pid, started["id"])
    assert state["status"] == "NEEDS_REVIEW"
    run = state["workflow"]["discovery_id"]
    reviews = f"/projects/{pid}/discovery-runs/{run}"
    first = client.get(f"/projects/{pid}/drafts/{started['id']}").json()
    context = client.get(reviews + '/questions').json()
    q = question({"issues": context["questions"]}, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES")
    answer = client.post(reviews + '/answers', json={"expected_version": context["version"],
        "reviewer_id": "expert", "rationale": "Checked exact compound identifiers",
        "answers": [{"question_id": q["id"], "option_id": "property:Compound_ID"}]})
    assert answer.status_code == 201, answer.text
    updated = drain(setup, pid, started["id"])
    assert updated["status"] == "READY_FOR_REVIEW", updated
    assert updated["workflow"]["discovery_id"] == answer.json()["run_id"]
    assert updated['version'] == 2
    assert client.get(f"/projects/{pid}/drafts/{started['id']}?version=1").json()['sections'] == first['sections']


def test_new_source_set_preserves_previous_draft_and_marks_it_superseded(setup):
    client, sessions, _ = setup
    pid, started = start(setup)
    drain(setup, pid, started['id'])
    upload(client, pid, 'additional.txt', b'Additional source material for expert review.')
    next_app = client.post(f"/projects/{pid}/automatic-applications", json={}).json()
    assert next_app["id"] != started["id"]
    old = client.get(f"/projects/{pid}/drafts/{started['id']}").json()
    assert old["status"] == 'STALE'
    assert len(client.get(f"/projects/{pid}/drafts").json()) == 1
    assert client.get(f"/projects/{pid}/drafts/{next_app['id']}").status_code == 409
    completed = drain(setup, pid, next_app['id'])
    assert completed['version'] == 2
    assert len(client.get(f'/projects/{pid}/drafts').json()) == 2
    with sessions() as db:
        assert db.get(AutomaticApplication, UUID(started["id"])).status == 'SUPERSEDED'
    restored = client.post(f"/projects/{pid}/automatic-applications", json={"source_ids": started["source_ids"]}).json()
    assert restored["id"] == started["id"] and restored["status"] == "READY_FOR_REVIEW"
    assert client.get(f"/projects/{pid}/drafts/{next_app['id']}").json()["status"] == 'STALE'


def test_candidate_risk_reflects_new_expert_rejection_and_changed_sources(setup):
    client, _, _ = setup
    pid, started = start(setup)
    state = drain(setup, pid, started["id"])
    assert state["status"] == "READY_FOR_REVIEW", state
    path = f"/projects/{pid}/drafts/{started['id']}"
    formula = client.get(path).json()["formula_priorities"][0]
    assert formula["risk"]["level"] == "MEDIUM", formula
    run = state["workflow"]["markush_ids"][0]
    report = client.get(f"/projects/{pid}/markush-runs/{run}/validation").json()
    result = client.post(f"/projects/{pid}/markush-variants/{formula['variant_id']}/decision", json={
        "decision": "REJECT", "expected_version": report["review_version"],
        "validation_id": report["validation_id"], "reviewer_id": "expert",
        "rationale": "Candidate scope requires correction against the disclosed sources.",
    })
    assert result.status_code == 201, result.text
    updated = client.get(path).json()["formula_priorities"][0]
    assert updated["risk"]["level"] == "HIGH"
    assert "EXPERT_REJECTED" in {item["code"] for item in updated["risk"]["reasons"]}
    upload(client, pid, "new-source.txt", b"Additional source information.")
    assert client.post(f"/projects/{pid}/automatic-applications", json={}).status_code == 202
    stale = client.get(path).json()["formula_priorities"][0]
    assert "STALE_INPUTS" in {item["code"] for item in stale["risk"]["reasons"]}
    restored = client.post(f"/projects/{pid}/automatic-applications", json={"source_ids": started["source_ids"]}).json()
    assert restored["id"] == started["id"] and restored["status"] == "READY_FOR_REVIEW"
    assert client.get(path).json()["version"] == 1


def test_document_only_batch_keeps_preview_and_requests_structures_without_inventing_claims(setup):
    client, _, _ = setup
    pid, started = start(setup, [("methods.txt", b"The material was isolated as a solid. Yield: 10 mg.")])
    state = drain(setup, pid, started["id"])
    assert state["status"] == "NEEDS_REVIEW", state
    assert state["issue"]["code"] == "SOURCE_STRUCTURES_REQUIRED"
    draft = client.get(f"/projects/{pid}/drafts/{started['id']}").json()
    assert draft["claims"] == [] and draft["formula_priorities"] == []
    assert draft["english_content"]
    assert client.get(f"/projects/{pid}/drafts/{started['id']}/preview-document?version=1").status_code == 200


def test_unresolved_discovery_preserves_inventory_without_blocking_on_extraction(setup):
    from backend.app.db import Evidence, ExtractedRecord, Job
    from test_automatic_documents import synthesis_document, FIRST, FakeDocumentExtractor
    client, sessions, storage = setup
    pid, started = start(setup, [*ambiguous_sources(), ("synthesis.docx", synthesis_document())])
    model = FakeDocumentExtractor()
    coordinator = AutomaticApplicationCoordinator(sessions, storage, llm=model)
    assert Worker(sessions, storage).run_once()
    assert coordinator.run_once()
    assert DiscoveryWorker(sessions, storage, llm=model).run_once()
    state = client.get(f"/projects/{pid}/automatic-applications/{started['id']}").json()
    assert state['processing']['stage'] == 'parse'
    assert ParseWorker(sessions, storage, llm=model).run_once()
    assert model.calls == 0
    with sessions() as db:
        parsed = db.scalar(select(Job).filter_by(project_id=UUID(pid), stage='parse'))
        assert parsed.status == 'SUCCEEDED'
        passages = db.scalars(select(Evidence.raw_excerpt).join(ExtractedRecord,
            ExtractedRecord.evidence_id == Evidence.id).where(ExtractedRecord.run_id == parsed.id)).all()
        assert FIRST in passages
        assert any(row['status'] in {'PARSED', 'PARTIAL'} for row in parsed.result['sources'])
    assert coordinator.run_once()
    assert AutomaticDraftWorker(sessions, storage, llm=None).run_once()
    complete = client.get(f"/projects/{pid}/automatic-applications/{started['id']}").json()
    assert complete['document_ready'] and complete['version'] == 1


def test_missing_translation_model_keeps_substantive_document_and_records_tasks(setup):
    client, _, _ = setup
    pid, started = start(setup, [("compounds.sdf", structures()), ("methods.txt", "Методика: материал 10 mg.".encode())])
    state = drain(setup, pid, started["id"])
    assert state["status"] == "READY_FOR_REVIEW", state
    path = f"/projects/{pid}/drafts/{started['id']}"
    draft = client.get(path).json()
    assert draft['version'] == 1
    assert any(issue['code'] == 'SOURCE_TRANSLATION_REQUIRED' for issue in draft['issues'])
    assert sum(block['kind'] == 'compound' for section in draft['sections'] for block in section['blocks']) == 2
    assert client.get(path + '/preview-document?version=2').status_code == 404
    assert client.get(path + '/preview-document?version=1').status_code == 200


def test_failed_processing_keeps_downloadable_source_document(setup):
    from backend.app.db import Job
    client, sessions, storage = setup
    pid, started = start(setup)
    with sessions.begin() as db:
        job = db.get(Job, UUID(started['workflow']['intake_id']))
        job.status = 'FAILED'
        job.error = {'code': 'CONTROL_PROCESSING_FAILURE', 'message': 'Control unavailable analysis'}
    AutomaticApplicationCoordinator(sessions, storage).run_once()
    path = f"/projects/{pid}/drafts/{started['id']}"
    assert client.get(path + '/preview-document?version=1').status_code == 409
    state = drain(setup, pid, started['id'])
    assert state['document_ready']
    draft = client.get(path).json()
    assert draft['automatic']['status'] == 'FAILED'
    assert len(draft['claims']) == 2
    document = client.get(path + '/preview-document?version=1')
    assert document.status_code == 200
    assert len(Document(BytesIO(document.content)).inline_shapes) == 2
    retry = client.post(f"/projects/{pid}/automatic-applications/{started['id']}/retry")
    assert retry.status_code == 200 and not retry.json()['document_ready']
    assert client.get(path + '/preview-document?version=2').status_code == 409
    previous = client.get(path + '/preview-document?version=1')
    assert [p.text for p in Document(BytesIO(previous.content)).paragraphs] == [p.text for p in Document(BytesIO(document.content)).paragraphs]
    completed = drain(setup, pid, started['id'])
    assert completed['status'] == 'READY_FOR_REVIEW' and completed['version'] == 2


def test_checkpoints_resume_without_exposing_intermediate_document_versions(setup):
    import json
    from datetime import timedelta
    from backend.app.db import AutomaticDraftVersion, DraftCheckpoint, Job
    from backend.app.automatic_applications import begin_document_version

    document = Document()
    for number in range(1, 13):
        document.add_paragraph(f'Материал {number} mg.')
    blob = BytesIO()
    document.save(blob)
    client, sessions, storage = setup
    pid, started = start(setup, [('compounds.sdf', structures()), ('methods.docx', blob.getvalue())])
    state = drain(setup, pid, started['id'])
    assert state['status'] == 'READY_FOR_REVIEW', state
    job_id = UUID(state['workflow']['render_id'])
    with sessions.begin() as db:
        application = db.get(AutomaticApplication, UUID(started['id']))
        begin_document_version(db, application)
        application.status = 'PROCESSING'
        application.workflow = {**application.workflow, 'phase': 'render'}
        job = db.get(Job, job_id)
        job.config = {**job.config, 'llm_version': 'translation-resume-control', 'document_version': 2}
        job.status, job.attempts = 'QUEUED', 0

    class Translation:
        version = 'translation-resume-control'
        def __init__(self, interrupt=False):
            self.calls, self.interrupt = 0, interrupt
        def extract(self, *, text, **kwargs):
            self.calls += 1
            if self.interrupt and self.calls == 7:
                raise KeyboardInterrupt('Simulated worker restart')
            return json.dumps({'english': text.replace('Материал', 'Material')})

    first = Translation(interrupt=True)
    with pytest.raises(KeyboardInterrupt):
        AutomaticDraftWorker(sessions, storage, llm=first).run_once()
    path = f"/projects/{pid}/drafts/{started['id']}"
    partial = client.get(path).json()
    assert partial['version'] == 1 and not partial['automatic']['document_ready']
    assert partial['automatic']['processing']['state'] == 'RUNNING'
    assert partial['automatic']['processing']['progress']['processed'] == 6
    assert partial['automatic']['processing']['progress']['total'] == 12
    assert client.get(path + '/preview-document?version=1').status_code == 200
    assert client.get(path + '/preview-document?version=2').status_code == 409
    with sessions.begin() as db:
        assert db.scalar(select(func.count()).select_from(DraftCheckpoint).where(DraftCheckpoint.run_id == job_id)) == 6
        job = db.get(Job, job_id)
        job.lease_until -= timedelta(minutes=3)
    paused = client.get(f"/projects/{pid}/automatic-applications/{started['id']}").json()
    assert paused['processing']['state'] == 'PAUSED' and not paused['document_ready']
    assert paused['processing']['progress']['processed'] == 6
    resumed = Translation()
    assert AutomaticDraftWorker(sessions, storage, llm=resumed).run_once()
    assert resumed.calls == 6
    complete = client.get(path).json()
    assert complete['version'] == 2 and complete['automatic']['document_ready']
    assert complete['automatic']['processing'] is None
    assert complete['coverage_report']['included_passages'] == 12
    assert complete['coverage_report']['remaining_passages'] == 0
    assert client.get(path, params={'version': 1}).json()['coverage_report']['included_passages'] == 0
    with sessions() as db:
        assert db.get(Job, job_id).status == 'SUCCEEDED'
        assert db.scalar(select(func.count()).select_from(AutomaticDraftVersion).where(AutomaticDraftVersion.application_id == UUID(started['id']))) == 2


def test_replacing_an_unfinished_source_batch_does_not_consume_a_public_version(setup):
    client, _, _ = setup
    pid, first = start(setup)
    upload(client, pid, 'additional.txt', b'Additional observations for source review.')
    second = client.post(f'/projects/{pid}/automatic-applications', json={}).json()
    assert second['id'] != first['id'] and second['version'] is None
    assert client.get(f'/projects/{pid}/drafts').json() == []
    completed = drain(setup, pid, second['id'])
    assert completed['version'] == 1 and completed['document_ready']
    assert [item['id'] for item in client.get(f'/projects/{pid}/drafts').json()] == [second['id']]


def test_finalization_failure_publishes_best_available_document_with_tasks(setup, monkeypatch):
    from backend.app.db import Job
    from backend.app.domain import Problem
    client, sessions, storage = setup
    pid, started = start(setup)
    with sessions.begin() as db:
        job = db.get(Job, UUID(started['workflow']['intake_id']))
        job.status, job.error = 'FAILED', {'code': 'CONTROL_ANALYSIS_FAILURE'}
    coordinator = AutomaticApplicationCoordinator(sessions, storage)
    coordinator.run_once()
    def broken(*args):
        raise Problem('CONTROL_FINALIZATION_FAILURE', 'Source rendering is unavailable', 500)
    monkeypatch.setattr(AutomaticDraftWorker, 'render_sources', broken)
    assert AutomaticDraftWorker(sessions, storage).run_once()
    coordinator.run_once()
    state = client.get(f"/projects/{pid}/automatic-applications/{started['id']}").json()
    assert state['document_ready'] and state['status'] == 'FAILED' and state['version'] == 1
    path = f"/projects/{pid}/drafts/{started['id']}"
    draft = client.get(path).json()
    assert any(issue['code'] == 'CONTROL_FINALIZATION_FAILURE' for issue in draft['issues'])
    assert client.get(path + '/preview-document?version=1').status_code == 200


def test_legacy_unfinished_renderer_resumes_without_exposing_preliminary_file(setup):
    from datetime import timedelta
    from backend.app.db import AutomaticDraftVersion, Job
    client, sessions, storage = setup
    pid, started = start(setup)
    completed = drain(setup, pid, started['id'])
    old_job = completed['workflow']['render_id']
    with sessions.begin() as db:
        app = db.get(AutomaticApplication, UUID(started['id']))
        app.status, app.workflow = 'PROCESSING', {**app.workflow, 'phase': 'render'}
        saved = db.get(AutomaticDraftVersion, (app.id, 1))
        saved.payload = {key: value for key, value in saved.payload.items() if key != 'publication'}
        job = db.get(Job, UUID(old_job))
        job.status, job.implementation = 'RUNNING', 'automatic-draft-v2'
        job.result = None
        job.lease_until = db.scalar(select(func.clock_timestamp())) + timedelta(minutes=1)
    AutomaticApplicationCoordinator(sessions, storage).run_once()
    state = client.get(f"/projects/{pid}/automatic-applications/{started['id']}").json()
    assert state['workflow']['render_id'] != old_job and not state['document_ready']
    assert client.get(f"/projects/{pid}/drafts/{started['id']}/preview-document?version=1").status_code == 409
    result = drain(setup, pid, started['id'])
    assert result['document_ready'] and result['version'] == 1
