"""Signing in with saved passwords, and holding back important clicks, in a real Chrome."""

from __future__ import annotations

import contextlib
import json
import time
import urllib.request

import pytest
from playwright.async_api import async_playwright

from flow.sandbox.devtools import DevTools, devtools
from flow.sandbox.guard import Guard, Rules
from flow.sandbox.passkeys import Keyring
from flow.sandbox.settings import belongs, site_of
from flow.sandbox.signin import Login, enter_code, sign_in

from .site import CODE, PASSWORD, USER, serve


@pytest.fixture
def site():
    server = serve()
    yield server
    server.shutdown()


@contextlib.asynccontextmanager
async def looking(chrome: str):
    """Playwright's view of the browser, for as long as it is needed."""
    async with async_playwright() as playwright:
        yield (await playwright.chromium.connect_over_cdp(chrome)).contexts[0]


@pytest.fixture
async def window(chrome):
    """The browser that Flow signs in with. As in Flow, nobody else is connected meanwhile: Chrome
    holds every new tab until Playwright lets it go on, and would wait with it if that is slow."""
    first = {tab["id"] for tab in tabs(chrome)}
    async with DevTools(address(chrome)) as connection:
        await connection.send("Storage.clearCookies")
    yield chrome
    async with DevTools(address(chrome)) as connection:
        for tab in tabs(chrome):
            if tab["id"] not in first:
                await connection.send("Target.closeTarget", {"targetId": tab["id"]})


@pytest.fixture
async def browser(chrome):
    """A Playwright page, as the agent has it, and the address for the daemon."""
    async with async_playwright() as playwright:
        connection = await playwright.chromium.connect_over_cdp(chrome)
        context = connection.contexts[0]
        await context.clear_cookies()
        page = await context.new_page()
        page.chrome = chrome
        yield page
        for other in context.pages[1:]:
            await other.close()


def tabs(chrome: str) -> list[dict]:
    with urllib.request.urlopen(f"{chrome}/json/list") as reply:
        return [target for target in json.load(reply) if target["type"] == "page"]


def address(chrome: str) -> str:
    with urllib.request.urlopen(f"{chrome}/json/version") as reply:
        return json.load(reply)["webSocketDebuggerUrl"]


async def login(chrome: str, path: str, password: str = PASSWORD, code: str = "", site=None):
    port = path.split("/")[2].split(":")[1]
    saved = Login("127.0.0.1", USER, password, path, code)
    assert password not in repr(saved)
    result = await sign_in(address(chrome), [], saved)
    assert port in result["url"]
    return result


async def test_sign_in(window, site):
    base = f"http://127.0.0.1:{site.server_port}"
    # From the start page, where the form is behind a link
    result = await login(window, f"{base}/home")
    assert result["status"] == "signed_in", result
    assert site.log == ["login right"]
    async with looking(window) as context:
        page = await context.new_page()
        await page.goto(f"{base}/home")
        assert await page.inner_text("h1") == "Welcome Ada"


async def test_sign_in_from_another_page_and_when_it_is_not_needed(window, site):
    base = f"http://127.0.0.1:{site.server_port}"
    saved = Login("127.0.0.1", USER, PASSWORD, f"{base}/login")
    # The agent is on a page of the site that has no form
    result = await sign_in(address(window), [{"id": "x", "url": f"{base}/shop"}], saved)
    assert result["status"] == "signed_in", result
    result = await sign_in(address(window), [{"id": "x", "url": f"{base}/home"}], saved)
    assert result["status"] == "already", result
    assert site.log == ["login right"]


async def test_a_wrong_password_is_tried_once_and_removed(window, site):
    result = await login(window, f"http://127.0.0.1:{site.server_port}/login", "wrong")
    assert (result["status"], result["detail"]) == ("rejected", "Wrong password")
    assert site.log == ["login wrong"]
    script = "[...document.querySelectorAll('input')].map((input) => input.value).join()"
    async with looking(window) as context:
        values = [await page.evaluate(script) for page in context.pages]
    assert "," in values  # the form is still there, with both fields empty
    assert "wrong" not in "".join(values)


