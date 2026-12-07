import asyncio
import json
from hashlib import sha256

import httpx
import pytest

import stage2


def test_p_plus_projection_and_inference_request():
    fixtures = {item["name"]: item for item in stage2.prepared_fixtures()}
    assert tuple(fixtures) == ("N02", "C01", "S02")
    group_prompt = fixtures["S02"]["projection"]["sources"]["system_prompt"]
    hidden = fixtures["S02"]
    assert stage2.fixture("S01", group_prompt)["body"] == hidden["body"]
    visible = stage2.fixture("S03", group_prompt)
    assert visible["projection"]["current_round"][-1] == {"speaker_id": "ha", "content": stage2.HA_EVENT}
    for item in fixtures.values():
        projection = item["projection"]
        assert set(projection["sources"]) == {"system_prompt", "character_card", "user_persona", "world_context", "scenario"}
        system, user = item["body"]["messages"]
        assert system == {"role": "system", "content": stage2.INSTRUCTION}
        assert json.loads(user["content"]) == {"context": projection, "question": item["question"]}
        assert projection["sources"]["character_card"] == stage2.CARDS[projection["npc_id"]]
        assert item["body"]["max_completion_tokens"] == 128
        assert item["body"]["temperature"] == 0


@pytest.mark.parametrize("mode", ["valid", "invalid_contract", "bad_proof", "missing_usage", "timeout"])
def test_poc_runner_counts_and_records_attempts(tmp_path, monkeypatch, mode):
    items = stage2.prepared_fixtures()
    monkeypatch.setattr(stage2, "prepared_fixtures", lambda: items)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".local").mkdir()
    (tmp_path / ".local/inference.json").write_text(json.dumps({
        "model": stage2.MODEL, "provider": "openai-compatible", "base_url": "https://fixture.invalid/v1",
    }))
    proof = tmp_path / "proof.json"
    proof.write_text(json.dumps({
        "model": stage2.MODEL, "build": stage2.BUILD, "template_sha256": stage2.TEMPLATE,
        "gateway_sha256": stage2.GATEWAY, "endpoint_host_fingerprint": sha256(b"fixture.invalid").hexdigest()[:16],
        "stage2_chat_prompts": {item["name"]: {
            "tokens": 99, "body_sha256": "bad" if mode == "bad_proof" else stage2.body_hash(item["body"]),
        } for item in items},
    }))
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", "synthetic-key")
    replies = [
        '{"value":0.8}',
        '{"distribution":[{"id":"wait","value":0.7},{"id":"ask","value":0.2},{"id":"edit","value":0.1}]}',
        '{"level_id":"medium"}',
    ]
    requests = []

    def respond(request):
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": stage2.MODEL}]})
        if mode == "timeout":
            raise httpx.ReadTimeout("mock")
        index = len(requests) - 2
        assert json.loads(request.content) == items[index]["body"]
        output = '{"value":2}' if mode == "invalid_contract" and index == 0 else replies[index]
        response = {
            "model": stage2.MODEL, "system_fingerprint": stage2.BUILD,
            "choices": [{"finish_reason": "stop", "message": {"content": output}}],
        }
        if mode != "missing_usage":
            response["usage"] = {"prompt_tokens": 99, "completion_tokens": 9, "total_tokens": 108}
        return httpx.Response(200, json=response)

    client_class = httpx.AsyncClient
    monkeypatch.setattr(stage2.httpx, "AsyncClient", lambda **kwargs: client_class(
        transport=httpx.MockTransport(respond), **kwargs))
    report = tmp_path / "report.json"
    if mode == "bad_proof":
        with pytest.raises(stage2.CapabilityError, match="exact_prompt_proof_missing_or_mismatch"):
            asyncio.run(stage2.evaluate(proof, report))
        assert not requests and not report.exists()
        return
    asyncio.run(stage2.evaluate(proof, report))
    evidence = json.loads(report.read_bytes())
    assert "synthetic-key" not in report.read_text(encoding="utf-8")
    count = 1 if mode in ("missing_usage", "timeout") else 3
    assert evidence["http_inference_requests"] == evidence["evaluated_inputs"] == count
    assert len(requests) == 1 + count
    first = evidence["probes"][0]
    if mode == "valid":
        assert [entry["value_source"] for entry in evidence["probes"]] == [
            "model_assigned_score", "model_assigned_score", "ordinal",
        ]
        assert first["expected_direction"] == {"toward_one": True, "higher_than_N01": None}
    else:
        assert first["error"] == {
            "invalid_contract": "invalid_response", "missing_usage": "runtime_or_usage_verification_failed",
            "timeout": "timeout",
        }[mode]
        assert "result" not in first
