"""Run AccessAgent's own scripts in an isolated JavaScript world of a scanned page.

``page.evaluate`` runs in the page's *main* world, which the scanned site controls: it can
define ``window.axe`` before we inject axe-core, replace our helper objects, or change
``Array.prototype`` and other built-ins our scripts call. Any of these lets a site fake
its own audit result.

An isolated world (the mechanism browser extensions use for content scripts) shares the
DOM with the page but has its own globals and built-ins, which page scripts cannot reach.
We create one per document through the Chrome DevTools Protocol (Chromium and Edge only,
the browsers AccessAgent supports) and run every script that reads or changes a scanned
page there.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from contextvars import ContextVar
from typing import Any

from playwright.async_api import CDPSession
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page as PlaywrightPage

logger = logging.getLogger(__name__)

WORLD_NAME = "accessagent"

# How long one of our scripts may run. ``page.evaluate`` and CDP calls have no timeout of
# their own, and a page can block its main thread for ever. Set per scan by the session.
script_timeout: ContextVar[float] = ContextVar("script_timeout", default=60.0)

_STALE_MARKERS = ("Cannot find context with specified id", "Execution context was destroyed")


class PageScriptError(PlaywrightError):
    """A script run in the isolated world threw an exception."""


class PageHungError(PlaywrightError):
    """The page did not run our script in time; later calls on that page fail at once."""


class IsolatedWorld:
    """One CDP session per page; one isolated world per document (re-created after a load)."""

    def __init__(self, page: PlaywrightPage) -> None:
        self.page = page
        self._cdp: CDPSession | None = None
        self._context_id: int | None = None
        self._lock = asyncio.Lock()
        self.hung = False

    async def _ensure_context(self) -> tuple[CDPSession, int]:
        async with self._lock:
            if self._cdp is None:
                self._cdp = await self.page.context.new_cdp_session(self.page)
            if self._context_id is None:
                tree = await self._cdp.send("Page.getFrameTree")
                created = await self._cdp.send(
                    "Page.createIsolatedWorld",
                    {
                        "frameId": tree["frameTree"]["frame"]["id"],
                        "worldName": WORLD_NAME,
                        "grantUniveralAccess": False,
                    },
                )
                self._context_id = created["executionContextId"]
            return self._cdp, self._context_id

    async def _call(self, function: str, args: tuple[Any, ...]) -> Any:
        cdp, context_id = await self._ensure_context()
        response = await cdp.send(
            "Runtime.callFunctionOn",
            {
                "functionDeclaration": function,
                "executionContextId": context_id,
                "arguments": [{"value": a} for a in args],
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        details = response.get("exceptionDetails")
        if details:
            exception = details.get("exception") or {}
            text = exception.get("description") or details.get("text") or "script error"
            raise PageScriptError(f"Page script failed: {text}")
        return response.get("result", {}).get("value")

    async def call(self, function: str, *args: Any, limit_seconds: float | None = None) -> Any:
        """Call the JavaScript ``function`` source with JSON ``args``; return its JSON result.

        If the page has loaded a new document since the world was created, the world is
        created again once. State kept in the old world (e.g. an installed probe) is lost,
        just as it would be in the page's own world.

        Raises :class:`PageHungError` if the call takes longer than ``limit_seconds`` (default:
        :data:`script_timeout`). A page that blocks its main thread blocks every world, so
        the page is then marked as hung and every later call fails at once instead of
        waiting again.
        """
        if self.hung:
            raise PageHungError("Page script skipped: the page stopped responding earlier")
        limit = script_timeout.get() if limit_seconds is None else limit_seconds
        try:
            return await asyncio.wait_for(self._call_once_more_if_stale(function, args), limit)
        except TimeoutError as exc:
            self.hung = True
            logger.info("Page %s did not run our script within %.0f s", self.page.url, limit)
            raise PageHungError(
                f"Page script timed out after {limit:.0f} s (the page may block its main thread)"
            ) from exc

    async def _call_once_more_if_stale(self, function: str, args: tuple[Any, ...]) -> Any:
        try:
            return await self._call(function, args)
        except PageScriptError:
            raise
        except PlaywrightError as exc:
            if not any(marker in str(exc) for marker in _STALE_MARKERS):
                raise
            self._context_id = None
            return await self._call(function, args)

    async def run_script(self, source: str) -> None:
        """Run a classic script (e.g. a library such as axe-core) in the isolated world."""
        await self.call("function (source) { (0, eval)(source); }", source)


_worlds: weakref.WeakKeyDictionary[PlaywrightPage, IsolatedWorld] = weakref.WeakKeyDictionary()


def world(page: PlaywrightPage) -> IsolatedWorld:
    """The isolated world helper for ``page`` (created on first use)."""
    found = _worlds.get(page)
    if found is None:
        found = _worlds[page] = IsolatedWorld(page)
    return found


async def press_key(page: PlaywrightPage, key: str) -> None:
    """``page.keyboard.press`` with the script timeout.

    A key press waits for the page's key handlers, so a page that blocks its main thread when
    a certain element gets focus would make it wait for ever. On timeout the page is marked
    as hung, like a timed-out script.
    """
    found = world(page)
    if found.hung:
        raise PageHungError("Key press skipped: the page stopped responding earlier")
    limit = script_timeout.get()
    try:
        await asyncio.wait_for(page.keyboard.press(key), limit)
    except TimeoutError as exc:
        found.hung = True
        raise PageHungError(
            f"Key press timed out after {limit:.0f} s (the page may block its main thread)"
        ) from exc


async def page_eval(
    page: PlaywrightPage, function: str, *args: Any, limit_seconds: float | None = None
) -> Any:
    """Like ``page.evaluate(function, arg)``, but in the isolated world of ``page``.

    ``function`` must be a JavaScript function (``"(arg) => ..."``), not a bare expression.
    """
    return await world(page).call(function, *args, limit_seconds=limit_seconds)
