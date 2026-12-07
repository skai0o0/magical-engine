import asyncio
import json
from contextlib import aclosing

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from magical_engine.api import create_app
from magical_engine.config import ProviderConfig
from magical_engine.context import estimate_input
from magical_engine.core import LocalError
from magical_engine.storage import BaselineStore

SECRET = "offline-test-key-53bc87"
HIDDEN = "offline-hidden-reasoning"
PROVIDER = {
    "provider": "openai-compatible", "base_url": "https://inference.invalid/v1",
    "model": "offline-gemma", "context_window": 16000, "max_output_tokens": 300,
}


def open_client(tmp_path, provider):
    return TestClient(
        create_app(tmp_path, httpx.MockTransport(provider)),
        base_url="http://127.0.0.1",
    )


def save_config(client, **changes):
    response = client.put("/api/config", json={**PROVIDER, **changes})
    assert response.status_code == 200, response.text
    return response.json()


def create_session(client, npc="khanh"):
    response = client.post("/api/sessions", json={
        "world_id": "trien-lam-thang-muoi", "npc_id": npc,
    })
    assert response.status_code == 201, response.text
    return response.json()


def send(client, session_id, **action):
    response = client.post(f"/api/sessions/{session_id}/turns", json=action)
    assert response.status_code == 200, response.text
    return [json.loads(line) for line in response.text.splitlines()]


