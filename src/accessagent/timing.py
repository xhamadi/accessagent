"""Wall-clock time per scan step, for profiling (``ScanResult.timings``)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager


class Timings:
    """Accumulates seconds per named step. Steps may repeat (e.g. once per page)."""

    def __init__(self) -> None:
        self._seconds: dict[str, float] = {}

    def add(self, name: str, seconds: float) -> None:
        """Add ``seconds`` to step ``name``."""
        self._seconds[name] = self._seconds.get(name, 0.0) + seconds

    @contextmanager
    def measure(self, name: str) -> Iterator[None]:
        """Time the ``with`` block (also when it raises) and add it to ``name``."""
        start = time.perf_counter()
        try:
            yield
        finally:
            self.add(name, time.perf_counter() - start)

    def snapshot(self) -> dict[str, float]:
        """Seconds per step, rounded, in the order the steps first ran."""
        return {name: round(value, 2) for name, value in self._seconds.items()}
