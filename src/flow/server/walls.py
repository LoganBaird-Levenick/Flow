"""What to do when a site shows something else than the page that was asked for.

- It wants to see a person: the user does that, once. Flow notices when it is done, and other tasks
  that wait at the same site go on as well.
- It wants a pause: Flow waits, if that does not take too long.
- It says no: then it is no. Whoever tries again and again makes it worse, for all other tasks too.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable

from .sandbox import CellResult, Sandbox, SandboxError
from .sessions import Session
from .vault import host_of

WAIT_S = 15 * 60  # for a pause that a site wants
ROUTINE_WAIT_S = 60 * 60  # nobody sits in front of it
ANSWER_S = 60 * 60  # a routine does not wait longer for the user than this
LOOK_EVERY_S = 1.5

PERSON = "{host} wants to see that you are a person. Please do that in the browser window."
SOLVED = "{host} wanted to see a person. The user has done that, and the page is open now."
UNSOLVED = (
    "{host} wants to see a person, and the user has not done that. Leave this site, and say what "
    "is missing."
)
SKIPPED = "{host} wants to see a person. The user did not do that, but said: {said}"
IN_A_FORM = (
    "There is a CAPTCHA{by} on this page, which only the user can solve. Do everything else on the "
    "page first. Then call ask_user, and send the form when the user is done."
)
WAITED = "{host} had asked for a pause, and Flow has waited. Open the page again."
PAUSED = (
    "{host} wants to be left alone for {minutes} more minutes. Do not ask it before that, not in "
    "another way either. Use another source, or tell the user what is missing."
)
REFUSED = (
    "{host} does not let Flow in. Do not try to get around that. If it has an official API or a "
    "feed for this, use that, or use another source. The user can also open the page in their "
    "own browser and hand it over with Flow's browser extension: say so if nothing else helps."
)
MISSED = "These pages were not given out, so nothing is known about them: {urls}"


def minutes(seconds: float) -> int:
    return max(1, round(seconds / 60))


class Walls:
    """For one browser of one task."""

    def __init__(
        self, session: Session, sandbox: Sandbox, run: Callable[[str], Awaitable[CellResult]]
    ) -> None:
        self.session = session
        self.sandbox = sandbox
        self.run = run  # code, in the browser of the task

    async def face(self, result: CellResult) -> list[str]:
        """Returns notes for the model.

        For scripts, `result.again` says that it is worth another try, and `result.blocked` why
        there is no result that anybody should trust.
        """
        notes: list[str] = []
        until, resting = 0.0, ""
        for wall in result.walls:
            host = host_of(wall["url"])
            if wall["kind"] in ("wait", "limit"):
                until, resting = max(until, wall.get("until") or 0), host
            elif not wall["active"]:
                continue
            elif not wall["whole"]:
                notes.append(IN_A_FORM.format(by=f" ({wall['by']})" if wall["by"] else ""))
            elif wall["kind"] == "refused":
                notes.append(REFUSED.format(host=host))
                result.blocked = f"{host} does not let Flow in."
            else:
                notes.append(await self._person(host, result))
        for page in result.missed:
            if page["kind"] == "limit":
                until, resting = max(until, page["until"]), host_of(page["url"])
        if resting:
            notes.append(await self._pause(resting, until, result))
        elif result.missed and not notes:
            urls = [page["url"] for page in result.missed]
            notes.append(MISSED.format(urls=", ".join(urls[:10])))
            result.blocked = f"{host_of(urls[0])} did not give out all pages."
        return notes

    # -- a pause --------------------------------------------------------------------------

    async def _pause(self, host: str, until: float, result: CellResult) -> str:
        left = until - time.time()
        most = ROUTINE_WAIT_S if self.session.origin == "routine" else WAIT_S
        if left > most:
            result.blocked, result.until = f"{host} wants to be left alone for a while.", until
            return PAUSED.format(host=host, minutes=minutes(left))
        if left > 0:
            self.session.emit("wait", host=host, seconds=round(left), until=until, why="limit")
            await asyncio.sleep(left + random.uniform(0.2, 2))  # noqa: S311
        result.again = True
        return WAITED.format(host=host)

    # -- a person -------------------------------------------------------------------------

    async def _stands(self, host: str) -> bool:
        """Whether a site still wants to see somebody."""
        return any(
            wall["whole"] and wall["kind"] in ("captcha", "check") and host_of(wall["url"]) == host
            for wall in await self.sandbox.walls(self.session.browser)
        )

    async def _person(self, host: str, result: CellResult) -> str:
        door = self.sandbox.doors[host]
        # One task asks after the other. Its user may well press the button in this window, though.
        turn = asyncio.create_task(door.acquire())
        gone = asyncio.create_task(self._gone(host))
        try:
            await asyncio.wait((turn, gone), return_when=asyncio.FIRST_COMPLETED)
            here = gone.done() and not gone.cancelled() and gone.exception() is None
            gone.cancel()
            said, solved = ("", True) if here else ("", await self._through_already(host, 600))
            if not solved:
                said, solved = await self._ask(host)
        finally:
            gone.cancel()
            if turn.done() and not turn.cancelled():
                door.release()
            turn.cancel()
        if solved:
            result.again = True
            return SOLVED.format(host=host)
        result.blocked = f"{host} wants to see a person."
        return SKIPPED.format(host=host, said=said) if said else UNSOLVED.format(host=host)

    async def _ask(self, host: str) -> tuple[str, bool]:
        """What the user has said, and whether the site is content."""
        session, id = self.session, f"person_{len(self.session.events)}"
        session.emit("ask", id=id, question=PERSON.format(host=host), host=host, person=True)
        looking = asyncio.create_task(self._look(host, id))
        try:
            answer = await session.wait_for_user("ask", id)
        finally:
            looking.cancel()
        said = str(answer.get("text") or "").strip()
        solved = bool(answer.get("solved")) or not await self._stands(host)
        session.emit("answer", id=id, text=said, solved=solved)
        return said, solved

    async def _through_already(self, host: str, seconds: float) -> bool:
        """Another task may have been let in while this one was waiting."""
        if not self.sandbox.opened.get(host, 0) > time.time() - seconds:
            return False
        await self.run("page.reload()")
        return not await self._stands(host)

    async def _gone(self, host: str) -> None:
        """Until the site is content with this browser."""
        times = 0
        while times < 2:  # between two pages, there is nothing in the way for a moment
            await asyncio.sleep(LOOK_EVERY_S)
            try:
                times = 0 if await self._stands(host) else times + 1
            except SandboxError:
                times = 0
        self.sandbox.opened[host] = time.time()

    async def _look(self, host: str, id: str) -> None:
        """Answer the question for the user as soon as the site is content, in any window."""
        began, known = time.monotonic(), self.sandbox.opened.get(host, 0)
        here = asyncio.create_task(self._gone(host))
        try:
            while not here.done():
                await asyncio.wait((here,), timeout=LOOK_EVERY_S)
                if not here.done() and self.sandbox.opened.get(host, 0) > known:
                    known = self.sandbox.opened[host]
                    if await self._through_already(host, 600):
                        break
                late = time.monotonic() - began > ANSWER_S
                if late and self.session.origin == "routine":
                    self.session.answer({"id": id, "text": ""})
                    return
        finally:
            here.cancel()
        self.session.answer({"id": id, "text": "", "solved": True})
