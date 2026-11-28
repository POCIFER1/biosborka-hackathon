import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from backend.app.api import create_app
from backend.app.chemical_analysis import AnalysisWorker
from backend.app.db import Evidence, ExtractedRecord, Job, KnowledgeFragment, SourceFile
from backend.app.knowledge import ContextWorker, enqueue_context
from backend.app.knowledge_corpus import import_corpus
from backend.app.knowledge_import import main as import_knowledge_cli
from backend.app.knowledge_types import ContextRequest, CorpusInput, CorpusVersion
from backend.app.matching import MatchWorker
from backend.app.parsing import ParseWorker
from backend.app.storage import LocalStorage
from backend.app.worker import Worker

AUTH = {"Authorization": "Bearer integration-test"}
CSV = b"id,value\n1,2\n"


def knowledge_spec(project_id=None, **changes):
    return CorpusInput.model_validate({
        "name": "External fixtures", "version": "1", "project_id": project_id,
        "excerpts": [
            {
                "source": "https://example.org/guide", "document": "Drafting handbook",
                "version": "2", "published_on": "2024-05-01", "jurisdiction": "WO",
                "area": "drafting", "kind": "GUIDELINE", "locator": "paragraph 3",
                "text": "Chemical patent drafting uses examples. The support comes from disclosure.",
            },
            {
                "source": "https://example.org/other", "document": "Other handbook",
                "version": "1", "published_on": "2025-02-01", "jurisdiction": "EP",
                "area": "terminology", "kind": "DEFINITION", "locator": "paragraph 1",
                "text": "Patent applications involve careful chemical drafting.",
            },
        ],
        **changes,
    })


def knowledge_project(client, enabled):
    response = client.post("/projects", json={
        "name": "Knowledge", "config": {"knowledge": {"enabled": enabled}},
    })
    assert response.status_code == 201
    return response.json()["id"]


def run_context(client, worker, project_id, **options):
    body = {"query": "chemical patent drafting", "purpose": "PATENT_DRAFT", **options}
    url = f"/projects/{project_id}/context-runs"
    queued = client.post(url, json=body)
    assert queued.status_code == 202, queued.text
    result_url = f"{url}/{queued.json()['id']}"
    assert client.get(result_url).status_code == 409
    assert worker.run_once()
    complete = client.get(f"/runs/{queued.json()['id']}").json()
    assert complete["status"] == "SUCCEEDED", complete
    repeated = client.post(url, json=body)
    assert repeated.status_code == 200 and repeated.json() == complete
    assert client.get(result_url).json() == complete["result"]
    return complete["result"]


def test_context_search_filters_and_original_citation(setup, tmp_path, monkeypatch, capsys):
    client, sessions, storage = setup
    pid = knowledge_project(client, True)
    spec = knowledge_spec()
    manifest = tmp_path / "corpus.json"
    manifest.write_text(spec.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["knowledge_import", str(manifest)])
    import_knowledge_cli()
    version = CorpusVersion.model_validate_json(capsys.readouterr().out)
    with sessions.begin() as db:
        assert import_corpus(db, spec) == version
    worker = ContextWorker(sessions, storage)
    result = run_context(client, worker, pid, corpus_version_id=str(version.id))
    assert result["status"] == "VERIFIED"
    assert result["corpus"]["sha256"] == version.sha256
    assert [item["locator"] for item in result["citations"]] == ["paragraph 3", "paragraph 1"]
    match = result["citations"][0]
    assert spec.excerpts[0].text[match["start"]:match["end"]] == match["quote"]
    assert match["original_sha256"]
    for field, value in [
        ("source", "https://example.org/guide"), ("as_of", "2024-12-31"),
        ("jurisdiction", "WO"), ("area", "drafting"), ("kind", "GUIDELINE"),
    ]:
        result = run_context(client, worker, pid, corpus_version_id=str(version.id),
                             **{field: value})
        assert [item["locator"] for item in result["citations"]] == ["paragraph 3"]
    result = run_context(client, worker, pid, corpus_version_id=str(version.id),
                         published_from="2025-01-01")
    assert [item["locator"] for item in result["citations"]] == ["paragraph 1"]


def test_context_access_disabled_and_immutable_version(setup):
    from backend.app.domain import Problem

    client, sessions, storage = setup
    owner = knowledge_project(client, True)
    other = knowledge_project(client, True)
    disabled = knowledge_project(client, False)
    spec = knowledge_spec(owner)
    with sessions.begin() as db:
        private = import_corpus(db, spec)
        public = import_corpus(db, knowledge_spec())
    changed = spec.model_copy(update={"excerpts": spec.excerpts[:1]})
    with sessions.begin() as db, pytest.raises(Problem, match="new version"):
        import_corpus(db, changed)
    worker = ContextWorker(sessions, storage)
    own = run_context(client, worker, owner, corpus_version_id=str(private.id))
    assert own["status"] == "VERIFIED"
    foreign = client.get(f"/projects/{other}/context-runs/{own['run_id']}")
    assert foreign.status_code == 404
    for pid, version, code in [
        (other, private.id, "CORPUS_UNAVAILABLE"),
        (other, uuid4(), "CORPUS_UNAVAILABLE"),
        (disabled, public.id, "RAG_DISABLED"),
    ]:
        result = run_context(client, worker, pid, corpus_version_id=str(version),
                             semantic=True, extract_guidance=True)
        assert result["status"] == "FALLBACK"
        assert result["citations"] == []
        assert result["corpus"] is None
        assert [item["code"] for item in result["issues"]] == [code]
        assert result["fallback"]["template"] == [
            "SUMMARY", "DETAILED DESCRIPTION", "EXAMPLES", "CLAIMS",
        ]


