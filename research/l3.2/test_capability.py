import asyncio
import json

import httpx
import pytest

from capability import CapabilityError, decision_from_scores, inspect_chat_response, single_token_candidates
from live_probe import TRIALS, ProbeRun, body_hash, chat_trial, native_evidence, visible_json


NOUL = {"kind": "noul"}
CHOICE = {"kind": "choice", "choices": [{"id": "wait"}, {"id": "act"}]}
SCORE = {"kind": "score", "levels": [{"id": "low"}, {"id": "high"}]}


def test_single_tokens_check_the_entire_rendered_prefix():
    tokens = {"Answer:": [10, 11], "Answer: A": [10, 11, 17], "Answer: B": [10, 11, 23],
              "Answer:A": [10, 99], "Answer: B!": [10, 11, 23, 6]}
    assert single_token_candidates(tokens.__getitem__, "Answer:", {"wait": " A", "act": " B"}) == {
        "wait": 17, "act": 23,
    }
    with pytest.raises(CapabilityError, match="not_one_token"):
        single_token_candidates(tokens.__getitem__, "Answer:", {"wait": "A", "act": " B"})
    with pytest.raises(CapabilityError, match="not_one_token"):
        single_token_candidates(tokens.__getitem__, "Answer:", {"wait": " A", "act": " B!"})
    with pytest.raises(CapabilityError, match="invalid_candidate_tokens"):
        single_token_candidates(tokens.__getitem__, "Answer:", {"wait": " A", "act": " A"})


def test_choice_uses_all_candidates_and_only_normalizes_their_scores():
    choices = {"act": 3, "wait": 1}
    result = decision_from_scores(CHOICE, choices, {1: 1000.0, 3: 1001.0, 8: 1004.0})
    assert [entry["id"] for entry in result["distribution"]] == ["wait", "act"]
    assert result["distribution"][1]["value"] == pytest.approx(0.7310585786)
    with pytest.raises(CapabilityError, match="incomplete_candidates"):
        decision_from_scores(CHOICE, choices, {1: 1000, 8: 1004})
    with pytest.raises(CapabilityError, match="invalid_candidate_score"):
        decision_from_scores(CHOICE, choices, {1: 0, 3: float("-inf")})


def test_noul_endpoint_and_score_ordinal_mapping():
    assert decision_from_scores(NOUL, {"0": 5, "1": 8}, {5: -5, 8: -5}) == {"value": 0.5}
    assert decision_from_scores(SCORE, {"low": 5, "high": 8}, {5: -4, 8: -2}) == {"level_id": "high"}
    with pytest.raises(CapabilityError, match="ambiguous_score"):
        decision_from_scores(SCORE, {"low": 5, "high": 8}, {5: -2, 8: -2})
    with pytest.raises(CapabilityError, match="invalid_candidate_ids"):
        decision_from_scores(SCORE, {"middle": 5, "high": 8}, {5: -4, 8: -2})


@pytest.mark.parametrize(("message", "finish", "usage", "expected"), [
    ({"content": '{"value":0.5}', "reasoning_content": "must not be stored"}, "stop",
     {"prompt_tokens": 11, "completion_tokens": 7, "completion_tokens_details": {"reasoning_tokens": 3}},
     {"result": {"value": 0.5}, "value_source": "model_assigned_score",
      "usage": {"prompt_tokens": 11, "completion_tokens": 7, "reasoning_tokens": 3}}),
    ({"content": '{"value":0.5}'}, "stop", None,
     {"result": {"value": 0.5}, "value_source": "model_assigned_score", "usage": None}),
    ({"content": '{"value":0.5}'}, "stop", {"completion_tokens_details": {}, "reasoning_tokens": 0},
     {"result": {"value": 0.5}, "value_source": "model_assigned_score", "usage": {"reasoning_tokens": 0}}),
    ({"content": '{"value":2}'}, "stop", None, {"error": "invalid_response"}),
    ({"content": '{"value":2}'}, "stop", {"prompt_tokens": 17}, {"error": "invalid_response", "usage": {"prompt_tokens": 17}}),
    ({"content": '{"value":0.5}'}, "length", None, {"error": "incomplete_response"}),
    ({"content": '{"value":0.5}', "refusal": "declined"}, "stop", None, {"error": "refusal"}),
    ({"tool_calls": [{"function": {"arguments": "discard"}}]}, "tool_calls", {"completion_tokens": 7},
     {"error": "unexpected_tool_call", "usage": {"completion_tokens": 7}}),
])
def test_chat_result_validates_completion_and_reports_only_allowed_fields(message, finish, usage, expected):
    payload = {"choices": [{"message": message, "finish_reason": finish}], "usage": usage}
    request = httpx.Request("POST", "http://probe.invalid")
    outcome = inspect_chat_response(lambda: httpx.Response(200, json=payload, request=request), NOUL)
    assert outcome == expected
    assert "must not be stored" not in json.dumps(outcome)


