"""Stage 1 only. Run from the key-entry shell with a vocabulary-only proof."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

import httpx

from capability import CapabilityError, decision_from_scores, inspect_chat_response


MAX_REQUESTS, MAX_INPUTS, MAX_PROMPT, MAX_COMPLETION = 8, 9, 2048, 128
INPUT_COUNT = "/v1/chat/completions/input_tokens"
JSON_CHAT = "/v1/chat/completions"
NATIVE = "/completion"
MESSAGES = [
    {"role": "system", "content": "Đánh giá NPC từ dữ liệu khả kiến. Chọn một nhãn."},
    {"role": "user", "content": "Fixture tổng hợp: ngoài cửa đang mưa. A: Chờ. B: Mở. C: Hỏi lại."},
]
PREFIX = "Kết quả:"
LABELS = {"wait": " A", "open": " B", "ask": " C"}
QUESTION = {"kind": "choice", "choices": [{"id": key} for key in LABELS]}
THINKING_OFF = {
    "chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none", "reasoning_budget_tokens": 0,
}


def schema(fields: dict) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


VALUE = {"type": "number", "minimum": 0, "maximum": 1}
TRIALS = (
    ("score", "Mức cần xác minh: low, medium hoặc high. Trả JSON với level_id.",
     {"kind": "score", "levels": [{"id": level} for level in ("low", "medium", "high")]},
     schema({"level_id": {"type": "string", "enum": ["low", "medium", "high"]}})),
    ("noul", "Có nên chờ trước khi mở cửa? Trả JSON với value trong [0, 1].",
     {"kind": "noul"}, schema({"value": VALUE})),
    ("choice", "Chấm ba lựa chọn wait, open và ask. Trả JSON distribution có mỗi id đúng một lần và tổng value bằng 1.",
     QUESTION, schema({"distribution": {"type": "array", "minItems": 3, "maxItems": 3,
                                        "items": schema({"id": {"enum": list(LABELS)}, "value": VALUE})}})),
)


def chat_trial(model: str, name: str, ask: str, contract: dict) -> dict:
    return {"model": model, "messages": [MESSAGES[0], {"role": "user", "content": ask}],
            "response_format": {"type": "json_schema", "json_schema": {"name": name, "schema": contract}},
            "temperature": 0, "max_completion_tokens": 96, "stream": False,
            **THINKING_OFF, "preserve_thinking": False}


def body_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def json_object(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def visible_json(text, allowed: set[str]) -> str | None:
    if not isinstance(text, str) or not text.startswith(("{", " ", "\n", "\t")) or len(text) > 1024:
        return None
    needles = re.findall(r'"([^"\n]*)"', text)
    remainder = re.sub(r'"[^"\n]*"', "", text)
    if set(needles) <= allowed and re.fullmatch(r'[\s\[\]{}:,.0-9+\-eE]*', remainder, flags=re.ASCII):
        return text
    return None


def native_evidence(response: httpx.Response, candidates: dict[str, int], post: bool) -> dict:
    data = json_object(response)
    result = {"http_status": response.status_code}
    usage = {field: data[field] for field in ("tokens_predicted", "tokens_evaluated")
             if type(data.get(field)) is int and data[field] >= 0}
    if usage:
        result["usage"] = usage
    if not response.is_success:
        return {**result, "error": "provider_error"}
    if data.get("refusal"):
        return {**result, "error": "refusal"}
    if data.get("tool_calls"):
        return {**result, "error": "unexpected_tool_call"}
    if data.get("stop_type") in ("eos", "word", "limit"):
        result["stop_type"] = data["stop_type"]
    candidates_set = set(candidates.values())
    if data.get("tokens") in [[token] for token in candidates_set] and data.get("content") in (*LABELS.values(), "A", "B", "C"):
        result["visible_label"] = data["content"]
        result["generated_token_ids"] = data["tokens"]
    probs = data.get("completion_probabilities")
    if usage.get("tokens_predicted") != 1 or "generated_token_ids" not in result or not isinstance(probs, list) or len(probs) != 1:
        return {**result, "error": "unverified_next_token_position"}
    if not isinstance(probs[0], dict) or probs[0].get("id") != data["tokens"][0]:
        return {**result, "error": "unverified_next_token_position"}
    rows = probs[0].get("top_probs" if post else "top_logprobs")
    if not isinstance(rows, list):
        return {**result, "error": "missing_candidate_score_table"}
    field = "prob" if post else "logprob"
    pairs = [(item["id"], item.get(field)) for item in rows
             if isinstance(item, dict) and type(item.get("id")) is int and item["id"] in candidates_set]
    values = dict(pairs)
    if len(pairs) != len(values):
        return {**result, "error": "duplicate_candidate_score"}
    if any(type(score) not in (int, float) or not math.isfinite(score) or (post and not 0 < score <= 1)
           for score in values.values()):
        return {**result, "error": "invalid_candidate_score"}
    result.update(candidate_scores=values, score_stage="after_sampling_and_grammar" if post else "before_sampling")
    result["missing_candidate_ids"] = sorted(candidates_set - values.keys())
    try:
        result["result"] = decision_from_scores(
            QUESTION, candidates, {key: math.log(score) if post else score for key, score in values.items()},
        )
    except CapabilityError as error:
        result["error"] = str(error)
    return result


class ProbeRun:
    def __init__(self, proof: dict, path: Path):
        self.proof = proof
        self.path = path
        with self.path.open("x", encoding="utf-8") as handle:
            handle.write("{}")
        self.evidence = {
            "model": proof["model"], "backend_build": proof["build"], "template_sha256": proof["template_sha256"],
            "metadata_requests": [], "probes": [], "http_inference_requests": 0, "evaluated_inputs": 0,
        }
        self.save()

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.evidence, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    async def metadata(self, client: httpx.AsyncClient, route: str, body: dict | None = None) -> dict:
        entry = {"route": route, "method": "POST" if body is not None else "GET"}
        self.evidence["metadata_requests"].append(entry)
        try:
            async with asyncio.timeout(30):
                response = await client.request(entry["method"], route, json=body)
            entry["http_status"] = response.status_code
            response.raise_for_status()
            return json_object(response)
        except (TimeoutError, httpx.HTTPError) as error:
            entry["error"] = type(error).__name__
            raise CapabilityError("metadata_preflight_failed") from None
        finally:
            self.save()

    async def infer(self, client: httpx.AsyncClient, name: str, route: str, body: dict,
                    prompt_tokens: int, completion: int) -> tuple[httpx.Response | None, dict]:
        cap_field = "n_predict" if route == NATIVE else "max_completion_tokens"
        if (route not in (JSON_CHAT, NATIVE) or body.get(cap_field) != completion
                or type(prompt_tokens) is not int or not 0 < prompt_tokens <= MAX_PROMPT
                or not 0 < completion <= MAX_COMPLETION
                or self.evidence["http_inference_requests"] >= MAX_REQUESTS
                or self.evidence["evaluated_inputs"] >= MAX_INPUTS):
            raise CapabilityError("budget_preflight_failed")
        entry = {"name": name, "route": route, "request": body, "prompt_tokens_preflight": prompt_tokens,
                 "completion_token_cap": completion}
        self.evidence["probes"].append(entry)
        self.evidence["http_inference_requests"] += 1
        self.evidence["evaluated_inputs"] += 1
        self.save()
        started = perf_counter()
        try:
            async with asyncio.timeout(30):
                response = await client.post(route, json=body)
            entry["http_status"] = response.status_code
            return response, entry
        except (TimeoutError, httpx.TimeoutException):
            entry["error"] = "timeout"
            return None, entry
        except httpx.RequestError:
            entry["error"] = "transport_error"
            return None, entry
        finally:
            entry["latency_ms"] = round((perf_counter() - started) * 1000)
            self.save()

    async def run(self, client: httpx.AsyncClient):
        qwen_chat_only = self.proof.get("gateway_mode") == "verified_qwen_chat_only"
        if not qwen_chat_only:
            props = await self.metadata(client, "/props")
            template = props.get("chat_template")
            if (not isinstance(props.get("build_info"), str) or self.proof["build"] not in props["build_info"]
                    or not isinstance(template, str) or hashlib.sha256(template.encode()).hexdigest() != self.proof["template_sha256"]):
                raise CapabilityError("build_or_template_drift")
        models = await self.metadata(client, "/v1/models")
        aliases = {row["id"] for row in models.get("data", [])
                   if isinstance(row, dict) and isinstance(row.get("id"), str)}
        verified_aliases = {self.proof["model"], self.proof["backend_alias"]}
        served = next((alias for alias in (self.proof["model"], self.proof["backend_alias"]) if alias in aliases), None)
        if served is None:
            raise CapabilityError("model_alias_not_served")
        self.evidence["gateway_alias_verified"] = True
        self.evidence["runtime_identity_source"] = "colab_process_gguf_gateway_source" if qwen_chat_only else "gateway_props"
        self.evidence["served_model_alias"] = served
        for name, ask, question, contract in TRIALS:
            # Keys and values admitted by these schemas are ASCII. Thinking is disabled.
            body = chat_trial(served, name, ask, contract)
            cap = body["max_completion_tokens"]
            if qwen_chat_only:
                prepared = self.proof["chat_prompts"].get(name, {})
                if prepared.get("body_sha256") != body_hash(body):
                    raise CapabilityError("exact_prompt_proof_missing_or_mismatch")
                count = prepared.get("tokens")
            else:
                count = (await self.metadata(client, INPUT_COUNT, body)).get("input_tokens")
            response, entry = await self.infer(client, f"A-{name}", JSON_CHAT, body, count, cap)
            if response is None:
                raise CapabilityError("dispatch_outcome_unconfirmed")
            inspected = inspect_chat_response(lambda: response, question)
            entry.update(inspected)
            data = json_object(response)
            choices = data.get("choices")
            first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
            message = first.get("message")
            if isinstance(message, dict):
                entry["thinking_content_present"] = bool(message.get("reasoning_content") or message.get("reasoning"))
                entry["visible_output"] = visible_json(
                    message.get("content"), {"value", "id", "distribution", "level_id", "low", "medium", "high", *LABELS},
                )
            if first.get("finish_reason") in ("stop", "length", "content_filter", "tool_calls"):
                entry["finish_reason"] = first["finish_reason"]
            self.save()
            if response.status_code in (401, 403, 429) or response.status_code >= 500:
                raise CapabilityError("gateway_unavailable_after_dispatch")
            if not response.is_success:
                break
            if data.get("model") not in verified_aliases:
                raise CapabilityError("model_response_drift")
            usage = inspected.get("usage") or {}
            if (usage.get("completion_tokens", 0) > cap or usage.get("prompt_tokens", 0) > MAX_PROMPT
                    or usage.get("reasoning_tokens", 0) > 0
                    or entry.get("thinking_content_present")):
                raise CapabilityError("unexpected_budget_or_thinking_evidence")
            if qwen_chat_only and usage.get("prompt_tokens", count) != count:
                raise CapabilityError("offline_prompt_count_drift")

        if qwen_chat_only:
            self.evidence["native_probe"] = "not_exposed_by_current_gateway"
            return

        rendered = await self.metadata(client, "/apply-template", {"messages": MESSAGES, **THINKING_OFF})
        prefix = rendered.get("prompt")
        if not isinstance(prefix, str) or len(prefix) > 16_384:
            raise CapabilityError("missing_rendered_prompt")
        prefix += PREFIX

        async def encode(text: str) -> list[int]:
            result = await self.metadata(client, "/tokenize", {"content": text, "add_special": True, "parse_special": True})
            tokens = result.get("tokens")
            if not isinstance(tokens, list) or not tokens or any(type(token) is not int or token < 0 for token in tokens):
                raise CapabilityError("invalid_tokenizer_response")
            return tokens

        prompt = await encode(prefix)
        token_ids = {}
        for key, suffix in LABELS.items():
            extended = await encode(prefix + suffix)
            if extended[:-1] != prompt:
                raise CapabilityError("candidate_not_one_token_at_gateway")
            token_ids[key] = extended[-1]
        if (prompt != self.proof["prefix_ids"] or token_ids != self.proof["candidate_token_ids"]
                or len(set(token_ids.values())) != len(LABELS)):
            raise CapabilityError("tokenizer_or_render_drift")
        self.evidence["candidate_token_ids"] = token_ids
        for post in (False, True):
            # The grammar admits only the three ASCII labels at the first sampled position.
            body = {"model": served, "prompt": prompt, "n_predict": 1, "n_cmpl": 1,
                    "return_tokens": True, "n_probs": 256, "post_sampling_probs": post, "reasoning_budget_tokens": 0,
                    "grammar": 'root ::= " A" | " B" | " C"', "temperature": 1, "top_k": 0, "top_p": 1,
                    "min_p": 0, "repeat_penalty": 1, "stream": False}
            response, entry = await self.infer(client, "B-post" if post else "B-pre", NATIVE, body, len(prompt), 1)
            if response is None:
                raise CapabilityError("dispatch_outcome_unconfirmed")
            entry.update(native_evidence(response, token_ids, post))
            self.save()
            if not response.is_success:
                break
            native = entry.get("usage") or {}
            if native.get("tokens_predicted", 0) > 1 or native.get("tokens_evaluated", 0) > MAX_PROMPT:
                raise CapabilityError("unexpected_native_budget_evidence")


async def main(proof_path: Path, report: Path):
    proof = json.loads(proof_path.read_bytes())
    run = ProbeRun(proof, report)
    try:
        settings = json.loads(Path(".local/inference.json").read_bytes())
        url = urlsplit(settings["base_url"])
        key = os.environ.get("MAGICAL_ENGINE_API_KEY")
        if (not key or settings["model"] != proof["model"] or settings["provider"] != "openai-compatible"
                or url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment
                or url.path.rstrip("/") != "/v1"
                or hashlib.sha256(url.hostname.encode()).hexdigest()[:16] != proof["endpoint_host_fingerprint"]):
            raise CapabilityError("credential_or_configuration_preflight_failed")
        async with httpx.AsyncClient(
            base_url=f"https://{url.netloc}", headers={"Authorization": f"Bearer {key}"},
            follow_redirects=False, trust_env=False, timeout=30,
        ) as client:
            await run.run(client)
        run.evidence["finished"] = True
    except CapabilityError as error:
        run.evidence["stop_reason"] = str(error)
    except Exception as error:
        run.evidence["stop_reason"] = type(error).__name__
    finally:
        run.save()
    print("Stage 1: dispatched", run.evidence["http_inference_requests"], "inference request(s).")
    print("Result:", run.evidence.get("stop_reason", "probe sequence ended"))


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--proof", type=Path, required=True)
    args.add_argument("--report", type=Path, required=True)
    options = args.parse_args()
    asyncio.run(main(options.proof, options.report))