def test_context_corrupt_fragment_and_unavailable_model_return_limited_context(setup):
    client, sessions, storage = setup
    pid = knowledge_project(client, True)
    with sessions.begin() as db:
        version = import_corpus(db, knowledge_spec())
        db.execute(update(KnowledgeFragment).where(
            KnowledgeFragment.text.like("Chemical patent drafting%")
        ).values(end=KnowledgeFragment.end - 1))
    result = run_context(client, ContextWorker(sessions, storage), pid,
                         corpus_version_id=str(version.id), extract_guidance=True, semantic=True)
    assert result["status"] == "LIMITED"
    assert [item["locator"] for item in result["citations"]] == ["paragraph 1"]
    assert {item["code"] for item in result["issues"]} == {
        "SEMANTIC_UNAVAILABLE", "SOURCE_CITATION_UNVERIFIED", "GUIDANCE_UNAVAILABLE",
    }


def test_context_hybrid_search_uses_index_and_applies_filters_to_semantics(setup):
    class FakeEmbeddings:
        version = "fake:embeddings-v1"

        def embed(self, texts):
            return [[1, 0] if "handbook" in text or "Other" in text
                    or text.startswith("Patent applications") else [0, 1] for text in texts]

    client, sessions, storage = setup
    pid = knowledge_project(client, True)
    embeddings = FakeEmbeddings()
    with sessions.begin() as db:
        version = import_corpus(db, knowledge_spec(), embeddings)
    worker = ContextWorker(sessions, storage, embeddings=embeddings)
    for jurisdiction, locators in [(None, ["paragraph 1"]), ("WO", [])]:
        request = ContextRequest(query="handbook", purpose="MARKUSH", semantic=True,
                                 corpus_version_id=version.id, jurisdiction=jurisdiction)
        with sessions.begin() as db:
            job = enqueue_context(db, UUID(pid), request, embedding_version=embeddings.version)
        assert worker.run_once()
        result = client.get(f"/runs/{job.id}").json()["result"]
        assert result["embedding_version"] == embeddings.version
        assert [item["locator"] for item in result["citations"]] == locators
        assert result["status"] == ("VERIFIED" if locators else "FALLBACK")


@pytest.fixture
def setup(tmp_path, monkeypatch, request):
    raw = os.environ.get("CHIMRAR_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Set CHIMRAR_TEST_DATABASE_URL to run PostgreSQL integration tests")
    schema = f"chimrar_test_{uuid4().hex}"
    admin = create_engine(raw)
    with admin.begin() as connection:
        connection.exec_driver_sql(f"CREATE SCHEMA {schema}")
    url = make_url(raw).update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(url)
    try:
        monkeypatch.setenv("CHIMRAR_DATABASE_URL", url.render_as_string(hide_password=False))
        command.upgrade(Config("alembic.ini"), "head")
        sessions = sessionmaker(engine, expire_on_commit=False)
        storage = LocalStorage(tmp_path, getattr(request, "param", 128))
        with TestClient(create_app(sessions, storage, AUTH["Authorization"].split()[1])) as client:
            client.headers.update(AUTH)
            yield client, sessions, storage
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        admin.dispose()


def project(client):
    response = client.post("/projects", json={"name": "Тест", "config": {"schema": 1}})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def upload(client, project_id, name="results.csv", content=CSV):
    return client.post(f"/projects/{project_id}/files", files={"file": (name, content)})


def enqueue(client, project_id, **body):
    response = client.post(f"/projects/{project_id}/runs", json=body)
    assert response.status_code == 202, response.text
    return response.json()


def test_duplicate_concurrent_upload_and_pinned_versions(setup):
    client, sessions, storage = setup
    pid = project(client)
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda _: upload(client, pid, "../results.csv"), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 201]
    first, duplicate = (response.json() for response in responses)
    assert first == duplicate
    assert first["original_name"] == "results.csv"
    one = enqueue(client, pid)
    assert enqueue(client, pid, source_ids=[first["id"]])["id"] == one["id"]
    replacement = upload(client, pid, content=b"id,value\n1,3\n").json()
    assert replacement["version"] == 2
    two = enqueue(client, pid)
    assert two["id"] != one["id"]
    worker = Worker(sessions, storage)
    assert worker.run_once() and worker.run_once()
    for job, expected in ((one, first), (two, replacement)):
        result = client.get(f"/runs/{job['id']}").json()
        assert result["status"] == "SUCCEEDED"
        assert result["result"]["verified_sources"] == [{
            key: expected[key] for key in ("id", "version", "sha256")
        }]
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(SourceFile)) == 2


def test_crash_before_commit_retries_and_fences_stale_worker(setup):
    client, sessions, storage = setup
    pid = project(client)
    assert upload(client, pid).status_code == 201
    job = enqueue(client, pid)
    worker = Worker(sessions, storage)
    first = worker.claim()
    assert first.job_id == UUID(job["id"])
    assert worker.claim() is None
    # Simulate process death after writing a result in a transaction but before COMMIT.
    with sessions() as db:
        db.execute(update(Job).where(Job.id == first.job_id).values(result={"partial": True}))
    assert client.get(f"/runs/{job['id']}").json()["result"] is None
    with sessions.begin() as db:
        db.execute(update(Job).where(Job.id == first.job_id).values(
            lease_until=func.clock_timestamp() - timedelta(seconds=1)
        ))
    assert worker.run_once()
    assert not worker.finish(first, {"stale": True})
    final = client.get(f"/runs/{job['id']}").json()
    assert final["status"] == "SUCCEEDED"
    assert final["attempts"] == 2
    assert len(final["result"]["verified_sources"]) == 1
    assert client.post(f"/projects/{pid}/runs", json={}).json() == final