def completion(text):
    return httpx.Response(200, json={
        "id": "fake-response", "model": "served-gemma",
        "choices": [{"message": {"content": text, "reasoning_content": HIDDEN},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 400, "completion_tokens": 30, "total_tokens": 430,
                  "completion_tokens_details": {"reasoning_tokens": 8}},
    })


def test_context_order_regenerate_and_reopen(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", SECRET)
    requests = []

    def provider(request):
        requests.append(request)
        return completion(f"  Phản hồi {len(requests)}\n")

    first_input = "  An đặt xấp ảnh xuống bàn.\nCậu nghĩ sao?  "
    with open_client(tmp_path, provider) as client:
        config = save_config(client)
        assert config["key_available"]["openai-compatible"]
        session = create_session(client)
        session_id = session["id"]
        path = f"/api/sessions/{session_id}"
        changes = {
            "character_card": "  Khánh\n\nGiữ khoảng trắng này.  ",
            "user_persona": "Minh An\n  chữ có dấu",
            "world_context": "Xưởng B12\n\nMưa vẫn rơi.\n",
        }
        assert client.put(path + "/context", json=changes).status_code == 200
        dispatched, result = send(client, session_id, text=first_input)
        sent_body = json.loads(requests[0].content)
        assert dispatched["payload"] == sent_body == result["turn"]["request"]
        assert requests[0].url == "https://inference.invalid/v1/chat/completions"
        assert requests[0].headers["Authorization"] == f"Bearer {SECRET}"
        assert sent_body["messages"][-1] == {"role": "user", "content": first_input}
        for name, source in changes.items():
            assert result["turn"]["sources"][name] == source
            assert source in sent_body["messages"][0]["content"]
        assert "temperature" not in sent_body and "reasoning_effort" not in sent_body
        assert result["turn"]["model"] == "served-gemma"
        assert result["turn"]["response"] == "  Phản hồi 1\n"

        second = send(client, session_id, text="Còn thư viện?")[-1]["turn"]
        assert second["history"] == [
            {"role": "user", "content": first_input},
            {"role": "assistant", "content": "  Phản hồi 1\n"},
        ]
        assert client.put(path + "/context", json={**changes, "character_card": "Hồ sơ mới"}).is_success
        regenerated = send(client, session_id, regenerate_id=second["id"])[-1]["turn"]
        assert regenerated["request"] == second["request"]
        assert regenerated["id"] != second["id"]
        assert [turn["response"] for turn in client.get(path).json()["turns"]] == [
            "  Phản hồi 1\n", "  Phản hồi 3\n",
        ]
        assert send(client, session_id, regenerate_id=second["id"])[-1]["type"] == "error"
        assert len(requests) == 3
        assert len(client.get("/api/worlds").json()[0]["npcs"]) == 3
        assert not create_session(client, "ha")["turns"]
        assert not create_session(client, "phuc")["turns"]

    with open_client(tmp_path, provider) as client:
        restored = client.get(path).json()
        assert len(client.get("/api/sessions").json()) == 3
        assert restored["context"]["character_card"] == "Hồ sơ mới"
        assert restored["turns"][1] == regenerated
        assert restored["turns"][0]["user_input"] == first_input


def test_openrouter_and_compatible_supported_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)
    bodies = []

    def provider(request):
        bodies.append(json.loads(request.content))
        return completion("Để mình xem.")

    with open_client(tmp_path, provider) as client:
        session_id = create_session(client)["id"]
        save_config(client, output_field="max_completion_tokens",
                    temperature=0, top_p=0.9, reasoning_field="reasoning_effort",
                    reasoning_effort="low")
        assert send(client, session_id, text="Chào.")[-1]["type"] == "done"
        assert bodies[0]["temperature"] == 0 and bodies[0]["top_p"] == 0.9
        assert bodies[0]["max_completion_tokens"] == 300
        assert bodies[0]["reasoning_effort"] == "low"
        assert "max_tokens" not in bodies[0] and "provider" not in bodies[0]

        save_config(client, provider="openrouter", reasoning_effort="medium")
        assert send(client, session_id, text="Cậu có rảnh không?")[-1]["type"] == "done"
        assert bodies[1]["reasoning"] == {"effort": "medium", "exclude": True}
        assert bodies[1]["provider"] == {"allow_fallbacks": False, "require_parameters": True}
        assert "reasoning_effort" not in bodies[1]
        assert client.put("/api/config", json={**PROVIDER, "reasoning_effort": "low"}).status_code == 422
    assert len(bodies) == 2


def test_budget_before_network_and_provider_context_error(tmp_path):
    calls = []

    def provider(request):
        calls.append(request)
        return httpx.Response(400, json={"error": {"code": "context_length_exceeded"}})

    with open_client(tmp_path, provider) as client:
        session = create_session(client, "phuc")
        path = f"/api/sessions/{session['id']}"
        assert client.put(path + "/context", json={
            "character_card": "A", "user_persona": "B", "world_context": "C",
        }).is_success
        save_config(client)
        first = send(client, session["id"], text="hé")
        assert first[-1]["message"] == "Provider từ chối vì vượt giới hạn context."
        estimate = first[0]["budget"]["estimated_input"]
        save_config(client, context_window=estimate + 399, output_includes_reasoning=False,
                    reasoning_reserve=100)
        assert "Vượt ngân sách" in send(client, session["id"], text="hé")[0]["message"]
        assert len(calls) == 1
        save_config(client, context_window=estimate + 400, output_includes_reasoning=False,
                    reasoning_reserve=100)
        exact = send(client, session["id"], text="hé")[0]["budget"]
        assert exact == {"estimated_input": estimate, "bytes_per_token": 3,
                         "reserved": 400, "output_reserved": 300,
                         "reasoning_reserved": 100, "window": estimate + 400}
        save_config(client, context_window=estimate + 300, output_includes_reasoning=True,
                    reasoning_reserve=100)
        exact = send(client, session["id"], text="hé")[0]["budget"]
        assert exact["reserved"] == exact["output_reserved"] == 300
        assert exact["reasoning_reserved"] == 0
        assert len(calls) == 3
        assert not client.get(path).json()["turns"]


class WireStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def stream_response(events):
    source = "".join(f"data: {json.dumps(event, ensure_ascii=False)}\r\n\r\n"
                     if isinstance(event, dict) else f"data: {event}\r\n\r\n" for event in events)
    data = source.encode()
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                          stream=WireStream([data[index:index + 3] for index in range(0, len(data), 3)]))


def delta(content, finish=None):
    return {"choices": [{"delta": {"content": content, "reasoning": HIDDEN},
                         "finish_reason": finish}], "model": "streamed-model"}


def test_stream_usage_and_interrupted_regenerate_are_safe(tmp_path):
    outcomes = iter([
        [delta("  Chào"), delta(" An.\n", "stop"),
         {"choices": [], "usage": {"total_tokens": 120}}, "[DONE]"],
        [delta("Đang thử lại")],
        [delta("Vẫn còn mưa.", "stop"), "[DONE]"],
    ])

    def provider(request):
        assert json.loads(request.content)["stream_options"] == {"include_usage": True}
        return stream_response(next(outcomes))

    with open_client(tmp_path, provider) as client:
        save_config(client, streaming=True, include_stream_usage=True)
        session_id = create_session(client, "ha")["id"]
        events = send(client, session_id, text="Chào Hạ.")
        assert [event["type"] for event in events] == ["request", "delta", "delta", "done"]
        turn = events[-1]["turn"]
        assert turn["response"] == "  Chào An.\n"
        assert turn["usage"] == {"total_tokens": 120}
        assert HIDDEN not in json.dumps(events)
        failed = send(client, session_id, regenerate_id=turn["id"])
        assert "Stream bị ngắt" in failed[-1]["message"]
        path = f"/api/sessions/{session_id}"
        assert client.get(path).json()["turns"] == [turn]
        success = send(client, session_id, regenerate_id=turn["id"])[-1]["turn"]
        assert client.get(path).json()["turns"] == [success]


