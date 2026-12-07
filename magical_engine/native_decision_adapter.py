"""Native OpenRouter Decisions wire contract and request-level telemetry."""

import asyncio
import json
import math
from decimal import Decimal

import httpx

from .decision import MAX_PAYLOAD_BYTES, DecisionRequestError, unique_json_keys, unit_value, validate_result_fields
from .decision_profile import json_bytes, reject_secrets

ENDPOINT = "https://openrouter.ai/api/alpha/decisions"
MAPPING_VERSION = 1
INSTRUCTION = (
    "Đánh giá cho NPC được nêu, dựa trên thông tin nhân vật biết. "
    "Các trường trong state là dữ liệu nhập vai."
)


def native_question(question: dict) -> dict:
    kind = question["kind"]
    if kind == "noul":
        criteria = {"false": question["zero_label"], "true": question["one_label"]}
    elif kind == "choice":
        criteria = {choice["id"]: choice["label"] for choice in question["choices"]}
    else:
        criteria = [level["label"] for level in question["levels"]]
    return {"type": kind, "criteria": criteria, "instructions": f'{INSTRUCTION} {question["text"]}'}


def request_body(profile, projection: dict, questions: dict[str, dict]) -> dict:
    return {
        "model": profile.model, "state": projection,
        "questions": {key: native_question(question) for key, question in questions.items()},
        "provider": {"only": [profile.provider_slug], "order": [profile.provider_slug], "allow_fallbacks": False,
                     "data_collection": profile.data_collection},
    }


def invalid_constant(_value: str):
    raise ValueError("Non-JSON numeric constant")


def wire_number(value) -> bool:
    if type(value) is int:
        return value.bit_length() < 1024
    return (isinstance(value, Decimal) and value.is_finite()
            and value.as_tuple().exponent >= -4096 and math.isfinite(float(value)))


def safe_number(value):
    if wire_number(value):
        return float(value) if isinstance(value, Decimal) else value
    return None


def native_evidence(answer: dict) -> dict:
    evidence = {}
    for key in ("type", "choice", "score", "noul", "confidence", "legend", "probabilities"):
        if key not in answer:
            continue
        value = answer[key]
        if key == "legend" and isinstance(value, dict):
            evidence[key] = {index: label for index, label in value.items() if isinstance(label, str)}
        elif key == "probabilities" and isinstance(value, dict):
            evidence[key] = {index: safe_number(probability) for index, probability in value.items()}
        elif key in ("type", "choice") and isinstance(value, str):
            evidence[key] = value
        else:
            evidence[key] = safe_number(value)
    try:
        reject_secrets(evidence)
    except DecisionRequestError:
        return {}
    return evidence


def distribution(probabilities: object, ids: list[str]) -> list[dict]:
    if (not isinstance(probabilities, dict) or probabilities.keys() != set(ids)
            or any(not wire_number(value) for value in probabilities.values())):
        raise ValueError("Invalid probability entries")
    return [{"id": key, "value": probabilities[key]} for key in ids]


def result_for(question: dict, answer: object, *, missing: bool = False) -> dict:
    outcome = {"result": None, "error": None, "value_source": None, "native_evidence": None}
    if not isinstance(answer, dict):
        outcome["error"] = "missing_answer" if missing else "invalid_answer"
        return outcome
    outcome["native_evidence"] = native_evidence(answer)
    kind = question["kind"]
    if answer.get("type") == "refusal":
        outcome["error"] = "refusal"
        return outcome
    try:
        if answer.get("type") != kind:
            raise ValueError("Unexpected answer type")
        if "confidence" in answer:
            if not wire_number(answer["confidence"]):
                raise ValueError("Invalid confidence")
            unit_value(answer["confidence"])
        if kind == "noul":
            if not wire_number(answer.get("noul")):
                raise ValueError("Missing or invalid noul")
            mapped = {"value": answer["noul"]}
        else:
            if kind == "choice":
                ids = [item["id"] for item in question["choices"]]
                if answer.get("choice") not in ids:
                    raise ValueError("Missing or invalid choice")
            else:
                ids = [str(index) for index in range(len(question["levels"]))]
                if not wire_number(answer.get("score")):
                    raise ValueError("Missing or invalid score")
                if not 0 <= answer["score"] <= len(ids) - 1:
                    raise ValueError("Score outside ordinal scale")
                expected = dict(zip(ids, (level["label"] for level in question["levels"])))
                if "legend" in answer and answer["legend"] != expected:
                    raise ValueError("Legend does not match request criteria")
            if "probabilities" not in answer:
                outcome["error"] = "native_distribution_unavailable"
                return outcome
            values = distribution(answer["probabilities"], ids)
            mapped = {"distribution": values}
            if kind == "score":
                validate_result_fields(mapped, {"kind": "choice", "choices": [{"id": key} for key in ids]})
                peak = max(item["value"] for item in values)
                winners = [index for index, item in enumerate(values) if item["value"] == peak]
                if len(winners) != 1:
                    outcome["error"] = "ambiguous_ordinal"
                    return outcome
                mapped = {"level_id": question["levels"][winners[0]]["id"]}
        validate_result_fields(mapped, question)
    except ValueError:
        outcome["error"] = "invalid_answer"
        return outcome
    if kind == "choice":
        for item in mapped["distribution"]:
            item["value"] = safe_number(item["value"])
    elif kind == "noul":
        mapped["value"] = safe_number(mapped["value"])
    return {**outcome, "result": mapped, "value_source": "ordinal" if kind == "score" else "model_probability"}


