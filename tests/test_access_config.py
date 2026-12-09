import httpx
import pytest
from fastapi.testclient import TestClient

from magical_engine.api import create_app


def client(tmp_path, **kwargs):
    return TestClient(create_app(tmp_path, httpx.MockTransport(lambda _: httpx.Response(500)), **kwargs),
                      base_url="http://127.0.0.1")


def test_local_and_explicit_hosts_and_origins(tmp_path):
    with client(tmp_path, additional_hosts=("meqa.skai0o0.id.vn",),
                permitted_origins=("https://meqa.skai0o0.id.vn",)) as c:
        assert c.get('/api/worlds', headers={'origin': 'http://127.0.0.1'}).status_code == 200
        assert c.get('/api/worlds', headers={'host': 'meqa.skai0o0.id.vn', 'origin': 'https://meqa.skai0o0.id.vn'}).status_code == 200
        assert c.get('/api/worlds', headers={'host': 'localhost:8144', 'origin': 'https://meqa.skai0o0.id.vn'}).status_code == 403
        assert c.get('/api/worlds', headers={'host': 'unknown.example'}).status_code == 400
        assert c.get('/api/worlds', headers={'host': 'meqa.skai0o0.id.vn', 'origin': 'http://meqa.skai0o0.id.vn'}).status_code == 403
        assert c.get('/api/worlds', headers={'origin': 'https://evil.example', 'x-forwarded-host': 'localhost'}).status_code == 403


def test_defaults_do_not_enable_public_host(tmp_path):
    with client(tmp_path) as c:
        assert c.get('/api/worlds', headers={'host': 'localhost:8144', 'origin': 'http://localhost:8144'}).status_code == 200
        assert c.get('/api/worlds', headers={'host': 'meqa.skai0o0.id.vn'}).status_code == 400


def test_environment_configuration_and_validation(tmp_path, monkeypatch):
    monkeypatch.setenv('ME_ADDITIONAL_HOSTS', 'example.com')
    monkeypatch.setenv('ME_PERMITTED_ORIGINS', 'https://example.com')
    with client(tmp_path) as c:
        assert c.get('/api/worlds', headers={'host': 'example.com', 'origin': 'https://example.com'}).status_code == 200
    monkeypatch.setenv('ME_ADDITIONAL_HOSTS', 'example.com,')
    with pytest.raises(ValueError):
        create_app(tmp_path)


@pytest.mark.parametrize('hosts,origins', [
    (('*',), ()), (('*.example.com',), ()), (('EXAMPLE.com',), ()),
    (('example.com:443',), ()), (('example.com',), ('https://*.example.com',)),
    (('example.com',), ('https://example.com/path',)), (('example.com',), ('https://evil.example',)),
    (('example.com',), ('https://user@example.com',)), (('example.com',), ('https://example.com:invalid',)),
])
def test_invalid_access_config(tmp_path, hosts, origins):
    with pytest.raises(ValueError):
        create_app(tmp_path, additional_hosts=hosts, permitted_origins=origins)
