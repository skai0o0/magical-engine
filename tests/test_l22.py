import asyncio
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing, closing
from uuid import uuid4

import httpx
import pytest

from test_l21 import NPCS, PLAYER, WORLD, create_group, local_client


CONFIG = {
    "provider": "openai-compatible", "base_url": "https://batch.invalid/v1",
    "model": "requested", "context_window": 30000, "max_output_tokens": 512,
}
REPLIES = [
    {"speaker_id": "phuc", "content": '  Tớ nói: "Chờ nhé!" ☔\n  '},
    {"speaker_id": "khanh", "content": "Mình để cửa hé."},
    {"speaker_id": "phuc", "content": "Được rồi."},
]
RAW = json.dumps({"micro_turns": REPLIES}, ensure_ascii=False)


def configure(client, **settings):
    result = client.put("/api/config", json={**CONFIG, **settings})
    assert result.is_success, result.text
    return result.json()["settings"]


def send(client, session_id, text=PLAYER):
    result = client.post(f"/api/sessions/{session_id}/turns", json={"text": text})
    assert result.is_success, result.text
    return [json.loads(line) for line in result.text.splitlines()]


def complete(text=RAW, finish="stop", **message_fields):
    choice = {"message": {"content": text, **message_fields}}
    if finish is not None:
        choice["finish_reason"] = finish
    return httpx.Response(200, json={
        "choices": [choice], "model": "served",
        "usage": {"prompt_tokens": 70, "completion_tokens": 21, "total_tokens": 91},
    })


class ByteStream(httpx.AsyncByteStream):
    def __init__(self, payload: bytes):
        self.payload = payload

    async def __aiter__(self):
        for byte in self.payload:
            yield bytes([byte])


def sse(*packets):
    body = "".join("data: " + (packet if isinstance(packet, str) else
                               json.dumps(packet, ensure_ascii=False)) + "\n\n" for packet in packets)
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          stream=ByteStream(body.encode("utf-8")))


def delta(text="", finish=None, **message_fields):
    return {"choices": [{"index": 0, "delta": {"content": text, **message_fields}, "finish_reason": finish}]}


def assert_no_batch(client, session_id):
    store = client.app.state.engine.sessions
    assert store.get_group(session_id)["rounds"] == []
    with closing(store.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM group_generations WHERE session_id = ?",
                          (session_id,)).fetchone()[0] == 0


def test_batch_snapshot_payload_history_and_restart(tmp_path, monkeypatch):
    secret = "offline-group-credential-ff38d3"
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", secret)
    requests = []

    def provider(request):
        requests.append(request)
        return complete(reasoning_content="separate hidden reasoning")

    with local_client(tmp_path, provider) as client:
        assert configure(client)["max_batch_micro_turns"] == 8
        session_id = create_group(client)["id"]
        path = f"/api/sessions/{session_id}"
        assert client.put(path + "/context", json={"system_prompt": "  Group của Nem.\r\n "}).is_success
        assert client.put(path + "/characters/phuc/card", json={"card": "  Phúc\n😊  "}).is_success
        client.app.state.engine.sessions.append_group_round(session_id, " Im lặng. ", [])
        request, progress, done = send(client, session_id)
        assert progress == {"type": "progress", "api_calls": 1}
        assert done["type"] == "done"
        assert request["payload"] == json.loads(requests[0].content)
        assert requests[0].headers["Authorization"] == f"Bearer {secret}"
        assert set(request["payload"]).isdisjoint({"max_batch_micro_turns", "response_format"})
        messages = request["payload"]["messages"]
        assert messages[-3:] == [
            {"role": "user", "content": " Im lặng. "},
            {"role": "assistant", "content": '{"micro_turns":[]}'},
            {"role": "user", "content": PLAYER},
        ]
        assert messages[0]["content"].startswith("  Group của Nem.\r\n ")
        roster = request["context"]["roster"]
        assert [item["speaker_id"] for item in roster] == NPCS
        assert roster[-1]["card"] == "  Phúc\n😊  "
        assert "từ 0 đến 8" in request["context"]["protocol"]
        assert request["context"]["protocol"] in messages[0]["content"]
        assert done["generation"]["micro_turn_count"] == 3
        assert done["generation"]["api_calls"] == 1
        generation_id = done["generation"]["id"]
        assert done["round"]["generation_id"] == generation_id
        assert [(event["speaker_id"], event["content"], event["generation_id"]) for event in done["round"]["events"]] == [
            ("player", PLAYER, None),
            *((turn["speaker_id"], turn["content"], generation_id) for turn in REPLIES),
        ]
        generation_url = f"{path}/generations/{generation_id}"
        snapshot = client.get(generation_url).json()
        assert snapshot["round_id"] == done["round"]["id"]
        assert snapshot["request"] == request["payload"]
        assert snapshot["context"] == request["context"]
        assert snapshot["budget"] == request["budget"]
        assert snapshot["micro_turns"] == REPLIES and snapshot["raw_visible_output"] == RAW
        assert snapshot["requested_model"] == "requested" and snapshot["returned_model"] == "served"
        assert snapshot["usage"]["prompt_tokens"] == 70 and snapshot["latency_ms"] >= 0
        assert "base_url" not in snapshot["parameters"]
        assert all(value not in str(snapshot) for value in (secret, CONFIG["base_url"], "separate hidden reasoning"))
        another_group = create_group(client)["id"]
        assert client.get(f"/api/sessions/{another_group}/generations/{generation_id}").status_code == 404
        assert len(requests) == 1

    with local_client(tmp_path, provider) as client:
        assert client.get(generation_url).json() == snapshot
        assert client.get(path).json()["rounds"][1] == done["round"]
        outbound = send(client, session_id, text="Tiếp nhé.")[0]["payload"]["messages"]
        assert outbound[-3]["content"] == PLAYER
        assert json.loads(outbound[-2]["content"]) == {"micro_turns": REPLIES}
        assert len(requests) == 2