def test_rejections_and_project_scope(setup):
    client, _, storage = setup
    first = project(client)
    second = project(client)
    assert upload(client, first, "fake.pdf").status_code == 422
    assert upload(client, first, "fake.exe").status_code == 415
    assert upload(client, first, content=b"x" * 129).status_code == 413
    source = upload(client, first).json()
    assert upload(client, second).json()["id"] != source["id"]
    assert len(list(storage.root.iterdir())) == 1
    response = client.post(f"/projects/{second}/runs", json={"source_ids": [source["id"]]})
    assert response.status_code == 422
    assert [item["code"] for item in client.get(f"/projects/{first}/issues").json()] == [
        "INVALID_FORMAT", "UNSUPPORTED_FORMAT", "FILE_TOO_LARGE"
    ]
    assert client.get(f"/projects/{second}/issues").json() == []
    assert client.get(f"/projects/{first}/files", headers={"Authorization": "Bearer wrong"}).status_code == 403


def test_bad_original_fails_run_without_publication(setup):
    client, sessions, storage = setup
    pid = project(client)
    source = upload(client, pid).json()
    job = enqueue(client, pid)
    (storage.root / source["sha256"]).write_bytes(b"corrupt")
    worker = Worker(sessions, storage)
    assert worker.run_once()
    result = client.get(f"/runs/{job['id']}").json()
    assert result["status"] == "FAILED"
    assert result["result"] is None
    assert result["error"]["code"] == "CHECKSUM_MISMATCH"
    assert not worker.run_once()
    assert client.get(f"/projects/{pid}/issues").json()[0]["run_id"] == job["id"]


def test_parse_pinned_original_and_publish_evidence_once(setup):
    client, sessions, storage = setup
    pid = project(client)
    source = upload(client, pid, content=b"Report\nCode;Readout;Unit\n0001;<0,025;uM\n").json()
    intake = enqueue(client, pid, source_ids=[source["id"]])
    start = f"/runs/{intake['id']}/parse"
    config = {"defaults": {"table": {"header_row": 2, "decimal_separator": ",",
                                     "namespace": "assay", "target_unit": "nM",
                                     "columns": {"id": "Code", "value": "Readout",
                                                 "unit": "Unit"}}}}
    assert client.post(start, json=config).status_code == 409
    assert Worker(sessions, storage).run_once()
    replacement = upload(client, pid, content=b"Code;Readout;Unit\n0002;2;nM\n").json()
    response = client.post(start, json=config)
    assert response.status_code == 202, response.text
    run = response.json()
    assert client.post(start, json=config).json()["id"] == run["id"]
    run_url = f"/runs/{run['id']}"
    assert client.get(f"{run_url}/records").status_code == 409
    worker = ParseWorker(sessions, storage)
    stale = worker.claim()
    with sessions.begin() as db:
        db.execute(update(Job).where(Job.id == stale.job_id).values(
            lease_until=func.clock_timestamp() - timedelta(seconds=1),
        ))
    assert worker.run_once()
    assert not worker.finish(stale, {}, publish=lambda _: pytest.fail("stale publication"))
    final = client.get(run_url).json()
    assert final["status"] == "SUCCEEDED" and final["attempts"] == 2
    assert final["result"]["sources"] == [{"source_id": source["id"], "status": "PARSED",
                                           "record_count": 1, "records_with_issues": 0}]
    records = client.get(f"{run_url}/records").json()
    assert len(records) == 1
    record = records[0]
    assert record["normalized_payload"]["identifier"]["value"] == "0001"
    assert record["normalized_payload"]["measurement"]["qualifier"] == "<"
    assert record["evidence"]["locator"]["line_start"] == 3
    assert client.get(f"{run_url}/records", params={"source_id": replacement["id"]}).json() == []
    assert client.get(f"{run_url}/records", params={"issues_only": True}).json() == []
    assert client.post(start, json=config).json() == final
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Evidence)) == 1
        assert db.scalar(select(func.count()).select_from(ExtractedRecord)) == 1
        assert db.get(SourceFile, UUID(source["id"])).parse_status == "PARSED"
        assert db.get(SourceFile, UUID(replacement["id"])).parse_status == "PENDING"


def test_parse_publishes_diagnostics_for_unresolved_column(setup):
    client, sessions, storage = setup
    pid = project(client)
    source = upload(client, pid).json()
    intake = enqueue(client, pid)
    assert Worker(sessions, storage).run_once()
    run = client.post(f"/runs/{intake['id']}/parse", json={
        "defaults": {"table": {"columns": {"id": "unknown"}}},
    }).json()
    assert ParseWorker(sessions, storage).run_once()
    records = client.get(f"/runs/{run['id']}/records", params={"issues_only": True}).json()
    assert [r["issues"] for r in records] == [["UNRESOLVED_COLUMN"], ["UNRESOLVED_COLUMN"]]
    with sessions() as db:
        assert db.get(SourceFile, UUID(source["id"])).parse_status == "PARTIAL"