@pytest.mark.parametrize("failure", ["timeout", "http", "invalid", "redirect"])
def test_failure_never_retries(tmp_path, failure):
    count = 0

    async def provider(request):
        nonlocal count
        count += 1
        if failure == "timeout":
            await asyncio.sleep(0.08)
        if failure == "http":
            return httpx.Response(503, json={"error": SECRET})
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://elsewhere.invalid"})
        return httpx.Response(200, content=b"not-json")

    with open_client(tmp_path, provider) as client:
        save_config(client, timeout_seconds=0.03 if failure == "timeout" else 1)
        session_id = create_session(client)["id"]
        events = send(client, session_id, text="Chào.")
        assert events[-1]["type"] == "error"
        assert SECRET not in str(events)
        assert not client.get(f"/api/sessions/{session_id}").json()["turns"]
    assert count == 1


def test_concurrent_turn_and_cancel_release_session(tmp_path):
    async def provider(_request):
        await asyncio.sleep(0)
        return completion("Chào An.")

    with open_client(tmp_path, provider) as client:
        save_config(client)
        session_id = create_session(client)["id"]
        engine = client.app.state.engine

        async def drive():
            async with aclosing(engine.run_turn(session_id, "Chào.", None)) as first:
                assert (await anext(first))["type"] == "request"
                async with aclosing(engine.run_turn(session_id, "Chào lại.", None)) as duplicate:
                    with pytest.raises(LocalError, match="đang xử lý"):
                        await anext(duplicate)
            assert not engine.active_sessions
            assert not engine.get_session(session_id)["turns"]

        asyncio.run(drive())
        assert send(client, session_id, text="Chào.")[-1]["type"] == "done"


