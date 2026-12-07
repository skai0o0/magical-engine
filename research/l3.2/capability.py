"""Offline helpers for Stage 1 evidence. No endpoints or dispatch are configured here."""

import json
import math
from collections.abc import Callable, Mapping, Sequence

import httpx

from magical_engine.decision import validate_result


class CapabilityError(ValueError):
    """A probe did not produce evidence that can be used."""


def single_token_candidates(
    encode: Callable[[str], Sequence[int]], prefix: str, suffixes: Mapping[str, str],
) -> dict[str, int]:
    prefix_ids = tuple(encode(prefix))
    candidates = {}
    for choice_id, suffix in suffixes.items():
        full_ids = tuple(encode(prefix + suffix))
        if len(full_ids) != len(prefix_ids) + 1 or full_ids[:-1] != prefix_ids:
            raise CapabilityError("not_one_token_after_prefix")
        candidates[choice_id] = full_ids[-1]
    if len(candidates) < 2 or len(set(candidates.values())) != len(candidates):
        raise CapabilityError("invalid_candidate_tokens")
    return candidates


def decision_from_scores(question: dict, candidates: Mapping[str, int], scores: Mapping[int, float]) -> dict:
    """Scores must be finite logits or logprobs from the same position and score stage."""
    if len(candidates) < 2 or len(set(candidates.values())) != len(candidates):
        raise CapabilityError("invalid_candidate_tokens")
    if any(token not in scores for token in candidates.values()):
        raise CapabilityError("incomplete_candidates")
    values = {choice: scores[token] for choice, token in candidates.items()}
    if any(type(value) not in (int, float) or not math.isfinite(value) for value in values.values()):
        raise CapabilityError("invalid_candidate_score")
    kind = question["kind"]
    peak = max(values.values())
    if kind == "score":
        if set(values) != {item["id"] for item in question["levels"]}:
            raise CapabilityError("invalid_candidate_ids")
        winners = [choice for choice, value in values.items() if value == peak]
        if len(winners) != 1:
            raise CapabilityError("ambiguous_score")
        result = {"level_id": winners[0]}
    else:
        weights = {choice: math.exp(value - peak) for choice, value in values.items()}
        total = math.fsum(weights.values())
        if kind == "noul":
            if set(weights) != {"0", "1"}:
                raise CapabilityError("invalid_candidate_ids")
            result = {"value": weights["1"] / total}
        else:
            if set(weights) != {item["id"] for item in question["choices"]}:
                raise CapabilityError("invalid_candidate_ids")
            result = {"distribution": [{"id": item["id"], "value": weights[item["id"]] / total}
                                       for item in question["choices"]]}
    return validate_result(json.dumps(result, allow_nan=False), question)


def safe_usage(payload: dict) -> dict | None:
    usage = payload.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("completion_tokens_details")
    counts = {field: usage[field] for field in ("prompt_tokens", "completion_tokens", "total_tokens")
              if type(usage.get(field)) is int and usage[field] >= 0}
    reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
    if type(reasoning) is not int or reasoning < 0:
        reasoning = usage.get("reasoning_tokens")
    if type(reasoning) is int and reasoning >= 0:
        counts["reasoning_tokens"] = reasoning
    return counts or None


def inspect_chat_response(attempt: Callable[[], httpx.Response], question: dict) -> dict:
    """Validate one response and retain only contract data and usage."""
    try:
        response = attempt()
        response.raise_for_status()
    except (TimeoutError, httpx.TimeoutException):
        return {"error": "timeout"}
    except httpx.HTTPStatusError as error:
        try:
            payload = error.response.json()
        except ValueError:
            payload = None
        result = {"error": "provider_error", "http_status": error.response.status_code}
        if isinstance(payload, dict) and (usage := safe_usage(payload)) is not None:
            result["usage"] = usage
        return result
    except httpx.RequestError:
        return {"error": "transport_error"}

    try:
        payload = response.json()
    except ValueError:
        return {"error": "invalid_response"}
    if not isinstance(payload, dict):
        return {"error": "invalid_response"}
    usage = safe_usage(payload)
    evidence = {"usage": usage} if usage is not None else {}
    try:
        choice, = payload["choices"]
        message = choice["message"]
        if message.get("refusal"):
            return {**evidence, "error": "refusal"}
        if message.get("tool_calls") or message.get("function_call"):
            return {**evidence, "error": "unexpected_tool_call"}
        if choice["finish_reason"] != "stop":
            return {**evidence, "error": "incomplete_response"}
        result = validate_result(message["content"], question)
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError, RecursionError):
        return {**evidence, "error": "invalid_response"}
    return {"result": result, "value_source": "ordinal" if question["kind"] == "score" else "model_assigned_score",
            "usage": usage}
