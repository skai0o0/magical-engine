import asyncio
import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .config import ProviderConfig
from .contracts import InferenceError


class OpenAICompatible:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    def payload(self, config: ProviderConfig, messages: list[dict]) -> dict:
        request = {
            "model": config.model,
            "messages": messages,
            config.output_field: config.max_output_tokens,
            "stream": config.streaming,
        }
        for field in ("temperature", "top_p"):
            if (value := getattr(config, field)) is not None:
                request[field] = value
        if config.streaming and config.include_stream_usage:
            request["stream_options"] = {"include_usage": True}
        if config.reasoning_field and config.reasoning_effort:
            request[config.reasoning_field] = config.reasoning_effort
        return request

    async def events(
        self, config: ProviderConfig, payload: dict, key: str | None, *, strict_completion: bool = False
    ) -> AsyncIterator[dict]:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            async with asyncio.timeout(config.timeout_seconds):
                async with self.client.stream(
                    "POST", config.endpoint, headers=headers, json=payload,
                    timeout=config.timeout_seconds, follow_redirects=False,
                ) as response:
                    if response.is_error or response.is_redirect:
                        request_id = response.headers.get("x-request-id")
                        if not request_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
                            request_id = None
                        if response.status_code in (400, 413, 422):
                            raw_error = (await response.aread()).decode("utf-8", "replace").lower()
                            if response.status_code == 413 or any(
                                signal in raw_error for signal in (
                                    "context_length_exceeded", "maximum context length",
                                    "context window", "context length", "prompt is too long",
                                    "too many tokens",
                                )
                            ):
                                raise InferenceError("Provider từ chối vì vượt giới hạn context.", code="http_rejection", status=response.status_code, request_id=request_id)
                        raise InferenceError(f"Provider trả lỗi HTTP {response.status_code}.", code="http_rejection", status=response.status_code, request_id=request_id)
                    if config.streaming:
                        async for event in self.stream_events(response, strict_completion=strict_completion):
                            yield event
                    else:
                        await response.aread()
                        event = self.parse_event(response.json(), streaming=False, strict_completion=strict_completion)
                        if strict_completion and event.get("finish_reason") != "stop":
                            raise InferenceError("Provider chưa xác nhận kết thúc batch bằng finish_reason=stop.")
                        yield event
        except (TimeoutError, httpx.TimeoutException):
            raise InferenceError("Inference quá thời gian chờ.", code="timeout") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise InferenceError("Kết nối inference gặp lỗi hoặc bị gián đoạn.", code="transport_failure") from None
        except (TypeError, ValueError):
            raise InferenceError("Provider trả dữ liệu inference không hợp lệ.") from None

    async def stream_events(
        self, response: httpx.Response, *, strict_completion: bool = False,
    ) -> AsyncIterator[dict]:
        if "text/event-stream" not in response.headers.get("content-type", "").lower():
            raise InferenceError("Provider không trả stream SSE.")
        data: list[str] = []
        finished = False
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
            elif not line and data:
                packet = "\n".join(data)
                data.clear()
                if packet == "[DONE]":
                    if strict_completion and not finished:
                        raise InferenceError("Stream kết thúc với [DONE] nhưng thiếu finish_reason=stop.")
                    return
                event = self.parse_event(json.loads(packet), streaming=True, strict_completion=strict_completion)
                if strict_completion and finished and ("text" in event or "finish_reason" in event):
                    raise InferenceError("Provider gửi thêm nội dung sau khi batch đã kết thúc.")
                finished = finished or bool(event.get("finish_reason"))
                yield event
        if data:
            packet = "\n".join(data)
            if packet == "[DONE]":
                if strict_completion and not finished:
                    raise InferenceError("Stream kết thúc với [DONE] nhưng thiếu finish_reason=stop.")
                return
            event = self.parse_event(json.loads(packet), streaming=True, strict_completion=strict_completion)
            finished = finished or bool(event.get("finish_reason"))
            yield event
        if strict_completion:
            raise InferenceError("Stream bị ngắt trước khi provider gửi [DONE].")
        if not finished:
            raise InferenceError("Stream bị ngắt trước khi provider hoàn thành câu trả lời.")

    @staticmethod
    def parse_event(raw: Any, *, streaming: bool, strict_completion: bool = False) -> dict:
        if not isinstance(raw, dict):
            raise InferenceError("Provider trả dữ liệu inference không hợp lệ.")
        if raw.get("error"):
            raise InferenceError("Provider báo lỗi trong phản hồi inference.")
        if strict_completion and raw.get("refusal"):
            raise InferenceError("Provider từ chối tạo batch.")
        choices = raw.get("choices")
        if not isinstance(choices, list) or (not streaming and not choices):
            raise InferenceError("Provider không trả câu trả lời hợp lệ.")
        event = {}
        for field in ("id", "model"):
            if isinstance(raw.get(field), str):
                event[field] = raw[field]
        usage = raw.get("usage")
        if isinstance(usage, dict):
            counts = {field: usage[field] for field in (
                "prompt_tokens", "completion_tokens", "total_tokens"
            ) if type(usage.get(field)) is int and usage[field] >= 0}
            details = usage.get("completion_tokens_details")
            reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
            if type(reasoning) is not int or reasoning < 0:
                reasoning = usage.get("reasoning_tokens")
            if type(reasoning) is int and reasoning >= 0:
                counts["reasoning_tokens"] = reasoning
            if counts:
                event["usage"] = counts
        if not choices:
            return event
        choice = choices[0]
        if not isinstance(choice, dict):
            raise InferenceError("Provider trả lựa chọn không hợp lệ.")
        reason = choice.get("finish_reason")
        message = choice.get("delta" if streaming else "message")
        if strict_completion:
            if len(choices) != 1 or choice.get("index", 0) != 0:
                raise InferenceError("Batch yêu cầu đúng một lựa chọn từ provider.")
            if choice.get("refusal") or (isinstance(message, dict) and message.get("refusal")):
                raise InferenceError("Provider từ chối tạo batch.")
            if isinstance(message, dict) and (message.get("tool_calls") or message.get("function_call")):
                raise InferenceError("Provider trả tool call thay cho batch.")
            if reason == "length":
                raise InferenceError("Provider đã chạm giới hạn output, batch bị cắt.")
            if reason == "content_filter":
                raise InferenceError("Provider dừng batch do bộ lọc nội dung.")
            if reason is not None and reason != "stop":
                raise InferenceError("Provider trả trạng thái kết thúc batch không được hỗ trợ.")
        if isinstance(reason, str):
            if reason in ("error", "content_filter", "tool_calls", "function_call"):
                raise InferenceError("Provider dừng lượt mà không hoàn thành lời nhập vai.")
            event["finish_reason"] = reason
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            event["text"] = message["content"]
        return event


class OpenRouter(OpenAICompatible):
    def payload(self, config: ProviderConfig, messages: list[dict]) -> dict:
        request = super().payload(config, messages)
        request.pop("reasoning_effort", None)
        request.pop(config.output_field)
        request[config.openrouter_output_field] = config.max_output_tokens
        request["provider"] = {"allow_fallbacks": False, "require_parameters": True}
        if config.reasoning_effort:
            request["reasoning"] = {"effort": config.reasoning_effort, "exclude": True}
        return request