def test_baseline_excludes_secrets_and_cannot_be_overwritten(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", SECRET)
    with open_client(tmp_path, lambda _request: completion("Chào.")) as client:
        config = save_config(client)
        assert SECRET not in json.dumps(config)
        rejected = client.put("/api/config", json={**PROVIDER, "api_key": SECRET})
        assert rejected.status_code == 422 and SECRET not in rejected.text
        assert client.put("/api/config", json=PROVIDER, headers={"Origin": "https://evil.invalid"}).status_code == 403
        session_id = create_session(client)["id"]
        turn = send(client, session_id, text="Chào.")[-1]["turn"]
        path = f"/api/sessions/{session_id}/baselines"
        assert not client.get("/api/baselines").json()
        assert client.post(path, json={"turn_id": turn["id"], "comment": " "}).status_code == 400
        assert client.post(path, json={"turn_id": turn["id"], "comment": SECRET}).status_code == 400
        response = client.post(path, json={"turn_id": turn["id"], "comment": "Giọng Khánh rõ."})
        assert response.status_code == 201, response.text
        snapshot = response.json()
        baseline_url = f"/api/baselines/{snapshot['id']}"
        before = client.get(baseline_url)
        assert before.json() == snapshot
        assert "attachment" in before.headers["content-disposition"]
        assert snapshot["request"] == turn["request"]
        assert snapshot["sources"] == turn["sources"]
        assert snapshot["comment"] == "Giọng Khánh rõ."
        assert snapshot["raw_response"]["content"] == turn["response"]
        assert snapshot["usage"]["reasoning_tokens"] == 8
        assert HIDDEN not in before.text and SECRET not in before.text
        with pytest.raises(FileExistsError):
            BaselineStore(tmp_path / "baselines").create({**snapshot, "comment": "Ghi đè"})
        new = send(client, session_id, regenerate_id=turn["id"])[-1]["turn"]
        another = client.post(path, json={"turn_id": new["id"], "comment": "Bản thứ hai."}).json()
        assert another["id"] != snapshot["id"]
        assert client.get(baseline_url).content == before.content
        assert len(client.get("/api/baselines").json()) == 2
    assert all(SECRET.encode() not in file.read_bytes() for file in tmp_path.rglob("*") if file.is_file())
    assert SECRET not in caplog.text and HIDDEN not in caplog.text


def test_secret_split_across_chunks_does_not_reach_client(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", SECRET)
    chunks = [delta("Ký tự " + SECRET[:11]), delta(SECRET[11:], "stop"), "[DONE]"]
    with open_client(tmp_path, lambda _request: stream_response(chunks)) as client:
        save_config(client, streaming=True)
        session_id = create_session(client)["id"]
        events = send(client, session_id, text="Hỏi chuyện.")
        assert events[1] == {"type": "delta", "text": "Ký tự "}
        assert events[-1]["type"] == "error"
        assert SECRET not in str(events)
        assert not client.get(f"/api/sessions/{session_id}").json()["turns"]


def test_marked_inline_reasoning_is_not_visible_or_persisted(tmp_path):
    chunks = [delta("<thi"), delta(f"nk>{HIDDEN}</think>Trời mưa.", "stop"), "[DONE]"]
    with open_client(tmp_path, lambda _request: stream_response(chunks)) as client:
        save_config(client, streaming=True)
        session_id = create_session(client)["id"]
        events = send(client, session_id, text="Hỏi chuyện.")
        assert [event["type"] for event in events] == ["request", "error"]
        assert "reasoning" in events[-1]["message"]
        assert HIDDEN not in str(events)
        assert not client.get(f"/api/sessions/{session_id}").json()["turns"]


def test_prompt_and_scenario_snapshot_survive_edits_and_reset(tmp_path):
    bodies = []

    def provider(request):
        bodies.append(json.loads(request.content))
        return completion("Tớ nghe đây.")

    with open_client(tmp_path, provider) as client:
        save_config(client)
        session = create_session(client)
        session_id = session["id"]
        path = f"/api/sessions/{session_id}"
        defaults = client.get("/api/context-defaults").json()
        assert defaults["system_prompt"] == session["context"]["system_prompt"]
        assert session["context"]["scenario"] not in session["context"]["world_context"]
        custom = {"system_prompt": "  Prompt của Nem.\r\nDòng thứ hai.  ",
                  "world_context": "  Thế giới riêng.  ", "scenario": "Mưa.\n"}
        assert client.put(path + "/context", json=custom).json()["context"] == {
            **session["context"], **custom,
        }
        sent, done = send(client, session_id, text="  Chào Khánh.\n")
        turn = done["turn"]
        assert sent["sources"] == turn["sources"]
        assert sent["history"] == []
        assert sent["user_input"] == "  Chào Khánh.\n"
        assert sent["payload"] == bodies[0]
        expected = (custom["system_prompt"]
                    + "\n\n[Hồ sơ nhân vật]\n" + session["context"]["character_card"]
                    + "\n\n[Nhân vật người chơi]\n" + session["context"]["user_persona"]
                    + "\n\n[Thế giới]\n" + custom["world_context"]
                    + "\n\n[Tình huống]\n" + custom["scenario"])
        assert bodies[0]["messages"] == [
            {"role": "system", "content": expected},
            {"role": "user", "content": sent["user_input"]},
        ]
        baseline = client.post(path + "/baselines", json={
            "turn_id": turn["id"], "comment": "Mốc offline.",
        }).json()
        baseline_path = f"/api/baselines/{baseline['id']}"
        original = client.get(baseline_path).content
        assert baseline["schema_version"] == 2 and baseline["sources"] == sent["sources"]
        assert baseline["request"] == bodies[0]
        assert client.put(path + "/context", json=defaults).is_success
        assert client.get(path).json()["context"]["system_prompt"] == defaults["system_prompt"]
        assert send(client, session_id, regenerate_id=turn["id"])[-1]["type"] == "done"
        assert bodies[1] == bodies[0]
        assert client.get(baseline_path).content == original
        assert send(client, session_id, text="Tiếp nhé.")[-1]["type"] == "done"
        assert bodies[2]["messages"][0]["content"].startswith(defaults["system_prompt"])
        assert len(bodies) == 3


def test_legacy_session_context_and_request_are_preserved(tmp_path):
    with open_client(tmp_path, lambda _request: completion("Chào.")) as client:
        save_config(client)
        session = create_session(client)
        session_id = session["id"]
        store = client.app.state.engine.sessions
        original = session["context"]
        merged = {key: value for key, value in original.items() if key != "scenario"}
        merged["world_context"] += "\n\n" + original["scenario"]
        store.save_context(session_id, merged)
        path = f"/api/sessions/{session_id}"
        assert client.get(path).json()["context"] == original
        merged["world_context"] += "\n  Người chơi đã chỉnh sửa. "
        store.save_context(session_id, merged)
        assert client.get(path).json()["context"] == {**merged, "scenario": ""}
        first = send(client, session_id, text="Chào.")[-1]["turn"]
        first["sources"] = merged
        first["request"]["messages"][0]["content"] = (
            "[Chỉ dẫn hệ thống]\n" + merged["system_prompt"] + "\n\n" + merged["world_context"]
        )
        store.save_turn(session_id, first, first["id"], True)
        replay, _ = send(client, session_id, regenerate_id=first["id"])
        assert replay["payload"] == first["request"]
        assert replay["sources"] == merged


@pytest.mark.parametrize(("content", "bytes_count", "estimate_at_three"), [
    ("Hello", 5, 82),
    ("Tiếng Việt", 14, 85),
    ("漢é", 5, 82),
    ("👩‍🚀", 11, 84),
    ("", 0, 80),
])
def test_utf8_estimator_with_old_and_default_ratios(content, bytes_count, estimate_at_three):
    messages = [{"role": "user", "content": content}]
    assert estimate_input(messages, 1.0) == 80 + bytes_count
    assert estimate_input(messages, 3.0) == estimate_at_three


def test_estimator_rounds_per_message_and_handles_finite_ratio_extremes():
    messages = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert estimate_input(messages, 3.0) == 98
    assert estimate_input([{"content": "123456"}], 1.2) == 85
    assert estimate_input(messages, 5e-324) == 96 + 4 * 10**323


@pytest.mark.parametrize("invalid", [0, -1, float("inf"), float("-inf"), float("nan"), True, "3"])
def test_rejects_invalid_bytes_per_token(invalid):
    with pytest.raises(ValidationError, match="bytes_per_token"):
        ProviderConfig.model_validate({**PROVIDER, "bytes_per_token": invalid})


def test_legacy_config_defaults_to_three_without_rewriting_file(tmp_path):
    config_file = tmp_path / "inference.json"
    original = json.dumps(PROVIDER).encode()
    config_file.write_bytes(original)
    with open_client(tmp_path, lambda _request: completion("Chào.")) as client:
        settings = client.get("/api/config").json()["settings"]
        assert settings["bytes_per_token"] == 3.0
        assert config_file.read_bytes() == original
        assert save_config(client, bytes_per_token=2.5)["settings"]["bytes_per_token"] == 2.5
    with open_client(tmp_path, lambda _request: completion("Chào.")) as client:
        assert client.get("/api/config").json()["settings"]["bytes_per_token"] == 2.5


def test_ratio_affects_only_budget_and_keeps_baseline_during_regenerate(tmp_path):
    outbound = []

    def provider(request):
        outbound.append(request.content)
        return completion("  Chào! 👋  ")

    with open_client(tmp_path, provider) as client:
        save_config(client, bytes_per_token=1.0)
        session_id = create_session(client)["id"]
        dispatched, done = send(client, session_id, text="  Xin chào! Hello 👩‍🚀\n")
        old = done["turn"]
        assert old["budget"] == dispatched["budget"]
        assert old["budget"]["bytes_per_token"] == 1
        expected = 64 + sum(16 + len(item["content"].encode("utf-8"))
                            for item in dispatched["payload"]["messages"])
        assert old["budget"]["estimated_input"] == expected
        baseline = client.post(f"/api/sessions/{session_id}/baselines", json={
            "turn_id": old["id"], "comment": "Bản trước khi đổi hệ số.",
        }).json()
        baseline_path = f"/api/baselines/{baseline['id']}"
        frozen = client.get(baseline_path).content

        save_config(client, bytes_per_token=3.0)
        dispatched, done = send(client, session_id, regenerate_id=old["id"])
        new = done["turn"]
        assert new["budget"] == dispatched["budget"]
        assert new["budget"]["bytes_per_token"] == 3.0
        assert new["budget"]["estimated_input"] < expected
        assert old["request"] == new["request"]
        assert outbound[0] == outbound[1]
        assert len(outbound) == 2
        assert client.get(baseline_path).content == frozen

    with open_client(tmp_path, provider) as client:
        assert client.get(f"/api/sessions/{session_id}").json()["turns"] == [new]
        assert client.get(baseline_path).content == frozen
