"""Build the configured provider and client from settings."""

from __future__ import annotations

from accessagent.config import Settings
from accessagent.llm.base import LLMConfigError, LLMProvider
from accessagent.llm.cache import ResponseCache
from accessagent.llm.client import LLMClient


def create_provider(settings: Settings) -> LLMProvider:
    """Instantiate the provider named by ``LLM_PROVIDER``. Raises :class:`LLMConfigError`."""
    timeout = settings.llm_timeout_seconds
    if settings.llm_provider == "gemini":
        from accessagent.llm.gemini import GeminiProvider

        key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else None
        return GeminiProvider(
            key,
            settings.gemini_text_model,
            settings.gemini_vision_model,
            timeout,
            fallback_vision_model=settings.gemini_fallback_vision_model,
        )
    if settings.llm_provider == "groq":
        from accessagent.llm.groq import GroqProvider

        key = settings.groq_api_key.get_secret_value() if settings.groq_api_key else None
        return GroqProvider(key, settings.groq_text_model, settings.groq_vision_model, timeout)
    if settings.llm_provider == "ollama":
        from accessagent.llm.ollama import OllamaProvider

        return OllamaProvider(
            settings.ollama_base_url,
            settings.ollama_text_model,
            settings.ollama_vision_model,
            timeout,
        )
    raise LLMConfigError(f"unknown LLM_PROVIDER {settings.llm_provider!r}")


def create_client(settings: Settings, provider: LLMProvider | None = None) -> LLMClient:
    """A fresh client (own call budget) for one scan."""
    cache = (
        ResponseCache(settings.llm_cache_dir, settings.llm_cache_ttl_days * 86400)
        if settings.llm_cache_enabled
        else None
    )
    return LLMClient(
        provider or create_provider(settings),
        max_calls=settings.llm_max_calls_per_scan,
        max_retries=settings.llm_max_retries,
        rate_limit_retries=settings.llm_rate_limit_retries,
        concurrency=settings.llm_concurrency,
        retry_window_seconds=settings.llm_timeout_seconds * 0.75,
        cache=cache,
    )
