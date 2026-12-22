"""Sign in to a site with a saved password that the agent never gets to see.

The password comes from the control plane and goes straight into the page. No code of the agent
runs in this browser while that happens: `Browser.sign_in` ends it first. The form is opened in
a new tab as well, so that nothing the agent may have left in an old one is listening.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .devtools import FAILURES, DevTools
from .settings import belongs

log = logging.getLogger("flow.signin")

SCRIPT = (Path(__file__).parent / "signin.js").read_text()
TIME_LIMIT_S = 50
PATIENCE_S = 9  # for a page to react to a form that was sent


@dataclass(frozen=True)
class Login:
    site: str
    username: str
    password: str = field(repr=False)
    url: str = ""  # of the page with the form
    code: str = field(default="", repr=False)  # for two-factor authentication, if there is one


def _is_page_of(url: str, site: str) -> bool:
    parts = urlsplit(url)
    local = parts.hostname in ("localhost", "127.0.0.1")
    return (parts.scheme == "https" or local) and belongs(parts.hostname or "", site)


class Form:
    """A tab with a sign-in form."""

    def __init__(self, chrome: DevTools, session: str, site: str) -> None:
        self.chrome = chrome
        self.session = session
        self.site = site

    async def do(self, action: str, value: str = "") -> Any:
        frame = (await self.chrome.send("Page.getFrameTree", session=self.session))["frameTree"]
        world = await self.chrome.send(
            "Page.createIsolatedWorld",
            {"frameId": frame["frame"]["id"], "worldName": "flow-sign-in"},
            session=self.session,
        )
        return await self.chrome.call(
            SCRIPT, action, self.site, value,
            session=self.session, context=world["executionContextId"], gesture=True,
        )  # fmt: skip

    async def look(self) -> dict[str, Any]:
        """What the page asks for. A page that is loading gets time to finish."""
        for attempt in range(40):
            with contextlib.suppress(*FAILURES):
                state = await self.do("look")
                if state["ready"] or attempt > 30:
                    return state
            await asyncio.sleep(0.25)
        raise ValueError("the page does not respond")

    async def press_enter(self) -> None:
        key = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "text": "\r"}
        for kind in ("keyDown", "keyUp"):
            await self.chrome.send(
                "Input.dispatchKeyEvent", {"type": kind, **key}, session=self.session
            )

    async def send(self, before: dict[str, Any]) -> dict[str, Any]:
        """Submit what was typed, and wait until the page shows something else."""
        await asyncio.sleep(0.15)
        with contextlib.suppress(*FAILURES):  # the page may be gone before it answers
            await self.press_enter()
        started = time.monotonic()
        clicked = False
        while True:
            await asyncio.sleep(0.4)
            state = await self.look()
            if any(state[k] != before[k] for k in ("url", "user", "password", "code")):
                await asyncio.sleep(0.6)  # often the first of several steps
                return await self.look()
            waited = time.monotonic() - started
            if state["trouble"] and state["trouble"] != before["trouble"]:
                return state
            if waited > 2.5 and not clicked:
                clicked = True
                with contextlib.suppress(*FAILURES):
                    await self.do("submit")
            if waited > PATIENCE_S:
                return state


async def fill(form: Form, login: Login) -> dict[str, Any]:
    """Work through the form. Sends the password once: a second try could lock the account."""
    opened, sent = 0, set[str]()
    waits = 0
    while True:
        state = await form.look()
        answer = {"url": state["url"], "detail": state["trouble"]}
        asks = state["user"] or state["password"] or state["code"]
        if not state["here"]:
            if "password" in sent:  # signed in, and sent on to where it belongs
                return {"status": "signed_in", **answer}
            return {"status": "elsewhere", **answer, "detail": state["host"]}
        if state["code"] and not state["password"]:
            if not login.code or "code" in sent:
                return {"status": "needs_code", **answer}
            await form.do("code", login.code)
            sent.add("code")
            await form.send(state)
        elif state["password"]:
            if "password" in sent:
                return {"status": "rejected", **answer}
            if state["user"] and login.username:
                await form.do("user", login.username)
            if state["code"] and login.code:
                await form.do("code", login.code)
            if not await form.do("password", login.password):
                continue  # it has just moved on to another page
            sent.add("password")
            await form.send(state)
        elif "password" in sent and not asks:
            return {"status": "signed_in", **answer}
        elif state["user"]:
            if "user" in sent:
                return {"status": "rejected", **answer}
            await form.do("user", login.username)
            sent.add("user")
            await form.send(state)
        elif state["link"] and opened < 2:
            opened += 1
            await form.do("open")
            await asyncio.sleep(1)
        elif waits < 12:  # forms that are put together by scripts take a moment
            waits += 1
            await asyncio.sleep(0.4)
        else:
            return {"status": "already" if state["out"] else "no_form", **answer}


async def sign_in(url: str, pages: list[dict[str, Any]], login: Login) -> dict[str, Any]:
    """Sign in, given a browser's DevTools address and its tabs, the active one first."""
    current = pages[0]["url"] if pages else ""
    start = login.url or f"https://{login.site}/"
    if not _is_page_of(start, login.site):
        return {"status": "elsewhere", "url": start, "detail": urlsplit(start).hostname or ""}
    places = [start]
    if _is_page_of(current, login.site) and current != start:
        places.insert(0, current)  # the agent may have looked for the form already
    async with DevTools(url) as chrome:
        target = (await chrome.send("Target.createTarget", {"url": "about:blank"}))["targetId"]
        for page in pages:
            if _is_page_of(page["url"], login.site) or page["url"] == "about:blank":
                with contextlib.suppress(*FAILURES):
                    await chrome.send("Target.closeTarget", {"targetId": page["id"]})
        attached = await chrome.send("Target.attachToTarget", {"targetId": target, "flatten": True})
        form = Form(chrome, attached["sessionId"], login.site)
        result: dict[str, Any] = {"status": "failed", "url": start, "detail": ""}
        try:
            async with asyncio.timeout(TIME_LIMIT_S):
                for place in places:
                    reply = await chrome.send(
                        "Page.navigate", {"url": place}, session=form.session, timeout=30
                    )
                    if reply.get("errorText"):
                        result["detail"] = f"The page did not open: {reply['errorText']}"
                        continue
                    result = await fill(form, login)
                    if result["status"] != "no_form":
                        break
        except FAILURES as error:
            result["detail"] = str(error) or "It took too long."
        finally:
            if result["status"] != "signed_in":
                with contextlib.suppress(*FAILURES):
                    await form.do("clear")
        return result