def test_stream_requires_stop_and_done_and_preserves_utf8(tmp_path):
    def provider(_request):
        split = RAW.index("☔") + 1
        return sse(delta(RAW[:split]), delta(RAW[split:], "stop"),
                   {"choices": [], "usage": {"total_tokens": 19}}, "[DONE]")

    with local_client(tmp_path, provider) as client:
        configure(client, streaming=True)
        session_id = create_group(client)["id"]
        events = send(client, session_id)
        assert [event["type"] for event in events] == ["request", "progress", "done"]
        final = events[-1]
        assert final["round"]["events"][1]["content"] == REPLIES[0]["content"]
        assert final["generation"]["usage"] == {"total_tokens": 19}


@pytest.mark.parametrize(("streaming", "case", "message"), [
    (False, "length", "giới hạn output"),
    (True, "length", "giới hạn output"),
    (True, "no_done", "[DONE]"),
    (True, "no_stop", "finish_reason=stop"),
    (False, "no_stop", "finish_reason=stop"),
    (False, "unknown", "không được hỗ trợ"),
    (True, "after_stop", "thêm nội dung"),
    (False, "refusal", "từ chối"),
    (True, "refusal", "từ chối"),
    (False, "filter", "bộ lọc"),
    (False, "timeout", "quá thời gian"),
    (False, "http", "HTTP 503"),
])
def test_valid_json_does_not_override_provider_failure(tmp_path, streaming, case, message):
    count = 0

    def provider(request):
        nonlocal count
        count += 1
        if case == "http":
            return httpx.Response(503, json={"error": "private provider body"})
        if case == "timeout":
            raise httpx.ReadTimeout("private timeout body", request=request)
        if case == "no_done":
            return sse(delta(RAW, "stop"))
        if case == "after_stop":
            return sse(delta(RAW, "stop"), delta(" "), "[DONE]")
        reason = {"length": "length", "no_stop": None, "unknown": "unknown", "filter": "content_filter"}.get(case, "stop")
        extra = {"refusal": "private provider refusal"} if case == "refusal" else {}
        return sse(delta(RAW, reason, **extra), "[DONE]") if streaming else complete(RAW, reason, **extra)

    with local_client(tmp_path, provider) as client:
        configure(client, streaming=streaming)
        session_id = create_group(client)["id"]
        failed = send(client, session_id)
        assert [event["type"] for event in failed] == ["request", "progress", "error"]
        assert message in failed[-1]["message"]
        assert "private" not in str(failed)
        assert failed[-1]["stage"] == "provider" and failed[-1]["api_calls"] == count == 1
        assert_no_batch(client, session_id)
        assert not client.app.state.engine.active_sessions


