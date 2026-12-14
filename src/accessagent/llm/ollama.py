"""Ollama provider (local models, no API key) via its HTTP API."""

from __future__ import annotations

import base64

import httpx

from accessagent.llm.base import (
    LLMConfigError,
    LLMError,
    LLMRequest,
    LLMTransientError,
    ModelKind,
    json_schema,
)


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        text_model: str | None,
        vision_model: str | None,
        timeout_seconds: float,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._models = {"text": text_model, "vision": vision_model}

    def model_for(self, kind: ModelKind) -> str:
        model = self._models[kind]
        if not model:
            var = "OLLAMA_TEXT_MODEL" if kind == "text" else "OLLAMA_VISION_MODEL"
            raise LLMConfigError(f"{var} is not set in .env (see `ollama list`)")
        return model

    async def generate(self, request: LLMRequest) -> str:
        message: dict = {"role": "user", "content": request.prompt}
        if request.images:
            message["images"] = [base64.b64encode(i.data).decode("ascii") for i in request.images]
        messages = [{"role": "system", "content": request.system}] if request.system else []
        payload = {
            "model": self.model_for(request.kind),
            "messages": [*messages, message],
            "stream": False,
            "format": json_schema(request.schema),
            "options": {
                "temperature": request.temperature,
                "num_predict": request.max_output_tokens,
            },
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout, trust_env=False) as client:
                response = await client.post(f"{self._base_url}/api/chat", json=payload)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMTransientError(f"Ollama not reachable at {self._base_url}") from exc
        if response.status_code >= 500:
            raise LLMTransientError(f"Ollama error {response.status_code}")
        if response.status_code == 404:
            raise LLMConfigError("Ollama model not found: run `ollama pull <model>`")
        if response.status_code >= 400:
            raise LLMError(f"Ollama error {response.status_code}")
        content = response.json().get("message", {}).get("content")
        if not content:
            raise LLMTransientError("Ollama returned an empty response")
        return content
