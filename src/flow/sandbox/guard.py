"""Hold back what sends, buys, publishes or deletes something until it is decided.

While a cell runs, the daemon puts `guard.js` into every page of the browser. The script stops such
clicks before the page sees them, whether they come from `click()`, from Playwright or from
JavaScript. In the same way, a bank or a health site is not opened before the user agrees. That
stops mistakes. It is no wall against code that is written to get around it, for example by
calling a site's API directly.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import sensitive
from .devtools import FAILURES
from .pages import Pages, host_of
from .settings import belongs

log = logging.getLogger("flow.guard")

SCRIPT = (Path(__file__).parent / "guard.js").read_text()
RULES = "{ /* filled in by guard.py */ }"
WORLD = "flow-guard"
BINDING = "flowHold"
MAX_HELD = 5
DOCUMENTS = [{"urlPattern": "*", "resourceType": "Document"}]
LOGIN_COOKIE = 16  # a site keeps the proof of a login in a long value its scripts cannot read


@dataclass(frozen=True)
class Rules:
    """What to hold back during one cell."""

    clicks: bool = False  # whether to hold back clicks at all
    paying: bool = False  # only those that cost money
    unknown: bool = False  # also in forms that may send something, without a word that says so
    harmless: tuple[str, ...] = ()  # those of them that have been looked at already
    visits: bool = False  # whether opening a sensitive site has to be decided
    more: tuple[str, ...] = ()  # sites that the user finds sensitive as well
    approved: tuple[str, ...] = ()  # sensitive sites that this task may open
    saved: tuple[str, ...] = ()  # sites with a saved login

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Rules:
        lists = ("harmless", "more", "approved", "saved")
        return cls(
            **{name: bool(data.get(name)) for name in ("clicks", "paying", "unknown", "visits")},
            **{name: tuple(str(one) for one in data.get(name) or ()) for name in lists},
        )

    def sensitive(self, host: str) -> str:
        """What makes a host one that the user decides about, or nothing."""
        if not self.visits or any(belongs(host, site) for site in self.approved):
            return ""
        return sensitive.kind_of(host, self.more)

    def signs_in(self, host: str, cookies: list[dict[str, Any]]) -> bool:
        """Whether the user is known there. Otherwise it is a page like any other."""
        return any(belongs(host, site) or belongs(site, host) for site in self.saved) or any(
            c["httpOnly"] and len(c["value"]) >= LOGIN_COOKIE for c in cookies
        )


class Guard(Pages):
    """Watches one browser during one cell."""

    def __init__(
        self, url: str, on_held: Callable[[dict[str, Any]], None], rules: Rules | None = None
    ) -> None:
        super().__init__(url)
        self.on_held = on_held
        self.rules = rules or Rules()
        self.held: dict[str, dict[str, Any]] = {}
        self._contexts: dict[tuple[str, int], str] = {}  # (session, context) -> its frame
        self._asked: set[str] = set()  # hosts that wait for a decision
        self._armed = False

    async def arm(self) -> None:
        self._armed = True
        await self.open()

    async def disarm(self) -> None:
        """Let go of the pages. What is held back stays held until it is decided."""
        self._armed = False
        await self.settle()
        pages = [s for s, target in self._targets.items() if target["type"] == "page"]
        await asyncio.gather(
            *(self._evaluate(session, id, "flowGuard.armed = false")
              for session, id in list(self._contexts)),
            *(self.send(session, "Fetch.disable") for session in pages if self.rules.visits),
            return_exceptions=True,
        )  # fmt: skip
        if not self.held:
            await self.close()

    async def close(self) -> None:
        self.held.clear()
        await super().close()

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
                    await self.send(session, "Input.dispatchKeyEvent", type=kind, **key)
        except FAILURES as error:
            log.info("could not release a click: %s", error)
        if not self.held and not self._armed:
            await self.close()
        return bool(done)

    # -- pages ----------------------------------------------------------------------------

    async def enter(self, session: str, kind: str) -> None:
        if kind not in ("page", "iframe"):
            return
        rules = {name: getattr(self.rules, name) for name in ("paying", "unknown", "harmless")}
        await self.send(session, "Page.enable")
        await self.send(session, "Runtime.enable")
        await self.send(session, "Runtime.addBinding", name=BINDING, executionContextName=WORLD)
        await self.send(
            session, "Page.addScriptToEvaluateOnNewDocument",
            source=SCRIPT.replace(RULES, json.dumps(rules), 1), worldName=WORLD,
            runImmediately=True,
        )  # fmt: skip
        if kind == "page" and self.rules.visits:
            await self.send(session, "Fetch.enable", patterns=DOCUMENTS)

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

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        super().on_event(session, method, params)
        match method:
            case "Runtime.executionContextCreated":
                context = params["context"]
                if context["name"] == WORLD:
                    frame = (context.get("auxData") or {}).get("frameId", "")
                    self._contexts[session, context["id"]] = frame
            case "Runtime.executionContextDestroyed":
                self._contexts.pop((session, params["executionContextId"]), None)
            case "Runtime.bindingCalled" if params["name"] == BINDING:
                self._hold(session, params["executionContextId"], params["payload"])
            case "Fetch.requestPaused":
                self.start(self._visit(session, params))

    # -- clicks ---------------------------------------------------------------------------

    def _hold(self, session: str, context: int, payload: str) -> None:
        if (session, context) not in self._contexts:
            return
        if len(self.held) >= MAX_HELD:
            self.on_held({"type": "held", "id": ""})  # one too many: dropped, and said so
            return
        try:
            item = json.loads(payload)
            number, report = int(item["id"]), _report(item)
        except (ValueError, KeyError, TypeError):
            return
        id = f"{session[:8]}-{context}-{number}"
        self.held[id] = {"session": session, "context": context, "number": number}
        self.on_held({"type": "held", "id": id, **report})

    # -- visits ---------------------------------------------------------------------------

    async def _visit(self, session: str, params: dict[str, Any]) -> None:
        """A page wants to go somewhere, or a frame in it does."""
        id, url = params["requestId"], params["request"]["url"]
        host = host_of(url)
        try:
            itself = params["frameId"] == self._targets.get(session, {}).get("targetId")
            kind = self.rules.sensitive(host) if itself else ""
            if kind and self.rules.signs_in(host, await self._cookies(session, url)):
                await self.send(
                    session, "Fetch.failRequest", requestId=id, errorReason="BlockedByClient"
                )
                if host not in self._asked:
                    self._asked.add(host)
                    self.on_held(visit(host, url, kind))
                return
            await self.send(session, "Fetch.continueRequest", requestId=id)
        except FAILURES as error:
            log.debug("a request went away: %s", error)

    async def _cookies(self, session: str, url: str) -> list[dict[str, Any]]:
        return (await self.send(session, "Network.getCookies", urls=[url]))["cookies"]


def visit(host: str, url: str, kind: str, id: str = "") -> dict[str, Any]:
    """What is reported when an agent is about to see a sensitive site."""
    return {
        "type": "held", "id": id or f"visit-{host}", "kind": "visit", "label": host,
        "url": url[:500], "why": kind,
    }  # fmt: skip


def _report(item: dict[str, Any]) -> dict[str, Any]:
    """What a page says about a click. It may say anything, so everything has its limits."""

    def text(value: Any, size: int) -> str:
        return str(value or "")[:size]

    return {
        "kind": text(item["kind"], 10),
        "label": text(item["label"], 80),
        "url": text(item["url"], 500),
        "known": bool(item.get("known")),
        "money": text(item.get("money"), 5),
        "key": text(item.get("key"), 200),
        "fields": [
            [text(name, 60), text(value, 300)] for name, value in list(item.get("fields") or [])[:8]
        ],
        "prices": [
            [[text(before, 120), text(line, 120)] for before, line in level[:20]]
            for level in list(item.get("prices") or [])[:6]
        ],
    }
