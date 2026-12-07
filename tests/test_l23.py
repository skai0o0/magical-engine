import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from test_l21 import PLAYER, create_group, local_client
from test_l22 import RAW, complete, configure, delta, send, sse


def change_mode(client, session_id, mode):
    return client.put(f"/api/sessions/{session_id}/generation-mode", json={"mode": mode})


def open_round(client, session_id, text=PLAYER):
    response = client.post(f"/api/sessions/{session_id}/rounds", json={"text": text})
    assert response.status_code == 201, response.text
    return response.json()["rounds"][-1]


def generate(client, session_id, round_id, speaker_id):
    response = client.post(f"/api/sessions/{session_id}/rounds/{round_id}/generations",
                           json={"speaker_id": speaker_id})
    assert response.is_success, response.text
    return [json.loads(line) for line in response.text.splitlines()]


def close_round(client, session_id, round_id):
    return client.post(f"/api/sessions/{session_id}/rounds/{round_id}/close")


def test_manual_sequence_reuses_one_round_and_sees_prior_committed_events(tmp_path):
    requests = []

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        return complete(f"  Lời đáp {len(requests)}. ☂️\n ")

    with local_client(tmp_path, provider) as client:
        configure(client)
        session_id = create_group(client)["id"]
        assert change_mode(client, session_id, "sequential").json()["generation_mode"] == "sequential"
        path = f"/api/sessions/{session_id}"
        round_id = open_round(client, session_id)["id"]
        assert not requests
        replies = []
        ids = []
        for speaker in ("khanh", "phuc", "khanh", "ha", "ha"):
            dispatched, progress, done = generate(client, session_id, round_id, speaker)
            assert progress["round_api_calls"] == len(replies) + 1
            assert dispatched["payload"] == requests[-1]
            messages = requests[-1]["messages"]
            assert "[Sequential Protocol]" in messages[0]["content"]
            assert f'speaker_id "{speaker}"' in messages[0]["content"]
            assert json.loads(messages[-1]["content"]) == {"player_input": PLAYER, "micro_turns": replies}
            assert dispatched["context"]["selected_speaker_id"] == speaker
            assert len(dispatched["context"]["roster"]) == 3
            assert len(dispatched["context"]["current_round"]["events"]) == len(replies) + 1
            round_ = done["round"]
            assert round_["id"] == round_id and round_["state"] == "open"
            event = round_["events"][-1]
            assert event["speaker_id"] == speaker and event["sequence"] == len(replies) + 1
            assert event["content"] == f"  Lời đáp {len(replies) + 1}. ☂️\n "
            generation_id = done["generation"]["id"]
            assert event["generation_id"] == generation_id
            snapshot = client.get(f"{path}/generations/{generation_id}").json()
            assert snapshot["context"] == dispatched["context"] and snapshot["request"] == requests[-1]
            assert snapshot["round_id"] == round_id and snapshot["speaker_id"] == speaker
            replies.append({"speaker_id": speaker, "content": event["content"]})
            ids.append(generation_id)
            if len(replies) == 4:
                assert len(requests) == 4 and len(round_["generations"]) == 4
        restored = client.get(path).json()["rounds"]
        assert len(restored) == 1 and restored[0]["api_calls"] == 5
        assert restored[0]["events"][0]["speaker_id"] == "player"
        assert [item["id"] for item in restored[0]["generations"]] == ids
        assert len(set(ids)) == len(requests) == 5


def test_open_round_survives_restart_then_can_close_without_npc(tmp_path):
    with local_client(tmp_path) as client:
        session_id = create_group(client)["id"]
        assert change_mode(client, session_id, "sequential").is_success
        opened = open_round(client, session_id)
        assert opened["generation_mode"] == "sequential"

    with local_client(tmp_path) as client:
        assert client.get(f"/api/sessions/{session_id}").json()["rounds"] == [opened]
        result = close_round(client, session_id, opened["id"])
        assert result.is_success
        closed = result.json()["rounds"][0]
        assert closed["state"] == "closed" and closed["api_calls"] == 0
        assert closed["events"] == opened["events"] and closed["generations"] == []
        assert change_mode(client, session_id, "batch").json()["rounds"] == [closed]