@pytest.mark.parametrize("invalid", [
    "[]", "{}", '{"micro_turns":{} }', '{"other":true,"micro_turns":[]}',
    '{"micro_turns":[],"micro_turns":[]}', chr(96) * 3 + 'json\n{"micro_turns":[]}\n' + chr(96) * 3,
    '{"micro_turns":[]} thêm chữ', '{"micro_turns":[{"speaker_id":"phuc","content":"  "}]}',
    '{"micro_turns":[{"speaker_id":"player","content":"mạo danh"}]}',
    '{"micro_turns":[{"speaker_id":"ghost","content":"lạ"}]}',
    '{"micro_turns":[{"speaker_id":"phuc","speaker_id":"ha","content":"hi"}]}',
    '{"micro_turns":[{"speaker_id":"phuc","content":"hi","extra":1}]}',
    '{"micro_turns":[{"speaker_id":"phuc","content":null}]}',
    '{"micro_turns":[{"speaker_id":"phuc","content":"\\ud800"}]}',
    '{"micro_turns":[{"speaker_id":"phuc","content":"\\u003cthink>ẩn"}]}',
    RAW[:-1],
])
def test_rejects_invalid_whole_batch(tmp_path, invalid):
    with local_client(tmp_path, lambda _request: complete(invalid)) as client:
        configure(client)
        session_id = create_group(client)["id"]
        error = send(client, session_id)[-1]
        assert error["type"] == "error" and error["stage"] == "validation" and error["api_calls"] == 1
        assert_no_batch(client, session_id)


def test_limit_and_empty_batch(tmp_path):
    responses = iter([RAW, RAW, '{"micro_turns":[]}'])
    with local_client(tmp_path, lambda _request: complete(next(responses))) as client:
        session_id = create_group(client)["id"]
        configure(client, max_batch_micro_turns=2)
        failed = send(client, session_id)[-1]
        assert failed["stage"] == "validation" and "giới hạn 2" in failed["message"]
        assert_no_batch(client, session_id)
        configure(client, max_batch_micro_turns=3)
        assert send(client, session_id)[-1]["generation"]["micro_turn_count"] == 3
        empty = send(client, session_id)[-1]
        assert empty["generation"]["micro_turn_count"] == 0
        assert len(empty["round"]["events"]) == 1
        assert empty["round"]["generation_id"] == empty["generation"]["id"]
        assert client.get(f"/api/sessions/{session_id}/generations/{empty['generation']['id']}").json()["micro_turns"] == []


@pytest.mark.parametrize("table", ["group_generations", "group_events"])
def test_commit_failure_rolls_back_entire_batch(tmp_path, table):
    with local_client(tmp_path, lambda _request: complete()) as client:
        configure(client)
        session_id = create_group(client)["id"]
        store = client.app.state.engine.sessions
        condition = "WHEN NEW.sequence > 0" if table == "group_events" else ""
        with closing(store.connect()) as db, db:
            db.execute(f"""
                CREATE TRIGGER fixture_fail BEFORE INSERT ON {table} {condition}
                BEGIN SELECT RAISE(ABORT, 'private trigger'); END
            """)
        failed = send(client, session_id)[-1]
        assert failed["type"] == "error" and failed["stage"] == "commit" and failed["api_calls"] == 1
        assert "private trigger" not in str(failed)
        assert_no_batch(client, session_id)
        with closing(store.connect()) as db, db:
            assert db.execute("SELECT COUNT(*) FROM group_events").fetchone()[0] == 0
            db.execute("DROP TRIGGER fixture_fail")
        retry = send(client, session_id)[-1]
        assert retry["type"] == "done" and retry["round"]["position"] == 0


def test_session_lock_does_not_hold_sqlite_write_transaction(tmp_path):
    provider_entered = threading.Event()
    release = threading.Event()
    calls = []

    async def provider(request):
        calls.append(request)
        provider_entered.set()
        assert await asyncio.to_thread(release.wait, 5)
        return complete()

    with local_client(tmp_path, provider) as client, ThreadPoolExecutor(max_workers=1) as threads:
        configure(client)
        session_id = create_group(client)["id"]
        other = create_group(client)["id"]
        active = threads.submit(send, client, session_id)
        try:
            assert provider_entered.wait(3)
            path = f"/api/sessions/{session_id}"
            assert client.post(path + "/turns", json={"text": "gửi lại"}).status_code == 409
            assert client.put(path + "/context", json={"scenario": "Sửa."}).status_code == 409
            assert client.put(path + "/characters/khanh/card", json={"card": "Sửa."}).status_code == 409
            assert client.put(f"/api/sessions/{other}/context", json={"scenario": "Phiên khác."}).is_success
        finally:
            release.set()
        assert active.result(timeout=5)[-1]["type"] == "done"
        assert client.put(path + "/characters/khanh/card", json={"card": "Sau lượt."}).is_success
        assert len(calls) == 1


