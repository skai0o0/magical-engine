import asyncio
import json

import httpx
import pytest

from magical_engine.config import ProviderConfig
from magical_engine.inference import OpenRouter
from test_l332_live_readiness import (MockProvider, authorization, confirm, native_grant,
    permit_for, preview, runtime, set_profile, setup, write_permit, ENDPOINT)


@pytest.mark.parametrize('field', ['max_tokens', 'max_completion_tokens'])
def test_openrouter_output_field_and_legacy(field):
    legacy = {'provider': 'openrouter', 'base_url': 'https://example.invalid/v1',
              'model': 'synthetic', 'context_window': 1000, 'max_output_tokens': 100,
              'output_field': 'max_tokens'}
    adapter = OpenRouter(None)
    assert 'max_completion_tokens' in adapter.payload(ProviderConfig(**legacy), [])
    body = adapter.payload(ProviderConfig(**legacy, openrouter_output_field=field), [])
    assert body[field] == 100
    assert ({'max_tokens', 'max_completion_tokens'} & body.keys()) == {field}
    assert body['provider'] == {'allow_fallbacks': False, 'require_parameters': True}


def test_output_field_is_pinned_and_drift_invalidates(tmp_path, monkeypatch):
    monkeypatch.setenv('MAGICAL_ENGINE_DECISION_API_KEY', 'synthetic-scheduler-decision-key')
    monkeypatch.setenv('MAGICAL_ENGINE_API_KEY', 'synthetic-scheduler-roleplay-key')
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            grant = await native_grant(client)
            path, *scope = await setup(client, state)
            set_profile(state, openrouter_output_field='max_tokens')
            write_permit(state, permit_for(state, scope, grant))
            proof = await preview(client, path)
            assert proof['pin']['roleplay_profile']['openrouter_output_field'] == 'max_tokens'
            set_profile(state, openrouter_output_field='max_completion_tokens')
            assert (await confirm(client, path, proof))['reason'] == 'stale_pin'
            assert not mock.native and not mock.roleplay
    asyncio.run(run())


@pytest.mark.parametrize('kind', ['http_rejection', 'timeout', 'transport_failure'])
def test_expression_failure_evidence_and_no_replay(tmp_path, monkeypatch, kind):
    monkeypatch.setenv('MAGICAL_ENGINE_DECISION_API_KEY', 'synthetic-scheduler-decision-key')
    monkeypatch.setenv('MAGICAL_ENGINE_API_KEY', 'synthetic-scheduler-roleplay-key')
    async def run():
        mock = MockProvider()
        async def handler(request):
            response = await mock.send(request)
            if str(request.url) == ENDPOINT:
                return response
            if kind == 'timeout':
                raise httpx.ReadTimeout('private detail', request=request)
            if kind == 'transport_failure':
                raise httpx.ConnectError('private detail', request=request)
            return httpx.Response(503, headers={'x-request-id': 'req_synthetic'},
                                  json={'error': 'private detail'})
        async with runtime(tmp_path, handler) as (client, state):
            grant = await native_grant(client)
            path, *scope = await setup(client, state)
            permit = permit_for(state, scope, grant)
            write_permit(state, permit)
            proof = await preview(client, path)
            approval = authorization(proof)
            result = await confirm(client, path, proof, approval)
            evidence = result['provider_failure']
            assert evidence['code'] == kind and evidence['stage'] == 'provider'
            assert evidence['elapsed_ms'] >= 0 and evidence['financial_outcome'] == 'unknown'
            assert evidence['http_status'] == (503 if kind == 'http_rejection' else None)
            assert evidence['request_id'] == ('req_synthetic' if kind == 'http_rejection' else None)
            assert 'private detail' not in json.dumps(result)
            assert result['reason'] == 'execution_outcome_unknown'
            assert await confirm(client, path, proof, approval) == result
            assert len(mock.roleplay) == 1 and len(mock.native) == 2
            assert len(state.engine.get_session(scope[0])['rounds'][-1]['events']) == 1
    asyncio.run(run())
