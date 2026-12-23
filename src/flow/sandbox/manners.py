"""How Flow behaves on the websites of others.

Sites count how many pages somebody asks for. They stop those who ask for too many at once, and even
more those who go on after they were told to wait. So all browsers share one pace for each site, and
when a site asks for a pause, it gets one from all of them.

A page that is a little too early waits before Chrome asks for it, whoever opened it: `goto()`, a
click or a script. If it takes longer, or a site has said that it was too much, Chrome shows a page
of Flow instead. It says when it goes on, and does so by itself. The site hears nothing until then.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import html
import ipaddress
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from .devtools import FAILURES
from .pages import Pages, host_of
from .settings import SEARCH_ENGINES, site_of

log = logging.getLogger("flow.manners")

HOLD_S = 20  # a page may wait this long unnoticed. Playwright gives up after 30 seconds.
PACES = {"careful": (10, 3), "normal": (24, 6), "off": (0, 0)}  # pages a minute, and in a row
SEARCHES = (8, 2)  # the same for search engines, which are much stricter
FIRST_PAUSE_S = 30  # if a site does not say how long. Then twice as long, and so on.
LONGEST_PAUSE_S = 24 * 3600
FORGIVEN_AFTER_S = 600
MAX_TABS = 8

# What the protection of a site says about its own answer. None of them is a limit.
CHECKS = {
    "cf-mitigated": ("challenge",),
    "x-amzn-waf-action": ("challenge", "captcha"),
    "x-vercel-mitigated": ("challenge",),
}
WALL_JS = (Path(__file__).parent / "wall.js").read_text()
WAITING = """<!doctype html><meta charset="utf-8"><meta name="flow-wait" content="{until}">
<title>Waiting for {host}</title><style>body{{font:16px system-ui;max-width:32em;margin:20vh auto;
padding:0 1em;color:#333}}@media(prefers-color-scheme:dark){{body{{background:#111;color:#ddd}}}}
</style><h1>Flow is waiting</h1><p>{why} Flow asks for this page again at {clock}.</p>
<script>setTimeout(() => location.reload(), {ms})</script>"""
RELOADS_LATE_S = 3  # by itself, as the REPL does so on time if it needs the page


def is_local(host: str) -> bool:
    """At home, or on this computer. Nobody counts there."""
    try:
        return not ipaddress.ip_address(host.strip("[]")).is_global
    except ValueError:
        return "." not in host.strip(".") or host.endswith((".local", ".internal", ".home.arpa"))


def searches(host: str) -> bool:
    return site_of(host) in {site_of(host_of(url)) for url in SEARCH_ENGINES.values()}


def seconds_in(header: str) -> float | None:
    """What `Retry-After` says: seconds, or a date."""
    with contextlib.suppress(ValueError):
        return max(0.0, float(header))
    with contextlib.suppress(ValueError, TypeError):
        return max(0.0, parsedate_to_datetime(header).timestamp() - time.time())
    return None


@dataclass
class Visits:
    """What is known about one site."""

    due: float = 0  # when the next page would come if all had kept their distance
    until: float = 0  # it wants to be left alone until then
    times: int = 0  # how often it had to say so lately
    since: float = 0  # when that changed


class Pace:
    """One for the whole installation, because all browsers come from the same address."""

    def __init__(self, speed: str = "normal", clock: Callable[[], float] = time.time) -> None:
        self.speed = speed  # one of PACES
        self.clock = clock
        self.sites: dict[str, Visits] = {}
        self.on_pause: Callable[[], None] = lambda: None

    def _of(self, host: str) -> Visits:
        if len(self.sites) > 2000:
            now = self.clock()
            self.sites = {s: v for s, v in self.sites.items() if max(v.due, v.until) > now}
        return self.sites.setdefault(site_of(host), Visits())

    def _distance(self, host: str, visits: Visits, speed: str = "") -> tuple[float, float]:
        """Seconds between two pages, and how much of it can be made up for by a few in a row."""
        pages, in_a_row = PACES.get(speed or self.speed, PACES["normal"])
        if pages and searches(host):
            pages, in_a_row = min(SEARCHES, (pages, in_a_row))
        if not pages and not visits.times:
            return 0, 0
        distance = 60 / (pages or 60) * 2 ** min(visits.times, 3)
        return distance, distance * max(0, in_a_row - 1)

    def wait(
        self, host: str, patience: float = HOLD_S, again: bool = False, speed: str = ""
    ) -> float:
        """How long the next page of a site has to wait. Up to `patience`, it takes its turn.

        `again`: it is the same page, which has had its turn before.
        """
        visits, now = self._of(host), self.clock()
        distance, spare = self._distance(host, visits, speed)
        wait = max(0.0, visits.until - now)
        if not again:
            wait = max(wait, visits.due - spare - now)
            if wait <= patience:
                # People are not as regular as a clock.
                visits.due = max(visits.due, now) + distance * random.uniform(0.8, 1.2)  # noqa: S311
        return wait

    def count(self, host: str, times: int) -> None:
        """Somebody has asked without a browser."""
        visits, now = self._of(host), self.clock()
        distance, _ = self._distance(host, visits)
        visits.due = max(visits.due, now) + distance / 4 * max(0, min(times, 100))

    def limited(self, host: str, after: float | None = None) -> float:
        """A site has had enough. Returns until when it is left alone."""
        visits, now = self._of(host), self.clock()
        if visits.until <= now:  # else it is about pages that were on their way already
            visits.times, visits.since = min(visits.times + 1, 6), now
        if after is None:
            after = min(FIRST_PAUSE_S * 2 ** (visits.times - 1), 900)
        else:  # some say a time that turns out to be too short
            after += min(after, 60) * (2 ** (visits.times - 1) - 1)
        until = now + min(after, LONGEST_PAUSE_S) + random.uniform(0.3, 1.5)  # noqa: S311
        visits.until = max(visits.until, until)
        _, spare = self._distance(host, visits)
        visits.due = max(visits.due, visits.until + spare)  # not many at once again
        log.info("%s wants a pause of %d s", site_of(host), visits.until - now)
        self.on_pause()
        return visits.until

    def fine(self, host: str) -> None:
        """A site has answered as usual."""
        visits, now = self._of(host), self.clock()
        if visits.times and now - max(visits.since, visits.until) > FORGIVEN_AFTER_S:
            visits.times, visits.since = visits.times - 1, now

    def pauses(self) -> dict[str, float]:
        """Sites that want to be left alone, and until when."""
        now = self.clock()
        return {site: visits.until for site, visits in self.sites.items() if visits.until > now}


@dataclass
class Shown:
    """The page in a tab."""

    url: str = ""
    status: int = 0
    check: str = ""  # what its protection has said


class Manners(Pages):
    """Looks after one browser. `active` tells whether an agent uses it now."""

    def __init__(
        self, url: str, pace: Pace, active: Callable[[], bool] = lambda: True,
        local: Callable[[str], bool] = is_local, speed: Callable[[], str] = lambda: "",
    ) -> None:  # fmt: skip
        super().__init__(url)
        self.pace = pace
        self.active = active
        self.local = local
        self.speed = speed
        self.shown: dict[str, Shown] = {}  # session of a tab -> its page
        self.checked: set[str] = set()  # sites that wanted to look at the browser first
        self.missed: dict[str, str] = {}  # pages that were not given out, and why
        self._held: dict[str, float] = {}  # session -> how long its page has waited so far

    async def _welcome(self, session: str, kind: str) -> None:
        """Only tabs matter here, not what is in them."""
        try:
            if kind == "page":
                self.shown[session] = Shown(self._targets[session].get("url", ""))
                await self.send(
                    session, "Fetch.enable",
                    patterns=[
                        {"urlPattern": "http*", "resourceType": "Document", "requestStage": stage}
                        for stage in ("Request", "Response")
                    ],
                )  # fmt: skip
        except FAILURES as error:
            log.debug("could not enter a tab: %s", error)
        finally:
            with contextlib.suppress(*FAILURES):
                await self.send(session, "Runtime.runIfWaitingForDebugger")

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        super().on_event(session, method, params)
        match method:
            case "Target.detachedFromTarget":
                self.shown.pop(params["sessionId"], None)
                self._held.pop(params["sessionId"], None)
            case "Fetch.requestPaused":
                self.start(self._quietly(self._meet(session, params)))

    async def _quietly(self, work: Any) -> None:
        try:
            await work
        except FAILURES as error:
            log.debug("a request went away: %s", error)

    async def _meet(self, session: str, params: dict[str, Any]) -> None:
        id, url = params["requestId"], params["request"]["url"]
        host, target = host_of(url), self._targets.get(session, {}).get("targetId")
        answered = "responseStatusCode" in params or "responseErrorReason" in params
        if params["frameId"] == target:  # and not a frame inside the page
            if answered and await self._look(session, params, host):
                return
            if not answered and self.active() and not self.local(host):
                again = "redirectedRequestId" in params
                if await self._hold(session, params, host, again):
                    return
        await self.send(session, "Fetch.continueRequest", requestId=id)

    async def _hold(self, session: str, params: dict[str, Any], host: str, again: bool) -> bool:
        """Before Chrome asks for a page. True if it does not ask at all."""
        held = self._held.get(session, 0) if again else 0
        wait = self.pace.wait(host, HOLD_S - held, again, self.speed())
        if wait > HOLD_S - held and params["request"]["method"] == "GET":
            await self._explain(session, params, host, time.time() + wait)
            return True
        self._held[session] = held + wait
        await asyncio.sleep(min(wait, HOLD_S))
        return False

    async def _look(self, session: str, params: dict[str, Any], host: str) -> bool:
        """After a site has answered. True if its answer is not shown."""
        url, status = params["request"]["url"], params.get("responseStatusCode", 0)
        headers = {h["name"].lower(): h["value"] for h in params.get("responseHeaders") or []}
        check = next((n for n, v in CHECKS.items() if headers.get(n, "").lower() in v), "")
        self.shown[session] = Shown(url, status, check)
        if check:
            self.checked.add(site_of(host))
            self.missed.setdefault(url, "check")
            return False
        after = headers.get("retry-after", "")
        if status != 429 and not (status == 503 and after):
            if 200 <= status < 400:
                self.missed.pop(url, None)
                self.pace.fine(host)
            return False
        if not self.active() or self.local(host):
            return False
        until = self.pace.limited(host, seconds_in(after) if after else None)
        if params["request"]["method"] != "GET":
            self.missed[url] = "limit"
            return False
        await self._explain(session, params, host, until)
        return True

    async def _explain(self, session: str, params: dict[str, Any], host: str, until: float) -> None:
        url = params["request"]["url"]
        self.missed[url] = "limit"
        self.shown[session] = Shown(url, 429)
        asked = self.pace.sites[site_of(host)].until > time.time()
        why = "has asked for a pause." if asked else "has given out many pages in a short time."
        body = WAITING.format(
            until=round(until, 1), host=html.escape(host), why=f"{html.escape(host)} {why}",
            clock=time.strftime("%H:%M:%S UTC", time.gmtime(until)),
            ms=round((min(until - time.time(), 7 * 86400) + RELOADS_LATE_S) * 1000),
        )  # fmt: skip
        await self.send(
            session, "Fetch.fulfillRequest", requestId=params["requestId"], responseCode=429,
            responseHeaders=[
                {"name": "Content-Type", "value": "text/html; charset=utf-8"},
                {"name": "Cache-Control", "value": "no-store"},
            ],
            body=base64.b64encode(body.encode()).decode(),
        )  # fmt: skip

    # -- walls ----------------------------------------------------------------------------

    def take_missed(self) -> dict[str, str]:
        """Pages that sites have kept to themselves since the last time."""
        missed, self.missed = self.missed, {}
        return missed

    async def walls(self) -> dict[str, dict[str, Any]]:
        """What stands in the way in each tab, by its target id. See wall.js."""
        tabs = [s for s, t in self._targets.items() if t["type"] == "page"][-MAX_TABS:]
        found = await asyncio.gather(*map(self._wall, tabs))
        return {
            self._targets[tab]["targetId"]: wall
            for tab, wall in zip(tabs, found, strict=True) if wall and tab in self._targets
        }  # fmt: skip

    async def _wall(self, session: str) -> dict[str, Any] | None:
        shown = self.shown.get(session) or Shown()
        try:
            async with asyncio.timeout(3):
                world = await self.send(
                    session, "Page.createIsolatedWorld",
                    frameId=self._targets[session]["targetId"], worldName="flow-look",
                )  # fmt: skip
                answer = await self.send(
                    session, "Runtime.evaluate", contextId=world["executionContextId"],
                    expression=f"({WALL_JS})({shown.status}, {bool(shown.check):d})",
                    returnByValue=True,
                )  # fmt: skip
        except (*FAILURES, KeyError):  # it is gone, or busy
            return None
        wall = answer.get("result", {}).get("value")
        return wall if isinstance(wall, dict) and wall.get("kind") else None