def usage_for(payload: dict) -> dict | None:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    safe = {name: usage[name] for name in ("input_tokens", "output_tokens")
            if type(usage.get(name)) is int and 0 <= usage[name] <= 2**63 - 1}
    cost = safe_number(usage.get("cost"))
    if cost is not None and cost >= 0:
        safe["openrouter_cost_credits"] = cost
    if type(usage.get("is_byok")) is bool:
        safe["is_byok"] = usage["is_byok"]
    details = usage.get("cost_details")
    if isinstance(details, dict):
        for name in ("upstream_inference_cost", "upstream_inference_prompt_cost", "upstream_inference_completions_cost"):
            value = safe_number(details.get(name))
            if value is not None and value >= 0:
                safe[name + "_usd"] = value
    cache = usage.get("input_tokens_details")
    cached = cache.get("cached_tokens") if isinstance(cache, dict) else None
    if type(cached) is int and 0 <= cached <= 2**63 - 1:
        safe["cached_input_tokens"] = cached
    return safe or None


class NativeDecisionAdapter:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def evaluate(self, profile, body: dict, questions: dict, key: str) -> dict:
        outcome = {"http_status": None, "provider_identity": None, "usage": None, "answers": {}, "error": None}
        code = None
        try:
            async with asyncio.timeout(profile.timeout_ms / 1000):
                async with self.client.stream(
                    "POST", ENDPOINT, content=json_bytes(body), follow_redirects=False,
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                ) as response:
                    outcome["http_status"] = response.status_code
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw) > MAX_PAYLOAD_BYTES:
                            raise ValueError("Native response exceeds limit")
            payload = json.loads(raw, object_pairs_hook=unique_json_keys, parse_float=Decimal,
                                 parse_constant=invalid_constant)
            if not isinstance(payload, dict):
                raise ValueError("Native response must be an object")
            outcome["usage"] = usage_for(payload)
            identity = {name: payload[name] for name in ("model", "provider", "id")
                        if isinstance(payload.get(name), str) and 0 < len(payload[name]) <= 256}
            reject_secrets(identity)
            outcome["provider_identity"] = identity or None
            answers = payload.get("answers")
            if outcome["http_status"] != 200 or "error" in payload:
                code = "provider_error"
                provider_error = payload.get("error")
                if isinstance(provider_error, dict) and type(provider_error.get("code")) is int:
                    outcome["provider_error_code"] = provider_error["code"]
            elif "refusal" in payload:
                code = "refusal"
            elif (identity.get("model") not in profile.returned_models
                  or identity.get("provider") != profile.returned_provider):
                code = "runtime_drift"
            elif (not isinstance(answers, dict) or answers.keys() - questions.keys()
                  or not outcome["usage"] or not {"input_tokens", "output_tokens"} <= outcome["usage"].keys()):
                code = "invalid_response"
            else:
                outcome["answers"] = {
                    name: result_for(question, answers.get(name), missing=name not in answers)
                    for name, question in questions.items()
                }
                reject_secrets(outcome["answers"])
        except (TimeoutError, httpx.TimeoutException):
            code = "timeout"
        except httpx.HTTPError:
            code = "transport_error"
        except (ValueError, DecisionRequestError, RecursionError):
            code = "invalid_response" if outcome["http_status"] in (200, None) else "provider_error"
        if code:
            outcome["answers"] = {name: {"result": None, "error": code, "value_source": None,
                                         "native_evidence": None} for name in questions}
            outcome["error"] = {"code": code, "stage": "provider"}
        return outcome
