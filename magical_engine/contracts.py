from collections.abc import AsyncIterator
from typing import Protocol

from .config import ProviderConfig


class InferenceError(Exception):
    """A safe inference error for the local client."""

    def __init__(self, message: str, *, code: str = "provider_response_invalid",
                 status: int | None = None, request_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.request_id = request_id


class InferenceProvider(Protocol):
    def payload(self, config: ProviderConfig, messages: list[dict]) -> dict: ...

    def events(
        self, config: ProviderConfig, payload: dict, key: str | None, *, strict_completion: bool = False
    ) -> AsyncIterator[dict]: ...
