"""Google Gemini provider (default; works on the free tier)."""

from __future__ import annotations

import logging
import re

import httpx

from accessagent.llm.base import (
    LLMConfigError,
    LLMError,
    LLMRateLimitError,
    LLMRequest,
    LLMTransientError,
    ModelKind,
    json_schema,
)

logger = logging.getLogger(__name__)

_RETRY_DELAY = re.compile(r"retry(?:Delay| in)[\"':\s]*([\d.]+)s", re.IGNORECASE)


class GeminiProvider:
    name = "gemini"

    def __init__(
        self,
        api_key: str | None,
        text_model: str | None,
        vision_model: str | None,
        timeout_seconds: float,
    ) -> None:
        if not api_key:
            raise LLMConfigError("GEMINI_API_KEY is not set in .env")
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=int(timeout_seconds * 1000)),
        )
        self._models = {"text": text_model, "vision": vision_model or text_model}

    def model_for(self, kind: ModelKind) -> str:
        model = self._models[kind]
        if not model:
            var = "GEMINI_TEXT_MODEL" if kind == "text" else "GEMINI_VISION_MODEL"
            raise LLMConfigError(f"{var} is not set in .env")
        return model

    async def generate(self, request: LLMRequest) -> str:
        from google.genai import errors

        types = self._types
        parts: list = [types.Part.from_text(text=request.prompt)]
        for index, image in enumerate(request.images, start=1):
            parts.append(types.Part.from_text(text=f"[image {index}]"))
            parts.append(types.Part.from_bytes(data=image.data, mime_type=image.mime_type))
        config = types.GenerateContentConfig(
            system_instruction=request.system,
            temperature=request.temperature,
            max_output_tokens=request.max_output_tokens,
            response_mime_type="application/json",
            response_json_schema=json_schema(request.schema),
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=self.model_for(request.kind),
                contents=[types.Content(role="user", parts=parts)],
                config=config,
            )
        except errors.APIError as exc:
            raise _map_api_error(exc) from exc
        except (httpx.TimeoutException, httpx.TransportError, TimeoutError) as exc:
            raise LLMTransientError(f"Gemini request failed: {type(exc).__name__}") from exc
        text = response.text
        finish = response.candidates[0].finish_reason if response.candidates else None
        if finish is not None and getattr(finish, "name", str(finish)) == "MAX_TOKENS":
            logger.warning("Gemini stopped at max_output_tokens; the JSON is probably cut off")
        if not text:
            raise LLMTransientError("Gemini returned an empty response")
        return text


def _map_api_error(exc: Exception) -> LLMError:
    code = getattr(exc, "code", None)
    status = getattr(exc, "status", None)
    label = f"Gemini API error {code} {status or ''}".strip()
    if code == 429:
        match = _RETRY_DELAY.search(str(exc))
        return LLMRateLimitError(label, retry_after=float(match.group(1)) if match else None)
    if code in (500, 502, 503, 504):
        return LLMTransientError(label)
    if code in (401, 403):
        return LLMConfigError(f"{label}: check GEMINI_API_KEY")
    if code == 404:
        return LLMConfigError(f"{label}: check the model names in .env")
    return LLMError(label)
