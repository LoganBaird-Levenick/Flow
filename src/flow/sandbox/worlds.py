"""Scripts of Flow in a world of their own on every page, and what they have to say.

The usual way to hear from such a script is a binding. That needs `Runtime.enable`, which makes
Chrome tell the outside about everything that a page logs. Pages can notice that, and some then take
the user for a robot. So nothing is switched on here: somebody asks the script for its next message
and waits, for as long as it takes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .devtools import FAILURES
from .pages import Pages

log = logging.getLogger("flow.worlds")

# Several questions wait at the same time, so that nothing is lost if a page says something twice
# and then goes away.
LISTENERS = 6
MAIL = """
(() => {
  if (globalThis.flowMail) return;
  const box = [], waiting = [];
  let last = 0;
  globalThis.flowMail = {
    tell(text) {
      const item = [++last, text], next = waiting.shift();
      if (next) next([item]);
      else if (box.length < 500) box.push(item);
    },
    next() { return box.length ? box.splice(0) : new Promise((done) => waiting.push(done)); },
    take() { return box.splice(0); },
  };
})();
"""


class Worlds(Pages):
    """Runs a script on all pages, out of their sight."""

    world = ""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self._contexts: dict[tuple[str, int], str] = {}  # (session, context) -> its frame
        self._listening: set[asyncio.Task[None]] = set()
        self._heard: dict[tuple[str, int], int] = {}  # the last message of each

    def script(self) -> str:
        """What runs there. It says something with `flowMail.tell(text)`."""
        raise NotImplementedError

    def told(self, session: str, context: int, text: str) -> None:
        """A script has said something."""

    async def close(self) -> None:
        listening, self._listening = self._listening, set()
        for task in listening:
            task.cancel()
        await super().close()
        self._contexts.clear()

    # -- getting in -----------------------------------------------------------------------

    async def enter(self, session: str, kind: str) -> None:
        if kind not in ("page", "iframe"):
            return
        # A page that has just been opened may answer only after it was told to go on. So these
        # are sent one after the other, and nobody waits for the answers.
        self.start(self._ask(session, "Page.enable"))
        self.start(self._ask(
            session, "Page.addScriptToEvaluateOnNewDocument", source=MAIL + self.script(),
            worldName=self.world, runImmediately=True,
        ))  # fmt: skip
        self.start(self._look_around(session))
        await asyncio.sleep(0)

    async def _ask(self, session: str, method: str, **params: Any) -> None:
        try:
            await self.send(session, method, **params)
        except FAILURES as error:
            log.debug("%s did not work: %s", method, error)

    async def _look_around(self, session: str) -> None:
        """The frames that are there already."""
        try:
            tree = (await self.send(session, "Page.getFrameTree"))["frameTree"]
        except FAILURES as error:
            log.debug("a page went away: %s", error)
            return
        await asyncio.gather(*(self._listen(session, frame) for frame in _frames(tree)))

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        super().on_event(session, method, params)
        match method:
            case "Page.frameNavigated":
                self.start(self._listen(session, params["frame"]["id"]))
            case "Page.frameAttached":  # until it goes somewhere it is an empty page
                self.start(self._listen(session, params["frameId"]))

    async def _listen(self, session: str, frame: str) -> None:
        """Find the script in a frame, and ask it for what it says from now on."""
        try:
            reply = await self.send(
                session, "Page.createIsolatedWorld", frameId=frame, worldName=self.world
            )
            context = reply["executionContextId"]
            if (session, context) in self._contexts:
                return
            self._contexts[session, context] = frame
            # It is there already, except in pages that were open before.
            await self.run(session, context, MAIL + self.script() + ";0")
        except FAILURES as error:
            log.debug("a frame went away: %s", error)
            return
        for _ in range(LISTENERS):
            task = asyncio.create_task(self._hear(session, context))
            self._listening.add(task)
            task.add_done_callback(self._listening.discard)

    async def _hear(self, session: str, context: int) -> None:
        while (session, context) in self._contexts:
            try:
                said = await self.run(session, context, "flowMail.next()", timeout=None)
            except FAILURES:  # the page has gone somewhere else
                self._contexts.pop((session, context), None)
                self._heard.pop((session, context), None)
                return
            self._pass_on(session, context, said)

    def _pass_on(self, session: str, context: int, said: list[list[Any]] | None) -> None:
        for number, text in said or ():
            # Answers come in the order of the questions, so this only guards against a surprise.
            if number > self._heard.get((session, context), 0):
                self._heard[session, context] = number
                self.told(session, context, text)

    async def collect(self) -> None:
        """What has been said until now, without waiting for more."""

        async def of(session: str, context: int) -> None:
            try:
                said = await self.run(session, context, "flowMail.take()")
            except FAILURES:
                return
            self._pass_on(session, context, said)

        await asyncio.gather(*(of(*key) for key in list(self._contexts)))

    async def run(
        self, session: str, context: int, script: str, gesture: bool = False,
        timeout: float | None = 3,
    ) -> Any:  # fmt: skip
        reply = await self._chrome.send(
            "Runtime.evaluate",
            {
                "expression": script, "contextId": context, "returnByValue": True,
                "userGesture": gesture, "awaitPromise": True,
            },
            session=session, timeout=timeout,
        )  # fmt: skip
        return reply["result"].get("value")


def _frames(tree: dict[str, Any]) -> list[str]:
    return [tree["frame"]["id"], *(f for c in tree.get("childFrames", ()) for f in _frames(c))]
