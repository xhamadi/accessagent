"""Provider-independent LLM interface and errors.

Agents never talk to a vendor SDK directly: they use :class:`accessagent.llm.client.LLMClient`,
which wraps one :class:`LLMProvider` with caching, a call budget, retries and validation.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel

ModelKind = Literal["text", "vision"]


@dataclass(frozen=True)
class ImageInput:
    """An image passed to a vision model, e.g. a JPEG crop of one element."""

    data: bytes
    mime_type: str = "image/jpeg"

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True)
class LLMRequest:
    """One structured-output request."""

    prompt: str
    schema: type[BaseModel]
    kind: ModelKind = "text"
    system: str | None = None
    images: tuple[ImageInput, ...] = ()
    temperature: float = 0.0
    max_output_tokens: int = 8192


class LLMProvider(Protocol):
    """A backend that turns a request into raw JSON text matching ``request.schema``."""

    name: str

    def model_for(self, kind: ModelKind) -> str:
        """Configured model name for ``kind`` (raises :class:`LLMConfigError` if unset)."""
        ...

    async def generate(self, request: LLMRequest) -> str:
        """Return the model's raw text output (expected to be JSON)."""
        ...


class LLMError(Exception):
    """Base class for LLM failures."""


class LLMConfigError(LLMError):
    """Missing key, model name or optional dependency. Not retried."""


class LLMBudgetExceededError(LLMError):
    """The per-scan LLM call limit was reached."""


class LLMRateLimitError(LLMError):
    """Short-term rate limit (e.g. requests per minute). Retried after the advised delay."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LLMQuotaExhaustedError(LLMError):
    """The provider's daily (or other long-term) quota is used up. Not retried: waiting minutes
    does not help, so the LLM is switched off for the rest of the scan."""


class LLMTransientError(LLMError):
    """Temporary failure (timeout, 5xx, connection). Retried with backoff."""


class LLMResponseError(LLMError):
    """The model answered, but not with valid JSON for the requested schema."""


def json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema of ``model`` with all ``$ref``s inlined (no ``$defs``).

    Provider structured-output features support different subsets of JSON Schema; a flat,
    reference-free schema is the most portable.
    """
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                return resolve(defs[ref.split("/")[-1]])
            return {k: resolve(v) for k, v in node.items()}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)
