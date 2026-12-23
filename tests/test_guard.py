"""What is held back or stopped in a real Chrome: payments, unclear buttons, sensitive sites, and
everything that a page may not send in a task that only reads there."""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from patchright.async_api import Error as PageError

from flow.sandbox.fence import Fence
from flow.sandbox.guard import Guard, Rules
from flow.sandbox.sensitive import kind_of

from .test_signin import address, browser, site  # noqa: F401


@pytest.fixture
async def watch(browser):  # noqa: F811
    """Guards with certain rules. What they hold back is in `log`."""
    guards = []

    async def watch(**rules) -> Guard:
        log: list[dict] = []
        guard = Guard(address(browser.chrome), log.append, Rules(clicks=True, **rules))
        guard.log = log
        guards.append(guard)
        await guard.arm()
        return guard

    yield watch
    for guard in guards:
        await guard.close()


async def test_a_payment_says_what_it_costs(browser, site, watch):  # noqa: F811
    guard = await watch(paying=True)
    await browser.goto(f"http://127.0.0.1:{site.server_port}/checkout")
    await browser.click("text=Confirm")
    await browser.wait_for_timeout(200)
    assert site.log == []
    [item] = guard.log
    assert (item["kind"], item["label"], item["money"], item["known"]) == (
        "click", "Confirm", "maybe", True
    )  # fmt: skip
    assert item["fields"] == [["Name", "Ada L."], ["Card", "••••"]]
    assert ["Total", "€ 1.254,90"] in [
        [before.split("\t")[0], line.split("\t")[-1]] for before, line in item["prices"][0]
    ] or any("1.254,90" in line for _, line in item["prices"][0])
    await guard.disarm()
    assert await guard.decide(item["id"], True)
    await browser.wait_for_timeout(200)
    assert site.log == ["confirmed"]


async def test_buttons_whose_words_say_nothing(browser, site, watch):  # noqa: F811
    guard = await watch(unknown=True)
    await browser.goto(f"http://127.0.0.1:{site.server_port}/letter")
    await browser.click("text=Off it goes")  # there is nothing to send yet
    await browser.wait_for_timeout(100)
    assert site.log == ["gone"] and guard.log == []
    await browser.fill("#text", "Dear Sir")
    await browser.fill("#find input", "words")
    await browser.click("#find button")  # a search is no message
    await browser.fill("#remark", "fine")
    await browser.click("#menu")
    await browser.click("text=Off it goes")
    await browser.click("#save")
    await browser.wait_for_timeout(200)
    assert site.log == ["gone", "found", "menu"]
    assert [(i["label"], i["known"]) for i in guard.log] == [("Off it goes", False), ("Aye", False)]
    assert guard.log[0]["fields"] == [["Text", "Dear Sir"]]
    await guard.disarm()

    # Once looked at, it is not reported again, and others are only reported if that is wanted.
    second = await watch(unknown=True, harmless=(guard.log[0]["key"], guard.log[1]["key"]))
    await browser.click("text=Off it goes")
    await second.disarm()
    third = await watch()
    await browser.click("#save")
    await browser.wait_for_timeout(200)
    assert second.log == third.log == [] and site.log[-2:] == ["gone", "saved"]


async def test_too_many_clicks_at_once(browser, site, watch):  # noqa: F811
    guard = await watch()
    await browser.goto(f"http://127.0.0.1:{site.server_port}/shop")
    await browser.evaluate("""() => { for (let n = 0; n < 7; n++) {
        const b = document.createElement("button"); b.textContent = "Send " + n;
        document.body.append(b); b.click(); } }""")
    await browser.wait_for_timeout(200)
    assert [bool(item["id"]) for item in guard.log] == [True] * 5 + [False] * 2


