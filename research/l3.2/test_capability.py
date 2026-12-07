import json

import httpx
import pytest

from capability import CapabilityError, decision_from_scores, inspect_chat_response, single_token_candidates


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
    ({"content": '{"value":0.5}'}, "length", None, {"error": "incomplete_response"}),
    ({"content": '{"value":0.5}', "refusal": "declined"}, "stop", None, {"error": "incomplete_response"}),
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
