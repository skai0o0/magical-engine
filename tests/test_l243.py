import json
from contextlib import closing

import pytest

from magical_engine.context import ContextSelectionError
from test_l21 import create_group, local_client
from test_l22 import complete, configure, send
from test_l23 import change_mode, close_round, generate, open_round
from test_l242 import CARDS, PRIVATE, RETELLING


DEBUG = "?view=authoritative"
ISOLATED = {"mode": "sequential", "context_mode": "isolated"}


def isolated_session(client):
    session_id = create_group(client)["id"]
    path = f"/api/sessions/{session_id}"
    changed = client.put(path + "/generation-mode", json=ISOLATED)
    assert changed.is_success and changed.json()["context_mode"] == "isolated"
    return session_id, path


def request_npc(client, root, speaker, observers, *, debug=False):
    response = client.post(
        root + "/generations" + (DEBUG if debug else ""),
        json={"speaker_id": speaker, "observer_ids": observers},
    )
    assert response.is_success, response.text
    return [json.loads(line) for line in response.text.splitlines()]


def test_isolated_sequential_routes_observations_and_protects_player_stream(tmp_path):
    captured = []
    replies = iter((RETELLING, " Chỉ Khánh biết lời này.\n ", "Phúc hỏi trời mưa."))

    def provider(request):
        captured.append(json.loads(request.content))
        return complete(next(replies))

    with local_client(tmp_path, provider) as client:
        configure(client)
        session_id, path = isolated_session(client)
        for npc, card in CARDS.items():
            assert client.put(f"{path}/characters/{npc}/card", json={"card": card}).is_success
        response = client.post(path + "/rounds", json={"text": PRIVATE, "observer_ids": ["ha", "player"]})
        assert response.status_code == 201
        opened = response.json()["rounds"][-1]
        root = f"{path}/rounds/{opened['id']}"
        assert opened["events"][0]["observer_ids"] == ["player", "ha"]
        assert not captured

        preview = client.get(root + "/context-preview" + DEBUG + "&speaker_id=ha").json()
        request, progress, done = request_npc(client, root, "ha", ["ha", "khanh"])
        assert request == {"type": "request", "context_mode": "isolated"}
        assert progress["api_calls"] == 1
        assert done["round"]["events"] == opened["events"]
        assert done["round"]["generations"] == [] and done["round"]["generation_id"] is None
        assert done["generation"] is None and RETELLING not in str(done)
        assert captured[0]["messages"] == preview["messages"]
        assert preview["context"]["sources"]["character_card"] == CARDS["ha"]
        assert preview["context"]["current_user_input"] == PRIVATE
        assert "CARD_KHANH_41F" not in str(captured[0]) and "CARD_PHUC_10B" not in str(captured[0])

        authoritative = client.get(path + DEBUG).json()["rounds"][-1]
        secret_event = authoritative["events"][-1]
        hidden_snapshot = f"{path}/generations/{secret_event['generation_id']}"
        assert client.get(hidden_snapshot).status_code == 404
        stored = client.get(hidden_snapshot + DEBUG).json()
        assert stored["context"] == preview["context"] and stored["request"] == captured[0]
        assert stored["context_mode"] == "isolated" and stored["speaker_id"] == "ha"
        assert stored["event"] == secret_event and stored["raw_visible_output"] == RETELLING
        assert stored["event"]["observer_ids"] == ["ha", "khanh"]
        assert stored["usage"]["total_tokens"] == 91 and stored["latency_ms"] >= 0 and stored["api_calls"] == 1

        preview = client.get(root + "/context-preview" + DEBUG + "&speaker_id=khanh").json()
        request, _, done = request_npc(client, root, "khanh", ["khanh"], debug=True)
        generation_context = request["context"]
        assert request["payload"] == captured[1] and preview["messages"] == captured[1]["messages"]
        assert request["budget"]["estimated_input"] == preview["budget"]["estimated_input"]
        assert generation_context["current_user_input"] is None
        assert generation_context["sources"]["character_card"] == CARDS["khanh"]
        assert generation_context["current_round"]["events"] == [{
            "event_id": secret_event["id"], "speaker_id": "ha", "content": RETELLING,
        }]
        assert "EVENT_RIENG_74A" not in str(captured[1]) and "CARD_HA_7D0" not in str(captured[1])
        assert done["round"]["events"][-1]["observer_ids"] == ["khanh"]

        request, _, done = request_npc(client, root, "phuc", None)
        assert request == {"type": "request", "context_mode": "isolated"}
        assert json.loads(captured[2]["messages"][-1]["content"]) == {"history": []}
        assert "CARD_PHUC_10B" in str(captured[2])
        assert not any(canary in str(captured[2]) for canary in (
            "EVENT_RIENG_74A", "EVENT_KE_LAI_35B", "CARD_HA_7D0", "CARD_KHANH_41F",
        ))
        events = done["round"]["events"]
        assert [event["speaker_id"] for event in events] == ["player", "phuc"]
        assert set(events[-1]["observer_ids"]) == {"player", "ha", "khanh", "phuc"}
        assert secret_event["id"] not in str(done)
        public_snapshot = f"{path}/generations/{done['generation']['id']}"
        assert client.get(public_snapshot).status_code == 404
        assert len(captured) == 3

    with local_client(tmp_path) as client:
        player = client.get(path).json()
        assert player["id"] == session_id and player["context_mode"] == "isolated"
        assert player["rounds"][-1] == done["round"]
        assert player["rounds"][-1]["api_calls"] == 3
        restored = client.get(path + DEBUG).json()["rounds"][-1]
        assert [event["speaker_id"] for event in restored["events"]] == ["player", "ha", "khanh", "phuc"]
        assert restored["events"][1] == secret_event
        assert client.get(hidden_snapshot + DEBUG).json() == stored
        assert client.get(public_snapshot).status_code == 404
        assert client.put(path + "/generation-mode", json={"mode": "sequential"}).status_code == 409
        assert close_round(client, session_id, opened["id"]).json()["rounds"][-1]["events"] == events
        assert change_mode(client, session_id, "sequential").is_success
        full_round = open_round(client, session_id)
        assert generate(client, session_id, full_round["id"], "ha")[0]["api_calls"] == 0
        assert close_round(client, session_id, full_round["id"]).is_success
        assert change_mode(client, session_id, "batch").is_success
        assert send(client, session_id)[0]["api_calls"] == 0