async def test_sensitive_sites_wait_for_a_yes(browser, site, watch):  # noqa: F811
    base = f"http://127.0.0.1:{site.server_port}"
    rules = {"visits": True, "more": ("127.0.0.1",)}
    guard = await watch(**rules)
    await browser.goto(f"{base}/set-login")  # nobody knows the user there yet
    assert guard.log == []
    with pytest.raises(Exception, match="ERR_BLOCKED_BY_CLIENT"):
        await browser.goto(f"{base}/home")
    [item] = guard.log
    assert item["kind"] == "visit" and item["label"] == "127.0.0.1" and item["why"] == "added"
    await guard.disarm()
    await browser.wait_for_url("chrome-error://**")  # it comes a moment after the refusal
    await browser.goto(f"{base}/home")  # this is the user, who may go anywhere
    allowed = await watch(**rules, approved=("127.0.0.1",))
    await browser.goto(f"{base}/shop")
    await allowed.disarm()
    assert allowed.log == []
    await browser.context.clear_cookies()
    saved = await watch(**rules, saved=("127.0.0.1",))
    with pytest.raises(Exception, match="ERR_BLOCKED_BY_CLIENT"):
        await browser.goto(f"{base}/shop")
    assert [item["kind"] for item in saved.log] == ["visit"]


def test_which_sites_are_sensitive():
    for host, kind in (
        ("www.sparkasse.de", "bank"), ("secure.chase.com", "bank"), ("ksk-reutlingen.de", ""),
        ("www.berliner-sparkasse.de", "bank"), ("online-banking.example.com", "bank"),
        ("paypal.com", "money"), ("notpaypal.com", ""), ("www.nhs.uk", "health"),
        ("elster.de", "state"), ("wikipedia.org", ""), ("shop.example.com", "added"), ("", ""),
        ("foodbank.org", ""), ("chase.com.evil.test", ""),
    ):  # fmt: skip
        assert kind_of(host, ["example.com"]) == kind, host


async def leaks(page, site, base: str, expected: int = 0) -> list[str]:  # noqa: F811
    """Everything that gets out of a page that tries all it can."""
    site.log.clear()
    await page.goto(f"{base}/leaks")
    ways = await page.evaluate("Object.keys(ways)", isolated_context=False)

    async def arrived(count: int) -> None:
        for _ in range(50):  # a Mac takes longer to find localhost, others to start a worker
            if len(site.log) >= count:
                return
            await page.wait_for_timeout(100)

    for way in ways:
        if way == "form":  # it leaves the page, and that ends what is still on its way
            await arrived(expected - 1)
        with contextlib.suppress(PageError):  # what it needs for that has been taken away
            await page.evaluate("(way) => { ways[way](); }", way, isolated_context=False)
        await page.wait_for_timeout(150)
    await page.wait_for_timeout(700)
    await arrived(expected)
    return sorted(site.log)


async def test_a_page_that_is_only_read_sends_nothing(browser, site):  # noqa: F811
    port = site.server_port
    everything = sorted([
        "fetch", "xhr", "put", "beacon", "worker", "shared", "service", "socket", "nested", "frame",
        "order",
    ])  # fmt: skip
    count = len(everything)
    assert await leaks(browser, site, f"http://127.0.0.1:{port}", count) == everything
    await browser.evaluate(
        "navigator.serviceWorker.getRegistrations().then((all) => all.map((r) => r.unregister()))"
    )
    fence = Fence(address(browser.chrome), ["localhost"])
    await fence.open()
    try:
        assert await leaks(browser, site, f"http://127.0.0.1:{port}") == []
        assert fence.take_stopped() == {"127.0.0.1": "POST"} and fence.take_stopped() == {}
        popup = await browser.context.new_page()  # opened later, and used at once
        assert await leaks(popup, site, f"http://127.0.0.1:{port}") == []
        await popup.goto(f"http://127.0.0.1:{port}/shop")  # reading works
        assert await popup.inner_text("#buy") == "Buy now"
        assert await leaks(popup, site, f"http://localhost:{port}", count) == everything
    finally:
        await fence.close()
    hung_up = asyncio.create_task(fence.closed())
    await asyncio.wait_for(hung_up, 5)
