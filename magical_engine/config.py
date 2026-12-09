import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    provider: Literal["openrouter", "openai-compatible"]
    base_url: str = Field(min_length=1)
    model: str = Field(min_length=1)
    context_window: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    max_batch_micro_turns: int = Field(default=8, strict=True, gt=0)
    bytes_per_token: float = Field(default=3.0, strict=True, gt=0, allow_inf_nan=False)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    reasoning_field: Literal["reasoning_effort"] | None = None
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh"] | None = None
    reasoning_reserve: int = Field(default=0, ge=0)
    output_includes_reasoning: bool = True
    streaming: bool = False
    include_stream_usage: bool = False
    timeout_seconds: float = Field(default=90, gt=0, le=900)
    output_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    # Older OpenRouter profiles stored output_field but ignored it on the wire.
    openrouter_output_field: Literal["max_tokens", "max_completion_tokens"] = "max_completion_tokens"

    @field_validator("base_url")
    @classmethod
    def check_base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        parts = urlsplit(value)
        if (
            parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or "#" in value or "?" in value
            or any(character.isspace() for character in value)
        ):
            raise ValueError("URL phải dùng HTTP(S) và không chứa thông tin xác thực.")
        if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("Kết nối ngoài loopback phải dùng HTTPS.")
        _ = parts.port
        return value

    @field_validator("model")
    @classmethod
    def check_model(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Cần nhập Model ID.")
        return value.strip()

    @model_validator(mode="after")
    def check_profile(self):
        if self.reasoning_effort and self.provider == "openai-compatible" and not self.reasoning_field:
            raise ValueError("Cần khai báo trường reasoning mà server hỗ trợ.")
        if self.reserved_tokens >= self.context_window:
            raise ValueError("Phần dành cho output và reasoning phải nhỏ hơn context window.")
        return self

    @property
    def reserved_tokens(self) -> int:
        return self.max_output_tokens + self.reserved_reasoning_tokens

    @property
    def reserved_reasoning_tokens(self) -> int:
        return 0 if self.output_includes_reasoning else self.reasoning_reserve

    @property
    def endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return self.base_url + "/chat/completions"


class ConfigStore:
    def __init__(self, path: Path):
        self.path = path

    @staticmethod
    def secrets() -> tuple[str, ...]:
        return tuple(value for name in ("OPENROUTER_API_KEY", "MAGICAL_ENGINE_API_KEY")
                     if (value := os.environ.get(name)))

    @staticmethod
    def key(provider: str) -> str | None:
        name = "OPENROUTER_API_KEY" if provider == "openrouter" else "MAGICAL_ENGINE_API_KEY"
        return os.environ.get(name) or None

    def load(self) -> ProviderConfig | None:
        if not self.path.exists():
            return None
        config = ProviderConfig.model_validate_json(self.path.read_text(encoding="utf-8"))
        self.check_secrets(config)
        return config

    def check_secrets(self, config: ProviderConfig) -> None:
        fields = config.model_dump().values()
        if any(secret in value for secret in self.secrets()
               for value in fields if isinstance(value, str)):
            raise ValueError("Hãy giữ API key trong biến môi trường phía server.")

    def save(self, config: ProviderConfig) -> None:
        self.check_secrets(config)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = NamedTemporaryFile(dir=self.path.parent, delete=False)
        try:
            with temporary:
                temporary.write(json.dumps(
                    config.model_dump(), ensure_ascii=False, indent=2
                ).encode("utf-8"))
            os.replace(temporary.name, self.path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