@pytest.mark.parametrize("setup", [4096], indirect=True)
def test_matching_worker_publishes_revision_and_evidence(setup):
    from rdkit import Chem

    client, sessions, storage = setup
    pid = project(client)
    compound = Chem.MolFromSmiles("CCO")
    sdf = (Chem.MolToMolBlock(compound) + ">  <CODE>\nA\n\n$$$$\n").encode()
    for name, data in {
        "structures.sdf": sdf,
        "samples.csv": b"sample,compound,batch\nS,A,one\nS,A,two\n",
        "results.csv": b"sample,batch,value\nS,two,5\nS,,6\n",
    }.items():
        assert upload(client, pid, name, data).status_code == 201
    intake = enqueue(client, pid)["id"]
    assert Worker(sessions, storage).run_once()
    parsed = client.post(f"/runs/{intake}/parse", json={"files": {
        "structures.sdf": {"sdf_id_property": "CODE", "sdf_namespace": "chem"},
        "samples.csv": {"table": {"namespace": "lab", "columns": {
            "id": "sample", "batch": "batch", "compound_id": "compound",
        }}},
        "results.csv": {"table": {"namespace": "lab", "columns": {
            "id": "sample", "batch": "batch", "value": "value",
        }}},
    }}).json()["id"]
    assert client.post(f"/runs/{parsed}/match").status_code == 409
    assert ParseWorker(sessions, storage).run_once()

    settings = {"files": {
        "samples.csv": {"role": "sample", "compound_namespace": "chem"},
        "results.csv": {"role": "result_for_sample"},
    }}
    response = client.post(f"/runs/{parsed}/match", json=settings)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    endpoint = f"/projects/{pid}/matches"
    params = {"run_id": run_id}
    assert client.get(endpoint, params=params).status_code == 409
    assert MatchWorker(sessions, storage).run_once()
    assert client.post(f"/runs/{parsed}/match", json=settings).json()["id"] == run_id
    assert client.get(f"/projects/{project(client)}/matches", params=params).status_code == 404
    run = client.get(f"/runs/{run_id}").json()
    assert run["result"] == {"parse_run_id": parsed, "counts": {
        "CONFIRMED_ALGORITHMIC": 4, "AMBIGUOUS": 1,
    }}
    records = {item["id"]: item for item in client.get(f"/runs/{parsed}/records").json()}
    rows = client.get(endpoint, params={**params, "relation": "RESULT_FOR_SAMPLE"}).json()
    confirmed = next(row for row in rows if row["status"] == "CONFIRMED_ALGORITHMIC")
    selected = records[confirmed["target"]["id"]]
    assert selected["normalized_payload"]["fields"]["batch"] == "two"
    assert confirmed["target"]["evidence_id"] == selected["evidence"]["id"]
    assert confirmed["parse_run_id"] == parsed
    unresolved = client.get(endpoint, params={**params, "status": "AMBIGUOUS"}).json()
    assert len(unresolved) == 1
    assert unresolved[0]["target"] is None

    changed = client.post(f"/runs/{parsed}/match", json={}).json()["id"]
    assert changed != run_id
    assert MatchWorker(sessions, storage).run_once()
    assert client.get(endpoint, params=params).json() != client.get(
        endpoint, params={"run_id": changed},
    ).json()


