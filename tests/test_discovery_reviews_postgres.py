from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from sqlalchemy import func, select

from backend.app.db import DiscoveryReview, Evidence, ExtractedRecord, Job, SourceFile
from backend.app.discovery_jobs import DiscoveryWorker
from backend.app.matching import MatchWorker
from backend.app.parsing import ParseWorker
from backend.app.worker import Worker
from test_intake_postgres import project, upload, enqueue
from test_discovery_reviews import ambiguous_sources, unit_sources, sample_sources, question

pytestmark = pytest.mark.parametrize("setup", [1048576], indirect=True)
pytest_plugins = ["test_intake_postgres"]


def prepare(setup, sources):
    client, sessions, storage = setup
    pid = project(client)
    for name, blob in sources:
        assert upload(client, pid, name, blob).status_code == 201
    intake = enqueue(client, pid)["id"]
    assert Worker(sessions, storage).run_once()
    run_id = client.post(f"/runs/{intake}/prepare").json()["id"]
    assert DiscoveryWorker(sessions, storage).run_once()
    return pid, run_id


def url(pid, run):
    return f"/projects/{pid}/discovery-runs/{run}"


def answer_body(state, code, option_id, **extra):
    q = question({"issues": state["questions"]}, code)
    return {"expected_version": state["version"], "reviewer_id": "expert",
            "rationale": "Verified the exact input identifiers and source passage",
            "answers": [{"question_id": q["id"], "option_id": option_id, **extra}]}


def finish_matching(setup, run_id):
    client, sessions, storage = setup
    plan = client.get(f"/runs/{run_id}").json()["result"]
    worker = ParseWorker(sessions, storage)
    while worker.run_once():
        pass
    parsed = client.get(f"/runs/{plan['parse_run_id']}").json()
    assert parsed["status"] == "SUCCEEDED", parsed
    assert MatchWorker(sessions, storage).run_once()
    return parsed["result"]["match_run_id"]


