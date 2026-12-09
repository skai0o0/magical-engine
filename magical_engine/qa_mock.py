"""Deterministic native Decision responses for an isolated QA runtime.

This module does not start a server or configure production credentials.
"""
import json
from copy import deepcopy

import httpx

from .native_decision import DISPOSITION
from .native_decision_adapter import ENDPOINT

SCENARIOS = (
    "success", "partial_refusal", "missing_distribution", "score_tie", "unknown_answer_id",
    "duplicate_json_key", "invalid_response", "timeout", "runtime_drift",
)
EXPERIMENTAL_ENDPOINT = "https://qa-decision.invalid/v1"
ROLEPLAY_ENDPOINT = "https://qa-roleplay.invalid/v1"
SYNTHETIC_KEY = "magical-engine-qa-synthetic-key"


class QAMock:
    def __init__(self):
        self.scenario = "success"
        self.mock_dispatches = 0
        self.roleplay_mock_dispatches = 0
        self.initialization_dispatches = 0
        self.rejected_requests = 0
        self.initializing = False

    def select(self, scenario: str) -> None:
        if scenario not in SCENARIOS:
            raise ValueError("Unknown QA scenario")
        self.scenario = scenario

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if (self.initializing and request.method == "POST"
                and str(request.url) == EXPERIMENTAL_ENDPOINT + "/chat/completions"
                and request.headers.get("authorization") == "Bearer " + SYNTHETIC_KEY):
            self.initialization_dispatches += 1
            return httpx.Response(200, json={
                "model": "qa-synthetic", "system_fingerprint": "qa-synthetic-runtime",
                "choices": [{"finish_reason": "stop", "message": {"content": '{"value":0.25}'}}],
                "usage": {"prompt_tokens": 450, "completion_tokens": 12, "total_tokens": 462},
            })
        if (request.method == "POST" and str(request.url) == ROLEPLAY_ENDPOINT + "/chat/completions"
                and request.headers.get("authorization") == "Bearer " + SYNTHETIC_KEY
                and json.loads(request.content).get("model") == "qa-scheduler-roleplay"):
            self.roleplay_mock_dispatches += 1
            return httpx.Response(200, json={
                "model": "qa-scheduler-roleplay",
                "choices": [{"finish_reason": "stop", "message": {"content": "Lời thoại Scheduler giả lập."}}],
            })
        # No request is ever delegated to a network transport, even on a mismatch.
        if (request.method != "POST" or str(request.url) != ENDPOINT
                or request.headers.get("authorization") != "Bearer " + SYNTHETIC_KEY):
            self.rejected_requests += 1
            raise httpx.RequestError("QA mock rejected unexpected request", request=request)
        if self.initializing:
            self.initialization_dispatches += 1
        else:
            self.mock_dispatches += 1
        if self.scenario == "timeout":
            raise httpx.ReadTimeout("Synthetic QA timeout", request=request)
        answers = {
            "speak_now": {"type": "noul", "noul": 0.96},
            "conversation_action": {"type": "choice", "choice": "wait", "confidence": 0.77,
                                    "probabilities": {"ask": 0.1, "respond": 0.2, "wait": 0.7}},
            DISPOSITION: {"type": "choice", "choice": "speak",
                          "probabilities": {"speak": 0.2, "withhold": 0.8}},
            "response_urgency": {"type": "score", "score": 1.19, "confidence": 0.8,
                                 "probabilities": {"0": 0.4, "1": 0.01, "2": 0.59}},
        }
        body = json.loads(request.content)
        answers = {key: deepcopy(answers[key]) for key in body.get("questions", {}) if key in answers}
        choice = DISPOSITION if DISPOSITION in answers else "conversation_action"
        if self.scenario == "partial_refusal" and choice in answers:
            answers[choice] = {"type": "refusal"}
        elif self.scenario == "missing_distribution" and choice in answers:
            answers[choice].pop("probabilities")
        elif self.scenario == "score_tie" and "response_urgency" in answers:
            answers["response_urgency"]["probabilities"] = {"0": 0.5, "1": 0.0, "2": 0.5}
        elif self.scenario == "unknown_answer_id":
            answers["unknown_qa_answer"] = {"type": "noul", "noul": 0.5}
        payload = {"id": "qa-synthetic", "model": "typesafe/jev-1.13-20260917",
                   "provider": "TypeSafe", "answers": answers,
                   "usage": {"input_tokens": 10, "output_tokens": 5, "cost": 0}}
        if self.scenario == "runtime_drift":
            payload["provider"] = "Unexpected QA provider"
        if self.scenario == "invalid_response":
            return httpx.Response(200, content=b"not-json")
        encoded = json.dumps(payload).encode()
        if self.scenario == "duplicate_json_key":
            encoded = encoded.replace(b'"answers":', b'"answers": {}, "answers":', 1)
        return httpx.Response(200, content=encoded, headers={"content-type": "application/json"})
