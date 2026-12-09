import httpx
import pytest

from magical_engine.native_decision_adapter import ENDPOINT
from magical_engine.qa_mock import QAMock, SCENARIOS, SYNTHETIC_KEY


@pytest.mark.parametrize('scenario', SCENARIOS)
def test_mock_scenarios_are_offline(scenario):
    mock = QAMock()
    mock.select(scenario)
    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        if scenario == 'timeout':
            with pytest.raises(httpx.ReadTimeout):
                client.post(ENDPOINT, headers={'authorization': f'Bearer {SYNTHETIC_KEY}'}, json={'questions': {}})
        else:
            response = client.post(ENDPOINT, headers={'authorization': f'Bearer {SYNTHETIC_KEY}'}, json={'questions': {}})
            assert response.status_code == 200
        assert mock.mock_dispatches == 1
        with pytest.raises(httpx.RequestError):
            client.post('https://unapproved.invalid/', headers={'authorization': f'Bearer {SYNTHETIC_KEY}'})
        assert mock.rejected_requests == 1


def test_mock_rejects_invalid_scenario_and_credential():
    mock = QAMock()
    with pytest.raises(ValueError):
        mock.select('other')
    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        with pytest.raises(httpx.RequestError):
            client.post(ENDPOINT, headers={'authorization': 'Bearer not-synthetic'}, json={})
    assert mock.mock_dispatches == 0


def test_initialization_dispatches_are_separate():
    mock = QAMock()
    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        mock.initializing = True
        client.post(ENDPOINT, headers={'authorization': f'Bearer {SYNTHETIC_KEY}'}, json={'questions': {}})
        mock.initializing = False
        client.post(ENDPOINT, headers={'authorization': f'Bearer {SYNTHETIC_KEY}'}, json={'questions': {}})
    assert mock.initialization_dispatches == 1
    assert mock.mock_dispatches == 1


def test_synthetic_session_visibility(tmp_path):
    from test_l21 import local_client
    from magical_engine.qa_fixtures import QUESTIONS, seed_session

    with local_client(tmp_path) as client:
        seed = seed_session(client.app.state.engine)
        root = f"/api/sessions/{seed['session_id']}"
        session = client.get(root + '?view=authoritative').json()
        assert [p['character_id'] for p in session['participants']] == ['player', 'khanh', 'ha', 'phuc']
        assert len({p['card'] for p in session['participants'][1:]}) == 3
        assert len(QUESTIONS) == 3
        debug = root + f"/rounds/{seed['round_id']}/decision-context?view=authoritative&npc_id="
        import json
        projections = {npc: json.dumps(client.get(debug + npc).json()) for npc in ('khanh', 'ha', 'phuc')}
        for npc, projection in projections.items():
            assert ('SYNTHETIC_HA_PLAYER_ONLY' in projection) == (npc == 'ha')
            for other in ('khanh', 'ha', 'phuc'):
                assert (f'SYNTHETIC_PRIVATE_CARD_{other.upper()}' in projection) == (npc == other)
        assert not list((tmp_path / 'baselines').glob('*.json'))