async def test_sign_in_with_several_steps(window, site):
    url = f"http://127.0.0.1:{site.server_port}/steps"
    result = await login(window, url)
    assert result["status"] == "needs_code", result
    result = await login(window, url, code=CODE)
    assert result["status"] == "signed_in", result
    assert site.log == ["steps right"]


async def test_a_connection_that_breaks_and_a_page_that_moves_on(window, site, monkeypatch):
    """This happens now and then on a slow line or computer. Once is no reason to give up."""
    site.drop = 1
    call, lost = DevTools.call, []

    async def sometimes(self, function, action, *arguments, **options):
        if action in ("user", "password") and action not in lost:
            lost.append(action)
            raise ValueError("Cannot find context with specified id")
        return await call(self, function, action, *arguments, **options)

    monkeypatch.setattr(DevTools, "call", sometimes)
    result = await login(window, f"http://127.0.0.1:{site.server_port}/steps", code=CODE)
    assert result["status"] == "signed_in", result
    assert site.log == ["steps right"] and lost == ["user", "password"] and site.drop == 0
    site.drop = 9
    result = await login(window, f"http://127.0.0.1:{site.server_port}/steps")
    assert result["status"] == "failed" and "did not open" in result["detail"], result


async def test_the_password_stays_away_from_other_sites(window, site):
    url = f"http://127.0.0.1:{site.server_port}/login"
    for name in ("example.com", "0.0.1"):
        result = await sign_in(address(window), [], Login(name, USER, PASSWORD, url))
        if name == "example.com":
            assert result["status"] == "elsewhere", result
    # A form elsewhere, reached through a redirect from the right site
    other = Login("localhost", USER, PASSWORD, url.replace("127.0.0.1", "localhost"))
    result = await sign_in(address(window), [], other)
    assert result["status"] in ("failed", "signed_in", "rejected")
    assert all(entry == "login right" for entry in site.log)


async def test_a_tab_that_does_not_answer_is_replaced(window, site, monkeypatch):
    send, sessions, slow = DevTools.send, [], []

    async def stuck(self, method, params=None, *, session="", timeout=10):
        if session and session not in sessions:
            sessions.append(session)
        if method == "Page.getFrameTree" and session == sessions[0]:
            raise TimeoutError("Chrome did not answer in time")
        began = time.monotonic()
        try:
            return await send(self, method, params, session=session, timeout=timeout)
        finally:
            if (took := time.monotonic() - began) > 1:
                slow.append((method, session and sessions.index(session), round(took, 1)))

    monkeypatch.setattr(DevTools, "send", stuck)
    before = len(tabs(window))
    result = await login(window, f"http://127.0.0.1:{site.server_port}/login")
    assert result["status"] == "signed_in", (result, slow)
    assert len(sessions) >= 2 and len(tabs(window)) == before + 1
    assert site.log == ["login right"]


def test_which_hosts_belong_to_a_site():
    assert belongs("accounts.example.com", "example.com")
    assert belongs("example.com", "example.com")
    for host in ("badexample.com", "example.com.evil.test", "com", ""):
        assert not belongs(host, "example.com")
    assert site_of(".www.shop.example.co.uk") == "example.co.uk"
    assert site_of("accounts.google.com") == "google.com"
    assert site_of("127.0.0.1") == "127.0.0.1"


@pytest.fixture
async def guard(browser):
    held: list[dict] = []
    guard = Guard(address(browser.chrome), held.append, Rules(clicks=True))
    guard.log = held
    await guard.arm()
    yield guard
    await guard.close()


async def test_important_clicks_wait_for_the_user(browser, site, guard):
    await browser.goto(f"http://127.0.0.1:{site.server_port}/shop")
    await browser.click("text=Search")
    await browser.click("#cart")
    await browser.click("#buy")
    await browser.click("#buy")  # it did not seem to work, so the agent tries again
    await browser.evaluate("document.querySelector('#order button').click()")
    await browser.wait_for_timeout(200)
    assert site.log == ["search", "cart"]
    assert [item["label"] for item in guard.log] == ["Buy now", "Place your order"]

    await guard.disarm()
    assert await guard.decide(guard.log[0]["id"], True)
    await browser.wait_for_timeout(200)
    assert site.log == ["search", "cart", "buy"]
    assert await guard.decide(guard.log[1]["id"], False)
    assert not await guard.decide(guard.log[1]["id"], True)  # only once
    await browser.wait_for_timeout(200)
    assert "order" not in site.log
    await browser.click("#order button")  # nobody is watching any more: this is the user
    await browser.wait_for_selector("text=Thank you")
    assert site.log[-1] == "order"


