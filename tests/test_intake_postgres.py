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
from backend.app.db import Job, SourceFile
from backend.app.storage import LocalStorage
from backend.app.worker import Worker

AUTH = {"Authorization": "Bearer integration-test"}
CSV = b"id,value\n1,2\n"


@pytest.fixture
def setup(tmp_path, monkeypatch):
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
        storage = LocalStorage(tmp_path, 128)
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