@pytest.mark.parametrize(("exception", "expected"), [
    (httpx.ReadTimeout("offline timeout"), {"error": "timeout"}),
    (httpx.ConnectError("offline disconnect"), {"error": "transport_error"}),
    (None, {"error": "provider_error", "http_status": 503}),
])
def test_transport_error_and_timeout_are_not_retried(exception, expected):
    attempts = []

    def respond(request):
        attempts.append(request)
        if exception:
            raise exception
        return httpx.Response(503, json={"error": "private body"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert inspect_chat_response(lambda: client.post("http://probe.invalid"), NOUL) == expected
    assert len(attempts) == 1


def test_native_token_limit_still_yields_evidence_at_verified_position():
    ids = {"wait": 3, "open": 6, "ask": 9}
    output = {
        "tokens_predicted": 1, "tokens_evaluated": 68, "tokens": [3], "content": " A", "stop_type": "limit",
        "completion_probabilities": [{"id": 3, "top_logprobs": [
            {"id": 3, "logprob": -1.0}, {"id": 6, "logprob": -2.0}, {"id": 9, "logprob": -3.0},
        ]}],
    }
    result = native_evidence(httpx.Response(200, json=output), ids, False)
    assert result["stop_type"] == "limit"
    assert result["score_stage"] == "before_sampling"
    assert result["missing_candidate_ids"] == []
    assert len(result["result"]["distribution"]) == 3
    output["completion_probabilities"][0]["top_logprobs"].pop()
    result = native_evidence(httpx.Response(200, json=output), ids, False)
    assert result["missing_candidate_ids"] == [9] and result["error"] == "incomplete_candidates"
    output["tokens_predicted"] = 2
    assert native_evidence(httpx.Response(200, json=output), ids, False)["error"] == "unverified_next_token_position"


def test_visible_telemetry_omits_thinking_and_unexpected_text():
    assert visible_json('{"value":0.5}', {"value"}) == '{"value":0.5}'
    assert visible_json('<think>thought</think>{"value":0.5}', {"value"}) is None
    assert visible_json('{"value":"secret reasoning"}', {"value"}) is None


def test_malformed_provider_body_is_invalid_without_retaining_body():
    request = httpx.Request("POST", "https://probe.invalid")
    response = httpx.Response(200, content=b'{"choices":', request=request)
    assert inspect_chat_response(lambda: response, NOUL) == {"error": "invalid_response"}


@pytest.mark.parametrize("proof_matches", [True, False])
def test_chat_only_gateway_checks_exact_body_and_skips_native(tmp_path, proof_matches):
    model = "fixture/model"
    fixtures = {
        "score": '{"level_id":"medium"}',
        "noul": '{"value":0.5}',
        "choice": '{"distribution":[{"id":"wait","value":0.5},{"id":"open","value":0.25},{"id":"ask","value":0.25}]}',
    }
    proof = {
        "model": model, "build": "fixture", "template_sha256": "fixture", "backend_alias": "model",
        "gateway_mode": "verified_qwen_chat_only", "chat_prompts": {
            name: {"tokens": 40, "body_sha256": body_hash(chat_trial(model, name, ask, contract))}
            for name, ask, _, contract in TRIALS
        },
    }
    if not proof_matches:
        proof["chat_prompts"]["score"]["body_sha256"] = "wrong"
    requests = []

    def respond(request):
        requests.append((request.method, request.url.path))
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": model}]})
        body = json.loads(request.content)
        return httpx.Response(200, json={"model": model, "choices": [{
            "message": {"content": fixtures[body["response_format"]["json_schema"]["name"]]},
            "finish_reason": "stop",
        }], "usage": {"prompt_tokens": 40, "completion_tokens": 8}})

    run = ProbeRun(proof, tmp_path / "report.json")

    async def evaluate():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="https://probe.invalid") as client:
            await run.run(client)

    if not proof_matches:
        with pytest.raises(CapabilityError, match="exact_prompt_proof_missing_or_mismatch"):
            asyncio.run(evaluate())
        assert requests == [("GET", "/v1/models")]
        assert run.evidence["http_inference_requests"] == 0
    else:
        asyncio.run(evaluate())
        assert requests == [("GET", "/v1/models")] + [("POST", "/v1/chat/completions")] * 3
        assert run.evidence["native_probe"] == "not_exposed_by_current_gateway"
        assert all("result" in probe for probe in run.evidence["probes"])
