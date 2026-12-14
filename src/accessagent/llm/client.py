"""LLMClient: caching, per-scan call budget, retries with backoff and Pydantic validation."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from accessagent.llm.base import (
    LLMBudgetExceededError,
    LLMError,
    LLMProvider,
    LLMRateLimitError,
    LLMRequest,
    LLMResponseError,
    LLMTransientError,
)
from accessagent.llm.cache import ResponseCache, cache_key
from accessagent.models import LLMUsage

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

RATE_LIMIT_BASE_DELAY = 8.0
TRANSIENT_BASE_DELAY = 2.0
MAX_DELAY = 60.0


def _strip_code_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


class LLMClient:
    """One instance per scan. Not safe for concurrent use from multiple scans."""

    def __init__(
        self,
        provider: LLMProvider,
        *,
        max_calls: int,
        max_retries: int = 3,
        cache: ResponseCache | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.provider = provider
        self.max_calls = max_calls
        self.max_retries = max_retries
        self.cache = cache
        self._sleep = sleep
        self.calls = 0
        self.cache_hits = 0
        self.errors = 0
        self.budget_exhausted = False

    @property
    def remaining_calls(self) -> int:
        return max(0, self.max_calls - self.calls)

    def usage(self) -> LLMUsage:
        try:
            vision_model: str | None = self.provider.model_for("vision")
        except LLMError:
            vision_model = None
        return LLMUsage(
            provider=self.provider.name,
            vision_model=vision_model,
            calls=self.calls,
            cache_hits=self.cache_hits,
            max_calls=self.max_calls,
            budget_exhausted=self.budget_exhausted,
            errors=self.errors,
        )

    async def generate_json(self, request: LLMRequest, schema: type[T] | None = None) -> T:
        """Return a validated ``schema`` instance (defaults to ``request.schema``)."""
        model_cls: type[T] = schema or request.schema  # type: ignore[assignment]
        model = self.provider.model_for(request.kind)
        key = cache_key(self.provider.name, model, request)

        if self.cache is not None:
            cached = self.cache.get(key)
            if cached is not None:
                try:
                    result = model_cls.model_validate_json(_strip_code_fence(cached))
                except ValidationError:
                    logger.debug("Ignoring invalid cache entry %s", key[:12])
                else:
                    self.cache_hits += 1
                    return result

        try:
            text, result = await self._call_with_retries(request, model_cls)
        except Exception:
            self.errors += 1
            raise
        if self.cache is not None:
            self.cache.put(key, text)
        return result

    async def _call_with_retries(self, request: LLMRequest, model_cls: type[T]) -> tuple[str, T]:
        attempt = 0
        invalid_retry_used = False
        current = request
        while True:
            self._charge()
            try:
                text = await self.provider.generate(current)
                return text, model_cls.model_validate_json(_strip_code_fence(text))
            except ValidationError as exc:
                first = exc.errors()[0] if exc.error_count() else {}
                where = ".".join(str(part) for part in first.get("loc", ())) or "-"
                logger.info(
                    "Invalid model output for %s: %s at %s",
                    model_cls.__name__,
                    first.get("type", "?"),
                    where,
                )
                if invalid_retry_used:
                    raise LLMResponseError(
                        f"model output did not match {model_cls.__name__}: "
                        f"{exc.error_count()} validation errors"
                    ) from exc
                invalid_retry_used = True
                current = _with_repair_hint(request)
                logger.info("Retrying once with a repair hint")
            except (LLMRateLimitError, LLMTransientError) as exc:
                if attempt >= self.max_retries:
                    raise
                delay = self._backoff(attempt, exc)
                attempt += 1
                logger.info(
                    "%s from %s, retry %d/%d in %.0fs",
                    type(exc).__name__,
                    self.provider.name,
                    attempt,
                    self.max_retries,
                    delay,
                )
                await self._sleep(delay)

    def _charge(self) -> None:
        if self.calls >= self.max_calls:
            self.budget_exhausted = True
            raise LLMBudgetExceededError(f"LLM call limit of {self.max_calls} per scan reached")
        self.calls += 1

    @staticmethod
    def _backoff(attempt: int, exc: Exception) -> float:
        if isinstance(exc, LLMRateLimitError):
            if exc.retry_after:
                return min(MAX_DELAY, exc.retry_after + random.uniform(0, 1))  # noqa: S311
            base = RATE_LIMIT_BASE_DELAY
        else:
            base = TRANSIENT_BASE_DELAY
        return min(MAX_DELAY, base * (2**attempt)) + random.uniform(0, 1)  # noqa: S311


def _with_repair_hint(request: LLMRequest) -> LLMRequest:
    hint = (
        "\n\nYour previous answer was not valid JSON for the required schema. "
        "Answer again with JSON only, exactly matching the schema."
    )
    return LLMRequest(
        prompt=request.prompt + hint,
        schema=request.schema,
        kind=request.kind,
        system=request.system,
        images=request.images,
        temperature=request.temperature,
        max_output_tokens=request.max_output_tokens,
    )