async def test_forms_and_messages_wait_too(browser, site, guard):
    await browser.goto(f"http://127.0.0.1:{site.server_port}/shop")
    await browser.press("#order input", "Enter")
    await browser.goto(f"http://127.0.0.1:{site.server_port}/shop?again")
    await browser.evaluate("document.querySelector('#order').requestSubmit()")
    popup = await browser.context.new_page()  # tabs that open later are watched as well
    await popup.goto(f"http://127.0.0.1:{site.server_port}/chat")
    await popup.type("#box", "hello")
    await popup.press("#box", "Enter")
    await popup.wait_for_timeout(200)
    assert site.log == []
    labels = [item["label"] for item in guard.log]
    assert labels == ["Place your order", "Place your order", "Send message"]
    await guard.disarm()
    assert not await guard.decide(guard.log[0]["id"], True)  # that page is gone
    assert await guard.decide(guard.log[1]["id"], True)
    assert await guard.decide(guard.log[2]["id"], True)
    await popup.wait_for_timeout(300)
    assert sorted(site.log) == ["order", "sent hello"]


async def test_a_lost_connection_is_an_error(chrome):
    async with DevTools(address(chrome)) as connection:
        assert (await connection.send("Browser.getVersion"))["product"]
        await connection._socket.close()
        with pytest.raises(ValueError):
            await connection.send("Browser.getVersion")
    with pytest.raises(ValueError):
        await devtools(address(chrome), "No.such")


async def test_a_passkey_is_made_and_used(window, site):
    """The user makes one in the window, and Flow signs in with it later."""
    base = f"http://localhost:{site.server_port}"
    ring = Keyring(address(window), [])
    await ring.open()
    async with looking(window) as context:
        page = await context.new_page()
        await page.goto(f"{base}/security")
        await page.get_by_text("Create a passkey").click()
        await page.get_by_text("Your passkey is ready").wait_for()
        [passkey] = ring.take_changed()
        assert (passkey["rpId"], passkey["userName"]) == ("localhost", "ada@example.com")
        assert passkey["privateKey"] and ring.take_changed() == []
        other = await context.new_page()  # the user signs in with it in another tab
        await other.goto(f"{base}/passkey-login")
        await other.get_by_text("Sign in with a passkey").click()
        await other.get_by_text("Welcome Ada").wait_for()
        [used] = ring.take_changed()
        assert used["signCount"] == passkey.get("signCount", 0) + 1
        await ring.close()

    for path in ("/passkey-login", "/passkey-login?auto"):
        async with looking(window) as context:
            await context.clear_cookies()
        saved = Login("localhost", "", "", f"{base}{path}", passkeys=[used])
        assert passkey["privateKey"] not in repr(saved)
        result = await sign_in(address(window), [], saved)
        assert result["status"] == "signed_in", result
        [used] = result["passkeys"]
    assert site.log == ["passkey made", *["passkey right"] * 3]

    # Nothing of it is left for the agent
    script = """() => Promise.race([navigator.credentials.get({publicKey: {
        challenge: new Uint8Array(32)}}).then(() => "found", (error) => error.name),
        new Promise((done) => setTimeout(done, 1500, "nothing"))])"""
    async with looking(window) as context:
        page = await context.new_page()
        await page.goto(f"{base}/passkey-login")
        assert await page.evaluate(script) != "found"


async def test_a_code_is_typed_in_afterwards(window, site):
    base = f"http://127.0.0.1:{site.server_port}"
    result = await login(window, f"{base}/steps")
    assert result["status"] == "needs_code", result
    for code, status in (("999999", "wrong_code"), (CODE, "signed_in")):
        result = await enter_code(address(window), tabs(window), "127.0.0.1", code)
        assert result["status"] == status, result
    assert site.log == ["steps wrong", "steps right"]
