import io

import pytest

from backend.app.worker import Worker
from test_intake_postgres import project, setup as postgres_setup, upload


@pytest.fixture
def setup(tmp_path, monkeypatch, request):
    yield from postgres_setup.__wrapped__(tmp_path, monkeypatch, request)


def test_application_catalog_keeps_documents_and_runs_in_separate_projects(setup):
    client, _, _ = setup
    first, second = project(client), project(client)
    source = upload(client, first, 'data.csv', b'id,value\nA,2\n').json()
    assert client.get(f'/projects/{second}/files').json() == []
    assert client.get(f'/projects/{second}/drafts').json() == []
    application = client.post(f'/projects/{first}/automatic-applications', json={'source_ids': [source['id']]}).json()
    rows = client.get('/projects').json()
    assert [row['id'] for row in rows] == [first, second]
    assert rows[0]['automatic_application_id'] == application['id']
    assert rows[1]['automatic_application_id'] is None
    assert 'config' not in rows[0] and rows[0]['created_at']
    assert client.get('/projects', params={'offset': 1, 'limit': 1}).json() == [rows[1]]
    assert client.get('/projects', params={'offset': -1}).status_code == 422
    assert client.get('/projects', params={'limit': 101}).status_code == 422
    assert client.post(f'/projects/{second}/automatic-applications', json={'source_ids': [source['id']]}).status_code >= 400
    other_source = upload(client, second, 'data.csv', b'id,value\nA,2\n').json()
    assert other_source['id'] != source['id'] and other_source['version'] == 1
    assert [row['id'] for row in client.get(f'/projects/{first}/files').json()] == [source['id']]
    client.headers.pop('Authorization')
    assert client.get('/projects').status_code == 403


def test_archived_documents_keep_pinned_sources_and_can_be_restored(setup):
    client, sessions, storage = setup
    pid = project(client)
    content = b"id,value\nA,2\n"
    source = upload(client, pid, "values.csv", content).json()
    path = f"/projects/{pid}/files"
    queued = client.post(f"/projects/{pid}/runs", json={"source_ids": [source["id"]]})
    assert queued.status_code == 202
    removed = client.delete(path + '/' + source["id"])
    assert removed.status_code == 200 and removed.json()["archived"]
    assert client.get(path).json() == []
    assert client.get(path, params={"include_archived": True}).json()[0]["archived"]
    assert client.post(f"/projects/{pid}/runs", json={}).json()["detail"]["code"] == "NO_SOURCES"
    assert client.post(f"/projects/{pid}/runs", json={"source_ids": [source["id"]]}).status_code == 422
    assert Worker(sessions, storage).run_once()
    assert client.get(f"/runs/{queued.json()['id']}").json()["status"] == "SUCCEEDED"
    restored = client.post(path + '/' + source["id"] + '/restore')
    assert restored.status_code == 200 and not restored.json()["archived"]
    assert len(client.get(path).json()) == 1
    client.delete(path + '/' + source["id"])
    # Explicitly uploading the same original restores its registration, without duplicating it.
    again = upload(client, pid, "values.csv", content)
    assert again.status_code == 200 and again.json()["id"] == source["id"]
    assert not client.get(path).json()[0]["archived"]
    other = project(client)
    assert client.delete(f"/projects/{other}/files/{source['id']}").status_code == 404
    assert client.post(f"/projects/{other}/files/{source['id']}/restore").status_code == 404


def test_workspace_settings_are_versioned_and_preserve_unrelated_configuration(setup):
    client, _, _ = setup
    response = client.post('/projects', json={"name": "Workspace", "config": {"defaults": {"namespace": "chem"}}})
    pid = response.json()["id"]
    path = f"/projects/{pid}"
    original = client.get(path).json()
    body = {"name": "Edited", "knowledge_enabled": True, "expected_config_hash": original["config_hash"]}
    updated = client.patch(path, json=body)
    assert updated.status_code == 200
    assert updated.json()["config"] == {"defaults": {"namespace": "chem"}, "knowledge": {"enabled": True}}
    assert client.patch(path, json=body).status_code == 409
    renamed = client.patch(path, json={**body, "expected_config_hash": updated.json()["config_hash"], "name": "Renamed"})
    assert renamed.status_code == 200
    assert client.patch(path, json={**body, "expected_config_hash": updated.json()["config_hash"], "name": "Conflicting rename"}).status_code == 409
    assert client.patch(path, json={**body, "expected_config_hash": renamed.json()["config_hash"], "name": "  "}).status_code == 422
    client.headers.pop('Authorization')
    assert client.get(path).status_code == 403
    assert client.patch(path, json=body).status_code == 403


def test_project_corpus_import_is_scoped_immutable_and_searchable(setup):
    from backend.app.knowledge import ContextWorker

    client, sessions, storage = setup
    pid, other = project(client), project(client)
    current = client.get(f"/projects/{pid}").json()
    assert client.patch(f"/projects/{pid}", json={"name": current["name"],
        "expected_config_hash": current["config_hash"], "knowledge_enabled": True}).status_code == 200
    body = {"name": "Reviewed sources", "version": "1", "project_id": pid, "excerpts": [{
        "source": "https://example.org/handbook", "document": "Synthetic handbook", "version": "1",
        "published_on": "2025-01-01", "jurisdiction": "WO", "area": "drafting",
        "kind": "GUIDELINE", "locator": "Section 1", "text": "Chemical patent drafting uses verified scientific evidence.",
    }]}
    path = f"/projects/{pid}/knowledge-corpora"
    imported = client.post(path, json=body)
    assert imported.status_code == 201, imported.text
    assert client.get(path).json() == [imported.json()]
    assert client.get(f"/projects/{other}/knowledge-corpora").json() == []
    assert client.post(f"/projects/{other}/knowledge-corpora", json=body).status_code == 422
    assert client.post(path, json=body).json() == imported.json()
    changed = {**body, "excerpts": [{**body["excerpts"][0], "text": "Changed scientific evidence."}]}
    assert client.post(path, json=changed).status_code == 409
    queued = client.post(f"/projects/{pid}/context-runs", json={"query": "chemical patent", "purpose": "PATENT_DRAFT",
        "corpus_version_id": imported.json()["id"]})
    assert queued.status_code == 202
    assert ContextWorker(sessions, storage).run_once()
    result = client.get(f"/projects/{pid}/context-runs/{queued.json()['id']}").json()
    assert result["status"] == "VERIFIED" and result["citations"][0]["locator"] == "Section 1"
    runs = client.get(f"/projects/{pid}/runs", params={"stage": "knowledge", "limit": 1}).json()
    assert [row["id"] for row in runs] == [queued.json()["id"]]
    assert client.get(f"/projects/{other}/runs").json() == []
    assert client.get(f"/projects/{pid}/runs", params={"offset": 1}).json() == []


@pytest.mark.parametrize("setup", [1048576], indirect=True)
def test_archiving_does_not_remove_originals_or_previous_draft_facts(setup):
    from backend.app.storage import LocalStorage
    client, _, storage = setup
    pid = project(client)
    source = upload(client, pid, "source.txt", "Original source text.".encode()).json()
    client.delete(f"/projects/{pid}/files/{source['id']}")
    with storage.stage(io.BytesIO(b"Original source text.")) as staged:
        assert isinstance(storage, LocalStorage)
        storage.verify(staged.sha256, staged.sha256, staged.size)
