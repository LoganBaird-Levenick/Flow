"""The interface in a real browser, with a scripted model and without a sandbox."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx2 as httpx
import pytest
import uvicorn
from playwright.async_api import async_playwright, expect

from .test_agent import TOKEN, Script, ask, browsers, code, flow, sandbox, say  # noqa: F401
from .test_routines import script as save
from .test_rows import DOUBLE, Clerks
from .test_rows import save as save_row
from .test_show import STEPS, shown  # noqa: F401
from .test_team import WHERE, Crew, delegate
from .test_voice import listening  # noqa: F401
from .test_watch import picks  # noqa: F401

expect.set_options(timeout=20_000)  # GitHub's machines are slow, and do several of these at once


@contextlib.asynccontextmanager
async def serve(app):
    """Run a server for real. Returns its address."""
    server = uvicorn.Server(
        uvicorn.Config(app, port=0, log_level="error", timeout_graceful_shutdown=1)
    )
    server.capture_signals = contextlib.nullcontext
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    await serving


# How Flow names the browser of these tests
THIS = "Chrome on Mac" if sys.platform == "darwin" else "Chrome on Linux"


@pytest.fixture
async def ui(flow, chrome):  # noqa: F811
    """A page that shows Flow. `ui.flow` is the server behind it."""
    async with serve(flow.server.app()) as address, async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(chrome)
        context = await browser.new_context(viewport={"width": 1300, "height": 850})
        context.set_default_timeout(8000)
        page = await context.new_page()
        problems: list[str] = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.on(
            "console",
            lambda m: problems.append(m.text) if "Content Security Policy" in m.text else None,
        )
        page.flow = flow
        await page.goto(f"{address}/login?token={TOKEN}")
        yield page
        await context.close()
    assert problems == []


def latest(page):
    sessions = page.flow.server.store.sessions.values()
    return max((s for s in sessions if not s.parent), key=lambda s: s.created)


async def test_from_the_start_page_to_the_answer_of_a_team(ui):
    ui.flow.model = Crew(
        [delegate("a", "b", "c"), say("**a** wins")],
        a=[code(WHERE), say("a is 1")],
        b=[code(WHERE), say("b is 2")],
        c=[code(WHERE), say("c is 3")],
    )
    await ui.get_by_label("Task", exact=True).fill("Compare a, b and c")
    await expect(ui.get_by_role("radio")).to_have_count(4)  # as many as the sandbox allows
    await ui.get_by_role("radio", name="3 browsers").check()
    await expect(ui.locator("#fleet-count")).to_have_text("3 browsers")
    await ui.get_by_role("button", name="Logins:").click()
    await ui.get_by_role("menuitemradio", name="Without logins").click()
    await ui.get_by_role("button", name="Start").click()

    plan = ui.locator(".plan li")
    await expect(plan).to_have_count(3)
    await expect(plan.nth(1)).to_contain_text("b is 2")
    await expect(ui.locator("#log-slot .md").last).to_have_text("a wins")
    await expect(ui.locator("#task-state")).to_contain_text("Done")
    await expect(ui.locator(".tile")).to_have_count(3)
    session = latest(ui)
    assert (session.browsers, session.logins, session.model) == (3, False, "x")

    # Into one part and back
    await plan.nth(1).click()
    await expect(ui.locator("#side-head h2")).to_have_text("b")
    await expect(ui.locator(".tile.large")).to_have_count(1)
    await expect(ui.locator("#log-slot .log:visible")).to_contain_text("b is 2")
    await expect(ui.locator("#composer")).to_be_hidden()
    await ui.get_by_role("link", name="Continue in the main conversation").click()
    await expect(ui.locator("#composer")).to_be_visible()

    # The choice of browsers is remembered, and the task is in the lists
    await ui.get_by_role("link", name="New task").click()
    await ui.reload()
    await expect(ui.locator("#fleet-count")).to_have_text("3 browsers")
    await expect(ui.get_by_role("button", name="Logins: Without logins")).to_be_visible()
    await expect(ui.locator("#recent .task-card")).to_contain_text("a wins")


async def test_a_question_from_a_helper(ui):
    ui.flow.model = Crew(
        [delegate("a", "b"), say("all done")],
        a=[ask("Which **colour**?"), say("the red one")],
        b=[say("b is 2")],
    )
    await ui.get_by_label("Task", exact=True).fill("Compare a and b")
    await ui.get_by_role("radio", name="2 browsers").check()
    await ui.get_by_label("Task", exact=True).press("Enter")
    await ui.locator("#asks a", has_text="Which colour?").click()
    await ui.get_by_placeholder("Your answer").fill("red")
    await ui.get_by_role("button", name="Reply").click()
    await expect(ui.locator("#log-slot .log:visible")).to_contain_text("the red one")
    await ui.get_by_role("link", name="Back").click()
    await expect(ui.locator("#log-slot .log:visible")).to_contain_text("all done")
    assert latest(ui).helpers[0].outcome == "done"


async def test_steering_a_single_task(ui):
    ui.flow.model = Crew([code("import time; time.sleep(1)"), say("done")])
    await ui.get_by_label("Task", exact=True).fill("Wait a bit")
    await ui.get_by_role("button", name="Start").click()
    await ui.get_by_role("button", name="Take over").click()
    await ui.get_by_role("button", name="Hand back").click()
    await expect(ui.locator("#task-state")).to_contain_text("Done")
    await ui.get_by_role("tab", name="Python").click()
    await ui.get_by_label("Python code").fill("20 + 3")
    await ui.get_by_label("Python code").press("Enter")
    await expect(ui.locator(".cell").last).to_contain_text("23")

    ui.flow.model = Crew([code("import time; time.sleep(20)")])
    await ui.get_by_label("Message").fill("Again")
    await ui.get_by_label("Message").press("Enter")
    await ui.get_by_role("button", name="Stop", exact=True).click()
    await expect(ui.locator("#task-state")).to_contain_text("Stopped")


async def test_attached_files_do_not_replace_others(ui, workspace):
    (workspace / "list.csv").write_text("old")
    ui.flow.model = Crew([say("read")])
    await ui.locator("#attach-input").set_input_files(
        [{"name": "list.csv", "mimeType": "text/csv", "buffer": b"new"}]
    )
    await expect(ui.locator("#attached li")).to_have_count(1)
    await ui.get_by_label("Task", exact=True).fill("Read the list")
    await ui.get_by_role("button", name="Start").click()
    await expect(ui.locator("#task-state")).to_contain_text("Done")
    assert (workspace / "list.csv").read_text() == "old"
    assert (workspace / "list (2).csv").read_text() == "new"
    assert "list (2).csv" in latest(ui).user_messages[0]

    await ui.get_by_role("link", name="Files", exact=True).click()
    await expect(ui.locator("#files tbody tr")).to_have_count(2)


async def test_the_other_pages(ui):
    ui.flow.model = Crew([say("The answer is 42.")])
    await ui.get_by_label("Task", exact=True).fill("Find the number")
    await ui.get_by_role("button", name="Start").click()
    await expect(ui.locator("#task-state")).to_contain_text("Done")

    await ui.get_by_role("link", name="Tasks", exact=True).click()
    await ui.get_by_label("Search tasks").fill("something else")
    await expect(ui.locator(".task-row")).to_have_count(0)
    await ui.get_by_label("Search tasks").fill("42")
    await expect(ui.locator(".task-row")).to_have_count(1)
    await ui.get_by_role("button", name="Delete Find the number").click()
    await ui.get_by_role("dialog").get_by_role("button", name="Delete").click()
    await expect(ui.locator("#task-list")).to_contain_text("No tasks yet")
    assert ui.flow.server.store.sessions == {}

    await ui.get_by_role("link", name="Browser", exact=True).click()
    await expect(ui.locator("#browser-hint")).to_contain_text("Sign in to sites here")
    await ui.get_by_role("link", name="Settings").last.click()
    await expect(ui.locator("#models .item")).to_have_count(1)
    await ui.get_by_role("link", name="System", exact=True).click()
    await expect(ui.locator("#settings")).to_contain_text("Up to 4")


async def test_without_a_model(ui):
    ui.flow.server.settings.models = []
    await ui.reload()
    await expect(ui.locator("#no-model")).to_be_visible()
    await ui.get_by_label("Task", exact=True).fill("Do something")
    await ui.get_by_role("button", name="Set up a model").click()
    await expect(ui.get_by_role("heading", name="Your models")).to_be_visible()
    await ui.locator(".sidebar").get_by_role("link", name="New task").click()
    await expect(ui.get_by_label("Task", exact=True)).to_have_value("Do something")


async def test_the_limits_of_a_task_and_a_click_that_is_held(ui, browsers):  # noqa: F811
    browsers.holds = [{"id": "h1", "label": "Buy now", "url": "https://shop.test/cart"}]
    ui.flow.model = Crew([code("click(3)"), say("ordered")])
    await ui.get_by_role("button", name="Sites:").click()
    await ui.get_by_label("Open only these sites").fill("https://shop.test/x\npay.test")
    await ui.get_by_role("button", name="Apply").click()
    await expect(ui.get_by_role("button", name="Sites: Only shop.test and 1 more")).to_be_visible()
    await ui.get_by_label("Task", exact=True).fill("Buy it")
    await ui.get_by_label("Task", exact=True).press("Enter")

    card = ui.locator(".card")
    await expect(card).to_contain_text("Press “Buy now”?")
    await expect(card).to_contain_text("shop.test")
    await expect(ui.locator("#task-state")).to_contain_text("Needs you")
    await card.get_by_role("button", name="Allow").click()
    await expect(ui.locator("#task-state")).to_contain_text("Done")
    await expect(card).to_contain_text("You allowed it.")
    assert "press h1" in browsers.log
    assert latest(ui).sites == ["shop.test", "pay.test"]

    await ui.get_by_role("button", name="When Flow asks you").last.click()
    await ui.get_by_role("menuitemradio", name="At each step").click()
    await expect(ui.get_by_role("button", name="Asks at each step")).to_be_visible()
    assert latest(ui).approve == "each"


async def test_help_with_signing_in(ui, browsers):  # noqa: F811
    vault = ui.flow.server.vault
    vault.put({"site": "shop.test", "username": "me", "password": "pw"})
    await ui.get_by_role("link", name="Logins").click()
    helpers = ui.locator("#logins .item.wraps")
    await expect(helpers).to_have_count(3)
    await helpers.filter(has_text="Codes from your mail").get_by_role("button").click()
    await ui.get_by_label("Mail address").fill("me@outlook.com")
    await ui.get_by_label("Password", exact=True).fill("secret")
    await ui.get_by_role("button", name="Connect", exact=True).last.click()
    await expect(ui.get_by_text("Microsoft does not let programs")).to_be_visible()
    await ui.keyboard.press("Escape")

    key = {"credentialId": "c", "rpId": "shop.test", "privateKey": "P", "userName": "me"}
    await ui.get_by_role("button", name="Add a passkey").click()
    passkeys = ui.get_by_role("button", name="Passkeys")
    await expect(passkeys).to_have_attribute("aria-pressed", "true")
    await passkeys.click()
    await expect(passkeys).to_have_attribute("aria-pressed", "false")
    browsers.new_passkeys = [key]
    await passkeys.click()
    await expect(ui.get_by_text("Passkey for shop.test saved")).to_be_visible()
    await ui.get_by_role("link", name="Logins").click()
    await expect(ui.locator("#logins .item").first).to_contain_text("Passkey")
    assert browsers.browsers["main"].keyring is None  # it is put away with the window


async def test_logins_and_money_for_one_task(ui, browsers):  # noqa: F811
    for host in ("shop.test", "mail.test"):
        browsers.cookies.append({"domain": host, "name": "a", "value": "b"})
    order = {"id": "h1", "label": "Place order", "url": "https://shop.test/cart", "money": "yes",
             "prices": [[["Total", "€49.90"]]], "fields": [["Street", "Quay 14"]]}  # fmt: skip
    dear = {**order, "id": "h2", "prices": [[["Total", "€80.00"]]]}
    send = {"id": "h3", "label": "Send message", "url": "https://shop.test/chat", "key": "k"}
    browsers.holds = [order, dear, send, send]
    steps = [code(str(n), f"c{n}") for n in range(4)]
    ui.flow.model = Crew([*steps, say("ordered")])
    ui.flow.model.lead.looks = ["YES", "ASK\nNobody asked for a message.", "YES", "YES"]

    await ui.get_by_role("button", name="Logins:").click()
    await ui.get_by_role("menuitemradio", name="With some logins").click()
    await ui.get_by_role("checkbox", name="shop.test").check()
    await ui.get_by_role("button", name="Apply").click()
    await expect(ui.get_by_role("button", name="Logins: Login for shop.test")).to_be_visible()
    await ui.get_by_role("button", name="When Flow asks you").click()
    await ui.get_by_role("menuitem", name="Set a spending limit").click()
    await ui.get_by_label("Spend at most").fill("60")
    await ui.get_by_label("Currency").select_option("EUR")
    await ui.get_by_role("button", name="Apply").click()
    await ui.get_by_role("button", name="Sites:").click()
    await ui.get_by_label("Fill in and send only on these sites").fill("shop.test")
    await ui.get_by_role("button", name="Apply").click()
    await ui.get_by_label("Task", exact=True).fill("Order the lamp")
    await ui.get_by_role("button", name="Start").click()

    card = ui.locator(".card:not(.done)")
    await expect(card).to_contain_text("Press “Place order” for €49.90?")
    await expect(card).to_contain_text("Quay 14")
    await expect(card.get_by_role("combobox")).to_have_count(0)  # paying is allowed once
    await card.get_by_role("button", name="Allow").click()
    await expect(card).to_contain_text("Nobody asked for a message.")
    await card.get_by_label("How long this applies").select_option("Always on shop.test")
    await card.get_by_role("button", name="Allow").click()
    await expect(ui.locator("#task-state")).to_contain_text("Done")
    log = ui.locator("#log-slot")
    await expect(log).to_contain_text("Not pressed: “Place order” on shop.test.")
    await expect(log).to_contain_text("Pressed “Send message”, as you have allowed for good")
    await expect(ui.locator("#task-state")).to_contain_text("€49.90")
    session = latest(ui)
    assert (session.login_sites, session.use_sites) == (["shop.test"], ["shop.test"])
    assert (session.spend, session.spent) == ("60 EUR", {"EUR": "49.90"})

    await ui.get_by_role("link", name="Settings").click()
    await ui.get_by_role("link", name="Safety").click()
    rule = ui.locator(".item", has_text="Press “Send message”")
    await rule.get_by_role("button", name="Ask again").click()
    await expect(ui.locator("#page-settings")).to_contain_text("Nothing yet")
    await ui.get_by_label("Ask about these sites too").fill("https://club.test/login")
    await ui.get_by_role("button", name="Save").click()
    await expect(ui.get_by_label("Ask about these sites too")).to_have_value("club.test")
    await ui.get_by_text("Take a second look").click()
    await expect(ui.get_by_role("switch", name="Take a second look")).not_to_be_checked()
    for _ in range(50):
        if not ui.flow.server.safety["second_look"]:
            break
        await asyncio.sleep(0.05)
    assert ui.flow.server.safety["more"] == ["club.test"]


async def test_an_example_that_repeats(ui):
    script = "report([{'name': 'Lamp', 'price': 12}])"
    ui.flow.model = Crew([save(script), say("Every day, then.")])
    await ui.get_by_role("button", name="Watch a price").click()
    task = ui.get_by_label("Task", exact=True)
    assert await task.evaluate("(e) => e.value.slice(e.selectionStart, e.selectionEnd)") == (
        "[link to a product]"
    )
    await ui.get_by_role("button", name="Start routine").click()  # not before it is filled in
    await expect(ui.locator(".toast")).to_contain_text("in brackets")
    await task.fill("Watch the lamp")
    await ui.get_by_role("button", name="Start routine").click()

    await expect(ui.get_by_role("heading", name="Watch the lamp")).to_be_visible()
    await expect(ui.locator("#routines table")).to_contain_text("Lamp")
    await expect(ui.locator(".run")).to_have_count(1)
    [routine] = ui.flow.server.routines.store.routines.values()
    assert routine.script == script and routine.schedule["time"] == "08:00"

    await ui.get_by_role("button", name="Run now").click()
    await expect(ui.locator(".run")).to_have_count(2)
    await expect(ui.locator(".run").first).to_contain_text("by script")
    await ui.get_by_role("button", name="Edit").click()
    await ui.get_by_label("How often").select_option("every")
    await ui.get_by_label("Interval").select_option("Every 2 hours")
    await ui.get_by_role("button", name="Save").click()
    await expect(ui.locator("aside .facts-list")).to_contain_text("Every 2 hours")
    assert routine.schedule == {"every": 120}

    await ui.get_by_role("link", name="Routines").last.click()
    await ui.get_by_role("switch", name="Run “Watch the lamp”").uncheck()
    await expect(ui.locator(".routine")).to_contain_text("Paused")
    assert not routine.enabled


async def test_a_finished_task_becomes_a_routine(ui):
    ui.flow.model = Crew([say("There are 3."), save("report(3)"), say("Saved.")])
    await ui.get_by_label("Task", exact=True).fill("Count them")
    await ui.get_by_role("button", name="Start").click()
    await expect(ui.locator("#task-state")).to_contain_text("Done")
    await ui.get_by_role("button", name="More", exact=True).click()
    await ui.get_by_role("menuitem", name="Make this a routine").click()
    await ui.get_by_role("button", name="Make routine").click()
    await expect(ui.locator("#log-slot")).to_contain_text("Saved.")
    await ui.locator("#side-head").get_by_role("link", name="Routine").click()
    await expect(ui.get_by_role("heading", name="Count them")).to_be_visible()


async def test_logins(ui, browsers):  # noqa: F811
    await ui.get_by_role("link", name="Logins", exact=True).click()
    await ui.get_by_role("button", name="Add login").click()
    dialog = ui.get_by_role("dialog")
    await dialog.get_by_label("Site", exact=True).fill("https://www.shop.test/login")
    await dialog.get_by_label("User name or email").fill("ada")
    await dialog.get_by_label("Password", exact=True).fill("s3cret")
    await dialog.get_by_role("button", name="Save").click()
    item = ui.locator("#logins .item", has_text="shop.test")
    await expect(item).to_contain_text("ada")
    [entry] = ui.flow.server.vault.entries.values()
    assert ui.flow.server.vault.reveal(entry)["password"] == "s3cret"
    assert "s3cret" not in await ui.content()

    # Changing something else keeps the password
    await item.get_by_role("button", name="More about").click()
    await ui.get_by_role("menuitem", name="Edit").click()
    await dialog.get_by_label("User name or email").fill("grace")
    await dialog.get_by_role("button", name="Save").click()
    await expect(item).to_contain_text("grace")
    [entry] = ui.flow.server.vault.entries.values()
    assert ui.flow.server.vault.reveal(entry)["password"] == "s3cret"

    # Exports of other programs
    async with ui.expect_file_chooser() as chooser:
        await ui.get_by_role("button", name="Import passwords").click()
    await (await chooser.value).set_files(
        [
            {
                "name": "p.csv",
                "mimeType": "text/csv",
                "buffer": b"url,username,password\nhttps://b.test,b,pw",
            }
        ]
    )
    await expect(ui.locator("#toasts")).to_contain_text("1 login added")
    await expect(ui.locator("#logins .item:not(.wraps)")).to_have_count(2)

    browsers.cookies = [{"domain": ".mail.test", "name": "s", "value": "x"}]
    await ui.reload()
    signed_in = ui.locator("#logins .item", has_text="mail.test")
    await expect(signed_in).to_contain_text("Probably signed in")
    await signed_in.get_by_role("button", name="Sign out").click()
    await dialog.get_by_role("button", name="Sign out").click()
    await expect(signed_in).to_have_count(0)
    assert browsers.cookies == []


async def test_the_settings_of_the_browser(ui, browsers):  # noqa: F811
    own = await ui.evaluate(
        "[[...navigator.languages], Intl.DateTimeFormat().resolvedOptions().timeZone]"
    )  # which are taken over without asking for them
    for _ in range(50):
        if browsers.settings["matched"]:
            break
        await asyncio.sleep(0.1)
    assert [browsers.settings["languages"], browsers.settings["timezone"]] == own
    await ui.get_by_role("link", name="Browser", exact=True).click()
    await ui.get_by_role("tab", name="Settings").click()
    await ui.get_by_label("Languages").fill("de, en")
    await ui.get_by_label("Zoom").select_option("125%")
    await ui.get_by_role("radio", name="Dark").check()
    await ui.get_by_role("button", name="Save").click()
    await expect(ui.locator(".toast")).to_contain_text("Saved")
    saved = browsers.settings
    assert (saved["languages"], saved["zoom"], saved["theme"]) == (["de", "en"], 125, "dark")
    await ui.get_by_role("tab", name="Bring over").click()
    await expect(ui.locator("#import-code")).to_contain_text("/#")


async def test_alerts_and_connections(ui):
    await ui.goto(ui.url.split("#")[0] + "#/settings/alerts")
    await ui.locator(".item", has_text="Webhook").get_by_role("button", name="Set up").click()
    await ui.get_by_label("Address", exact=True).fill("http://127.0.0.1:1/hook")
    await ui.get_by_role("button", name="Save").click()
    await expect(ui.locator(".item", has_text="Webhook")).to_contain_text("127.0.0.1:1")
    await expect(ui.locator(".toast")).to_contain_text("That did not work")  # nobody is there
    await ui.get_by_role("switch", name="When a longer task is finished").uncheck()
    await ui.get_by_role("link", name="Agents").click()
    await expect(ui.locator("#settings")).to_contain_text("claude mcp add")
    assert not ui.flow.server.alerts.wanted("finished")


async def test_a_bot_in_telegram(ui):
    from .test_telegram import TOKEN, Service

    service, bot = Service(), ui.flow.server.telegram
    bot.transport = httpx.MockTransport(service)
    await ui.goto(ui.url.split("#")[0] + "#/settings/alerts")
    row = ui.locator(".item", has_text="Telegram")
    await row.get_by_role("button", name="Set up").click()
    await ui.get_by_label("Token").fill(TOKEN)
    await ui.get_by_role("button", name="Next").click()
    await expect(ui.get_by_role("img", name="A code with the address https://t.me")).to_be_visible()
    service.write(f"/start {bot.pairing.code}")
    await expect(row).to_contain_text("Anna and @my_flow_bot")
    await ui.get_by_role("button", name="More about Telegram").click()
    await ui.get_by_role("menuitem", name="Options").click()
    await ui.get_by_role("switch", name="Use my logins for tasks from there").uncheck()
    await ui.get_by_role("button", name="Done").click()
    assert ui.flow.server.settings.telegram["logins"] is False
    ui.flow.model = Script(say("**42**"))
    service.write("What is it?")
    await service.says("<b>42</b>")
    await bot.close()


MICROPHONE = """navigator.mediaDevices.getUserMedia = async () => {
  if (window.noMicrophone) throw new DOMException("", "NotFoundError");
  const context = new AudioContext(), tone = context.createOscillator();
  const out = context.createMediaStreamDestination();
  tone.connect(out); tone.start(); await context.resume();
  return out.stream;
}"""


async def test_speaking_instead_of_typing(ui, listening):  # noqa: F811
    from .test_voice import WEIGHTS, Shelf

    voice = listening(ui.flow.server.voice, here=False)
    voice.transport = httpx.MockTransport(Shelf())
    # Tells what kind of sound it was, instead of what was said.
    voice.command[-1] = voice.command[-1].replace(
        "data.decode()", "data[:4].decode()+str(len(data))"
    )
    await ui.evaluate(MICROPHONE)
    await ui.locator("#ask").get_by_role("button", name="Speak").click()
    await expect(ui.get_by_label("You speak")).to_have_value("en")  # what the browser speaks
    await ui.get_by_role("dialog").get_by_role("button", name="Download").click()
    await expect(ui.locator(".toast")).to_contain_text("Flow can listen now")
    assert (voice.folder / "small.bin").read_bytes() == WEIGHTS
    await ui.locator("#task").fill("Please")
    await ui.locator("#ask").get_by_role("button", name="Speak").click()
    await expect(ui.locator("#ask").get_by_role("timer")).to_have_text("0:01")
    await ui.get_by_role("button", name="Stop and write it down").click()
    await expect(ui.locator("#task")).to_have_value(re.compile(r"^Please RIFF\d{5} 1 en$"))
    size = int((await ui.locator("#task").input_value())[11:-5])
    assert 28_000 < size < 90_000  # a second or two, at 16 kHz and two bytes
    await ui.locator("#ask").get_by_role("button", name="Speak").click()
    await ui.get_by_role("button", name="Do not use it").click()
    await expect(ui.locator("#ask").get_by_role("timer")).to_be_hidden()
    await ui.evaluate("window.noMicrophone = true")
    await ui.locator("#ask").get_by_role("button", name="Speak").click()
    await expect(ui.locator(".toast").last).to_contain_text("has no microphone")
    await ui.goto(ui.url.split("#")[0] + "#/settings/models")
    row = ui.locator("#voice .item", has_text="Balanced")
    await expect(row).to_contain_text("In use")
    await ui.get_by_label("You speak").select_option("de")
    await row.get_by_role("button", name="Remove Balanced").click()
    await expect(row.get_by_role("button", name="Download")).to_be_visible()
    assert ui.flow.server.settings.voice["language"] == "de"


async def test_a_task_that_uses_a_calendar(ui):
    from .test_services import BACK, Calendar, Door, use

    door, calendar = Door(), Calendar()
    door.calendar.key = "nobody has this"
    door.about = {"registration_endpoint": None}
    ui.flow.server.safety.change({"second_look": False})
    base = ui.url.split("#")[0]
    async with serve(calendar.app) as plain, serve(door.calendar.app) as locked:
        await expect(ui.get_by_role("button", name="Services:")).to_be_hidden()
        await ui.goto(base + "#/settings/services")
        await ui.get_by_role("button", name="Connect Another service").click()
        await ui.get_by_label("Name", exact=True).fill("My calendar")
        await ui.get_by_label("Address", exact=True).fill(f"{plain}/mcp")
        await ui.get_by_role("dialog").get_by_role("button", name="Connect").click()
        await expect(ui.locator(".item", has_text="My calendar")).to_contain_text("2 tools")

        # One that needs a sign-in, at a place where Flow has to be registered by hand.
        await ui.get_by_role("button", name="Connect Another service").click()
        await ui.get_by_label("Name", exact=True).fill("Locked")
        await ui.get_by_label("Address", exact=True).fill(f"{locked}/mcp")
        await ui.get_by_role("dialog").get_by_role("button", name="Connect").click()
        await expect(ui.get_by_role("dialog")).to_contain_text(base + BACK.rsplit("/", 1)[1])
        await ui.get_by_label("Client ID").fill("mine")
        await ui.get_by_role("dialog").get_by_role("button", name="Sign in").click()
        await ui.wait_for_url(f"{locked}/authorize**")
        said = door.agree(ui.url)
        await ui.goto(f"{base}connected?{urlencode(said)}")
        await ui.wait_for_url(f"{base}#/settings/services")
        await expect(ui.locator(".item", has_text="Locked")).to_contain_text("2 tools")

        await ui.locator(".item", has_text="Locked").get_by_role("button", name="Tools").click()
        await ui.get_by_label("List events").select_option("off")
        await ui.get_by_role("button", name="Save").click()
        await expect(ui.get_by_role("dialog")).to_have_count(0)
        assert ui.flow.server.services.public()[0]["tools"][0]["rule"] == "off"

        await ui.goto(base + "#/")
        await ui.get_by_role("button", name="Services: No services").click()
        await ui.get_by_role("switch", name="My calendar").check()
        await ui.get_by_role("button", name="Apply").click()
        ui.flow.model = Script(use("my_calendar__create_event", title="Dentist"), say("Booked."))
        await ui.get_by_label("Task", exact=True).fill("Book the dentist")
        await ui.get_by_role("button", name="Start", exact=True).click()
        card = ui.locator(".card")
        await expect(card).to_contain_text("Create event in My calendar?")
        await expect(card).to_contain_text("Dentist")
        await card.get_by_role("button", name="Allow").click()
        await expect(ui.locator("#log-slot")).to_contain_text("Booked.")
        assert calendar.events == [{"title": "Dentist"}]
        await expect(ui.locator("#task-state")).to_contain_text("My calendar")


async def test_finding_things_and_the_theme(ui):
    await ui.keyboard.press("ControlOrMeta+k")
    await ui.get_by_role("combobox", name="Search").fill("zoom")
    await ui.keyboard.press("Enter")
    await expect(ui.get_by_label("Zoom")).to_be_visible()
    await ui.get_by_role("button", name="Theme").click()
    await ui.get_by_role("menuitemradio", name="Dark").click()
    await ui.reload()
    assert await ui.evaluate("document.documentElement.dataset.theme") == "dark"
    assert await ui.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(11, 17, 16)"


async def test_on_a_phone(ui):
    await ui.set_viewport_size({"width": 390, "height": 800})
    await expect(ui.get_by_role("link", name="Routines")).to_be_hidden()
    await ui.get_by_role("button", name="Menu").click()
    await ui.get_by_role("link", name="Routines").click()
    await expect(ui.get_by_text("Nothing repeats yet")).to_be_visible()
    await expect(ui.get_by_role("link", name="Logins", exact=True)).to_be_hidden()
    pages = ("", "tasks", "routines", "browser/settings", "browser/bring", "logins", "files")
    settings = ("models", "alerts", "services", "programs")
    for page in (*pages, *(f"settings/{name}" for name in settings)):
        await ui.goto(ui.url.split("#")[0] + f"#/{page}")
        await ui.wait_for_timeout(150)
        # Nothing may be wider than the screen
        wide = await ui.evaluate("""() => [document.documentElement, ...document.querySelectorAll(
          "main > .page, .scroll")].filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) =>
          [...e.querySelectorAll("*")].filter((c) => c.getBoundingClientRect().right > innerWidth)
            .map((c) => c.outerHTML.slice(0, 80)).slice(0, 5))""")
        assert not wide, (page, wide)


async def test_this_installation(ui, tmp_path):
    """The age of the browser, clean-up, and a backup that is saved and brought back."""
    address = ui.url.split("#")[0]
    await ui.goto(f"{address}#/settings/system")
    await expect(ui.locator("#settings .callout")).to_contain_text("./flow update")  # an old one
    await ui.get_by_label("Delete finished tasks").select_option("After a month")
    await expect(ui.locator("#toasts")).to_contain_text("Saved")
    assert ui.flow.server.settings.keep_days == 30

    ui.flow.server.vault.put({"site": "a.test", "username": "me", "password": "pw"})
    await ui.get_by_role("button", name="Save a backup").click()
    await ui.get_by_label("Password").fill("correct horse")
    await ui.get_by_label("Once more").fill("correct house")
    await ui.get_by_role("button", name="Save", exact=True).click()
    await expect(ui.locator("#toasts")).to_contain_text("two different passwords")
    await ui.get_by_label("Once more").fill("correct horse")
    async with ui.expect_download() as download:
        await ui.get_by_role("button", name="Save", exact=True).click()
    saved = tmp_path / "it.backup"
    await (await download.value).save_as(saved)
    ui.flow.server.vault.clear()

    await ui.get_by_role("button", name="Restore one").click()
    await ui.get_by_label("File", exact=True).set_input_files(saved)
    await ui.get_by_label("Password").fill("correct horse")
    await ui.get_by_role("button", name="Restore", exact=True).click()
    await expect(ui.locator("#toasts")).to_contain_text("1 logins")
    assert ui.flow.server.vault.find("a.test")


async def test_fetching_a_model(ui, monkeypatch):
    """The page follows a download to its end, and then the model is in use."""
    downloads = ui.flow.server.installation.downloads
    arrived = asyncio.Event()

    async def find():
        return [{"provider": "ollama", "base_url": "http://ollama:11434", "models": []}]

    async def pull(self, model):
        yield "Downloading", 2_100_000_000, 6_600_000_000
        await arrived.wait()

    monkeypatch.setattr(downloads, "find", find)
    monkeypatch.setattr("flow.server.downloads.Ollama.pull", pull)
    monkeypatch.setattr("flow.server.downloads.memory_of_machine", lambda: 16 * 10**9)
    await ui.goto(f"{ui.url.split('#')[0]}#/settings/models")
    row = ui.locator("#download .item", has_text="qwen3.5:9b")
    await expect(row).to_contain_text("Fits best")
    await ui.get_by_role("button", name="Download qwen3.5:9b").click()
    await expect(ui.locator("#download")).to_contain_text("2.1 GB of 6.6 GB")
    arrived.set()
    await expect(ui.locator("#toasts")).to_contain_text("qwen3.5:9b is ready")
    await expect(ui.locator("#models input:checked + .icon + span")).to_contain_text("qwen3.5:9b")


async def test_adding_a_phone(ui):
    address = ui.url.split("#")[0]
    await ui.goto(address + "#/settings/devices")
    await expect(ui.get_by_text(THIS)).to_be_visible()
    await ui.get_by_text("Another way, with an address of your own").click()
    await ui.get_by_label("Address").fill(address)
    await ui.get_by_role("button", name="Save").click()
    await expect(ui.get_by_text("The address is")).to_be_visible()
    await ui.get_by_role("button", name="Add a device").click()
    await expect(ui.locator("img.qr")).to_be_visible()
    code = await ui.locator("dialog .code").inner_text()

    other = await ui.context.browser.new_context()
    try:
        phone = await other.new_page()
        await phone.goto(address)
        await phone.get_by_label("Code or access key").fill(code)
        await phone.get_by_role("button", name="Sign in").click()
        await expect(phone.get_by_role("heading", name="This device")).to_be_visible()
        await expect(ui.locator("dialog")).to_have_count(0)  # noticed by itself
        devices = ui.locator(".item", has_text=THIS)
        await expect(devices).to_have_count(2)

        await ui.get_by_role("button", name=f"More about {THIS}").last.click()
        await ui.get_by_role("menuitem", name="Sign out").click()
        await ui.get_by_role("dialog").get_by_role("button", name="Sign out").click()
        await expect(devices).to_have_count(1)
        await phone.reload()
        await expect(phone.get_by_label("Code or access key")).to_be_visible()
    finally:
        await other.close()


async def test_allowing_a_step_from_a_notification(ui):
    """The part that runs in the browser when Flow is not open: sw.js."""
    await ui.context.grant_permissions(["notifications"])
    session = await ui.flow.begin("buy", code("1"), say("Bought."), approve=True)
    await ui.flow.until("waiting")

    cdp = await ui.context.new_cdp_session(ui)
    known = asyncio.get_running_loop().create_future()

    def on_registration(event):
        for one in event["registrations"]:
            if ui.url.startswith(one["scopeURL"]) and not known.done():
                known.set_result(one["registrationId"])

    cdp.on("ServiceWorker.workerRegistrationUpdated", on_registration)
    await cdp.send("ServiceWorker.enable")
    await ui.evaluate("navigator.serviceWorker.ready.then(() => 0)")
    message = {
        "web_push": 8030,
        "notification": {"title": "Needs you", "body": "x", "navigate": ui.url, "tag": "t"},
        "answer": {"session": session.id, "id": session.pending.id},
    }
    push = {"origin": ui.url.split("/#")[0], "registrationId": await known}
    await cdp.send("ServiceWorker.deliverPushMessage", {**push, "data": json.dumps(message)})

    titles = """async () => {
        const registration = await navigator.serviceWorker.ready;
        for (let i = 0; i < 400; i++) {  // the first one takes a while on a busy computer
            const [one] = await registration.getNotifications();
            if (one) return { title: one.title, actions: one.actions.map((a) => a.title) };
            await new Promise((done) => setTimeout(done, 50));
        }
    }"""
    assert await ui.evaluate(titles) == {"title": "Needs you", "actions": ["Allow", "Refuse"]}
    [worker] = [w for w in ui.context.service_workers if w.url.startswith(push["origin"])]
    await worker.evaluate("""async () => {
        const [notification] = await registration.getNotifications();
        dispatchEvent(new NotificationEvent("notificationclick", { notification, action: "yes" }));
    }""")
    await ui.flow.finish()
    assert ui.flow.events("decision")[0]["approved"]


async def test_what_a_routine_has_found(ui):
    """Its values as a chart, its script, its address, and the page of the day."""
    store, now = ui.flow.server.routines.store, time.time()
    desk = store.edit({"title": "Desk", "task": "Watch", "schedule": {"every": 60}, "zone": "UTC"})
    desk.set_script("report(1)", "agent")
    desk.runs = [
        {"session": "s", "started": now - 2, "finished": now, "outcome": "done", "how": "script",
         "changed": True, "summary": "price: 380, was 420"},
    ]  # fmt: skip
    desk.value = {"price": 380}
    for at, price in ((now - 7200, 420), (now - 3600, 420), (now - 1, 380)):
        entry = {"time": at, "session": "s", "outcome": "done", "value": {"price": price}}
        entry |= {"changed": price == 380, "summary": "price: 380, was 420"}
        store.history.add(desk.id, entry, None)
    store.save(desk)

    await ui.goto(f"{ui.url.split('#')[0]}#/routines/{desk.id}")
    chart = ui.locator(".plot svg")
    await expect(chart).to_be_visible()
    await expect(chart.locator(".end")).to_have_text("380")
    await chart.focus()
    await expect(ui.locator(".tip strong")).to_have_text("380")
    await chart.press("ArrowLeft")
    await expect(ui.locator(".tip strong")).to_have_text("420")
    await ui.get_by_text("As a table").click()
    await expect(ui.locator(".chart tbody tr")).to_have_count(3)
    async with ui.expect_download() as file:
        await ui.get_by_role("link", name="CSV").click()
    text = Path(await (await file.value).path()).read_text()
    assert text.count("420") == 2 and "price" in text

    # The script: change it, try it, save it
    await ui.get_by_role("button", name="Open the script").click()
    editor = ui.get_by_label("Script", exact=True)
    await expect(editor).to_have_value("report(1)")
    await editor.fill("report({'price': 350}, alert='Cheap')")
    await ui.get_by_role("button", name="Try it").click()
    await expect(ui.locator(".tried")).to_contain_text("It works")
    await expect(ui.locator(".tried")).to_contain_text("It would tell you: Cheap")
    assert desk.script == "report(1)" and desk.value == {"price": 380}
    await ui.get_by_role("button", name="Save").click()
    await expect(ui.get_by_text("Changed by you.")).to_be_visible()
    assert desk.script.startswith("report({'price': 350}")

    # Its address
    await ui.get_by_role("button", name="Make an address").click()
    address = await ui.locator(".snippet pre").first.inner_text()
    assert address.endswith(f"/hooks/{desk.id}/{ui.flow.server.routines.key(desk)}")
    await ui.get_by_role("button", name="Turn off").click()
    await expect(ui.get_by_role("button", name="Make an address")).to_be_visible()

    # The page of the day
    await ui.goto(f"{ui.url.split('#')[0]}#/today")
    await expect(ui.locator(".day h2")).to_have_text("Desk")
    await expect(ui.locator(".day .news")).to_contain_text("price: 380, was 420")
    await ui.get_by_role("button", name="Send me this").click()
    await ui.get_by_role("switch").check()
    await ui.get_by_label("At", exact=True).fill("19:15")
    await ui.get_by_role("button", name="Save").click()
    await expect(ui.get_by_role("button", name="Sent at 19:15")).to_be_visible()

    # Another one that comes after it
    ui.flow.model = Script(say("Nothing to do."), say("Nothing to do."))
    await ui.goto(f"{ui.url.split('#')[0]}#/")
    await ui.get_by_role("button", name="Repeat:").click()
    await ui.get_by_label("How often").select_option("after")
    await ui.get_by_role("button", name="Repeat", exact=True).click()
    await expect(ui.get_by_role("button", name="Repeat:")).to_contain_text("After “Desk”")


async def test_an_offer_to_repeat(ui):
    ui.flow.model = Script(code("1 + 1"), say("It costs 420 EUR."))
    ui.flow.model.checks = ["DONE\nREPEAT day"]
    await ui.get_by_label("Task", exact=True).fill("What does the desk cost?")
    await ui.get_by_role("button", name="Start").click()
    await ui.get_by_role("button", name="Every day…").click()
    await expect(ui.get_by_label("How often")).to_have_value("day")
    await ui.get_by_role("button", name="Cancel").click()
    await ui.get_by_role("button", name="Never offer this").click()
    await expect(ui.locator(".offer")).to_have_count(0)
    assert ui.flow.server.settings.results["offers"] is False
    await ui.reload()
    await expect(ui.locator("#log-slot .md")).to_have_text("It costs 420 EUR.")
    await expect(ui.locator(".offer")).to_have_count(0)


async def test_watching_a_part_of_a_page(ui, picks):  # noqa: F811
    await ui.get_by_role("link", name="Browser", exact=True).click()
    await ui.get_by_role("button", name="Watch a part of this page").click()
    form = ui.get_by_role("dialog", name="Watch this")
    await expect(form).to_contain_text("€420.00")
    await expect(form.get_by_label("Name")).to_have_value("Walnut desk on shop.test")
    await form.locator(".segments label", has_text="Table").click()
    await expect(form.get_by_label("Tell me")).not_to_contain_text("below")
    await form.locator(".segments label", has_text="This").click()
    await form.get_by_label("Tell me").select_option("below")
    await form.get_by_label("Amount").fill("400")
    ui.flow.model = Script(say("The page is gone."), say("The page is gone."))
    await form.get_by_role("button", name="Watch", exact=True).click()
    await expect(ui.locator("#routines-title")).to_have_text("Walnut desk on shop.test")
    [routine] = ui.flow.server.routines.store.routines.values()
    assert "now < 400.0" in routine.script and routine.schedule == {"every": 60}


async def test_details_for_forms(ui, browsers):  # noqa: F811
    await ui.get_by_role("link", name="Logins", exact=True).click()
    await ui.get_by_role("button", name="Add your details").click()
    form = ui.get_by_role("dialog", name="Add your details")
    await form.get_by_label("First name").fill("Ada")
    await form.get_by_label("Street and number").fill("Lange Gasse 12")
    await form.get_by_label("Country").select_option("DE")
    await form.get_by_role("button", name="Something of your own").click()
    await form.get_by_label("What it is").fill("Customer number")
    await form.get_by_label("Its value").fill("K-2207")
    await form.get_by_role("button", name="Save").click()
    block = ui.locator(".block", has_text="Your details for forms")
    await expect(block.locator(".item")).to_contain_text("Street and number")
    [one] = ui.flow.server.details.sets
    assert one["values"]["country"] == "Germany" and "Deutschland" in one["country_names"]

    # The question shows what would be filled in, and the record of the task does not have it.
    await block.get_by_role("button", name="More about Me").click()
    await ui.get_by_role("menuitem", name="Edit").click()
    form = ui.get_by_role("dialog", name="Your details")
    await expect(form.get_by_label("Country")).to_have_value("DE")
    await form.get_by_role("button", name="Cancel").click()
    held = {"kind": "details", "id": "details-1", "label": "shop.test", "profile": "Me",
            "url": "https://shop.test/", "fields": [["Your street", "street"]]}  # fmt: skip
    browsers.holds = [held]
    ui.flow.model = Script(code("1"), say("Done."))
    await ui.get_by_role("link", name="New task").click()
    await ui.get_by_label("Task", exact=True).fill("Order it")
    await ui.get_by_role("button", name="Start").click()
    card = ui.locator(".card", has_text="Fill in your details on shop.test?")
    await expect(card.locator("dd")).to_have_text("Lange Gasse 12")
    await card.get_by_role("button", name="Allow").click()
    await expect(card).to_contain_text("You allowed it")
    session = max(ui.flow.server.store.sessions.values(), key=lambda one: one.created)
    assert "Lange" not in str([e for e in session.events if e["type"] == "hold"])


async def test_showing_a_task_once(ui, shown):  # noqa: F811
    await ui.get_by_role("link", name="Routines", exact=True).click()
    await ui.get_by_role("link", name="Show it once").click()
    panel = ui.get_by_role("complementary", name="What Flow has seen")
    await expect(panel.locator("li")).to_have_text(["Open https://www.power.test/"])
    shown["steps"] = STEPS
    await expect(panel.locator("li")).to_have_count(7)
    await expect(panel.locator("li.left-out")).to_have_count(3)
    await expect(panel).to_contain_text("You have signed in to power.test")
    await panel.locator("li", has_text="Offers").hover()
    await panel.get_by_role("button", name="Leave out: Click “Offers”").click()
    await panel.get_by_role("button", name="Done").click()
    await panel.get_by_role("button", name="Only that it is done").click()
    form = ui.get_by_role("dialog", name="Save as a routine")
    await form.get_by_label("Name").fill("The bill")
    await form.locator("label.toggle", has_text="Try it now").click()
    await form.get_by_role("button", name="Save").click()
    await expect(ui.locator("#routines-title")).to_have_text("The bill")
    [routine] = ui.flow.server.routines.store.routines.values()
    assert "November" in routine.script and "Offers" not in routine.script
    await expect(panel).to_have_count(0)

    # Leaving the page ends it as well.
    await ui.get_by_role("link", name="Browser", exact=True).click()
    await ui.get_by_role("button", name="Show it once").click()
    await expect(panel).to_be_visible()
    await ui.get_by_role("link", name="Files", exact=True).click()
    await expect(panel).to_have_count(0)
    assert shown["asked"][-1][0] == "DELETE"


async def test_a_plan_before_the_start(ui):
    ui.flow.model = Script(code("print(1)"), say("All in prices.csv."), say("And again."))
    ui.flow.model.plans = ["1. Open the shop.\n2. Note the prices.\nQUESTION: Which one?",
                           "1. Open the other shop."]  # fmt: skip
    await ui.flow.http.put("/api/files/prices.csv", content=b"what,price\nsocks,5\n")
    await ui.get_by_label("Task", exact=True).fill("Collect the prices")
    await ui.get_by_role("button", name="Plan first").click()
    await ui.get_by_role("button", name="Start").click()

    card = ui.locator(".agree")
    await expect(card.locator("li")).to_have_text(["Open the shop.", "Note the prices."])
    await expect(card).to_contain_text("Which one?")
    await card.get_by_placeholder("Your answer").fill("The other one")
    await card.get_by_role("button", name="Answer").click()
    await expect(card.nth(1).locator("li")).to_have_text(["Open the other shop."])
    await expect(card.nth(0)).to_contain_text("An earlier plan")
    await card.nth(1).get_by_role("button", name="Edit").click()
    await card.nth(1).get_by_label("Steps, one per line").fill("Open the other shop.\nBuy nothing.")
    await card.nth(1).get_by_role("button", name="Start").click()
    await expect(card.nth(1)).to_contain_text("The plan you agreed to")
    await expect(card.nth(1).locator("li")).to_have_count(2)

    # Below the answer: its file, the film, and the same once more
    tools = ui.locator(".answer-tools")
    await expect(tools).to_be_visible()
    assert "2. Buy nothing." in ui.flow.model.seen[0][0].text
    await tools.get_by_role("button", name="prices.csv").click()
    dialog = ui.get_by_role("dialog")
    await expect(dialog.locator("tbody td")).to_have_text(["socks", "5"])
    await dialog.get_by_role("button", name="Close").click()
    await tools.get_by_role("button", name="Watch").click()
    await expect(dialog.locator("img")).to_be_visible()  # it plays until there is a page
    await ui.keyboard.press("Space")
    await expect(dialog.get_by_role("button", name="Play")).to_be_visible()
    await dialog.get_by_label("Step", exact=True).press("End")
    await expect(dialog.locator(".film-line")).to_contain_text("All in prices.csv.")
    await dialog.get_by_role("button", name="Close").click()

    await tools.get_by_role("button", name="Again").click()
    await ui.get_by_role("menuitem", name="With changes").click()
    await expect(ui.get_by_label("Task", exact=True)).to_have_value("Collect the prices")
    await expect(ui.get_by_role("button", name="Plan first")).to_have_attribute(
        "aria-pressed", "true"
    )
    await ui.get_by_role("button", name="Plan first").click()
    await ui.get_by_role("button", name="Start").click()
    await expect(ui.locator("#log-slot .md").last).to_have_text("And again.")


async def test_examples_of_your_own(ui, tmp_path):
    await ui.get_by_role("button", name="Add your own").click()
    dialog = ui.get_by_role("dialog")
    await dialog.get_by_label("Name").fill("Look up a word")
    await dialog.get_by_label("Task").fill("What does [word] mean in [language]?")
    await dialog.get_by_role("button", name="Save").click()
    own = ui.locator(".own")
    await own.get_by_role("button", name="Look up a word", exact=False).first.click()
    task = ui.get_by_label("Task", exact=True)
    assert await task.evaluate("t => t.value.slice(t.selectionStart, t.selectionEnd)") == "[word]"
    await ui.get_by_role("button", name="Start").click()
    await expect(ui.locator("#toasts")).to_contain_text("Fill in the part in brackets first.")

    await own.get_by_role("button", name="More about").click()
    async with ui.expect_download() as download:
        await ui.get_by_role("menuitem", name="Save as a file").click()
    file = tmp_path / "example.json"
    await (await download.value).save_as(file)
    await ui.wait_for_timeout(250)  # a menu does not open again with the click that closed it
    await own.get_by_role("button", name="More about").click()
    await ui.get_by_role("menuitem", name="Delete").click()
    await dialog.get_by_role("button", name="Delete").click()
    await expect(own).to_have_count(0)
    await ui.locator("#starters-tools input").set_input_files(file)
    await expect(own).to_contain_text("What does [word] mean in [language]?")


async def test_a_task_for_every_row(ui, tmp_path, monkeypatch):
    monkeypatch.setattr("flow.server.scripts.OPEN_TAB", "")
    monkeypatch.setattr("flow.server.scripts.CLOSE_TABS", "")
    script = "if given['Number'] == '3': raise ValueError('gone')\n" + DOUBLE

    def work(number, row):
        if number == 1:
            return [save(script), say("Done.")]
        return [save_row({"Double": 6}, "The page is gone, so this is a guess."), say("Done.")]

    ui.flow.model = Clerks(work)
    table = tmp_path / "firms.csv"
    table.write_text("Company,Number\nAcme,1\nBolt,2\nCog,3\nDent,4\n")
    await ui.locator("#attach-input").set_input_files(table)
    await expect(ui.locator("#each")).to_contain_text("4 rows: Company, Number")
    names = ui.get_by_role("switch", name="The first row has the names of the columns")
    await names.click()
    await expect(ui.locator("#each")).to_contain_text("5 rows: Column 1, Column 2")
    await names.click()
    await expect(ui.locator("#each")).to_contain_text("4 rows: Company, Number")
    await ui.get_by_label("Task", exact=True).fill("Double the number")
    await ui.get_by_role("button", name="Start 4 rows").click()

    rows = ui.locator("#rows tbody tr")
    await expect(ui.locator("#rows")).to_contain_text("All 4 rows are done")
    await expect(rows.nth(1)).to_contain_text("4")
    await expect(rows.nth(2)).to_contain_text("The page is gone")
    await expect(ui.locator(".log")).to_contain_text("2 of them needed no model")
    await ui.get_by_role("button", name="The script").click()
    await expect(ui.get_by_role("dialog")).to_contain_text("raise ValueError('gone')")
    await ui.keyboard.press("Escape")
    await rows.nth(2).get_by_role("button", name="More about row 3").click()
    await ui.get_by_role("menuitem", name="See what the agent did").click()
    await expect(ui.locator("#side-head")).to_contain_text("Cog")
    await expect(ui.locator("#watch")).to_be_visible()
    await ui.get_by_role("link", name="Back").click()
    await expect(ui.locator("#rows")).to_be_visible()
    await ui.get_by_role("button", name="Save the table").click()
    async with ui.expect_download() as download:
        await ui.get_by_role("menuitem", name="As CSV").click()
    assert (await download.value).suggested_filename == "firms - done.csv"

    # A task without a table does not show one.
    ui.flow.model = Script(say("Hello."))
    await ui.get_by_role("link", name="New task").click()
    await expect(ui.locator("#each")).to_be_hidden()
    await ui.get_by_label("Task", exact=True).fill("Say hello")
    await ui.get_by_role("button", name="Start", exact=True).click()
    await expect(ui.locator("#watch")).to_be_visible()
    await expect(ui.locator("#tab-rows")).to_be_hidden()


async def test_notes_on_sites(ui):
    await ui.goto(ui.url.split("#")[0] + "#/settings/sites")
    await ui.get_by_role("button", name="Write one").click()
    dialog = ui.get_by_role("dialog")
    await dialog.get_by_label("Site").fill("shop.example")
    await dialog.get_by_label("What an agent should know").fill(
        "The search needs the article number."
    )
    await dialog.get_by_role("button", name="Save").click()
    await expect(ui.locator("#page-settings")).to_contain_text("shop.example")
    notes = (await ui.flow.http.get("/api/notes")).json()
    assert "article number" in json.dumps(notes)


async def test_looking_into_files(ui):
    http = ui.flow.http
    await http.put("/api/files/notes.md", content=b"# Notes\n\nSome **words**")
    await http.put("/api/files/what.bin", content=b"\0\1")
    await ui.get_by_role("link", name="Files").click()
    dialog = ui.get_by_role("dialog")
    await ui.get_by_role("button", name="notes.md", exact=True).click()
    await expect(dialog.locator("h1, h2").last).to_have_text("Notes")
    await dialog.get_by_role("button", name="Close").click()
    await ui.get_by_role("button", name="what.bin", exact=True).click()
    await expect(dialog).to_contain_text("Flow cannot show this file")


async def test_in_another_language(ui):
    """Everything on a page, what the server says, and the page to sign in."""
    await ui.get_by_role("button", name="Language: English").click()
    await ui.get_by_role("menuitemradio", name="Deutsch").click()
    await expect(ui.get_by_role("heading", name="Was soll Flow tun?")).to_be_visible()
    assert await ui.evaluate("document.documentElement.lang") == "de"
    await expect(ui.get_by_role("button", name="Sprache: Deutsch")).to_be_visible()
    for _ in range(100):
        if ui.flow.server.settings.language == "de":
            break
        await asyncio.sleep(0.02)
    assert ui.flow.server.settings.language == "de"

    await ui.flow.begin("buy", code("1"), say("Gekauft."), approve=True)
    await ui.flow.until("waiting")
    await expect(ui.locator("#latest a")).to_have_attribute("title", "buy (Braucht dich)")
    await ui.locator("#latest a").click()
    await expect(ui.locator("#page-task")).to_contain_text("Diesen Code ausführen?")
    await ui.get_by_role("button", name="Ausführen", exact=True).click()
    await expect(ui.locator("#log-slot")).to_contain_text("Gekauft.")

    wrong = """import("/static/dom.js").then(({ api }) =>
        api("PUT", "language", { language: "xx" }).catch((error) => error.message))"""
    assert await ui.evaluate(wrong) == "Wähle eine Sprache aus der Liste."

    # Without a key, in a browser that is set to German.
    german = await ui.context.browser.new_context(locale="de-AT")
    door = await german.new_page()
    await door.goto(ui.url.split("#")[0] + "login?code=wrong")
    await expect(door.get_by_role("heading", name="Bei Flow anmelden")).to_be_visible()
    await expect(door.get_by_role("button", name="Anmelden")).to_be_visible()
    await expect(door.locator(".hint")).to_contain_text("unter Einstellungen → Geräte.")
    await german.close()
