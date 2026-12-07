"""Independent local configuration and exact-count runtime binding."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .config import ConfigStore, ProviderConfig
from .decision import DecisionRequestError


Count = Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class DecisionLimits(StrictModel):
    max_dispatches: Count
    total_prompt_tokens: Count
    total_completion_tokens: Count


class DecisionPolicy(DecisionLimits):
    per_input_prompt_tokens: Count
    per_input_completion_tokens: Count


class DecisionProfileFields(StrictModel):
    enabled: bool = False
    provider: Literal["openai-compatible"] = "openai-compatible"
    base_url: str = Field(max_length=2048)
    model: str = Field(min_length=1, max_length=256)
    context_window: Count = 16384
    max_output_tokens: Count = 128
    temperature: float = Field(default=0, ge=0, le=2)
    thinking: Literal["off"] = "off"
    structured_output: Literal["json_schema"] = "json_schema"
    timeout_ms: int = Field(default=30000, strict=True, ge=1, le=30000)
    credential_mode: Literal["decision_env", "none"] = "decision_env"
    budget_policy: DecisionPolicy

    @field_validator("base_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        url = ProviderConfig.check_base_url(value).removesuffix("/chat/completions")
        return ProviderConfig.check_base_url(url)

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        return ProviderConfig.check_model(value)

    @model_validator(mode="after")
    def validate_budget(self):
        if self.max_output_tokens >= self.context_window or self.max_output_tokens > self.budget_policy.per_input_completion_tokens:
            raise ValueError("Trần output phải nằm trong context window và quota mỗi lượt.")
        return self


class DecisionProfile(DecisionProfileFields):
    schema_version: Literal[1] = 1
    revision: str


class DecisionProfileEdit(DecisionProfileFields):
    expected_revision: str | None


class RuntimeBinding(StrictModel):
    """Operator-pinned capability, never editable through the browser."""

    base_url: str
    model: str
    runtime_fingerprint: Digest
    response_fingerprint: str = Field(min_length=1)
    counter_executable: Path
    counter_sha256: Digest
    vocabulary_gguf: Path
    vocabulary_sha256: Digest
    template_sha256: Digest
    gateway_mode: Literal["llama_cpp_qwen_chat"]
    context_window: Count
    max_total_output_tokens: Count


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_bytes(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def reject_secrets(value: dict) -> None:
    secrets = (*ConfigStore.secrets(), os.getenv("MAGICAL_ENGINE_DECISION_API_KEY") or "")
    serialized = json_bytes(value)
    if any(secret and (secret.encode() in serialized
                       or json.dumps(secret, ensure_ascii=False)[1:-1].encode() in serialized)
           for secret in secrets):
        raise DecisionRequestError("Dữ liệu Decision chứa credential.")


class DecisionProfileStore:
    filename = "decision-inference.json"
    profile_type = DecisionProfile

    def __init__(self, directory: Path):
        self.path = directory / self.filename

    def load(self) -> DecisionProfile | None:
        try:
            profile = self.profile_type.model_validate_json(self.path.read_bytes())
        except FileNotFoundError:
            return None
        except ValidationError:
            raise DecisionRequestError("Decision profile cục bộ không hợp lệ.", 409, "profile_invalid") from None
        reject_secrets(profile.model_dump())
        return profile

    def save(self, edit: DecisionProfileEdit) -> DecisionProfile:
        current = self.load()
        if edit.expected_revision != (current.revision if current else None):
            raise DecisionRequestError("Decision profile đã thay đổi.", 409, "profile_revision_conflict")
        profile = self.profile_type(**edit.model_dump(exclude={"expected_revision"}), revision=str(uuid4()))
        reject_secrets(profile.model_dump())
        temporary = NamedTemporaryFile(dir=self.path.parent, delete=False)
        try:
            with temporary:
                temporary.write(json_bytes(profile.model_dump()))
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary.name, self.path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
        return profile


def decision_key(profile: DecisionProfile) -> str | None:
    if profile.credential_mode == "decision_env":
        return os.getenv("MAGICAL_ENGINE_DECISION_API_KEY") or None
    return None


def endpoint_is_bound(profile: DecisionProfile) -> bool:
    try:
        return DecisionProfileFields.validate_url(os.getenv("MAGICAL_ENGINE_DECISION_ALLOWED_BASE_URL", "")) == profile.base_url
    except ValueError:
        return False


class LocalExactCounter:
    def __init__(self, directory: Path):
        self.path = directory / "decision-runtime-binding.json"

    def binding(self, profile: DecisionProfile) -> RuntimeBinding:
        try:
            binding = RuntimeBinding.model_validate_json(self.path.read_bytes())
        except (OSError, ValidationError):
            raise DecisionRequestError("Thiếu runtime binding đã xác minh.", 409, "capability_unverified") from None
        if (binding.base_url != profile.base_url or binding.model != profile.model
                or profile.context_window > binding.context_window
                or profile.max_output_tokens > binding.max_total_output_tokens):
            raise DecisionRequestError("Runtime binding không khớp profile.", 409, "capability_unverified")
        return binding

    async def count(self, binding: RuntimeBinding, body: dict) -> int:
        try:
            async with asyncio.timeout(10):
                return await self._count(binding, body)
        except (OSError, TimeoutError, ValueError, KeyError, TypeError):
            raise DecisionRequestError("Không xác minh được số prompt token.", 409, "token_count_unavailable") from None

    async def _count(self, binding: RuntimeBinding, body: dict) -> int:
        for path, expected in ((binding.counter_executable, binding.counter_sha256),
                               (binding.vocabulary_gguf, binding.vocabulary_sha256)):
            if not path.is_absolute() or not path.is_file() or path.stat().st_size > 128 * 1024 * 1024:
                raise ValueError("counter artifact unavailable")
            data = await asyncio.to_thread(path.read_bytes)
            if digest(data) != expected:
                raise ValueError("counter artifact changed")
        process = await asyncio.create_subprocess_exec(
            str(binding.counter_executable), str(binding.vocabulary_gguf),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={key: value for key, value in os.environ.items() if key in (
                "PATH", "SystemRoot", "SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH", "TEMP", "TMP")},
        )
        try:
            output, _ = await process.communicate(json_bytes(body) + b"\n")
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
        if process.returncode != 0:
            raise ValueError("counter failed")
        counted = json.loads(output)
        if digest(counted["template"].encode()) != binding.template_sha256:
            raise ValueError("counter template changed")
        if type(counted["tokens"]) is not int or counted["tokens"] <= 0:
            raise ValueError("invalid count")
        return counted["tokens"]
