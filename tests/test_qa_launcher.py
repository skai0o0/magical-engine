import asyncio
import os
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest
import httpx
from uuid import uuid4
from fastapi.testclient import TestClient

from magical_engine import qa_launcher
from magical_engine.qa_mock import SYNTHETIC_KEY


@pytest.fixture
def qa_env(tmp_path, monkeypatch):
    directory = tmp_path / 'qa'
    directory.mkdir(mode=0o700)
    monkeypatch.setattr(qa_launcher, 'QA_DIR', directory)
    monkeypatch.setattr(qa_launcher.pwd, 'getpwnam', lambda _: type('User', (), {'pw_uid': os.geteuid()})())
    monkeypatch.setenv('ME_QA_DATA_DIR', str(directory))
    monkeypatch.setenv('ME_QA_REVISION', 'a' * 40)
    monkeypatch.setattr(qa_launcher.subprocess, 'run', lambda args, **kwargs: type('Result', (), {
        'stdout': 'a' * 40 + '\n' if 'rev-parse' in args else ''})())
    for name in qa_launcher.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    return directory


def test_prerequisites_and_rejections(qa_env, monkeypatch):
    assert qa_launcher.check_prerequisites() == 'a' * 40
    monkeypatch.setenv('MAGICAL_ENGINE_API_KEY', 'real-value-must-not-be-used')
    with pytest.raises(RuntimeError, match='non-synthetic'):
        qa_launcher.check_prerequisites()
    monkeypatch.setenv('MAGICAL_ENGINE_API_KEY', SYNTHETIC_KEY)
    monkeypatch.setenv('ME_QA_REVISION', 'invalid')
    with pytest.raises(RuntimeError, match='commit SHA'):
        qa_launcher.check_prerequisites()


@pytest.mark.parametrize('head,status,match', [('b' * 40, '', 'does not match'), ('a' * 40, ' M file\n', 'dirty')])
def test_revision_attestation_rejects_mismatch_and_dirty(qa_env, monkeypatch, head, status, match):
    monkeypatch.setattr(qa_launcher.subprocess, 'run', lambda args, **kwargs: type('Result', (), {
        'stdout': head if 'rev-parse' in args else status})())
    with pytest.raises(RuntimeError, match=match):
        qa_launcher.check_prerequisites()


def test_symlinks_and_unmarked_data_are_rejected(qa_env):
    (qa_env / 'unmarked').write_text('do not touch')
    with pytest.raises(RuntimeError, match='empty'):
        qa_launcher.check_prerequisites()
    (qa_env / 'unmarked').unlink()
    (qa_env / 'link').symlink_to(Path('/tmp'))
    with pytest.raises(RuntimeError, match='symlink'):
        qa_launcher.check_prerequisites()


def test_app_exposes_mock_status_and_blocks_experimental(qa_env, monkeypatch):
    qa_launcher.check_prerequisites()
    for name in qa_launcher.KEY_NAMES:
        monkeypatch.setenv(name, SYNTHETIC_KEY)
    with TestClient(qa_launcher.make_app('a' * 40), base_url='http://127.0.0.1') as client:
        data = client.get('/api/qa/status').json()
        assert data['mode'] == 'MOCK' and data['process_counters']['mock_dispatches'] == 0
        assert data['historical_dispatch_totals'] is None and data['runtime_instance_id']
        assert data['seeded_session']['seeded']
        assert client.put('/api/qa/scenario', json={'scenario': 'timeout'}).status_code == 200
        assert client.get('/api/qa/status').json()['fixture'] == 'timeout'
        assert client.put('/api/qa/scenario', json={'scenario': 'invalid'}).status_code == 422
        assert client.get('/api/decision-inference?view=authoritative').status_code == 403
        assert client.get('/api/qa/status', headers={'host': 'meqa.skai0o0.id.vn'}).status_code == 400


def start_fixture():
    async def run():
        app = qa_launcher.make_app('a' * 40)
        async with app.router.lifespan_context(app):
            return dict(app.state.qa_seed)
    with patch.dict(os.environ, {name: SYNTHETIC_KEY for name in qa_launcher.KEY_NAMES}):
        return asyncio.run(run())


def row_counts(directory):
    with closing(sqlite3.connect(directory / 'sessions.sqlite3')) as db:
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {table: db.execute('SELECT count(*) FROM "' + table + '"').fetchone()[0] for table in tables}


def test_fixture_restart_reuses_artifacts(qa_env):
    qa_launcher.check_prerequisites()
    first = start_fixture()
    counts = row_counts(qa_env)
    snapshots = {p.name for p in (qa_env / 'decision-snapshots').glob('*.json')}
    assert len(snapshots) == 3
    assert counts['group_sessions'] == 1
    baseline = qa_env / 'baselines' / 'synthetic-golden.json'
    baseline.write_bytes(b'unchanged golden baseline')
    second = start_fixture()
    assert first == second
    assert row_counts(qa_env) == counts
    assert {p.name for p in (qa_env / 'decision-snapshots').glob('*.json')} == snapshots
    assert baseline.read_bytes() == b'unchanged golden baseline'