@pytest.mark.parametrize("setup", [4096], indirect=True)
def test_context_review_search_approval_history_and_conflicts(setup):
    from rdkit import Chem

    client, sessions, storage = setup
    pid = project(client)
    sdf = "".join(
        Chem.MolToMolBlock(Chem.MolFromSmiles(smiles)) + f">  <CODE>\n{code}\n\n$$$$\n"
        for code, smiles in (("A", "CCO"), ("B", "CCN"))
    ).encode()
    for name, data in {
        "structures.sdf": sdf,
        "results.csv": b"id,smiles,value\nX,,5\nA,CC,6\nY,CCC,7\n",
        "aliases.csv": b"alias,compound\nZ,\nZ,\n",
        "references.txt": b"Laboratory code X refers to compound A.\n",
        "alias-references.txt": b"First alias Z maps to A.\nSecond alias Z maps to B.\n",
    }.items():
        assert upload(client, pid, name, data).status_code == 201
    intake = enqueue(client, pid)["id"]
    assert Worker(sessions, storage).run_once()
    parsed = client.post(f"/runs/{intake}/parse", json={"files": {
        "structures.sdf": {"sdf_id_property": "CODE", "sdf_namespace": "chem"},
        "results.csv": {"table": {"namespace": "chem", "columns": {
            "id": "id", "smiles": "smiles", "value": "value",
        }}},
        "aliases.csv": {"table": {"namespace": "chem", "columns": {
            "id": "alias", "compound_id": "compound",
        }}},
    }}).json()["id"]
    assert ParseWorker(sessions, storage).run_once()
    start = client.post(f"/runs/{parsed}/match", json={
        "files": {"results.csv": {"role": "result_for_compound"},
                  "aliases.csv": {"role": "alias", "compound_namespace": "chem"}},
    })
    assert start.status_code == 202, start.text
    run = start.json()["id"]
    base = f"/projects/{pid}/match-runs/{run}/reviews"
    assert client.get(base).status_code == 409
    assert MatchWorker(sessions, storage).run_once()
    matches = client.get(f"/projects/{pid}/matches", params={"run_id": run}).json()
    records = {r["id"]: r for r in client.get(f"/runs/{parsed}/records").json()}
    queue = client.get(base).json()
    cases = {records[row["record_id"]]["normalized_payload"]["identifier"]["value"]: row
             for row in queue if row["relation_type"] == "RESULT_FOR_COMPOUND"}
    url = f"{base}/{cases['X']['id']}"
    detail = client.get(url, params={"query": "A", "suggest": True})
    assert detail.status_code == 200, detail.text
    data = detail.json()
    document, = [item for item in data["document_hits"] if item["original_name"] == "references.txt"]
    target, = data["identifier_hits"]
    assert document["original_name"] == "references.txt"
    assert data["suggestion"]["candidate_id"] is None
    assert client.get(url.replace(pid, project(client))).status_code == 404
    body = {
        "expected_version": 0, "status": "CONFIRMED_EXPERT", "reviewer_id": "chemist",
        "rationale": "Explicit lab code cross-reference", "relation_type": "RESULT_FOR_COMPOUND",
        "target_id": target["id"],
        "citations": [{"evidence_id": document["evidence"]["id"], "start": 0,
                       "quote": "Laboratory code X refers to compound A."}],
    }
    assert client.post(url, json=body | {"target_id": str(uuid4())}).status_code == 422
    forged = body | {"citations": [body["citations"][0] | {"quote": "Fabricated"}]}
    assert client.post(url, json=forged).json()["detail"]["code"] == "INVALID_REVIEW_CITATION"
    assert client.post(f"{base}/{cases['A']['id']}", json=body).status_code == 409
    mismatch = client.post(f"{base}/{cases['Y']['id']}", json=body)
    assert mismatch.json()["detail"]["code"] == "HARD_MATCH_CONFLICT", mismatch.text
    with ThreadPoolExecutor(max_workers=2) as workers:
        attempts = list(workers.map(lambda _: client.post(url, json=body), range(2)))
    assert sorted(response.status_code for response in attempts) == [201, 409], [
        response.text for response in attempts
    ]
    assert client.get(base, params={"status": "CONFIRMED_EXPERT"}).json()[0]["id"] == cases["X"]["id"]
    analyze = f"/projects/{pid}/match-runs/{run}/analyze"
    analysis_settings = {"series": [{
        "name": "Reviewed series", "compound_ids": [target["id"]],
        "core_smarts": "CC[*:1]", "reviewer_id": "chemist", "rationale": "Verified series",
    }]}
    started = client.post(analyze, json=analysis_settings)
    assert started.status_code == 202, started.text
    old_id = started.json()["id"]
    assert client.post(analyze, json=analysis_settings).json()["id"] == old_id
    wrong_scope = analyze.replace(pid, project(client))
    assert client.post(wrong_scope, json=analysis_settings).status_code == 404

    reopen = {"expected_version": 1, "status": "AMBIGUOUS", "reviewer_id": "chemist",
              "rationale": "Awaiting the original laboratory log"}
    assert client.post(url, json=reopen).status_code == 201
    reject = reopen | {"expected_version": 2, "status": "REJECTED"}
    assert client.post(url, json=reject).status_code == 201
    final = client.get(url).json()
    assert final["target_id"] is None
    assert [entry["status"] for entry in final["history"]] == [
        "REJECTED", "AMBIGUOUS", "CONFIRMED_EXPERT",
    ]
    assert {item["id"] for item in final["review_records"]} == {target["id"], document["id"]}
    assert client.get(f"/projects/{pid}/matches", params={"run_id": run}).json() == matches
    latest = client.post(analyze, json=analysis_settings)
    assert latest.status_code == 202, latest.text
    new_id = latest.json()["id"]
    assert new_id != old_id
    worker = AnalysisWorker(sessions, storage)
    assert worker.run_once() and worker.run_once() and not worker.run_once()
    publications = f"/projects/{pid}/analyses"
    before = client.get(f"{publications}/{old_id}").json()
    after = client.get(f"{publications}/{new_id}").json()
    assert before["dataset_revision_id"] != after["dataset_revision_id"]
    first, = before["series"]
    assert first["r_group_matrix"][0]["roundtrip_verified"]
    observed, = first["sar"]["matrix"]
    assert observed["raw_value"] == "5"
    assert observed["review_version"] == 1
    assert after["series"][0]["sar"]["matrix"] == []
    assert {item["id"] for item in client.get(publications).json()} == {old_id, new_id}
    manifest = client.get(
        f"/projects/{pid}/dataset-revisions/{before['dataset_revision_id']}",
    ).json()["manifest"]
    assert len(manifest["compounds"]) == 2

    alias_cases = [item for item in queue if item["relation_type"] == "ALIAS_OF"]
    responses = []
    for alias_case, code, quote in zip(
        alias_cases, ("A", "B"), ("First alias Z maps to A.", "Second alias Z maps to B."),
        strict=True,
    ):
        alias_url = f"{base}/{alias_case['id']}"
        details = client.get(alias_url, params={"query": code}).json()
        evidence, = [item["evidence"] for item in details["document_hits"]
                     if item["evidence"]["raw_excerpt"].startswith(quote)]
        registry_entry, = details["identifier_hits"]
        responses.append(client.post(alias_url, json=body | {
            "target_id": registry_entry["id"], "relation_type": "ALIAS_OF",
            "citations": [{"evidence_id": evidence["id"], "start": 0, "quote": quote}],
        }))
    assert responses[0].status_code == 201, responses[0].text
    assert responses[1].json()["detail"]["code"] == "REGISTRY_COLLISION", responses[1].text