def test_cancellation_releases_group_lock_before_commit(tmp_path):
    async def provider(_request):
        await asyncio.sleep(60)
        raise AssertionError("The fixture should be cancelled")

    with local_client(tmp_path, provider) as client:
        configure(client)
        session_id = create_group(client)["id"]
        engine = client.app.state.engine

        async def drive():
            async def consume():
                async with aclosing(engine.run_turn(session_id, PLAYER, None)) as stream:
                    async for _event in stream:
                        pass

            task = asyncio.create_task(consume())
            await asyncio.sleep(0)
            assert session_id in engine.active_sessions
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(drive())
        assert not engine.active_sessions
        assert_no_batch(client, session_id)


def test_group_defaults_legacy_notice_and_preflight_budget(tmp_path):
    with local_client(tmp_path) as client:
        group = create_group(client, ["khanh", "phuc"])
        path = f"/api/sessions/{group['id']}"
        engine = client.app.state.engine
        defaults = client.get("/api/context-defaults?mode=group").json()["system_prompt"]
        solo = client.get("/api/context-defaults").json()["system_prompt"]
        assert group["context"]["system_prompt"] == defaults != solo
        assert "Trần Vân Hạ" not in group["context"]["scenario"]
        assert "Lê Minh Phúc" in group["context"]["scenario"]
        old = engine.group_setup["scenario"]
        engine.sessions.save_group_context(group["id"], {"system_prompt": solo, "scenario": old})
        legacy = client.get(path).json()
        assert legacy["uses_solo_prompt"] and legacy["context"]["system_prompt"] == solo
        assert legacy["context"]["scenario"] == group["context"]["scenario"]
        assert engine.sessions.get_group(group["id"])["context"]["scenario"] == old
        assert client.put(path + "/context", json={"system_prompt": "Prompt tùy chỉnh."}).is_success
        custom = client.get(path).json()
        assert not custom["uses_solo_prompt"] and custom["context"]["system_prompt"] == "Prompt tùy chỉnh."
        configure(client, context_window=514)
        failed = send(client, group["id"])[0]
        assert failed["api_calls"] == 0 and failed["stage"] == "preflight"
        assert_no_batch(client, group["id"])


def test_legacy_scenario_normalized_transactionally_without_rewriting_prompt(tmp_path):
    with local_client(tmp_path, lambda _request: complete('{"micro_turns":[]}')) as client:
        configure(client)
        group = create_group(client, ["khanh", "phuc"])
        engine = client.app.state.engine
        old_scenario = engine.group_setup["scenario"]
        solo_prompt = engine.default_system_prompt
        engine.sessions.save_group_context(group["id"], {"system_prompt": solo_prompt, "scenario": old_scenario})
        events = send(client, group["id"])
        assert events[-1]["type"] == "done"
        sources = events[0]["context"]["sources"]
        assert sources["scenario"] == group["context"]["scenario"] != old_scenario
        assert sources["system_prompt"] == solo_prompt
        stored = engine.sessions.get_group(group["id"])["context"]
        assert stored == sources


def test_generation_identity_cannot_be_shared_across_rounds_or_sessions(tmp_path):
    with local_client(tmp_path, lambda _request: complete()) as client:
        configure(client)
        first = create_group(client)["id"]
        second = create_group(client)["id"]
        saved = send(client, first)[-1]
        generation_id = saved["generation"]["id"]
        store = client.app.state.engine.sessions
        another_round = store.append_group_round(first, "Round fixture khác.", [])
        another_session_round = store.append_group_round(second, "Phiên fixture khác.", [])
        with closing(store.connect()) as db:
            for session_id, round_id in ((first, another_round), (second, another_session_round)):
                with pytest.raises(sqlite3.IntegrityError, match="same session and round"), db:
                    db.execute("""
                        INSERT INTO group_events (id, session_id, round_id, sequence, speaker_id, content, generation_id)
                        VALUES (?, ?, ?, 1, 'phuc', 'Sai round', ?)
                    """, (str(uuid4()), session_id, round_id, generation_id))
            with pytest.raises(sqlite3.IntegrityError, match="immutable"), db:
                db.execute("UPDATE group_generations SET round_id = ? WHERE id = ?", (another_round, generation_id))
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_l1_still_accepts_length_and_done_without_stop(tmp_path):
    responses = iter([complete("Lời NPC đã có.", "length"), sse(delta("Một lời khác."), "[DONE]")])
    with local_client(tmp_path, lambda _request: next(responses)) as client:
        session_id = client.post("/api/sessions", json={"world_id": WORLD, "npc_id": "khanh"}).json()["id"]
        configure(client)
        result = send(client, session_id)[-1]
        assert result["turn"]["raw_response"]["finish_reason"] == "length"
        configure(client, streaming=True)
        result = send(client, session_id)[-1]
        assert result["turn"]["response"] == "Một lời khác."
