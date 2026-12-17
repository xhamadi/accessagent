"""On-disk cache for LLM responses, so re-scans of unchanged pages cost no quota."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path

from accessagent.llm.base import LLMRequest, json_schema

logger = logging.getLogger(__name__)


def cache_key(provider: str, model: str, request: LLMRequest) -> str:
    """Hash of everything that influences the answer (never includes API keys)."""
    payload = {
        "provider": provider,
        "model": model,
        "system": request.system,
        "prompt": request.prompt,
        "schema": json_schema(request.schema),
        "images": [image.sha256 for image in request.images],
        "temperature": request.temperature,
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


class ResponseCache:
    """Stores raw response text in ``<dir>/<key[:2]>/<key>.json``."""

    def __init__(self, directory: Path, ttl_seconds: float) -> None:
        self.directory = directory
        self.ttl_seconds = ttl_seconds
        self.prune()

    def prune(self) -> int:
        """Delete expired entries (by file time), so the cache does not grow for ever."""
        removed = 0
        cutoff = time.time() - self.ttl_seconds
        try:
            files = list(self.directory.glob("*/*.json")) + list(self.directory.glob("*/*.tmp"))
        except OSError:
            return 0
        for path in files:
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
        return removed

    def _path(self, key: str) -> Path:
        return self.directory / key[:2] / f"{key}.json"

    def get(self, key: str) -> str | None:
        path = self._path(key)
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if time.time() - float(entry.get("created", 0)) > self.ttl_seconds:
            return None
        response = entry.get("response")
        return response if isinstance(response, str) else None

    def put(self, key: str, response: str) -> None:
        path = self._path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps({"created": time.time(), "response": response}, ensure_ascii=False)
            fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("Could not write LLM cache entry: %s", exc)
