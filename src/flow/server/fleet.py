"""Which task works in which browser.

A task holds one or more browsers and lends each of them to one session at a time: to the
task's own session, or to a helper. The main browser is the one that keeps logins; a task that
may use them gets it if it is free, and a copy of its logins otherwise. A task with limits, such
as certain sites or certain logins only, always gets the copy.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from .sandbox import Sandbox, SandboxError
from .sessions import Session

log = logging.getLogger("flow.fleet")

MAIN = "main"
KEEP_OPEN_S = 600  # how long the browsers of a finished task stay, for a look or a follow-up


def limited(task: Session) -> bool:
    """Whether a task may do less than the main browser can. That one is the user's own."""
    return bool(not task.logins or task.sites or task.login_sites or task.use_sites)


@dataclass
class Lease:
    browser: str
    task: Session | None = None  # who holds it
    user: Session | None = None  # who works in it at the moment
    shown: str = ""  # the session whose work it shows
    since: float = field(default_factory=time.monotonic)
    held: bool = False  # the user shows something in it, and must not be disturbed

    @property
    def idle(self) -> bool:
        """Nobody works in it, and nobody is about to."""
        return self.user is None and not self.held and not (self.task and self.task.busy)


class Fleet:
    def __init__(self, sandbox: Sandbox, family: list[Fleet] | None = None) -> None:
        self.sandbox = sandbox
        self.family = [] if family is None else family  # of everybody who shares the sandbox
        self.family.append(self)
        self.leases: dict[str, Lease] = {MAIN: Lease(MAIN)}
        self.maximum = 1
        self._opening = 0
        self._closing = 0
        self._changed = asyncio.Event()
        self._photos: dict[str, tuple[float, bytes]] = {}

    @property
    def taken(self) -> int:
        """How many browsers there are, whoever has them."""
        return sum(len(one.leases) + one._opening + one._closing for one in self.family)

    def part(self) -> None:
        """This person has left."""
        self.family.remove(self)
        for one in self.family:
            one.wake()

    # -- borrowing ------------------------------------------------------------------------

    @contextlib.asynccontextmanager
    async def use(
        self, user: Session, *, wait: bool = True, photo: bool = True
    ) -> AsyncIterator[None]:
        """A browser for as long as the block runs. `user.browser` says which."""
        await self._acquire(user, wait)
        try:
            yield
        finally:
            try:
                with contextlib.suppress(SandboxError, OSError):
                    if photo:
                        user.save_photo(await self.sandbox.screenshot(user.browser))
            finally:
                self.release(user)

    async def _acquire(self, user: Session, wait: bool) -> None:
        task = user.lead or user
        status = user.status
        await self._refresh()
        if self.maximum <= len(self.family) and limited(task):
            raise SandboxError(
                "This needs a second browser, and the sandbox has room for one. See "
                "FLOW_SANDBOX_MEMORY in .env.example."
            )
        while (lease := self._pick(task, user)) is None:
            if self.taken < self.maximum:
                lease = await self._open(task, user)
                break
            spare = [
                (one, x) for one in self.family for x in one.leases.values()
                if x.idle and x.browser != MAIN
            ]  # fmt: skip
            if spare:
                fleet, oldest = min(spare, key=lambda x: x[1].since)
                await fleet.close(oldest)
                continue
            if not wait and not any(one._closing for one in self.family):
                raise SandboxError("All browsers are in use. Stop a task first.")
            user.set_status("queued")
            self._changed.clear()
            await self._changed.wait()
        previous = lease.task
        lease.task, lease.user, lease.shown = task, user, user.id
        user.browser = lease.browser
        if user.status != status:
            user.set_status(status)
        if previous is not task:
            self._show(previous)
        self._show(task)

    def _pick(self, task: Session, user: Session) -> Lease | None:
        own = [x for x in self.leases.values() if x.task is task and x.user is None and not x.held]
        for lease in own:
            if lease.browser == user.browser:
                return lease
        if own:
            return own[0]
        main = self.leases[MAIN]
        return main if main.idle and not limited(task) else None

    async def _open(self, task: Session, user: Session) -> Lease:
        self._opening += 1
        try:
            id = await self.sandbox.create_browser(
                logins=task.logins, sites=task.sites, login_sites=task.login_sites,
                use_sites=task.use_sites,
            )  # fmt: skip
            lease = self.leases[id] = Lease(id, task, user)
            return lease
        finally:
            self._opening -= 1

    async def reclaim(self, user: Session) -> None:
        """Back to work after others had the browser. Goes with an earlier release()."""
        await self._acquire(user, wait=True)

    def release(self, user: Session) -> None:
        for lease in self.leases.values():
            if lease.user is user:
                lease.user = None
                lease.since = time.monotonic()
        self.wake()

    def hold(self, browser: str) -> None:
        """Keep the tasks out of a browser until let_go()."""
        lease = self.leases.get(browser)
        if lease is None:
            raise SandboxError("This browser is not open any more.")
        if not lease.idle:
            raise SandboxError("A task uses this browser at the moment.")
        lease.held = True

    def let_go(self, browser: str) -> None:
        if lease := self.leases.get(browser):
            lease.held, lease.since = False, time.monotonic()
        self.wake()

    def wake(self) -> None:
        """Have those who wait for a browser look again."""
        for one in self.family:
            one._changed.set()

    # -- closing --------------------------------------------------------------------------

    async def close(self, lease: Lease) -> None:
        if self.leases.pop(lease.browser, None) is None:
            return
        self._show(lease.task)
        self._closing += 1  # it takes up room until it is gone
        try:
            with contextlib.suppress(SandboxError):
                await self.sandbox.remove_browser(lease.browser)
        finally:
            self._closing -= 1
            self.wake()

    async def close_all(self, task: Session) -> None:
        for lease in [x for x in self.leases.values() if x.task is task]:
            if lease.browser == MAIN:
                lease.task = None
                lease.shown = ""
            else:
                await self.close(lease)

    async def tidy(self) -> None:
        """Close browsers that nobody came back to, and notice those that are gone."""
        await self._refresh()
        now = time.monotonic()
        for lease in list(self.leases.values()):
            if lease.browser != MAIN and lease.idle and now - lease.since > KEEP_OPEN_S:
                await self.close(lease)

    async def tidy_forever(self) -> None:
        while True:
            await asyncio.sleep(30)
            try:
                await self.tidy()
            except SandboxError:
                pass  # it restarts
            except Exception:
                log.exception("could not close idle browsers")

    async def _refresh(self) -> None:
        """The sandbox may have been restarted, or have browsers from before we were."""
        known = set(self.leases)
        moving = self._opening or self._closing
        health = await self.sandbox.health(patience=30)
        if health is None:
            raise SandboxError("The sandbox is not reachable. See ./flow logs.")
        self.maximum = health["max_browsers"]
        running = {browser["id"] for browser in health["browsers"]}
        for id in known - running - {MAIN}:
            if lease := self.leases.pop(id, None):
                self._show(lease.task)
        if not (moving or self._opening or self._closing):
            for id in running - set(self.leases) - {MAIN}:
                with contextlib.suppress(SandboxError):
                    await self.sandbox.remove_browser(id)

    # -- looking --------------------------------------------------------------------------

    def _show(self, task: Session | None) -> None:
        """Tell those who watch a task which browsers it has."""
        if task is None:
            return
        task.windows = [
            {"browser": x.browser, "session": x.shown}
            for x in self.leases.values()
            if x.task is task
        ]
        task.publish_team()

    async def photo(self, session: Session) -> bytes | None:
        """What a session's browser shows, or showed last."""
        lease = self.leases.get(session.browser)
        if lease and lease.shown == session.id:
            taken, photo = self._photos.get(lease.browser, (0.0, b""))
            if time.monotonic() - taken < 1.5:
                return photo
            with contextlib.suppress(SandboxError):
                photo = await self.sandbox.screenshot(lease.browser)
                self._photos = {k: v for k, v in self._photos.items() if k in self.leases}
                self._photos[lease.browser] = (time.monotonic(), photo)
                return photo
        return session.photo()