def test_rejects_invalid_mode_round_and_speaker_without_dispatch(tmp_path):
    with local_client(tmp_path) as client:
        group = create_group(client, ["khanh", "phuc"])
        session_id = group["id"]
        assert group["generation_mode"] == "batch"
        root = f"/api/sessions/{session_id}"
        assert client.post(root + "/rounds", json={"text": "Hi"}).status_code == 409
        assert change_mode(client, session_id, "sequential").is_success
        assert client.post(root + "/rounds", json={"text": " \n "}).status_code == 400
        round_id = open_round(client, session_id)["id"]
        assert client.post(root + "/rounds", json={"text": "Hi"}).status_code == 409
        assert client.post(root + "/turns", json={"text": "Hi"}).status_code == 409
        assert change_mode(client, session_id, "batch").status_code == 409
        for speaker in ("player", "ha", "unknown"):
            result = generate(client, session_id, round_id, speaker)
            assert len(result) == 1 and result[0]["type"] == "error" and result[0]["api_calls"] == 0
        other = create_group(client)["id"]
        change_mode(client, other, "sequential")
        other_round = open_round(client, other)["id"]
        assert generate(client, session_id, other_round, "khanh")[0]["api_calls"] == 0
        assert close_round(client, session_id, other_round).status_code == 404
        assert close_round(client, session_id, round_id).is_success
        assert generate(client, session_id, round_id, "khanh")[0]["api_calls"] == 0


def test_failure_in_middle_preserves_prior_events_and_counts_after_restart(tmp_path):
    replies = iter([complete("  Một lời. "), complete("Đã bị cắt.", "length"), complete("Lời tiếp.")])

    def provider(_request):
        return next(replies)

    with local_client(tmp_path, provider) as client:
        configure(client)
        session_id = create_group(client)["id"]
        change_mode(client, session_id, "sequential")
        round_id = open_round(client, session_id)["id"]
        first = generate(client, session_id, round_id, "khanh")[-1]["round"]
        failed = generate(client, session_id, round_id, "phuc")
        assert failed[-1]["type"] == "error" and failed[-1]["stage"] == "provider"
        assert failed[-1]["round_api_calls"] == 2
        assert client.get(f"/api/sessions/{session_id}").json()["rounds"] == [{**first, "api_calls": 2}]

    with local_client(tmp_path, provider) as client:
        events = generate(client, session_id, round_id, "ha")
        assert events[1]["round_api_calls"] == 3
        assert json.loads(events[0]["payload"]["messages"][-1]["content"])["micro_turns"] == [
            {"speaker_id": "khanh", "content": "  Một lời. "},
        ]
        assert [event["speaker_id"] for event in events[-1]["round"]["events"]] == ["player", "khanh", "ha"]


@pytest.mark.parametrize(("streaming", "response", "stage"), [
    (False, lambda: complete("  "), "validation"),
    (False, lambda: complete("<think>riêng</think>Chào."), "validation"),
    (False, lambda: complete("Xin chào.", refusal="riêng tư"), "provider"),
    (True, lambda: sse(delta("Đã có nội dung.", "stop")), "provider"),
])
def test_sequential_completion_and_plain_text_validation(tmp_path, streaming, response, stage):
    with local_client(tmp_path, lambda _request: response()) as client:
        configure(client, streaming=streaming)
        session_id = create_group(client)["id"]
        change_mode(client, session_id, "sequential")
        opened = open_round(client, session_id)
        error = generate(client, session_id, opened["id"], "khanh")[-1]
        assert error["stage"] == stage and error["api_calls"] == 1
        assert client.get(f"/api/sessions/{session_id}").json()["rounds"] == [{**opened, "api_calls": 1}]


def test_sequential_over_budget_keeps_dispatch_count_zero(tmp_path):
    with local_client(tmp_path) as client:
        configure(client, context_window=514)
        session_id = create_group(client)["id"]
        change_mode(client, session_id, "sequential")
        opened = open_round(client, session_id)
        error, = generate(client, session_id, opened["id"], "khanh")
        assert error["stage"] == "preflight" and error["api_calls"] == 0
        assert client.get(f"/api/sessions/{session_id}").json()["rounds"] == [opened]


