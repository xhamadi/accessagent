"""LLM layer: client (cache, budget, retries, validation), schema helper, providers, factory."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import BaseModel, SecretStr

from accessagent.config import Settings
from accessagent.llm.base import (
    ImageInput,
    LLMBudgetExceededError,
    LLMConfigError,
    LLMQuotaExhaustedError,
    LLMRateLimitError,
    LLMRequest,
    LLMResponseError,
    LLMTransientError,
    json_schema,
)
from accessagent.llm.cache import ResponseCache, cache_key
from accessagent.llm.client import LLMClient
from accessagent.llm.factory import create_client, create_provider
from fakes import FakeProvider


class Answer(BaseModel):
    value: int


class Inner(BaseModel):
    name: str


class Outer(BaseModel):
    items: list[Inner]


REQUEST = LLMRequest(prompt="give me a number", schema=Answer)


class Sleeps:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def make_client(provider: FakeProvider, tmp_path: Path | None = None, **kwargs) -> LLMClient:
    cache = ResponseCache(tmp_path / "cache", ttl_seconds=3600) if tmp_path else None
    kwargs.setdefault("max_calls", 10)
    return LLMClient(provider, cache=cache, sleep=Sleeps(), **kwargs)


async def test_returns_validated_model() -> None:
    client = make_client(FakeProvider(answers=['{"value": 7}']))
    assert await client.generate_json(REQUEST) == Answer(value=7)
    assert client.calls == 1


async def test_strips_markdown_code_fence() -> None:
    client = make_client(FakeProvider(answers=['```json\n{"value": 3}\n```']))
    assert (await client.generate_json(REQUEST)).value == 3


async def test_cache_avoids_second_call(tmp_path: Path) -> None:
    provider = FakeProvider(answers=['{"value": 1}'])
    first = make_client(provider, tmp_path)
    await first.generate_json(REQUEST)
    second = make_client(provider, tmp_path)  # a new scan, same cache directory
    assert (await second.generate_json(REQUEST)).value == 1
    assert second.calls == 0
    assert second.cache_hits == 1
    assert len(provider.requests) == 1


async def test_cache_key_depends_on_images_and_model() -> None:
    with_image = LLMRequest(prompt="x", schema=Answer, kind="vision", images=(ImageInput(b"\x01"),))
    other_image = LLMRequest(
        prompt="x", schema=Answer, kind="vision", images=(ImageInput(b"\x02"),)
    )
    assert cache_key("p", "m", with_image) != cache_key("p", "m", other_image)
    assert cache_key("p", "m", with_image) != cache_key("p", "m2", with_image)


def test_expired_cache_entry_is_ignored(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path, ttl_seconds=-1)
    cache.put("ab" * 32, '{"value": 1}')
    assert cache.get("ab" * 32) is None


async def test_budget_limit_raises_and_is_reported() -> None:
    client = make_client(FakeProvider(answers=['{"value": 1}'] * 3), max_calls=2)
    await client.generate_json(LLMRequest(prompt="a", schema=Answer))
    await client.generate_json(LLMRequest(prompt="b", schema=Answer))
    with pytest.raises(LLMBudgetExceededError):
        await client.generate_json(LLMRequest(prompt="c", schema=Answer))
    usage = client.usage()
    assert usage.calls == 2
    assert usage.budget_exhausted


async def test_retries_rate_limit_with_backoff() -> None:
    provider = FakeProvider(
        answers=[LLMRateLimitError("429"), LLMRateLimitError("429", retry_after=5), '{"value": 2}']
    )
    client = make_client(provider)
    assert (await client.generate_json(REQUEST)).value == 2
    delays = client._sleep.delays  # type: ignore[attr-defined]
    assert len(delays) == 2
    assert delays[0] >= 8  # rate-limit base delay
    assert 5 <= delays[1] <= 6  # server's retry_after wins
    assert client.calls == 1  # rejected (429) attempts use no quota, so no budget either


async def test_gives_up_after_max_retries() -> None:
    provider = FakeProvider(answers=[LLMTransientError("503")] * 5)
    client = make_client(provider, max_retries=2)
    with pytest.raises(LLMTransientError):
        await client.generate_json(REQUEST)
    assert client.calls == 3
    assert client.errors == 1


async def test_slow_failures_are_not_retried() -> None:
    """A 504 after a long wait is not retried: that would multiply the wait (seen: 232 s)."""

    class SlowFailing(FakeProvider):
        async def generate(self, request: LLMRequest) -> str:
            self.requests.append(request)
            await asyncio.sleep(0.2)
            raise LLMTransientError("504")

    provider = SlowFailing()
    client = make_client(provider, max_retries=3, retry_window_seconds=0.1)
    with pytest.raises(LLMTransientError):
        await client.generate_json(REQUEST)
    assert len(provider.requests) == 1
    fast = FakeProvider(answers=[LLMTransientError("503"), '{"value": 3}'])
    client = make_client(fast, max_retries=3, retry_window_seconds=0.1)
    assert (await client.generate_json(REQUEST)).value == 3  # quick failures are retried


async def test_invalid_json_is_retried_once_with_repair_hint() -> None:
    provider = FakeProvider(answers=["not json", '{"value": 4}'])
    client = make_client(provider)
    assert (await client.generate_json(REQUEST)).value == 4
    assert "not valid JSON" in provider.requests[1].prompt


async def test_invalid_json_twice_raises_response_error() -> None:
    client = make_client(FakeProvider(answers=['{"value": "x"}', "{}"]))
    with pytest.raises(LLMResponseError):
        await client.generate_json(REQUEST)


def test_json_schema_inlines_refs() -> None:
    schema = json_schema(Outer)
    text = json.dumps(schema)
    assert "$ref" not in text
    assert "$defs" not in schema
    assert schema["properties"]["items"]["items"]["properties"]["name"]["type"] == "string"


# --- providers and factory -------------------------------------------------------------------


def settings(**update) -> Settings:
    return Settings().model_copy(update=update)


def test_factory_requires_gemini_key() -> None:
    with pytest.raises(LLMConfigError, match="GEMINI_API_KEY"):
        create_provider(settings(llm_provider="gemini", gemini_api_key=None))


def test_factory_builds_gemini_without_network() -> None:
    fake_key = SecretStr("test-" + "x" * 10)  # built at runtime, not a real key
    provider = create_provider(
        settings(
            gemini_api_key=fake_key,
            gemini_text_model="text-model",
            gemini_vision_model=None,
        )
    )
    assert provider.name == "gemini"
    assert provider.model_for("vision") == "text-model"  # falls back to the text model


def test_missing_model_name_is_a_config_error() -> None:
    provider = create_provider(settings(llm_provider="ollama", ollama_vision_model=None))
    with pytest.raises(LLMConfigError, match="OLLAMA_VISION_MODEL"):
        provider.model_for("vision")


def test_groq_requires_key() -> None:
    with pytest.raises(LLMConfigError, match="GROQ_API_KEY"):
        create_provider(settings(llm_provider="groq", groq_api_key=None))


def test_create_client_uses_budget_from_settings(tmp_path: Path) -> None:
    client = create_client(
        settings(llm_max_calls_per_scan=7, llm_cache_dir=tmp_path, llm_cache_enabled=True),
        FakeProvider(),
    )
    assert client.max_calls == 7
    assert client.cache is not None


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (429, LLMRateLimitError),
        (503, LLMTransientError),
        (403, LLMConfigError),
        (404, LLMConfigError),
    ],
)
def test_gemini_error_mapping(code: int, expected: type[Exception]) -> None:
    from accessagent.llm.gemini import _map_api_error

    class FakeApiError(Exception):
        def __init__(self) -> None:
            super().__init__("Quota exceeded. Please retry in 12.5s.")
            self.code = code
            self.status = "X"

    error = _map_api_error(FakeApiError())
    assert isinstance(error, expected)
    if code == 429:
        assert error.retry_after == pytest.approx(12.5)  # type: ignore[attr-defined]


def test_gemini_daily_quota_is_not_a_rate_limit() -> None:
    from accessagent.llm.gemini import _map_api_error

    class FakeApiError(Exception):
        code = 429
        status = "RESOURCE_EXHAUSTED"

    message = "quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier. Retry in 20s."
    assert isinstance(_map_api_error(FakeApiError(message)), LLMQuotaExhaustedError)


async def test_rate_limit_waits_have_their_own_retry_count() -> None:
    provider = FakeProvider(answers=[LLMRateLimitError("429", retry_after=1)] * 4)
    client = make_client(provider, max_retries=0, rate_limit_retries=3)
    with pytest.raises(LLMRateLimitError):
        await client.generate_json(REQUEST)
    assert len(client._sleep.delays) == 3  # type: ignore[attr-defined]
    usage = client.usage()
    assert usage.calls == 0
    assert usage.backoff_seconds >= 3


async def test_ollama_provider_posts_schema_and_images(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from accessagent.llm.ollama import OllamaProvider

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"value": 9}'}})

    real_client = httpx.AsyncClient

    def fake_client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake_client)
    provider = OllamaProvider("http://localhost:11434", "t", "v", 5)
    request = LLMRequest(prompt="p", schema=Answer, kind="vision", images=(ImageInput(b"img"),))
    assert await provider.generate(request) == '{"value": 9}'
    assert seen["model"] == "v"
    assert seen["format"]["properties"]["value"]["type"] == "integer"
    assert seen["messages"][-1]["images"] == ["aW1n"]


async def test_gemini_falls_back_when_vision_model_is_overloaded() -> None:
    from accessagent.llm.gemini import GeminiProvider

    provider = GeminiProvider("k", "text-m", "vision-m", 5, fallback_vision_model="backup-m")
    used: list[str] = []

    class Response:
        text = '{"value": 1}'
        candidates = ()

    async def fake_call(model: str, contents: list, config: object) -> Response:
        used.append(model)
        if model == "vision-m":
            raise LLMTransientError("503")
        return Response()

    provider._call = fake_call  # type: ignore[method-assign]
    vision = LLMRequest(prompt="p", schema=REQUEST.schema, kind="vision")
    assert await provider.generate(vision) == '{"value": 1}'
    assert used == ["vision-m", "backup-m"]
    assert provider.fallback_calls == 1
    text = LLMRequest(prompt="p", schema=REQUEST.schema, kind="text")
    used.clear()
    provider._models["text"] = "vision-m"
    with pytest.raises(LLMTransientError):
        await provider.generate(text)  # text requests have no fallback
