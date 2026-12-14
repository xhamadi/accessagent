"""Element crops for the vision model: screenshot a region, then downscale + JPEG-compress it."""

from __future__ import annotations

import base64
from dataclasses import dataclass

from playwright.async_api import BrowserContext
from playwright.async_api import Page as PlaywrightPage

from accessagent.agents.js_assets import page_function

MAX_CROP_W = 900
MAX_CROP_H = 500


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

    async def shrink(self, png: bytes, *, max_px: int, quality: float) -> bytes:
        if self._page is None:
            self._page = await self._context.new_page()
        b64 = await self._page.evaluate(
            self._script,
            {"data": base64.b64encode(png).decode("ascii"), "maxPx": max_px, "quality": quality},
        )
        return base64.b64decode(b64)

    async def close(self) -> None:
        if self._page is not None:
            await self._page.close()
            self._page = None


async def crop_selector(
    page: PlaywrightPage,
    selector: str,
    shrinker: ImageShrinker,
    *,
    max_px: int,
    quality: float,
    margin: tuple[float, float] = (16, 12),
) -> bytes | None:
    """Small JPEG of the element matched by ``selector`` (None if not found or not visible)."""
    if not selector or ">>>" in selector or selector.strip() in {"html", "body"}:
        return None
    box = await page.locator(selector).first.bounding_box(timeout=1000)
    if not box or box["width"] < 1 or box["height"] < 1:
        return None
    scroll = await page.evaluate("() => [scrollX, scrollY]")
    doc_box = Box(box["x"] + scroll[0], box["y"] + scroll[1], box["width"], box["height"])
    png = await crop_element(page, doc_box, margin=margin)
    return await shrinker.shrink(png, max_px=max_px, quality=quality)


async def crop_element(page: PlaywrightPage, box: Box, *, margin: tuple[float, float]) -> bytes:
    """Full-resolution PNG of ``box`` (document coordinates) plus a margin of context."""
    size = await page.evaluate(
        "() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]"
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
