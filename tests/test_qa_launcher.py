import os
from pathlib import Path

import pytest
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
