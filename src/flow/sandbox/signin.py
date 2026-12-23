"""Sign in to a site with a saved password or passkey that the agent never gets to see.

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
from .passkeys import Passkey, clean, plug_in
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
    passkeys: list[Passkey] = field(default_factory=list, repr=False)


def _is_page_of(url: str, site: str) -> bool:
    parts = urlsplit(url)
    local = parts.hostname in ("localhost", "127.0.0.1")
    return (parts.scheme == "https" or local) and belongs(parts.hostname or "", site)


class Form:
    """A tab with a sign-in form."""

    def __init__(self, chrome: DevTools, session: str, site: str, target: str = "") -> None:
        self.chrome = chrome
        self.session = session
        self.site = site
        self.target = target
        self.used: dict[str, Passkey] = {}  # passkeys that the page has asked for
        self.waiting_for = ""  # why it has not gone on yet
        chrome.on_event = self._on_event

    def _on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        if method == "WebAuthn.credentialAsserted" and session == self.session:
            passkey = clean(params["credential"])
            self.used[passkey["credentialId"]] = passkey

    async def move(self, target: str, passkeys: list[Passkey]) -> None:
        """To another tab."""
        attached = await self.chrome.send(
            "Target.attachToTarget", {"targetId": target, "flatten": True}
        )
        self.target, self.session = target, attached["sessionId"]

        async def send(method: str, **params: Any) -> dict[str, Any]:
            return await self.chrome.send(method, params, session=self.session)

        if passkeys:
            await plug_in(send, passkeys)

    async def answers(self, timeout: float) -> bool:
        for _ in range(2):
            with contextlib.suppress(*FAILURES):
                await self.do("look", timeout=timeout)
                return True
        return False

    async def do(self, action: str, value: str = "", timeout: float = 10) -> Any:
        frame = await self.chrome.send(
            "Page.getFrameTree", session=self.session, timeout=timeout
        )  # fmt: skip
        world = await self.chrome.send(
            "Page.createIsolatedWorld",
            {"frameId": frame["frameTree"]["frame"]["id"], "worldName": "flow-sign-in"},
            session=self.session, timeout=timeout,
        )  # fmt: skip
        return await self.chrome.call(
            SCRIPT, action, self.site, value,
            session=self.session, context=world["executionContextId"], gesture=True,
            timeout=timeout,
        )  # fmt: skip

    async def type(self, what: str, value: str) -> bool:
        """Fill in a field. False if the page has been replaced in the meantime: look again."""
        with contextlib.suppress(*FAILURES):
            if await self.do(what, value, timeout=5):
                return True
        await asyncio.sleep(0.3)
        return False

    async def open(self, address: str) -> str:
        """Go to an address, once more if the connection breaks off. Returns the error."""
        for pause in (1, 0):
            reply = await self.chrome.send(
                "Page.navigate", {"url": address}, session=self.session, timeout=30
            )
            if not (error := reply.get("errorText", "")):
                break
            await asyncio.sleep(pause)
        return error

    async def look(self) -> dict[str, Any]:
        """What the page asks for. A page that is loading gets time to finish."""
        for attempt in range(40):
            try:
                # A page that is replaced at this moment never answers, but the next one does.
                state = await self.do("look", timeout=3)
            except FAILURES as error:
                self.waiting_for = f"The page does not respond: {error}"
            else:
                if state["ready"] or attempt > 30:
                    self.waiting_for = f"It stopped at {state['url']}"
                    return state
                self.waiting_for = f"{state['url']} did not finish loading"
            await asyncio.sleep(0.25)
        raise ValueError(self.waiting_for)

    async def press_enter(self) -> None:
        key = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "text": "\r"}
        for kind in ("keyDown", "keyUp"):
            await self.chrome.send(
                "Input.dispatchKeyEvent", {"type": kind, **key}, session=self.session, timeout=3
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
            if _changed(before, state):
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

    async def show_passkey(self, before: dict[str, Any]) -> None:
        """Let the page ask for a passkey, and wait for what it does with it."""
        if before["passkey"]:
            with contextlib.suppress(*FAILURES):  # the click may lead to another page at once
                await self.do("passkey")
        for _ in range(20):
            await asyncio.sleep(0.3)
            with contextlib.suppress(*FAILURES):
                if _changed(before, await self.look()):
                    break
        await asyncio.sleep(0.6)


def _changed(before: dict[str, Any], state: dict[str, Any]) -> bool:
    return any(state[k] != before[k] for k in ("url", "user", "password", "code"))


async def fill(form: Form, login: Login) -> dict[str, Any]:
    """Work through the form. Sends the password once: a second try could lock the account."""
    opened, sent = 0, set[str]()
    waits = 0
    while True:
        state = await form.look()
        answer = {"url": state["url"], "detail": state["trouble"]}
        asks = state["user"] or state["password"] or state["code"]
        proven = "password" in sent or form.used
        if not state["here"]:
            if proven:  # signed in, and sent on to where it belongs
                return {"status": "signed_in", **answer}
            return {"status": "elsewhere", **answer, "detail": state["host"]}
        if login.passkeys and "passkey" not in sent and (state["passkey"] or state["offers"]):
            sent.add("passkey")
            await form.show_passkey(state)
        elif state["code"] and not state["password"]:
            if not login.code or "code" in sent:
                return {"status": "needs_code", **answer}
            if not await form.type("code", login.code):
                continue
            sent.add("code")
            await form.send(state)
        elif state["password"]:
            if "password" in sent:
                return {"status": "rejected", **answer}
            if not login.password:
                return {"status": "no_password", **answer}
            if state["user"] and login.username:
                await form.type("user", login.username)
            if state["code"] and login.code:
                await form.type("code", login.code)
            if not await form.type("password", login.password):
                continue  # it has just moved on to another page
            sent.add("password")
            await form.send(state)
        elif proven and not asks:
            return {"status": "signed_in", **answer}
        elif state["user"]:
            if "user" in sent:
                return {"status": "rejected", **answer}
            if not await form.type("user", login.username):
                continue
            sent.add("user")
            await form.send(state)
        elif state["link"] and opened < 2:
            opened += 1
            with contextlib.suppress(*FAILURES):
                await form.do("open")
            await asyncio.sleep(1)
        elif waits < 12:  # forms that are put together by scripts take a moment
            waits += 1
            await asyncio.sleep(0.4)
        else:
            return {"status": "already" if state["out"] else "no_form", **answer}


async def _new_tab(chrome: DevTools) -> str:
    return (await chrome.send("Target.createTarget", {"url": "about:blank"}))["targetId"]


async def _open(form: Form, place: str, login: Login) -> str:
    """Open the page with the form. Returns what went wrong.

    Now and then, Chrome gets stuck on the way to the first page of a new tab, and nothing in this
    tab answers any more. Another one works then. Nothing has been typed in so far.
    """
    for patience in (3, 6):
        error = await form.open(place)
        if error or await form.answers(patience):
            return error
        log.warning("a tab does not answer, so another one takes its place")
        stuck = form.target
        await form.move(await _new_tab(form.chrome), login.passkeys)
        with contextlib.suppress(*FAILURES):
            await form.chrome.send("Target.closeTarget", {"targetId": stuck}, timeout=3)
    return await form.open(place)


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
        target = await _new_tab(chrome)
        for page in pages:
            if _is_page_of(page["url"], login.site) or page["url"] == "about:blank":
                with contextlib.suppress(*FAILURES):
                    await chrome.send("Target.closeTarget", {"targetId": page["id"]})
        form = Form(chrome, "", login.site)
        result: dict[str, Any] = {"status": "failed", "url": start, "detail": ""}
        try:
            async with asyncio.timeout(TIME_LIMIT_S):
                await form.move(target, login.passkeys)
                for place in places:
                    if error := await _open(form, place, login):
                        result["detail"] = f"The page did not open: {error}"
                        continue
                    result = await fill(form, login)
                    if result["status"] != "no_form":
                        break
        except FAILURES as error:
            result["detail"] = str(error) or f"It took too long. {form.waiting_for}".strip()
        finally:
            if result["status"] != "signed_in":
                with contextlib.suppress(*FAILURES):
                    await form.do("clear")
        # The security key goes with this connection, before the agent is let in again.
        return {**result, "passkeys": list(form.used.values())}


async def enter_code(url: str, pages: list[dict[str, Any]], site: str, code: str) -> dict[str, Any]:
    """Finish signing in: type a code into the tab that asks for it."""
    result = {"status": "failed", "url": "", "detail": "No page asks for a code."}
    async with DevTools(url) as chrome:
        for page in pages:
            if not _is_page_of(page["url"], site):
                continue
            target = {"targetId": page["id"], "flatten": True}
            attached = await chrome.send("Target.attachToTarget", target)
            form = Form(chrome, attached["sessionId"], site)
            state = await form.look()
            if not state["code"]:
                continue
            async with asyncio.timeout(TIME_LIMIT_S):
                await form.do("code", code)
                after = await form.send(state)
            status = "wrong_code" if after["code"] else "signed_in"
            return {"status": status, "url": after["url"], "detail": after["trouble"]}
    return result
