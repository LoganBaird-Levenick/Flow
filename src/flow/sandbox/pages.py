"""A way into every page of a browser, over a DevTools connection of its own.

New tabs and frames wait until they have been entered, so nothing in them runs unseen.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any
from urllib.parse import urlsplit

from .devtools import FAILURES, DevTools

log = logging.getLogger("flow.pages")


def host_of(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


class Pages:
    """Enters all pages that are open, and all that will be."""

    def __init__(self, url: str) -> None:
        self._chrome = DevTools(url, self.on_event)
        self._targets: dict[str, dict[str, Any]] = {}  # session -> what it is connected to
        self._parents: dict[str, str] = {}  # session of a frame -> the one of the page around it
        self._busy: set[asyncio.Task[None]] = set()

    async def open(self) -> None:
        await self._chrome.__aenter__()
        await self._attach("")
        await self.settle()

    async def close(self) -> None:
        await self._chrome.close()

    async def closed(self) -> None:
        """Until the connection is gone, for example because Chrome has crashed."""
        await self._chrome.closed()

    # -- for those who build on this ------------------------------------------------------

    async def enter(self, session: str, kind: str) -> None:
        """Get ready in a page, a frame or a worker, before anything in it runs."""

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        match method:
            case "Target.attachedToTarget":
                child, target = params["sessionId"], params["targetInfo"]
                self._targets[child], self._parents[child] = target, session
                self.start(self._welcome(child, target["type"]))
            case "Target.detachedFromTarget":
                self._targets.pop(params["sessionId"], None)
                self._parents.pop(params["sessionId"], None)

    def start(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._busy.add(task)
        task.add_done_callback(self._busy.discard)

    async def settle(self) -> None:
        while self._busy:
            await asyncio.wait(set(self._busy), timeout=5)

    async def send(self, session: str, method: str, **params: Any) -> dict[str, Any]:
        return await self._chrome.send(method, params, session=session)

    # -- attaching ------------------------------------------------------------------------

    async def _attach(self, session: str) -> None:
        await self.send(
            session, "Target.setAutoAttach",
            autoAttach=True, waitForDebuggerOnStart=True, flatten=True,
        )  # fmt: skip

    async def _welcome(self, session: str, kind: str) -> None:
        try:
            if kind in ("page", "iframe", "tab"):
                await self._attach(session)
            await self.enter(session, kind)
        except FAILURES as error:
            log.debug("could not enter a page: %s", error)
        finally:
            try:
                await self.send(session, "Runtime.runIfWaitingForDebugger")
            except FAILURES:
                log.debug("a page went away")
