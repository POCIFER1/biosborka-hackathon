import os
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
from backend.app.db import Evidence, ExtractedRecord, Job, SourceFile
from backend.app.matching import MatchWorker
from backend.app.parsing import ParseWorker
from backend.app.storage import LocalStorage
from backend.app.worker import Worker

AUTH = {"Authorization": "Bearer integration-test"}
CSV = b"id,value\n1,2\n"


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
