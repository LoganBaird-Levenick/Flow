"""Watch what the user does in a browser, to do the same by a script later.

What is noted: clicks, texts, choices, and addresses that were opened. Not noted: passwords, codes
and card numbers, and where the mouse went. How to turn this into a script is in server/show.py.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from functools import cache
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from .devtools import FAILURES
from .pages import Pages

log = logging.getLogger("flow.recorder")

RECORDER_JS = (Path(__file__).parent / "recorder.js").read_text()
WORLD = "flow-recorder"
TELL = "flowTell"
MOST = 200  # steps. Longer than that is not one task
SOON_S = 6  # what opens this shortly after a click was opened by it
TYPED = {"typed", "address_bar", "generated", "keyword", "auto_bookmark", "auto_toplevel"}
ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


@cache
def engine() -> str:
    """Playwright's code for naming elements, as it comes with the installed version.

    It is what its own recorder uses, and what finds the elements again in a script.
    """
    spec = find_spec("playwright")
    assert spec and spec.origin
    bundle = Path(spec.origin).parent / "driver/package/lib/coreBundle.js"
    text = bundle.read_text()
    start = re.compile(r'injectedScriptSource\.ts"\(\) \{\s*"use strict";\s*\w+ = \'')
    found = start.search(text)
    if not found:
        raise LookupError("This version of Playwright keeps its code elsewhere.")
    literal = re.compile(r"(?:[^'\\]|\\.)*", re.DOTALL).match(text, found.end())
    assert literal
    return re.sub(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", _plain, literal[0], flags=re.DOTALL)


def _plain(match: re.Match[str]) -> str:
    code = match[1]
    return chr(int(code[1:], 16)) if len(code) > 1 else ESCAPES.get(code, code)


def source() -> str:
    options = {"isUnderTest": False, "sdkLanguage": "python", "frameSeq": 0,
               "testIdAttributeName": "data-testid", "stableRafCount": 1,
               "browserName": "chromium", "customEngines": []}  # fmt: skip
    return f"""(() => {{
  if (!/^https?:|^file:/.test(location.href) && window === top) return;
  const tell = globalThis.{TELL};
  if (!tell || globalThis.flowRecords) return;
  globalThis.flowRecords = true;
  const module = {{}};
  {engine()}
  const engine = new (module.exports.InjectedScript())(globalThis, {json.dumps(options)});
  ({RECORDER_JS})(engine, tell);
}})()"""


class Recorder(Pages):
    """Collects the steps of the user on all pages of a browser."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.steps: list[dict[str, Any]] = []
        self.began = False
        self._last_id = 0
        self._numbers: dict[str, int] = {}  # session of a page -> its number in the script
        self._places: dict[str, int] = {}  # session of a page -> where it is in its history
        self._loads: dict[str, int] = {}  # session of a page -> how many documents it had

    async def open(self) -> None:
        await super().open()
        for session, target in list(self._targets.items()):
            if target["type"] == "page" and await self._visible(session):
                self._numbers[session] = 1
                await self._look(session)
                url = target["url"]
                if url.startswith(("http://", "https://")):
                    self._add(session, kind="open", url=url)
                break
        self.began = True

    async def enter(self, session: str, kind: str) -> None:
        if kind not in ("page", "iframe"):
            return
        # A page that has just been opened may answer only after it was told to go on. So these
        # are sent one after the other, and nobody waits for the answers.
        for method, params in (
            ("Page.enable", {}), ("Runtime.enable", {}),
            ("Runtime.addBinding", {"name": TELL, "executionContextName": WORLD}),
            ("Page.addScriptToEvaluateOnNewDocument",
             {"source": source(), "worldName": WORLD, "runImmediately": True}),
        ):  # fmt: skip
            self.start(self._ask(session, method, params))
        if kind == "page":
            self.start(self._look(session))
        await asyncio.sleep(0)

    async def _ask(self, session: str, method: str, params: dict[str, Any]) -> None:
        try:
            await self.send(session, method, **params)
        except FAILURES as error:
            log.debug("%s did not work: %s", method, error)

    # -- what happens ---------------------------------------------------------------------

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        if method == "Target.attachedToTarget" and self.began:
            self._opened(params["sessionId"], params["targetInfo"])
        super().on_event(session, method, params)
        match method:
            case "Runtime.bindingCalled" if params["name"] == TELL:
                self._told(session, json.loads(params["payload"]))
            case "Page.frameNavigated" if "parentId" not in params["frame"]:
                self._navigated(session)
            case "Page.navigatedWithinDocument":
                self.start(self._look(session, back=True))
            case "Page.downloadWillBegin" | "Page.javascriptDialogClosed":
                self._came_of(session, method, params)

    def _page_of(self, session: str) -> str:
        while self._targets.get(session, {}).get("type") == "iframe":
            session = self._parents[session]
        return session

    def _add(self, page: str, **step: Any) -> dict[str, Any]:
        if page not in self._numbers:  # a tab that the user has opened or gone to
            self._numbers[page] = len(self._numbers) + 1
            if step["kind"] != "open":
                self._add(page, kind="open", url=self._targets[page]["url"])
        self._last_id += 1
        step |= {"id": self._last_id, "page": self._numbers[page], "at": time.monotonic(),
                 "load": self._loads.get(page, 0)}  # fmt: skip
        if len(self.steps) < MOST:
            self.steps.append(step)
        return step

    def _told(self, session: str, said: dict[str, Any]) -> None:
        page = self._page_of(session)
        if page not in self._targets:
            return
        last = self.steps[-1] if self.steps else {}
        same = last.get("locator") == said.get("locator") and self._numbers.get(page) == last.get(
            "page"
        )
        if same and said["kind"] == last["kind"] and said["kind"] in ("fill", "secret", "choose"):
            last.update(said)
            return
        if said["kind"] == "double":  # the second click of two
            if same and last["kind"] == "click":
                self.steps.pop()
        self._add(page, **said)

    def _latest(self, page: str, *kinds: str) -> dict[str, Any] | None:
        """What the user has just done on a page, if it was one of these."""
        number, now = self._numbers.get(page), time.monotonic()
        for step in reversed(self.steps):
            if step["page"] == number:
                fresh = now - step["at"] < SOON_S and step["kind"] in kinds
                return step if fresh else None
        return None

    def _opened(self, session: str, target: dict[str, Any]) -> None:
        """A new tab. Either a click has opened it, or the user."""
        if target["type"] != "page":
            return
        for opener, other in self._targets.items():
            if other["targetId"] == target.get("openerId"):
                step = self._latest(opener, "click", "enter", "double")
                if step and "opens" not in step:
                    step["opens"] = self._numbers[session] = len(self._numbers) + 1

    def _came_of(self, session: str, method: str, params: dict[str, Any]) -> None:
        step = self._latest(self._page_of(session), "click", "enter", "double")
        if step and method == "Page.downloadWillBegin":
            step["download"] = params["suggestedFilename"]
        elif step and params["result"]:
            step["accepts"] = True

    # -- where it goes --------------------------------------------------------------------

    def _navigated(self, session: str) -> None:
        self._loads[session] = self._loads.get(session, 0) + 1
        self.start(self._look(session, back=True, came=True))

    async def _look(self, session: str, back: bool = False, came: bool = False) -> None:
        """Whether the user has typed an address or gone back. All else follows from clicks."""
        before = self._places.get(session)
        clicked = self._latest(session, "click", "enter", "double") if back else None
        if clicked:  # it leads to one page. What comes after that has another reason.
            if (clicked.get("went") == "on" and not came) or clicked.get("went") == "away":
                clicked = None
            else:
                clicked["went"] = "away" if came else "on"
        # What follows may be told before Chrome has answered, so this keeps its place.
        place = len(self.steps)
        for left in range(10, -1, -1):
            try:
                history = await self.send(session, "Page.getNavigationHistory")
                break
            except FAILURES as error:  # between two pages there is a moment without an answer
                if not left or session not in self._targets:
                    log.debug("a page went away: %s", error)
                    return
                await asyncio.sleep(0.1)
        now = history["currentIndex"]
        entry = history["entries"][now]
        self._places[session] = now
        if session in self._targets:
            self._targets[session]["url"] = entry["url"]
        if not self.began or not back:
            return
        step: dict[str, Any] | None = None
        if before is not None and now < before and not clicked:
            step = {"kind": "back"}
        elif came and entry["transitionType"] in TYPED and (now != before or not clicked):
            typed = entry.get("userTypedURL", "")
            given = typed if re.match(r"https?://\S+$", typed) else entry["url"]
            if given.startswith(("http://", "https://")):
                step = {"kind": "open", "url": given}
        if step is not None:
            self._add(session, **step)
            if place < len(self.steps) - 1:
                self.steps.insert(place, self.steps.pop())

    async def _visible(self, session: str) -> bool:
        try:
            answer = await self.send(
                session, "Runtime.evaluate", expression="document.visibilityState",
                returnByValue=True,
            )  # fmt: skip
            return answer["result"]["value"] == "visible"
        except FAILURES:
            return False
