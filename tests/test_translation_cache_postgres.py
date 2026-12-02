from copy import deepcopy
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from backend.app.db import DraftCheckpoint, Job
from backend.app.draft_checkpoints import CheckpointStore
from backend.app.intake import digest
from backend.app.worker import Worker
from test_intake_postgres import project

pytest_plugins = ['test_intake_postgres']
pytestmark = pytest.mark.parametrize('setup', [1048576], indirect=True)


class TranslationWorker(Worker):
    stage = 'automatic_draft'
    implementation = 'translation-cache-control'


def claim(sessions, storage, pid, version):
    config = {'document_version': version}
    with sessions.begin() as db:
        db.add(Job(project_id=UUID(pid), stage=TranslationWorker.stage,
            implementation=TranslationWorker.implementation, input_hash=digest(str(uuid4())),
            config_hash=digest(config), config=config, inputs=[]))
    worker = TranslationWorker(sessions, storage)
    return worker, worker.claim()


def seed(setup):
    client, sessions, storage = setup
    pid = project(client)
    worker, attempt = claim(sessions, storage, pid, 1)
    source = 'Материал 10 mg'
    context = {'source': source, 'provider': 'fixture-model', 'prompt_version': 'control-v1'}
    payload = {'source': source, 'provider': 'fixture-model', 'english': 'Material 10 mg'}
    key = 'english:' + sha256(source.encode()).hexdigest()
    assert CheckpointStore(worker, attempt).translation(key, context, lambda: payload) == payload
    worker.finish(attempt, {'complete': True})
    return pid, attempt, key, context, payload


def test_new_document_reuses_verified_translation_from_previous_run(setup):
    _, sessions, storage = setup
    pid, previous, key, context, payload = seed(setup)
    worker, attempt = claim(sessions, storage, pid, 2)
    def unexpected():
        raise AssertionError('The model must not be called for an unchanged verified passage')
    assert CheckpointStore(worker, attempt).translation(key, context, unexpected) == payload
    with sessions() as db:
        saved = db.get(DraftCheckpoint, (attempt.job_id, key))
        assert saved.output_hash == digest(payload)
        assert saved.context_hash == digest({'config': attempt.config, 'context': context})
        assert db.get(DraftCheckpoint, (previous.job_id, key)).payload == payload


@pytest.mark.parametrize('change', ['project', 'provider', 'prompt', 'checksum', 'invalid_value'])
def test_reuse_rejects_other_contexts_and_unverified_values(setup, change):
    client, sessions, storage = setup
    pid, previous, key, context, payload = seed(setup)
    context = deepcopy(context)
    if change == 'project':
        pid = project(client)
    elif change == 'provider':
        context['provider'] = 'another-model'
    elif change == 'prompt':
        context['prompt_version'] = 'control-v2'
    else:
        with sessions.begin() as db:
            row = db.scalar(select(DraftCheckpoint).where(DraftCheckpoint.run_id == previous.job_id))
            if change == 'checksum':
                row.output_hash = '0' * 64
            else:
                row.payload = {**row.payload, 'english': 'Material 99 mg'}
                row.output_hash = digest(row.payload)
    worker, attempt = claim(sessions, storage, pid, 2)
    calls = []
    fresh = {**payload, 'provider': context['provider'], 'english': 'Fresh material 10 mg'}
    def generate():
        calls.append(True)
        return fresh
    assert CheckpointStore(worker, attempt).translation(key, context, generate) == fresh
    assert len(calls) == 1