def prepare_markush_analysis(setup, *, extra_record=False, draft_records=False):
    from rdkit import Chem

    client, sessions, storage = setup
    pid = project(client)
    sdf = "".join(
        Chem.MolToMolBlock(Chem.MolFromSmiles(smiles)) + f">  <CODE>\n{code}\n\n$$$$\n"
        for smiles, code in [("Fc1ncc(C)cc1", "A"), ("Clc1ncc(O)cc1", "B")]
    ).encode()
    assert upload(client, pid, "series.sdf", sdf).status_code == 201
    parse_files = {
        "series.sdf": {"sdf_id_property": "CODE", "sdf_namespace": "chem"},
    }
    match_files = {}
    if extra_record:
        assert upload(client, pid, "results.csv", b"id,value\nX,2\n").status_code == 201
        parse_files["results.csv"] = {"table": {"namespace": "chem",
                                                "columns": {"id": "id", "value": "value"}}}
        match_files["results.csv"] = {"role": "result_for_compound", "compound_namespace": "chem"}
    if draft_records:
        assert upload(client, pid, "activity.csv", (
            b"code,value,endpoint,assay,unit,protocol\nA,<=10,IC50,assay-A,uM,P-A\n"
            b"UNKNOWN,5,IC50,assay-A,uM,P-A\n"
        )).status_code == 201
        assert upload(client, pid, "methods.csv", (
            b"code,procedure,analysis\nA,Procedure S,Characterization C\n"
        )).status_code == 201
        parse_files["activity.csv"] = {"table": {"namespace": "chem", "columns": {
            "id": "code", "value": "value", "endpoint": "endpoint", "assay_id": "assay",
            "unit": "unit", "protocol_ref": "protocol",
        }}}
        parse_files["methods.csv"] = {"table": {"namespace": "chem", "columns": {
            "id": "code", "steps": "procedure", "characterization": "analysis",
        }}}
        match_files["activity.csv"] = {"role": "result_for_compound"}
        match_files["methods.csv"] = {"role": "synthesis"}
    intake = enqueue(client, pid)["id"]
    assert Worker(sessions, storage).run_once()
    parsed = client.post(f"/runs/{intake}/parse", json={"files": parse_files}).json()["id"]
    assert ParseWorker(sessions, storage).run_once()
    match = client.post(f"/runs/{parsed}/match", json={"files": match_files}).json()["id"]
    assert MatchWorker(sessions, storage).run_once()
    records = client.get(f"/runs/{parsed}/records").json()
    compounds = [row["id"] for row in records if row["record_type"] == "structure"]
    assert len(compounds) == 2
    analysis = client.post(f"/projects/{pid}/match-runs/{match}/analyze", json={"series": [{
        "name": "test series", "compound_ids": compounds, "reviewer_id": "expert-test",
        "rationale": "Synthetic data", "core_smarts": "[*:1]c1ncc([*:2])cc1",
    }]})
    assert analysis.status_code == 202, analysis.text
    aid = analysis.json()["id"]
    return pid, aid, match, compounds


@pytest.mark.parametrize("setup", [8192], indirect=True)
def test_markush_publishes_from_uploaded_structures_and_pins_run_versions(setup):
    from backend.app.markush import MarkushWorker

    client, sessions, storage = setup
    pid, aid, _, compounds = prepare_markush_analysis(setup)
    other = project(client)
    endpoint = f"/projects/{pid}/analyses/{aid}/markush"
    settings = {"series_name": "test series", "rule_version": "test-v1"}
    assert client.post(endpoint, json=settings).status_code == 409
    assert AnalysisWorker(sessions, storage).run_once()
    assert client.post(endpoint, json={"series_name": "missing"}).status_code == 422
    assert client.post(f"/projects/{other}/analyses/{aid}/markush", json=settings).status_code == 404

    queued = client.post(endpoint, json=settings)
    assert queued.status_code == 202, queued.text
    run_id = queued.json()["id"]
    assert client.post(endpoint, json=settings).json()["id"] == run_id
    query = {"run_id": run_id}
    output = f"/projects/{pid}/markush-variants"
    assert client.get(output, params=query).status_code == 409
    assert MarkushWorker(sessions, storage).run_once()

    rerun = client.post(endpoint, json=settings)
    assert rerun.status_code == 200 and rerun.json()["id"] == run_id
    assert client.get(f"/projects/{other}/markush-variants", params=query).status_code == 404
    result = client.get(output, params=query).json()
    a, b = result["variants"]
    assert result["analysis_id"] == aid and result["run_id"] == run_id
    source = client.get(f"/projects/{pid}/analyses/{aid}").json()
    assert result["dataset_revision_id"] == source["dataset_revision_id"]
    assert result["rule_version"] == "test-v1"
    assert (a["level"], b["level"]) == ("A", "B")
    assert [v["space"]["exact_distinct_structures"] for v in (a, b)] == [2, 4]
    assert {row["compound_id"] for row in b["coverage"]} == set(compounds)
    assert all(row["status"] == "MATCH" and row["evidence_ids"] for row in b["coverage"])

    changed = client.post(endpoint, json={**settings, "rule_version": "test-v2"}).json()["id"]
    assert changed != run_id
    assert MarkushWorker(sessions, storage).run_once()
    assert client.get(output, params=query).json() == result


