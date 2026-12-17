"""Timing helpers shared by ``record_demo.py`` and ``make_demo_gif.py`` (standard library only)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Frame:
    """One recorded frame: its file name and the moment it appeared (seconds)."""

    file: str
    t: float


@dataclass
class Segment:
    """A stretch of the recording, from ``start`` to ``end``, played at ``speed`` x real time."""

    start: float
    end: float
    speed: float


def build_schedule(frames: list[Frame], segments: list[Segment], fps: int) -> list[int]:
    """Map the recording to a fixed frame rate: the frame index to show at each output tick.

    Real time inside a segment advances by ``speed / fps`` per tick, so long waits can be sped
    up. Time outside every segment is dropped. Each tick shows the last frame that had appeared
    at that moment (frames arrive only when the screen changes).
    """
    if not frames or fps <= 0:
        return []
    schedule: list[int] = []
    current = 0
    for segment in segments:
        if segment.speed <= 0:
            raise ValueError("segment speed must be positive")
        tick = 0
        while (t := segment.start + tick * segment.speed / fps) < segment.end:
            while current + 1 < len(frames) and frames[current + 1].t <= t:
                current += 1
            schedule.append(current)
            tick += 1
    return schedule


def fit_segments(segments: list[Segment], targets: list[float]) -> list[Segment]:
    """Return the segments with speeds chosen so each lasts about its target (seconds).

    A segment is never slowed down below real time.
    """
    fitted = []
    for segment, target in zip(segments, targets, strict=True):
        span = segment.end - segment.start
        speed = max(1.0, span / target) if target > 0 else segment.speed
        fitted.append(Segment(segment.start, segment.end, speed))
    return fitted
