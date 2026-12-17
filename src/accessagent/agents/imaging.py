"""Element crops for the vision model and evidence: screenshot, downscale, JPEG-compress.

Many crops of one page are cut from a single full-page screenshot (one ``page.screenshot`` call
instead of one per element); very tall pages fall back to one screenshot per element.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import BrowserContext
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page as PlaywrightPage

from accessagent.agents.js_assets import page_function
from accessagent.isolated_world import page_eval

MAX_CROP_W = 900
MAX_CROP_H = 500
# Taller pages are cropped element by element (a huge full-page PNG costs more than it saves).
MAX_FULL_PAGE_PX = 12000


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float

    def expanded(self, dx: float, dy: float, page_w: float, page_h: float) -> Box:
        """Grow by a margin, clamp to the page, and cap the size (keeping the top-left area)."""
        x = max(0.0, self.x - dx)
        y = max(0.0, self.y - dy)
        w = min(self.w + 2 * dx, page_w - x, MAX_CROP_W)
        h = min(self.h + 2 * dy, page_h - y, MAX_CROP_H)
        return Box(x, y, max(1.0, w), max(1.0, h))


class ImageShrinker:
    """Resizes images in a blank helper page using a canvas (no Python imaging dependency)."""

    def __init__(self, context: BrowserContext) -> None:
        self._context = context
        self._page: PlaywrightPage | None = None
        self._script = page_function("shrink_image.js", arg="args", is_async=True)
        self._crop_script = page_function("crop_many.js", arg="args", is_async=True)

    async def _helper(self) -> PlaywrightPage:
        if self._page is None:
            self._page = await self._context.new_page()
        return self._page

    async def crop_many(
        self, png: bytes, clips: list[Box], *, max_px: int, quality: float
    ) -> list[bytes | None]:
        """Cut ``clips`` (image pixels) out of ``png``; one JPEG (or None) per clip."""
        page = await self._helper()
        encoded = await page.evaluate(
            self._crop_script,
            {
                "data": base64.b64encode(png).decode("ascii"),
                "clips": [{"x": c.x, "y": c.y, "w": c.w, "h": c.h} for c in clips],
                "maxPx": max_px,
                "quality": quality,
            },
        )
        return [base64.b64decode(item) if item else None for item in encoded]

    async def shrink(self, png: bytes, *, max_px: int, quality: float) -> bytes:
        page = await self._helper()
        b64 = await page.evaluate(
            self._script,
            {"data": base64.b64encode(png).decode("ascii"), "maxPx": max_px, "quality": quality},
        )
        return base64.b64decode(b64)

    async def close(self) -> None:
        if self._page is not None:
            await self._page.close()
            self._page = None


async def full_page_screenshot(page: PlaywrightPage, path: Path) -> None:
    """Full-page PNG, cut at ``MAX_FULL_PAGE_PX`` so a very tall page cannot fill the disk."""
    size = await page_eval(
        page,
        "() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]",
    )
    width = max(1, min(int(size[0]), MAX_FULL_PAGE_PX))
    height = max(1, min(int(size[1]), MAX_FULL_PAGE_PX))
    await page.screenshot(
        path=path,
        full_page=True,
        clip={"x": 0, "y": 0, "width": width, "height": height},
    )


async def crop_element(page: PlaywrightPage, box: Box, *, margin: tuple[float, float]) -> bytes:
    """Full-resolution PNG of ``box`` (document coordinates) plus a margin of context."""
    size = await page_eval(
        page, "() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]"
    )
    clip = box.expanded(margin[0], margin[1], float(size[0]), float(size[1]))
    return await page.screenshot(
        clip={"x": clip.x, "y": clip.y, "width": clip.w, "height": clip.h},
        full_page=True,
        type="png",
        animations="disabled",
        caret="hide",
        scale="css",
    )


_BOXES_JS = """(selectors) => selectors.map((sel) => {
  if (!sel || sel.includes('>>>') || sel.trim() === 'html' || sel.trim() === 'body') return null;
  let el = null;
  try { el = document.querySelector(sel); } catch (e) { return null; }
  if (!el) return null;
  const r = el.getBoundingClientRect();
  if (r.width < 1 || r.height < 1) return null;
  return [r.x + scrollX, r.y + scrollY, r.width, r.height];
})"""


async def selector_boxes(page: PlaywrightPage, selectors: list[str]) -> list[Box | None]:
    """Document-coordinate boxes of the first element of each selector (one page call)."""
    if not selectors:
        return []
    raw = await page_eval(page, _BOXES_JS, selectors)
    return [Box(*item) if item else None for item in raw]


async def crop_regions(
    page: PlaywrightPage,
    regions: list[tuple[Box, tuple[float, float]]],
    shrinker: ImageShrinker,
    *,
    max_px: int,
    quality: float,
) -> list[bytes | None]:
    """Small JPEGs of ``(box, margin)`` regions, in order (None where a crop failed)."""
    if not regions:
        return []
    size = await page_eval(
        page, "() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]"
    )
    clips = [box.expanded(m[0], m[1], float(size[0]), float(size[1])) for box, m in regions]
    if size[1] <= MAX_FULL_PAGE_PX:
        try:
            png = await page.screenshot(
                full_page=True, type="png", animations="disabled", caret="hide", scale="css"
            )
            return await shrinker.crop_many(png, clips, max_px=max_px, quality=quality)
        except PlaywrightError:
            pass  # fall back to one screenshot per element
    results: list[bytes | None] = []
    for clip in clips:
        try:
            png = await crop_element(page, clip, margin=(0, 0))
            results.append(await shrinker.shrink(png, max_px=max_px, quality=quality))
        except PlaywrightError:
            results.append(None)
    return results
