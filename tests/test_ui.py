"""The interface in a real browser, with a scripted model and without a sandbox."""

from __future__ import annotations

import asyncio
import contextlib

import pytest
import uvicorn
from playwright.async_api import async_playwright, expect

from .test_agent import TOKEN, ask, browsers, code, flow, sandbox, say  # noqa: F401
from .test_team import WHERE, Crew, delegate


@pytest.fixture
async def ui(flow, chrome):  # noqa: F811
    """A page that shows Flow. `ui.flow` is the server behind it."""
    server = uvicorn.Server(
        uvicorn.Config(flow.server.app(), port=0, log_level="error", timeout_graceful_shutdown=1)
    )
    server.capture_signals = contextlib.nullcontext
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    async with async_playwright() as playwright:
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
        await page.goto(f"http://127.0.0.1:{port}/login?token={TOKEN}")
        yield page
        await context.close()
    server.should_exit = True
    await serving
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
    await ui.get_by_label("Logins").select_option("Without logins")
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
    await ui.get_by_role("link", name="New", exact=True).click()
    await ui.reload()
    await expect(ui.locator("#fleet-count")).to_have_text("3 browsers")
    await expect(ui.get_by_label("Logins")).to_have_value("")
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

    await ui.get_by_role("link", name="Files").click()
    await expect(ui.locator("#files tbody tr")).to_have_count(2)


async def test_the_other_pages(ui):
    ui.flow.model = Crew([say("The answer is 42.")])
    await ui.get_by_label("Task", exact=True).fill("Find the number")
    await ui.get_by_role("button", name="Start").click()
    await expect(ui.locator("#task-state")).to_contain_text("Done")

    await ui.get_by_role("link", name="Tasks").click()
    await ui.get_by_label("Search tasks").fill("something else")
    await expect(ui.locator(".task-row")).to_have_count(0)
    await ui.get_by_label("Search tasks").fill("42")
    await expect(ui.locator(".task-row")).to_have_count(1)
    await ui.get_by_role("button", name="Delete Find the number").click()
    await expect(ui.locator("#task-list")).to_contain_text("No tasks yet")
    assert ui.flow.server.store.sessions == {}

    await ui.get_by_role("link", name="Browser").click()
    await expect(ui.locator("#browser-hint")).to_contain_text("Sign in to sites here")
    await ui.get_by_role("link", name="Models").click()
    await expect(ui.locator("#models")).to_contain_text("Up to 4")


async def test_without_a_model(ui):
    ui.flow.server.settings.models = []
    await ui.reload()
    await expect(ui.locator("#no-model")).to_be_visible()
    await ui.get_by_label("Task", exact=True).fill("Do something")
    await ui.get_by_role("button", name="Set up a model").click()
    await expect(ui.get_by_role("heading", name="Models")).to_be_visible()
    await ui.get_by_role("link", name="New", exact=True).click()
    await expect(ui.get_by_label("Task", exact=True)).to_have_value("Do something")
