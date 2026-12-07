from collections.abc import AsyncIterator
from typing import Protocol

from .config import ProviderConfig


class InferenceError(Exception):
    """A safe inference error for the local client."""


class InferenceProvider(Protocol):
    def payload(self, config: ProviderConfig, messages: list[dict]) -> dict: ...

    def events(
        self, config: ProviderConfig, payload: dict, key: str | None, *, strict_completion: bool = False
    ) -> AsyncIterator[dict]: ...
