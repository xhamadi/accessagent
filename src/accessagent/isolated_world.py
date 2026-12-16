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
from typing import Any

from playwright.async_api import CDPSession
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page as PlaywrightPage

logger = logging.getLogger(__name__)

WORLD_NAME = "accessagent"

_STALE_MARKERS = ("Cannot find context with specified id", "Execution context was destroyed")


class PageScriptError(PlaywrightError):
    """A script run in the isolated world threw an exception."""


class IsolatedWorld:
    """One CDP session per page; one isolated world per document (re-created after a load)."""

    def __init__(self, page: PlaywrightPage) -> None:
        self.page = page
        self._cdp: CDPSession | None = None
        self._context_id: int | None = None
        self._lock = asyncio.Lock()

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

    async def call(self, function: str, *args: Any) -> Any:
        """Call the JavaScript ``function`` source with JSON ``args``; return its JSON result.

        If the page has loaded a new document since the world was created, the world is
        created again once. State kept in the old world (e.g. an installed probe) is lost,
        just as it would be in the page's own world.
        """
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
        await self.call(
            "function (source) { (0, eval)(source); }",
            source,
        )


_worlds: weakref.WeakKeyDictionary[PlaywrightPage, IsolatedWorld] = weakref.WeakKeyDictionary()


def world(page: PlaywrightPage) -> IsolatedWorld:
    """The isolated world helper for ``page`` (created on first use)."""
    found = _worlds.get(page)
    if found is None:
        found = _worlds[page] = IsolatedWorld(page)
    return found


async def page_eval(page: PlaywrightPage, function: str, *args: Any) -> Any:
    """Like ``page.evaluate(function, arg)``, but in the isolated world of ``page``.

    ``function`` must be a JavaScript function (``"(arg) => ..."``), not a bare expression.
    """
    return await world(page).call(function, *args)