@pytest.mark.parametrize('damage', ['snapshot', 'session', 'database', 'corrupt', 'version', 'fixture_version', 'round', 'roster'])
def test_fixture_damage_fails_before_storage_initialization(qa_env, damage):
    qa_launcher.check_prerequisites()
    seed = start_fixture()
    manifest_path = qa_env / qa_launcher.MANIFEST
    if damage == 'snapshot':
        (qa_env / 'decision-snapshots' / (seed['snapshots']['v1']['id'] + '.json')).unlink()
    elif damage == 'database':
        (qa_env / 'sessions.sqlite3').unlink()
    elif damage in ('session', 'round', 'roster'):
        with sqlite3.connect(qa_env / 'sessions.sqlite3') as db:
            if damage == 'session':
                db.execute('DELETE FROM group_sessions WHERE id=?', (seed['session_id'],))
            elif damage == 'round':
                db.execute('DELETE FROM group_rounds WHERE id=?', (seed['round_id'],))
            else:
                db.execute("DELETE FROM group_participants WHERE session_id=? AND character_id='ha'", (seed['session_id'],))
    elif damage == 'corrupt':
        manifest_path.write_text('{broken')
    else:
        manifest = json.loads(manifest_path.read_text())
        manifest['fixture_version' if damage == 'fixture_version' else 'schema_version'] = 1
        manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match='fixture manifest or artifacts'):
        start_fixture()
    if damage == 'database':
        assert not (qa_env / 'sessions.sqlite3').exists()


def test_interrupted_initialization_is_not_reseeded(qa_env, monkeypatch):
    qa_launcher.check_prerequisites()
    original_seed = qa_launcher.seed_session
    def fail_seed(engine):
        original_seed(engine)
        raise RuntimeError('interrupted')
    monkeypatch.setattr(qa_launcher, 'seed_session', fail_seed)
    with pytest.raises(RuntimeError, match='interrupted'):
        start_fixture()
    assert json.loads((qa_env / qa_launcher.MANIFEST).read_text())['state'] == 'INITIALIZING'
    counts = row_counts(qa_env)
    with pytest.raises(RuntimeError, match='fixture manifest or artifacts'):
        start_fixture()
    assert row_counts(qa_env) == counts


def test_existing_data_without_manifest_is_not_adopted(qa_env):
    qa_launcher.check_prerequisites()
    existing = qa_env / 'sessions.sqlite3'
    existing.write_bytes(b'preserve')
    with pytest.raises(RuntimeError, match='without a fixture manifest'):
        start_fixture()
    assert existing.read_bytes() == b'preserve'
    assert not (qa_env / qa_launcher.MANIFEST).exists()


def test_snapshot_history_privacy_and_counters(qa_env):
    qa_launcher.check_prerequisites()
    async def run():
        app = qa_launcher.make_app('a' * 40)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1') as client:
                status = (await client.get('/api/qa/status')).json()
                seed = status['seeded_session']
                assert status['process_counters']['initialization_mock_dispatches'] == 2
                assert status['process_counters']['interactive_mock_dispatches'] == 0
                assert status['historical_dispatch_totals'] is None
                scope = '/api/sessions/' + seed['session_id']
                history = scope + '/rounds/' + seed['round_id'] + '/decisions'
                entries = (await client.get(history, params={'view': 'authoritative', 'npc_id': 'khanh'})).json()
                assert {entry['id'] for entry in entries} == {item['id'] for item in seed['snapshots'].values()}
                assert (await client.get(history, params={'npc_id': 'khanh'})).status_code == 404
                for version in (1, 2, 3):
                    identifier = seed['snapshots'][f'v{version}']['id']
                    detail = scope + '/decisions/' + identifier
                    response = await client.get(detail, params={'view': 'authoritative'})
                    assert response.status_code == 200
                    snapshot = response.json()
                    assert snapshot['schema_version'] == version and snapshot['error'] is None
                    if version < 3:
                        assert 'value' in snapshot['result']
                    else:
                        assert set(snapshot['answers']) == {'speak_now', 'conversation_action', 'response_urgency'}
                        assert all(answer['result'] and answer['error'] is None for answer in snapshot['answers'].values())
                    assert (await client.get(detail)).status_code == 404
                    assert (await client.get(f'/api/sessions/{uuid4()}/decisions/{identifier}', params={'view': 'authoritative'})).status_code == 404
                assert (await client.get('/api/decision-inference', params={'view': 'authoritative'})).status_code == 403
                assert (await client.post(scope + '/rounds/' + seed['round_id'] + '/live-decision-preview', params={'view': 'authoritative'}, json={})).status_code == 403
    with patch.dict(os.environ, {name: SYNTHETIC_KEY for name in qa_launcher.KEY_NAMES}):
        asyncio.run(run())


@pytest.mark.parametrize('damage', ['v1_result', 'v2_result', 'v3_answer', 'card', 'event', 'observers'])
def test_fixture_content_damage_fails_closed(qa_env, damage):
    qa_launcher.check_prerequisites()
    seed = start_fixture()
    if damage.startswith('v'):
        version = damage[:2]
        path = qa_env / 'decision-snapshots' / (seed['snapshots'][version]['id'] + '.json')
        snapshot = json.loads(path.read_text())
        if version == 'v3':
            del snapshot['answers']['conversation_action']['result']
        else:
            del snapshot['result']
        path.write_text(json.dumps(snapshot))
    else:
        with sqlite3.connect(qa_env / 'sessions.sqlite3') as db:
            if damage == 'card':
                db.execute("UPDATE group_participants SET card='damaged' WHERE character_id='ha'")
            elif damage == 'event':
                db.execute("UPDATE group_events SET content='damaged' WHERE sequence=1")
            else:
                db.execute("DELETE FROM group_event_observers WHERE observer_id='ha' AND event_id IN (SELECT id FROM group_events WHERE sequence=0)")
    with pytest.raises(RuntimeError, match='fixture manifest or artifacts'):
        start_fixture()
