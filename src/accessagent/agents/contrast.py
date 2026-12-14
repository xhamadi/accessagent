"""WCAG contrast math (relative luminance, contrast ratio) and colour adjustment for fixes."""

from __future__ import annotations

import re

RGB = tuple[float, float, float]

_RGB_RE = re.compile(r"rgba?\(([^)]+)\)")


def parse_css_color(value: str | None) -> RGB | None:
    """Parse ``rgb(...)`` / ``rgba(...)`` as returned by ``getComputedStyle``."""
    match = _RGB_RE.search(value or "")
    if not match:
        return None
    parts = [p for p in re.split(r"[\s,/]+", match.group(1)) if p]
    try:
        r, g, b = (float(p) for p in parts[:3])
    except ValueError:
        return None
    return (r, g, b)


def relative_luminance(rgb: RGB) -> float:
    """WCAG 2.x relative luminance."""

    def channel(c: float) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: RGB, b: RGB) -> float:
    la, lb = sorted((relative_luminance(a), relative_luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def required_ratio(font_size_px: float, font_weight: int) -> float:
    """4.5:1 for normal text, 3:1 for large text (24px, or 18.66px bold)."""
    large = font_size_px >= 24 or (font_size_px >= 18.66 and font_weight >= 700)
    return 3.0 if large else 4.5


def to_hex(rgb: RGB) -> str:
    return "#" + "".join(f"{round(max(0, min(255, c))):02x}" for c in rgb)


def _mix(a: RGB, b: RGB, t: float) -> RGB:
    return tuple(x + (y - x) * t for x, y in zip(a, b, strict=True))  # type: ignore[return-value]


def adjust_foreground(fg: RGB, bg: RGB, target: float, margin: float = 0.1) -> RGB:
    """The colour closest to ``fg`` (mixing towards black or white) that meets ``target``."""
    goal = target + margin
    best: tuple[float, RGB] | None = None
    for anchor in ((0.0, 0.0, 0.0), (255.0, 255.0, 255.0)):
        for step in range(1, 101):
            candidate = _mix(fg, anchor, step / 100)
            if contrast_ratio(candidate, bg) >= goal:
                if best is None or step < best[0]:
                    best = (step, candidate)
                break
    if best is not None:
        return best[1]
    black, white = (0.0, 0.0, 0.0), (255.0, 255.0, 255.0)
    return black if contrast_ratio(black, bg) >= contrast_ratio(white, bg) else white