@pytest.mark.parametrize("setup", [8192], indirect=True)
def test_markush_approval_checks_reports_versions_and_scope(setup):
    from backend.app.domain import Problem
    from backend.app.markush import MarkushWorker
    from backend.app.markush_review import require_approved_markush
    from backend.app.markush_validation import MarkushValidationWorker

    client, sessions, storage = setup
    pid, aid, _, compounds = prepare_markush_analysis(setup)
    assert AnalysisWorker(sessions, storage).run_once()
    endpoint = f"/projects/{pid}/analyses/{aid}/markush"
    generation = {"series_name": "test series"}
    run = client.post(endpoint, json=generation).json()["id"]
    assert MarkushWorker(sessions, storage).run_once()
    output = client.get(f"/projects/{pid}/markush-variants", params={"run_id": run}).json()
    a, b = output["variants"]
    path = f"/projects/{pid}/markush-runs/{run}/validation"
    decision_path = f"/projects/{pid}/markush-variants/{b['id']}/decision"
    body = {"decision": "APPROVE", "expected_version": 0, "validation_id": str(uuid4()),
            "reviewer_id": "chemist", "rationale": "Reviewed the synthetic scope"}
    assert client.post(decision_path, json=body).json()["detail"]["code"] == "MARKUSH_VALIDATION_REQUIRED"
    assert client.get(path).status_code == 409
    queued = client.post(path)
    assert queued.status_code == 202, queued.text
    validation = queued.json()["id"]
    assert client.post(path).json()["id"] == validation
    assert MarkushValidationWorker(sessions, storage).run_once()
    assert client.get(f"/runs/{validation}").json()["status"] == "SUCCEEDED"
    report = client.get(path).json()
    assert report["status"] == "REVIEW_READY"
    assert report["active_approval_id"] is None
    assert report["review_version"] == 0
    assert len(report["evidence"]) == 2
    assert all(ref["locator"] and ref["source_version"] == 1 for ref in report["evidence"].values())
    assert client.post(decision_path, json=body).json()["detail"]["code"] == "STALE_MARKUSH_REVIEW"
    body["validation_id"] = validation
    other = project(client)
    assert client.get(path.replace(pid, other)).status_code == 404
    assert client.post(decision_path.replace(pid, other), json=body).status_code == 404
    assert client.post(decision_path, json=body | {"rationale": "  "}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda _: client.post(decision_path, json=body), range(2)))
    assert sorted(row.status_code for row in responses) == [201, 409]
    approval = next(row.json() for row in responses if row.status_code == 201)
    assert approval["variant_hash"] == report["variants"][1]["variant_hash"]
    assert report["dataset_revision_id"] == approval["dataset_revision_id"]
    with sessions.begin() as db:
        resolved = require_approved_markush(db, UUID(pid), UUID(approval["id"]))
        assert resolved.model.level == "B"
        assert set(map(str, resolved.compound_ids)) == set(compounds)

    a_path = decision_path.replace(b["id"], a["id"])
    replacement = client.post(a_path, json=body | {"expected_version": 1})
    assert replacement.status_code == 201, replacement.text
    active = replacement.json()["id"]
    current = client.get(path).json()
    assert current["active_approval_id"] == active
    assert [row["id"] for row in current["reviews"]] == [active, approval["id"]]
    with sessions.begin() as db, pytest.raises(Problem, match="current approved variant"):
        require_approved_markush(db, UUID(pid), UUID(approval["id"]))

    new_run = client.post(endpoint, json=generation | {"rule_version": "test-v2"}).json()["id"]
    assert new_run != run
    assert client.post(endpoint, json=generation).json()["id"] == run
    stale = client.get(path).json()
    assert stale["status"] == "STALE" and stale["active_approval_id"] is None
    assert stale["issues"][-1]["code"] == "MARKUSH_RUN_SUPERSEDED"
    assert len(stale["reviews"]) == 2
    with sessions.begin() as db, pytest.raises(Problem) as err:
        require_approved_markush(db, UUID(pid), UUID(active))
    assert err.value.code == "MARKUSH_RUN_SUPERSEDED"


