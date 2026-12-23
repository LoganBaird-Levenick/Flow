"""Sites that a task may use, and all others, which it may only read.

A page that is only to be read can be opened, scrolled and followed to the next one. What it cannot
do is send something: forms, uploads and every other request that is more than asking for a page
are stopped on their way out of the browser. So it does not matter whether the agent clicked, or
ran code in the page.

An address can still carry a few words with it, because reading a page means asking for it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

from .devtools import FAILURES
from .pages import Pages, host_of
from .settings import CHECKS, belongs, is_check

log = logging.getLogger("flow.fence")

READING = ("GET", "HEAD", "OPTIONS")
# Images, scripts, styles and fonts are always asked for with GET, so they need no look.
KINDS = ("Document", "XHR", "Fetch", "Ping", "CSPViolationReport", "Other")
# These send without a request that could be stopped here, so pages that are only read lose them.
CHANNELS = (
    "WebSocket", "WebSocketStream", "WebTransport", "RTCPeerConnection",
    "webkitRTCPeerConnection", "SharedWorker",
)  # fmt: skip
CUT = f"for (const name of {json.dumps(CHANNELS)}) delete globalThis[name];"
CUT_IN_PAGES = """(() => {
  let host = "";
  try { host = new URL([...location.ancestorOrigins].at(-1) || location.href).hostname; } catch {}
  if (SITES.some((site) => host === site || host.endsWith("." + site))) return;
  // The frame of a CAPTCHA has to work wherever it is.
  if (self !== top && CHECKS.some((url) => `${location.host}/`.endsWith(url) ||
      `${location.host}${location.pathname}`.startsWith(url))) return;
  CUT
  delete Navigator.prototype.serviceWorker;
})();"""


class Fence(Pages):
    """Stands around one browser for as long as it is open."""

    def __init__(
        self, url: str, sites: Iterable[str], checking: Callable[[str], bool] = lambda host: False
    ) -> None:
        """`checking`: whether a site is taking a look at the browser before it opens."""
        super().__init__(url)
        self.checking = checking
        self.sites = tuple(sites)
        self.stopped: dict[str, str] = {}  # host of the page -> method of the first request
        self._urls: dict[str, str] = {}

    def may_send(self, session: str) -> bool:
        """Whether the page that a session belongs to is one to be used."""
        while self._parents.get(session):
            session = self._parents[session]
        host = host_of(self._urls.get(session, ""))
        return any(belongs(host, site) for site in self.sites)

    def take_stopped(self) -> dict[str, str]:
        """What has been stopped since the last time."""
        stopped, self.stopped = self.stopped, {}
        return stopped

    async def enter(self, session: str, kind: str) -> None:
        target = self._targets[session]
        if kind in ("page", "iframe"):
            self._urls[session] = target.get("url", "")
            checks = [one if "/" in one else f"{one}/" for one in CHECKS]
            script = CUT_IN_PAGES.replace("SITES", json.dumps(self.sites))
            script = script.replace("CHECKS", json.dumps(checks)).replace("CUT", CUT)
            await self.send(session, "Page.enable")
            await self.send(
                session, "Page.addScriptToEvaluateOnNewDocument", source=script,
                runImmediately=True,
            )  # fmt: skip
            patterns = [{"urlPattern": "*", "resourceType": what} for what in KINDS]
            await self.send(session, "Fetch.enable", patterns=patterns)
        elif kind == "worker":  # its requests go through the page, but not its sockets
            if not self.may_send(session):
                await self.send(session, "Runtime.evaluate", expression=CUT)
            await self._attach(session)  # workers can have workers
        elif kind in ("shared_worker", "service_worker"):
            self._urls[session] = target.get("url", "")
            own = target.get("url", "").startswith("chrome-extension:")
            if not own and not self.may_send(session):
                await self.send("", "Target.closeTarget", targetId=target["targetId"])

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        super().on_event(session, method, params)
        match method:
            case "Page.frameNavigated" if not params["frame"].get("parentId"):
                self._urls[session] = params["frame"]["url"]
            case "Fetch.requestPaused":
                self.start(self._quietly(self._judge(session, params)))

    async def _judge(self, session: str, params: dict[str, Any]) -> None:
        id, method = params["requestId"], params["request"]["method"].upper()
        url = params["request"]["url"]
        # Cloudflare sends what its check has found out with a form, to the page itself.
        passes = (
            params["resourceType"] == "Document" and "__cf_chl_" in urlsplit(url).query
            and self.checking(host_of(url))
        )  # fmt: skip
        if method in READING or self.may_send(session) or is_check(url) or passes:
            await self.send(session, "Fetch.continueRequest", requestId=id)
            return
        top = session
        while self._parents.get(top):
            top = self._parents[top]
        self.stopped.setdefault(host_of(self._urls.get(top, "")) or "this page", method)
        await self.send(session, "Fetch.failRequest", requestId=id, errorReason="BlockedByClient")

    @staticmethod
    async def _quietly(work: Any) -> None:
        try:
            await work
        except FAILURES as error:
            log.debug("a request went away: %s", error)
