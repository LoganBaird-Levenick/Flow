"""Hold back what sends, buys, publishes or deletes something until the user agrees.

While a cell runs, the daemon puts `guard.js` into every page of the browser, over a DevTools
connection of its own. The script stops such clicks before the page sees them, whether they
come from `click()`, from Playwright or from JavaScript. That stops mistakes. It is no wall
against code that is written to get around it, for example by calling a site's API directly.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from .devtools import FAILURES, DevTools

log = logging.getLogger("flow.guard")

SCRIPT = (Path(__file__).parent / "guard.js").read_text()
WORLD = "flow-guard"
BINDING = "flowHold"
MAX_HELD = 5


class Guard:
    """Watches one browser during one cell."""

    def __init__(self, url: str, on_held: Callable[[dict[str, Any]], None]) -> None:
        self.on_held = on_held
        self.held: dict[str, dict[str, Any]] = {}
        self._chrome = DevTools(url, self._on_event)
        self._sessions: set[str] = set()
        self._contexts: dict[tuple[str, int], str] = {}  # (session, context) -> its frame
        self._busy: set[asyncio.Task[None]] = set()
        self._armed = False

    async def arm(self) -> None:
        await self._chrome.__aenter__()
        self._armed = True
        await self._attach("")
        await self._settle()

    async def disarm(self) -> None:
        """Let go of the pages. What is held back stays held until it is decided."""
        self._armed = False
        await self._settle()
        await asyncio.gather(
            *(self._evaluate(session, id, "flowGuard.armed = false")
              for session, id in list(self._contexts)),
            return_exceptions=True,
        )  # fmt: skip
        if not self.held:
            await self.close()

    async def close(self) -> None:
        self.held.clear()
        await self._chrome.close()

    async def decide(self, id: str, allowed: bool) -> bool:
        """Carry out what was held back, or drop it. False if the page has moved on."""
        item = self.held.pop(id, None)
        if item is None:
            return False
        session, context = item["session"], item["context"]
        done: Any = False
        try:
            choice = "true" if allowed else "false"
            script = f"flowGuard.resolve({int(item['number'])}, {choice})"
            done = await self._evaluate(session, context, script, gesture=True)
            if done in ("enter", "combo"):
                key = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "text": "\r"}
                if done == "combo":
                    key["modifiers"] = 2
                for kind in ("keyDown", "keyUp"):
                    await self._chrome.send(
                        "Input.dispatchKeyEvent", {"type": kind, **key}, session=session
                    )
        except FAILURES as error:
            log.info("could not release a click: %s", error)
        if not self.held and not self._armed:
            await self.close()
        return bool(done)

    # -- pages ----------------------------------------------------------------------------

    def _start(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._busy.add(task)
        task.add_done_callback(self._busy.discard)

    async def _settle(self) -> None:
        while self._busy:
            await asyncio.wait(set(self._busy), timeout=5)

    async def _attach(self, session: str) -> None:
        # New tabs and frames wait until this script is in them.
        await self._chrome.send(
            "Target.setAutoAttach",
            {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True},
            session=session,
        )

    async def _enter(self, session: str, kind: str) -> None:
        send = self._chrome.send
        try:
            if kind in ("page", "iframe", "tab"):
                await self._attach(session)
            if kind in ("page", "iframe"):
                self._sessions.add(session)
                await send("Page.enable", session=session)
                await send("Runtime.enable", session=session)
                await send(
                    "Runtime.addBinding",
                    {"name": BINDING, "executionContextName": WORLD}, session=session,
                )  # fmt: skip
                await send(
                    "Page.addScriptToEvaluateOnNewDocument",
                    {"source": SCRIPT, "worldName": WORLD, "runImmediately": True},
                    session=session,
                )
        except FAILURES as error:
            log.debug("could not enter a page: %s", error)
        finally:
            try:
                await send("Runtime.runIfWaitingForDebugger", session=session)
            except FAILURES:
                log.debug("a page went away")

    async def _evaluate(
        self, session: str, context: int, script: str, gesture: bool = False
    ) -> Any:
        reply = await self._chrome.send(
            "Runtime.evaluate",
            {
                "expression": script, "contextId": context, "returnByValue": True,
                "userGesture": gesture,
            },
            session=session, timeout=3,
        )  # fmt: skip
        return reply["result"].get("value")

    def _on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        match method:
            case "Target.attachedToTarget":
                self._start(self._enter(params["sessionId"], params["targetInfo"]["type"]))
            case "Runtime.executionContextCreated":
                context = params["context"]
                if context["name"] == WORLD:
                    frame = (context.get("auxData") or {}).get("frameId", "")
                    self._contexts[session, context["id"]] = frame
            case "Runtime.executionContextDestroyed":
                self._contexts.pop((session, params["executionContextId"]), None)
            case "Runtime.bindingCalled" if params["name"] == BINDING:
                self._hold(session, params["executionContextId"], params["payload"])

    def _hold(self, session: str, context: int, payload: str) -> None:
        if (session, context) not in self._contexts or len(self.held) >= MAX_HELD:
            return
        try:
            item = json.loads(payload)
            number, label, url = int(item["id"]), str(item["label"]), str(item["url"])
        except (ValueError, KeyError, TypeError):
            return
        id = f"{session[:8]}-{context}-{number}"
        self.held[id] = {"session": session, "context": context, "number": number}
        self.on_held({"type": "held", "id": id, "label": label[:80], "url": url[:500]})