@pytest.mark.parametrize("setup", [8192], indirect=True)
def test_patent_draft_worker_api_versions_and_stale_approval(setup):
    from backend.app.markush import MarkushWorker
    from backend.app.markush_validation import MarkushValidationWorker
    from backend.app.patent_drafts import DraftWorker

    client, sessions, storage = setup
    pid, aid, _, compounds = prepare_markush_analysis(setup, draft_records=True)
    assert AnalysisWorker(sessions, storage).run_once()
    run = client.post(f"/projects/{pid}/analyses/{aid}/markush",
                      json={"series_name": "test series"}).json()["id"]
    assert MarkushWorker(sessions, storage).run_once()
    variants = client.get(f"/projects/{pid}/markush-variants", params={"run_id": run}).json()
    variant = variants["variants"][0]["id"]
    validation = client.post(f"/projects/{pid}/markush-runs/{run}/validation").json()["id"]
    assert MarkushValidationWorker(sessions, storage).run_once()
    decision_url = f"/projects/{pid}/markush-variants/{variant}/decision"
    decision = {"decision": "APPROVE", "expected_version": 0, "validation_id": validation,
                "reviewer_id": "expert", "rationale": "Checked the synthetic series"}
    approval = client.post(decision_url, json=decision)
    assert approval.status_code == 201, approval.text

    other = project(client)
    listing = f"/projects/{pid}/drafts"
    request = {
        "approval_id": approval.json()["id"], "suggest_prose": True,
        "activity_profiles": [{"assay_id": "assay-A", "endpoint": "IC50", "unit": "uM", "bands": [
            {"label": "A", "upper": "10"}, {"label": "B", "lower": "10", "lower_inclusive": True},
        ]}],
    }
    assert client.post(listing.replace(pid, other), json=request).status_code == 404
    queued = client.post(listing, json=request)
    assert queued.status_code == 202, queued.text
    job_id = queued.json()["id"]
    assert client.post(listing, json=request).json()["id"] == job_id
    detail = f"{listing}/{job_id}"
    assert client.get(detail).status_code == 404
    worker = DraftWorker(sessions, storage)
    assert worker.run_once()
    job = client.get(f"/runs/{job_id}").json()
    assert job["status"] == "SUCCEEDED", job
    assert client.post(listing, json=request).status_code == 200
    original = client.get(detail).json()
    assert original["numbering_map"] == dict(zip(sorted(compounds), [1, 2], strict=True))
    assert original["version"] == 1
    assert original["dataset_revision_id"] == approval.json()["dataset_revision_id"]
    assert {"code": "DRAFT_PROSE_SUGGESTION_UNAVAILABLE"} in original["issues"]
    examples = original["sections"][2]["blocks"]
    result, = examples[-1]["rows"]
    assert result["raw_value"] == "<=10" and result["category"]["status"] == "INDETERMINATE"
    assert result["assay"]["protocol_ref"] == "P-A"
    compound_example = next(row for row in examples if row.get("compound_id") == result["compound_id"])
    assert compound_example["patent_number"] == result["patent_number"]
    assert compound_example["records"] == [{"steps": "Procedure S", "characterization": "Characterization C"}]
    fact = original["fact_map"][result["fact_id"]]
    assert all(original["evidence"][key]["locator"] for key in fact["evidence_ids"])
    assert client.get(detail.replace(pid, other)).status_code == 404
    assert client.post(listing, json=request | {"external_sections": {"BACKGROUND": str(uuid4())}}
                       ).json()["detail"]["code"] == "DRAFT_CONTEXT_DISABLED"

    edit = {"expected_version": 1, "editor_id": "expert", "rationale": "Clarified the wording",
            "blocks": {"summary-intro": {"text": "Compounds of Formula (I) are described.",
                                         "fact_ids": ["formula"]}}}
    assert client.patch(detail, json=edit | {"blocks": {"claim-1": {
        "text": "Expanded claim", "fact_ids": ["formula"],
    }}}).status_code == 422
    assert client.patch(detail, json=edit | {"blocks": {"summary-intro": {
        "text": "Expanded claim", "fact_ids": ["wrong"],
    }}}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        edits = list(pool.map(lambda _: client.patch(detail, json=edit), range(2)))
    assert sorted(response.status_code for response in edits) == [201, 409]
    updated = client.get(detail).json()
    assert updated["version"] == 2 and updated["claims"] == original["claims"]
    assert updated["fact_map"] == original["fact_map"]
    assert updated["sections"][0]["blocks"][0]["text"] == edit["blocks"]["summary-intro"]["text"]
    assert client.get(detail, params={"version": 1}).json() == original
    assert [item["version"] for item in client.get(listing).json()] == [2]

    waiting = client.post(listing, json=request | {"language": "ru"}).json()["id"]
    assert client.post(decision_url, json=decision | {
        "decision": "REQUEST_CHANGES", "expected_version": 1,
    }).status_code == 201
    assert client.get(detail).json()["status"] == "STALE"
    assert client.patch(detail, json=edit | {"expected_version": 2}).status_code == 409
    assert client.post(listing, json=request).status_code == 409
    assert worker.run_once()
    assert client.get(f"/runs/{waiting}").json()["error"]["code"] == "MARKUSH_APPROVAL_INACTIVE"
    assert client.get(f"{listing}/{waiting}").status_code == 404


@pytest.mark.parametrize("setup", [8192], indirect=True)
def test_markush_blocks_critical_approval_and_detects_source_and_fact_updates(setup):
    from rdkit import Chem

    from backend.app.markush import MarkushWorker
    from backend.app.markush_validation import MarkushValidationWorker

    client, sessions, storage = setup
    pid, aid, match, _ = prepare_markush_analysis(setup, extra_record=True)
    assert AnalysisWorker(sessions, storage).run_once()
    enqueue_generation = f"/projects/{pid}/analyses/{aid}/markush"
    run = client.post(enqueue_generation, json={"series_name": "test series", "exclusions": [{
        "groups": {"R1": "F[*:1]"},
        "approval": {"reviewer_id": "chemist", "rationale": "Evaluate the excluded combination"},
    }]}).json()["id"]
    assert MarkushWorker(sessions, storage).run_once()
    path = f"/projects/{pid}/markush-runs/{run}/validation"
    validation = client.post(path).json()["id"]
    assert MarkushValidationWorker(sessions, storage).run_once()
    report = client.get(path).json()
    assert report["status"] == "BLOCKED"
    variant = report["variants"][0]
    decision = f"/projects/{pid}/markush-variants/{variant['variant_id']}/decision"
    body = {"decision": "APPROVE", "expected_version": 0, "validation_id": validation,
            "reviewer_id": "chemist", "rationale": "Reviewed the excluded combination"}
    assert client.post(decision, json=body).json()["detail"]["code"] == "MARKUSH_APPROVAL_BLOCKED"
    request_changes = client.post(decision, json=body | {"decision": "REQUEST_CHANGES"})
    assert request_changes.status_code == 201, request_changes.text
    assert client.get(path).json()["active_approval_id"] is None

    reviews = f"/projects/{pid}/match-runs/{match}/reviews"
    missing, = client.get(reviews, params={"status": "MISSING"}).json()
    revision = client.post(f"{reviews}/{missing['id']}", json={
        "expected_version": 0, "status": "REJECTED", "reviewer_id": "chemist",
        "rationale": "The experimental source needs correction",
    })
    assert revision.status_code == 201, revision.text
    stale = client.get(path).json()
    assert stale["status"] == "STALE"
    assert {row["code"] for row in stale["issues"]} == {"DATASET_REVIEW_CHANGED"}

    replacement = Chem.MolToMolBlock(Chem.MolFromSmiles("CCO")) + ">  <CODE>\nC\n\n$$$$\n"
    assert upload(client, pid, "series.sdf", replacement.encode()).status_code == 201
    issues = client.get(path).json()["issues"]
    assert {row["code"] for row in issues} == {"DATASET_REVIEW_CHANGED", "SOURCE_VERSION_CHANGED"}
