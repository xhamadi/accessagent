"""Groq provider (OpenAI-compatible chat API). Requires the optional ``groq`` extra."""

from __future__ import annotations

import base64
import json

from accessagent.llm.base import (
    LLMConfigError,
    LLMError,
    LLMRateLimitError,
    LLMRequest,
    LLMTransientError,
    ModelKind,
    json_schema,
)


class GroqProvider:
    name = "groq"

    def __init__(
        self,
        api_key: str | None,
        text_model: str | None,
        vision_model: str | None,
        timeout_seconds: float,
    ) -> None:
        if not api_key:
            raise LLMConfigError("GROQ_API_KEY is not set in .env")
        try:
            import groq
        except ImportError as exc:
            raise LLMConfigError('Groq support needs: pip install -e ".[groq]"') from exc
        self._groq = groq
        self._client = groq.AsyncGroq(api_key=api_key, timeout=timeout_seconds, max_retries=0)
        self._models = {"text": text_model, "vision": vision_model}

    def model_for(self, kind: ModelKind) -> str:
        model = self._models[kind]
        if not model:
            var = "GROQ_TEXT_MODEL" if kind == "text" else "GROQ_VISION_MODEL"
            raise LLMConfigError(f"{var} is not set in .env")
        return model

    async def generate(self, request: LLMRequest) -> str:
        groq = self._groq
        schema = json.dumps(json_schema(request.schema))
        text = (
            f"{request.prompt}\n\nRespond with a JSON object matching this JSON schema:\n{schema}"
        )
        content: list[dict] = [{"type": "text", "text": text}]
        for image in request.images:
            url = f"data:{image.mime_type};base64,{base64.b64encode(image.data).decode('ascii')}"
            content.append({"type": "image_url", "image_url": {"url": url}})
        messages: list[dict] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": content if request.images else text})
        try:
            response = await self._client.chat.completions.create(
                model=self.model_for(request.kind),
                messages=messages,  # type: ignore[arg-type]
                temperature=request.temperature,
                max_completion_tokens=request.max_output_tokens,
                response_format={"type": "json_object"},
            )
        except groq.RateLimitError as exc:
            raise LLMRateLimitError("Groq rate limit") from exc
        except (groq.APITimeoutError, groq.APIConnectionError, groq.InternalServerError) as exc:
            raise LLMTransientError(f"Groq request failed: {type(exc).__name__}") from exc
        except (groq.AuthenticationError, groq.PermissionDeniedError) as exc:
            raise LLMConfigError("Groq rejected the API key: check GROQ_API_KEY") from exc
        except groq.APIError as exc:
            raise LLMError(f"Groq API error: {type(exc).__name__}") from exc
        message = response.choices[0].message.content if response.choices else None
        if not message:
            raise LLMTransientError("Groq returned an empty response")
        return message