def test_failed_sequential_event_commit_leaves_snapshot_and_events_unchanged(tmp_path):
    with local_client(tmp_path, lambda _request: complete("Đến lượt mình.")) as client:
        configure(client)
        session_id = create_group(client)["id"]
        change_mode(client, session_id, "sequential")
        round_id = open_round(client, session_id)["id"]
        first = generate(client, session_id, round_id, "ha")[-1]["round"]
        store = client.app.state.engine.sessions
        with closing(store.connect()) as db, db:
            db.execute("""
                CREATE TRIGGER fixture_fail_sequential BEFORE INSERT ON group_events WHEN NEW.sequence = 2
                BEGIN SELECT RAISE(ABORT, 'fixture'); END
            """)
        failure = generate(client, session_id, round_id, "phuc")[-1]
        assert failure["type"] == "error" and failure["stage"] == "commit"
        assert client.get(f"/api/sessions/{session_id}").json()["rounds"] == [{**first, "api_calls": 2}]
        with closing(store.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM group_generations").fetchone()[0] == 1


def test_open_round_controls_lock_during_generation_without_blocking_other_sessions(tmp_path):
    ready = threading.Event()
    release = threading.Event()

    async def provider(_request):
        ready.set()
        assert await asyncio.to_thread(release.wait, 5)
        return complete("Đợi một chút.")

    with local_client(tmp_path, provider) as client, ThreadPoolExecutor(max_workers=1) as threads:
        configure(client)
        session_id = create_group(client)["id"]
        other = create_group(client)["id"]
        change_mode(client, session_id, "sequential")
        round_id = open_round(client, session_id)["id"]
        pending = threads.submit(generate, client, session_id, round_id, "khanh")
        try:
            assert ready.wait(3)
            path = f"/api/sessions/{session_id}"
            assert client.post(f"{path}/rounds/{round_id}/generations", json={"speaker_id": "phuc"}).status_code == 409
            assert client.put(path + "/context", json={"scenario": "Sửa."}).status_code == 409
            assert client.put(path + "/characters/ha/card", json={"card": "Sửa."}).status_code == 409
            assert close_round(client, session_id, round_id).status_code == 409
            assert change_mode(client, session_id, "batch").status_code == 409
            assert client.put(f"/api/sessions/{other}/context", json={"scenario": "Phiên khác."}).is_success
        finally:
            release.set()
        assert pending.result(timeout=5)[-1]["type"] == "done"
        assert close_round(client, session_id, round_id).is_success


def test_batch_payload_unchanged_after_switching_modes(tmp_path):
    requests = []

    def provider(request):
        requests.append(json.loads(request.content))
        return complete(RAW)

    with local_client(tmp_path, provider) as client:
        configure(client)
        session_id = create_group(client)["id"]
        assert send(client, session_id)[-1]["type"] == "done"
        path = f"/api/sessions/{session_id}"
        original = client.get(path).json()
        original_snapshot = client.get(f"{path}/generations/{original['rounds'][0]['generation_id']}").content
        assert change_mode(client, session_id, "sequential").is_success
        assert change_mode(client, session_id, "batch").json() == original
        assert send(client, session_id, text="Lượt Batch mới.")[-1]["type"] == "done"
        round_ = original["rounds"][0]
        batch_history = {"micro_turns": [
            {"speaker_id": event["speaker_id"], "content": event["content"]}
            for event in round_["events"][1:]
        ]}
        expected_messages = [
            requests[0]["messages"][0],
            {"role": "user", "content": round_["events"][0]["content"]},
            {"role": "assistant", "content": json.dumps(batch_history, ensure_ascii=False, separators=(",", ":"))},
            {"role": "user", "content": "Lượt Batch mới."},
        ]
        assert requests[-1] == {**requests[0], "messages": expected_messages}
        assert "[Batch Protocol]" in requests[-1]["messages"][0]["content"]
        newest = client.get(path).json()["rounds"][-1]["generation_id"]
        context = client.get(f"{path}/generations/{newest}").json()["context"]
        assert context["history"][0].keys() == {"id", "position", "generation_id", "events"}
        assert client.get(f"{path}/generations/{original['rounds'][0]['generation_id']}").content == original_snapshot
