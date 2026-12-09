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
        qa_launcher.prepare_marker()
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


def all_database_counts(directory):
    counts = {}
    for path in directory.glob('*.sqlite*'):
        if path.suffix not in ('.sqlite', '.sqlite3'):
            continue
        with closing(sqlite3.connect(path)) as db:
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            counts[path.name] = {table: db.execute('SELECT count(*) FROM "' + table + '"').fetchone()[0]
                                 for table in tables}
    return counts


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


@pytest.mark.parametrize('version,damage', [
    ('v1', 'missing'), ('v2', 'malformed'), ('v3', 'missing'), ('v3', 'malformed'),
    ('v3', 'noul'), ('v3', 'choice_mass'), ('v3', 'choice_id'), ('v3', 'score'),
    ('v3', 'scope'), ('v3', 'identity'),
])
def test_semantic_damage_with_updated_digest_is_rejected(qa_env, version, damage):
    import hashlib
    seed = start_fixture()
    manifest_path = qa_env / qa_launcher.MANIFEST
    manifest = json.loads(manifest_path.read_text())
    path = qa_env / 'decision-snapshots' / (seed['snapshots'][version]['id'] + '.json')
    snapshot = json.loads(path.read_text())
    if version != 'v3':
        if damage == 'missing':
            del snapshot['result']
        else:
            snapshot['result'] = {'value': 'bad'}
    elif damage == 'missing':
        del snapshot['answers']['conversation_action']
    elif damage == 'malformed':
        snapshot['answers']['conversation_action']['result'] = 'bad'
    elif damage == 'noul':
        snapshot['answers']['speak_now']['result']['value'] = 2
    elif damage == 'choice_mass':
        snapshot['answers']['conversation_action']['result']['distribution'][0]['value'] = 0.1
    elif damage == 'choice_id':
        snapshot['answers']['conversation_action']['result']['distribution'][0]['id'] = 'other'
    elif damage == 'score':
        snapshot['answers']['response_urgency']['result']['level_id'] = 'other'
    elif damage == 'scope':
        snapshot['trace']['session_id'] = str(uuid4())
    else:
        snapshot['questions'][0]['question_id'] = 'other'
    path.write_text(json.dumps(snapshot))
    manifest['snapshots'][version]['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match='fixture manifest or artifacts'):
        start_fixture()


def test_restart_process_counters_and_snapshot_bytes(qa_env):
    async def run_once():
        app = qa_launcher.make_app('a' * 40)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1') as client:
                return (await client.get('/api/qa/status')).json()
    with patch.dict(os.environ, {name: SYNTHETIC_KEY for name in qa_launcher.KEY_NAMES}):
        first = asyncio.run(run_once())
        counts = all_database_counts(qa_env)
        snapshots = {p.name: p.read_bytes() for p in (qa_env / 'decision-snapshots').glob('*.json')}
        second = asyncio.run(run_once())
    for status, expected in ((first, 2), (second, 0)):
        assert status['process_counters']['initialization_mock_dispatches'] == expected
        assert status['process_counters']['interactive_mock_dispatches'] == 0
        assert status['process_counters']['rejected_requests'] == 0
        assert status['historical_dispatch_totals'] is None
    assert first['runtime_instance_id'] != second['runtime_instance_id']
    assert first['seeded_session'] == second['seeded_session']
    assert counts == all_database_counts(qa_env)
    assert snapshots == {p.name: p.read_bytes() for p in (qa_env / 'decision-snapshots').glob('*.json')}


def test_seed_grant_consumed_and_operator_grant_works(qa_env):
    from magical_engine.native_decision import NativeGrantInput, NativeSelection
    from magical_engine.decision_journal import DecisionConfirmation
    async def run():
        app = qa_launcher.make_app('a' * 40)
        async with app.router.lifespan_context(app):
            native = app.state.native_decisions
            seed = app.state.qa_seed
            selection = NativeSelection(npc_id='khanh', questions=list(qa_launcher.QUESTIONS))
            assert native.configuration()['grant'] is None
            assert not native.preview(seed['session_id'], seed['round_id'], selection)['ready']
            with closing(sqlite3.connect(qa_env / 'decision-native-dispatch.sqlite')) as db:
                limits, revoked = db.execute('SELECT limits, revoked_at FROM decision_grant').fetchone()
                assert json.loads(limits)['max_dispatches'] == 1
                assert json.loads(limits)['total_questions'] == 3 and revoked
                assert db.execute('SELECT count(*) FROM decision_attempt').fetchone()[0] == 1
            profile = native.configuration()['profile']
            operator_grant = native.issue_grant(NativeGrantInput(max_dispatches=1, total_questions=3, total_body_bytes=65000,
                profile_revision=profile['revision'], expected_grant_id=None))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1') as client:
                assert (await client.get('/api/qa/status')).json()['process_counters']['interactive_mock_dispatches'] == 0
                pre = native.preview(seed['session_id'], seed['round_id'], selection)
                assert pre['ready']
                result = await native.confirm(seed['session_id'], seed['round_id'], DecisionConfirmation(
                    preview_id=pre['preview_id'], confirmation_id=uuid4()))
                assert result['error'] is None
                assert (await client.get('/api/qa/status')).json()['process_counters']['interactive_mock_dispatches'] == 1
        restarted = qa_launcher.make_app('a' * 40)
        async with restarted.router.lifespan_context(restarted):
            assert restarted.state.native_decisions.configuration()['grant']['id'] == operator_grant['id']
    with patch.dict(os.environ, {name: SYNTHETIC_KEY for name in qa_launcher.KEY_NAMES}):
        asyncio.run(run())


def test_actual_roleplay_dispatch_is_rejected_without_retry(qa_env, monkeypatch):
    monkeypatch.setenv('ME_ADDITIONAL_HOSTS', 'external.example')
    monkeypatch.setenv('ME_PERMITTED_ORIGINS', 'https://external.example')
    async def run():
        app = qa_launcher.make_app('a' * 40)
        async with app.router.lifespan_context(app):
            seed = app.state.qa_seed
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1') as client:
                config = {'provider': 'openai-compatible', 'base_url': 'https://roleplay.invalid/v1',
                          'model': 'synthetic', 'context_window': 8192, 'max_output_tokens': 128}
                assert (await client.put('/api/config', json=config)).status_code == 200
                root = '/api/sessions/' + seed['session_id']
                assert (await client.put(root + '/generation-mode', json={'mode': 'sequential', 'context_mode': 'isolated'})).status_code == 200
                opened = await client.post(root + '/rounds', json={'text': 'Synthetic test'})
                assert opened.status_code == 201
                round_id = opened.json()['rounds'][-1]['id']
                before = row_counts(qa_env)['group_events']
                counters = (await client.get('/api/qa/status')).json()['process_counters']
                response = await client.post(root + '/rounds/' + round_id + '/generations', json={'speaker_id': 'khanh'})
                assert response.status_code == 200
                assert 'error' in response.text
                after = (await client.get('/api/qa/status')).json()['process_counters']
                assert after['rejected_requests'] == counters['rejected_requests'] + 1, response.text
                assert after['initialization_mock_dispatches'] == counters['initialization_mock_dispatches'] == 2
                assert after['interactive_mock_dispatches'] == counters['interactive_mock_dispatches'] == 0
                assert row_counts(qa_env)['group_events'] == before
                assert (await client.get('/api/qa/status', headers={'host': 'external.example'})).status_code == 400
                preflight = await client.options('/api/qa/status', headers={'origin': 'https://external.example',
                    'access-control-request-method': 'GET'})
                assert preflight.status_code != 200
                mock = app.state.native_decisions.adapter.client._transport.handler
                request = httpx.Request('POST', qa_launcher.EXPERIMENTAL_ENDPOINT + '/chat/completions',
                    headers={'authorization': 'Bearer ' + SYNTHETIC_KEY})
                with pytest.raises(httpx.RequestError):
                    mock(request)
                assert (await client.get('/api/qa/status')).json()['process_counters']['rejected_requests'] == after['rejected_requests'] + 1
    with patch.dict(os.environ, {name: SYNTHETIC_KEY for name in qa_launcher.KEY_NAMES}):
        asyncio.run(run())


def test_launcher_lock_precedes_marker_and_releases(qa_env, monkeypatch):
    import fcntl
    fd = os.open(qa_env, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(RuntimeError, match='already running'):
            qa_launcher.main()
        assert not (qa_env / qa_launcher.MARKER).exists()
    finally:
        os.close(fd)
    calls = []
    monkeypatch.setattr(qa_launcher, 'make_app', lambda revision: object())
    def server(app, **kwargs):
        calls.append(kwargs)
        assert (qa_env / qa_launcher.MARKER).exists()
    monkeypatch.setattr(qa_launcher.uvicorn, 'run', server)
    qa_launcher.main()
    assert calls == [{'host': '127.0.0.1', 'port': 8144, 'proxy_headers': False}]
    def fail(*args, **kwargs):
        raise RuntimeError('synthetic startup failure')
    monkeypatch.setattr(qa_launcher.uvicorn, 'run', fail)
    with pytest.raises(RuntimeError, match='synthetic startup failure'):
        qa_launcher.main()
    monkeypatch.setattr(qa_launcher.uvicorn, 'run', server)
    qa_launcher.main()
    assert len(calls) == 2


def test_prerequisites_wrong_user_and_missing_environment(qa_env, monkeypatch):
    monkeypatch.setattr(qa_launcher.pwd, 'getpwnam', lambda _: type('User', (), {'pw_uid': os.geteuid() + 1})())
    with pytest.raises(RuntimeError, match='medeveloper'):
        qa_launcher.check_prerequisites()
    monkeypatch.setattr(qa_launcher.pwd, 'getpwnam', lambda _: type('User', (), {'pw_uid': os.geteuid()})())
    monkeypatch.delenv('ME_QA_DATA_DIR')
    with pytest.raises(RuntimeError, match='ME_QA_DATA_DIR'):
        qa_launcher.check_prerequisites()
    monkeypatch.setenv('ME_QA_DATA_DIR', str(qa_env))
    monkeypatch.delenv('ME_QA_REVISION')
    with pytest.raises(RuntimeError, match='ME_QA_REVISION'):
        qa_launcher.check_prerequisites()


def test_independent_launcher_processes_preserve_fixture(qa_env, monkeypatch):
    import multiprocessing
    context = multiprocessing.get_context('fork')
    ready = context.Event()
    release = context.Event()
    results = context.Queue()
    def server(app, **kwargs):
        results.put(start_fixture())
        ready.set()
        assert release.wait(10)
    monkeypatch.setattr(qa_launcher.uvicorn, 'run', server)
    first = context.Process(target=qa_launcher.main)
    first.start()
    try:
        assert ready.wait(10)
        seed = results.get(timeout=5)
        with pytest.raises(RuntimeError, match='already running'):
            qa_launcher.main()
    finally:
        release.set()
        first.join(10)
    assert first.exitcode == 0
    counts = row_counts(qa_env)
    ready.clear()
    second = context.Process(target=qa_launcher.main)
    second.start()
    try:
        assert ready.wait(10)
        assert results.get(timeout=5) == seed
    finally:
        release.set()
        second.join(10)
    assert second.exitcode == 0
    assert row_counts(qa_env) == counts