def test_answer_creates_immutable_revision_and_invalidates_only_its_descendants(setup):
    client, sessions, storage = setup
    pid, root = prepare(setup, ambiguous_sources())
    original = client.get(f"/runs/{root}").json()
    state = client.get(url(pid, root) + "/questions").json()
    response = client.post(url(pid, root) + "/answers", json=answer_body(
        state, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES", "property:Compound_ID"))
    assert response.status_code == 201, response.text
    next_run = response.json()["run_id"]
    assert client.post(url(pid, root) + "/answers", json=answer_body(
        state, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES", "property:Compound_ID")).status_code == 409
    assert DiscoveryWorker(sessions, storage).run_once()
    matched = finish_matching(setup, next_run)
    assert client.post(f"/projects/{pid}/match-runs/{matched}/analyze", json={}).status_code == 202
    current = client.get(url(pid, next_run) + "/questions").json()
    assert current["version"] == 1 and len(current["history"]) == 1
    revised = client.post(url(pid, next_run) + "/answers", json=answer_body(
        current, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES", "property:ID"))
    assert revised.status_code == 201, revised.text
    stale = client.post(f"/projects/{pid}/match-runs/{matched}/analyze", json={})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "INTERPRETATION_SUPERSEDED"
    assert client.get(f"/runs/{root}").json() == original
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(DiscoveryReview)) == 2
        assert db.scalar(select(func.count()).select_from(SourceFile)) == 2


def test_concurrent_answers_get_one_revision_and_one_409(setup):
    client, sessions, _ = setup
    pid, root = prepare(setup, ambiguous_sources())
    state = client.get(url(pid, root) + "/questions").json()
    body = answer_body(state, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES", "property:Compound_ID")
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: client.post(url(pid, root) + "/answers", json=body), range(2)))
    assert sorted(response.status_code for response in responses) == [201, 409]
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(DiscoveryReview)) == 1


def test_wrong_source_citation_and_cross_project_question_are_rejected(setup):
    client, sessions, storage = setup
    pid, root = prepare(setup, unit_sources())
    state = client.get(url(pid, root) + "/questions").json()
    body = answer_body(state, "MEASUREMENT_UNIT_UNRESOLVED", "nM")
    assert client.post(url(pid, root) + "/answers", json=body).status_code == 422
    body["answers"][0]["citation"] = {"context_id": "foreign-context", "quote": "nM"}
    assert client.post(url(pid, root) + "/answers", json=body).status_code == 422
    context = next(row for row in state["contexts"] if "expressed in nM" in row["excerpt"])
    body["answers"][0]["citation"] = {"context_id": context["id"], "quote": context["excerpt"]}
    other = project(client)
    assert client.post(url(other, root) + "/answers", json=body).status_code == 404
    response = client.post(url(pid, root) + "/answers", json=body)
    assert response.status_code == 201, response.text
    assert DiscoveryWorker(sessions, storage).run_once()
    matched = finish_matching(setup, response.json()["run_id"])
    links = client.get(f"/projects/{pid}/matches", params={"run_id": matched}).json()
    assert sum(row["relation"] == "RESULT_FOR_COMPOUND" and row["status"] == "CONFIRMED_ALGORITHMIC"
               for row in links) == 2


@pytest.mark.parametrize("suffix", ["csv", "docx"])
def test_sample_answers_keep_results_with_their_batches(setup, suffix):
    client, sessions, storage = setup
    pid, root = prepare(setup, sample_sources(suffix))
    state = client.get(url(pid, root) + "/questions").json()
    response = client.post(url(pid, root) + "/answers", json=answer_body(
        state, "SAMPLE_SPECIFICITY_REQUIRES_REVIEW", "samples"))
    assert response.status_code == 201, response.text
    assert DiscoveryWorker(sessions, storage).run_once()
    matched = finish_matching(setup, response.json()["run_id"])
    links = client.get(f"/projects/{pid}/matches", params={"run_id": matched}).json()
    assert sum(row["relation"] == "SAMPLE_OF" and row["status"] == "CONFIRMED_ALGORITHMIC"
               for row in links) == 2
    assert sum(row["relation"] == "RESULT_FOR_SAMPLE" and row["status"] == "CONFIRMED_ALGORITHMIC"
               for row in links) == 2
    from backend.app.chemical_analysis import snapshot
    with sessions.begin() as db:
        revision = snapshot(db, db.get(Job, UUID(matched)))
        observations = [row for rows in revision.manifest["observations"].values() for row in rows]
        assert {row["batch"] for row in observations} == {"batch-A", "batch-B"}
        assert all(row["specificity"] == "sample" for row in observations)
        assert revision.manifest["interpretation"]["version"] == 1


def test_one_sample_and_batch_cannot_point_to_two_structures(setup):
    from backend.app.chemical_analysis import snapshot
    client, sessions, storage = setup
    sources = [(name, blob.replace(b"batch-B", b"batch-A")) for name, blob in sample_sources()]
    pid, root = prepare(setup, sources)
    state = client.get(url(pid, root) + "/questions").json()
    response = client.post(url(pid, root) + "/answers", json=answer_body(
        state, "SAMPLE_SPECIFICITY_REQUIRES_REVIEW", "samples"))
    assert response.status_code == 201
    DiscoveryWorker(sessions, storage).run_once()
    matched = finish_matching(setup, response.json()["run_id"])
    links = client.get(f"/projects/{pid}/matches", params={"run_id": matched}).json()
    assert all(row["status"] != "CONFIRMED_ALGORITHMIC" for row in links
               if row["relation"] == "RESULT_FOR_SAMPLE")
    with sessions.begin() as db:
        assert not snapshot(db, db.get(Job, UUID(matched))).manifest["observations"]


def test_replaced_source_and_unproved_order_cannot_be_confirmed(setup):
    from test_source_discovery import structures
    client, _, _ = setup
    pid, root = prepare(setup, [("graphs.sdf", structures(properties=False))])
    state = client.get(url(pid, root) + "/questions").json()
    assert client.post(url(pid, root) + "/answers", json=answer_body(
        state, "STRUCTURE_IDENTIFIERS_UNRESOLVED", "confirm_sequence")).status_code == 422
    upload(client, pid, "graphs.sdf", structures())
    assert client.post(url(pid, root) + "/answers", json=answer_body(
        state, "STRUCTURE_IDENTIFIERS_UNRESOLVED", "confirm_sequence")).status_code == 409


def test_answer_enqueue_failure_rolls_back_history(setup, monkeypatch):
    from backend.app import discovery_jobs
    client, sessions, _ = setup
    pid, root = prepare(setup, ambiguous_sources())
    state = client.get(url(pid, root) + "/questions").json()
    original = discovery_jobs.enqueue_discovery

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("Failure after enqueue before commit")

    with monkeypatch.context() as patch:
        patch.setattr(discovery_jobs, "enqueue_discovery", fail)
        with pytest.raises(RuntimeError):
            client.post(url(pid, root) + "/answers", json=answer_body(
                state, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES", "property:Compound_ID"))
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(DiscoveryReview)) == 0
        assert db.scalar(select(func.count()).select_from(Job).where(Job.stage == "source_discovery")) == 1
        assert db.scalar(select(func.count()).select_from(Evidence)) == 0


def test_review_page_has_no_private_data_and_questions_require_auth(setup):
    client, _, _ = setup
    pid, root = prepare(setup, ambiguous_sources())
    client.headers.pop("Authorization")
    page = client.get("/discovery-review/")
    assert page.status_code == 200 and "API-токен" in page.text
    assert "LAB-1" not in page.text
    assert client.get(url(pid, root) + "/questions").status_code == 403


def test_deferred_alias_requires_expert_evidence_before_entering_snapshot(setup):
    from io import BytesIO
    from docx import Document
    from test_source_discovery import structures
    from backend.app.chemical_analysis import snapshot

    doc = Document()
    quote = "OTHER is the same compound as LAB-1 in graphs.sdf."
    doc.add_paragraph(quote)
    blob = BytesIO()
    doc.save(blob)
    client, sessions, storage = setup
    pid, root = prepare(setup, [("graphs.sdf", structures()),
        ("results.csv", b"Compound,IC50 (nM)\nOTHER,3\n"), ("cross-reference.docx", blob.getvalue())])
    state = client.get(url(pid, root) + "/questions").json()
    response = client.post(url(pid, root) + "/answers", json=answer_body(
        state, "RESULT_IDENTIFIERS_UNRESOLVED", "match_review"))
    assert response.status_code == 201
    DiscoveryWorker(sessions, storage).run_once()
    matched = finish_matching(setup, response.json()["run_id"])
    links = client.get(f"/projects/{pid}/matches", params={"run_id": matched}).json()
    result = next(row for row in links if row["relation"] == "RESULT_FOR_COMPOUND")
    assert result["status"] == "MISSING"
    with sessions.begin() as db:
        assert not snapshot(db, db.get(Job, UUID(matched))).manifest["observations"]
        target = db.scalar(select(ExtractedRecord).where(
            ExtractedRecord.run_id == UUID(db.get(Job, UUID(matched)).config["parse_run_id"]),
            ExtractedRecord.record_type == "structure",
            ExtractedRecord.normalized_payload["identifier"]["value"].as_string() == "LAB-1"))
        evidence = db.scalar(select(Evidence).join(ExtractedRecord,
            ExtractedRecord.evidence_id == Evidence.id).where(
            ExtractedRecord.run_id == UUID(db.get(Job, UUID(matched)).config["parse_run_id"]),
            Evidence.project_id == UUID(pid), Evidence.raw_excerpt == quote))
        target_id, evidence_id = str(target.id), str(evidence.id)
    reviewed = client.post(f"/projects/{pid}/match-runs/{matched}/reviews/{result['id']}", json={
        "expected_version": 0, "reviewer_id": "expert", "rationale": "Verified explicit cross-reference",
        "status": "CONFIRMED_EXPERT", "target_id": target_id, "relation_type": "RESULT_FOR_COMPOUND",
        "citations": [{"evidence_id": evidence_id, "start": 0, "quote": quote}],
    })
    assert reviewed.status_code == 201, reviewed.text
    with sessions.begin() as db:
        revision = snapshot(db, db.get(Job, UUID(matched)))
        values = [row for rows in revision.manifest["observations"].values() for row in rows]
        assert len(values) == 1 and values[0]["measurement"]["normalized_value"] == "3"
        assert values[0]["review_evidence_ids"] == [evidence_id]