@pytest.mark.parametrize("observers", [[], ["other"], ["ha", "ha"], ["ha", "outside"]])
def test_invalid_observers_are_rejected_before_dispatch(tmp_path, observers):
    with local_client(tmp_path) as client:
        configure(client)
        _, path = isolated_session(client)
        invalid = client.post(path + "/rounds", json={"text": PRIVATE, "observer_ids": observers})
        assert invalid.status_code == 422
        assert client.get(path).json()["rounds"] == []
        opened = client.post(path + "/rounds", json={"text": PRIVATE}).json()["rounds"][-1]
        assert set(opened["events"][0]["observer_ids"]) == {"player", "ha", "khanh", "phuc"}
        root = f"{path}/rounds/{opened['id']}"
        failure, = request_npc(client, root, "ha", observers)
        assert failure["stage"] == "preflight" and failure["api_calls"] == 0
        assert client.get(path).json()["rounds"] == [opened]


def test_isolation_error_never_falls_back(tmp_path, monkeypatch):
    def fail(*_args):
        raise ContextSelectionError("Fixture isolation error")

    with local_client(tmp_path) as client:
        configure(client)
        session_id, path = isolated_session(client)
        opened = open_round(client, session_id)
        monkeypatch.setattr("magical_engine.core.assemble_isolated", fail)
        failure, = generate(client, session_id, opened["id"], "ha")
        assert failure["stage"] == "preflight" and failure["api_calls"] == 0
        assert client.get(path).json()["rounds"] == [opened]


def test_isolated_failures_keep_previous_events_and_snapshots(tmp_path):
    captured = []

    def provider(request):
        captured.append(json.loads(request.content))
        return complete("Phản hồi.", finish="length" if len(captured) == 2 else "stop")

    with local_client(tmp_path, provider) as client:
        configure(client)
        session_id, path = isolated_session(client)
        opened = open_round(client, session_id)
        root = f"{path}/rounds/{opened['id']}"
        assert request_npc(client, root, "ha", ["ha"])[-1]["type"] == "done"
        stored = client.get(path + DEBUG).json()["rounds"][-1]
        failure = request_npc(client, root, "ha", ["ha"])[-1]
        assert failure["stage"] == "provider" and failure["api_calls"] == 1
        store = client.app.state.engine.sessions
        with closing(store.connect()) as db, db:
            db.execute("""
                CREATE TRIGGER fail_isolated_observer BEFORE INSERT ON group_event_observers
                WHEN NEW.observer_id = 'phuc'
                BEGIN SELECT RAISE(ABORT, 'fixture observer failure'); END
            """)
        failure = request_npc(client, root, "ha", ["ha", "phuc"])[-1]
        assert failure["stage"] == "commit" and failure["api_calls"] == 1
        assert len(captured) == 3
        assert client.get(path + DEBUG).json()["rounds"][-1] == {**stored, "api_calls": 3}
        with closing(store.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM group_generations").fetchone()[0] == 1
