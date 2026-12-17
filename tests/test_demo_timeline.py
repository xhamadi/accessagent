"""Tests for the demo recording timeline (scripts/demo_timeline.py)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "demo_timeline.py"
_spec = importlib.util.spec_from_file_location("demo_timeline", SCRIPT)
timeline = importlib.util.module_from_spec(_spec)
sys.modules["demo_timeline"] = timeline  # dataclasses look the module up by name
_spec.loader.exec_module(timeline)

Frame, Segment = timeline.Frame, timeline.Segment


def test_schedule_holds_the_last_frame_until_the_next_one_appears() -> None:
    frames = [Frame("a", 0.0), Frame("b", 1.0), Frame("c", 1.5)]
    schedule = timeline.build_schedule(frames, [Segment(0.0, 2.0, 1.0)], fps=2)
    assert schedule == [0, 0, 1, 2]  # ticks at 0, 0.5, 1.0 and 1.5 s


def test_sped_up_segment_is_shorter_and_skips_frames() -> None:
    frames = [Frame(str(i), float(i)) for i in range(10)]
    normal = timeline.build_schedule(frames, [Segment(0.0, 10.0, 1.0)], fps=1)
    fast = timeline.build_schedule(frames, [Segment(0.0, 10.0, 5.0)], fps=1)
    assert len(normal) == 10
    assert fast == [0, 5]


def test_time_between_segments_is_dropped() -> None:
    frames = [Frame("a", 0.0), Frame("b", 5.0), Frame("c", 9.0)]
    segments = [Segment(0.0, 1.0, 1.0), Segment(9.0, 10.0, 1.0)]
    assert timeline.build_schedule(frames, segments, fps=2) == [0, 0, 2, 2]


def test_empty_input_and_bad_speed() -> None:
    assert timeline.build_schedule([], [Segment(0.0, 1.0, 1.0)], fps=10) == []
    with pytest.raises(ValueError):
        timeline.build_schedule([Frame("a", 0.0)], [Segment(0.0, 1.0, 0.0)], fps=10)


def test_fit_segments_speeds_up_long_parts_but_never_slows_down() -> None:
    fitted = timeline.fit_segments([Segment(0.0, 60.0, 1.0), Segment(60.0, 62.0, 1.0)], [6.0, 10.0])
    assert fitted[0].speed == pytest.approx(10.0)
    assert fitted[1].speed == 1.0
