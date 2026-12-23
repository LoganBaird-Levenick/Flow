"""The extension that copies logins, bookmarks and settings from the user's browser into Flow."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from playwright.async_api import async_playwright, expect

from .conftest import find_chrome
from .test_agent import browsers, flow, sandbox  # noqa: F401
from .test_ui import serve

FOLDER = Path(__file__).parents[1] / "extension"


@pytest.fixture
async def page(flow, tmp_path):  # noqa: F811
    """The page of the extension in a browser of its own. `page.code` is what the user pastes."""
    binary = find_chrome()
    if binary is None:
        pytest.skip("Chrome is not installed")
    copy = tmp_path / "extension"
    shutil.copytree(FOLDER, copy)
    # Nobody is there to click on Chrome's own question for the permission.
    manifest = json.loads((copy / "manifest.json").read_text())
    manifest["host_permissions"] = manifest.pop("optional_host_permissions")
    (copy / "manifest.json").write_text(json.dumps(manifest))
    async with serve(flow.server.app()) as address, async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            tmp_path / "profile", executable_path=binary, headless=False, locale="de-DE",
            args=["--headless=new", "--no-sandbox", f"--disable-extensions-except={copy}",
                  f"--load-extension={copy}"],
        )  # fmt: skip
        context.set_default_timeout(8000)
        workers = context.service_workers
        worker = workers[0] if workers else await context.wait_for_event("serviceworker")
        page = await context.new_page()
        problems: list[str] = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        await page.add_init_script(
            "chrome.permissions.remove = async () => { window.gaveBack = true; };"
        )
        await page.goto(f"chrome-extension://{worker.url.split('/')[2]}/page.html")
        page.code = f"{address}/#{flow.server.settings.token_for('import')}"
        yield page
        await context.close()
    assert problems == []


async def test_bringing_over(page, browsers):  # noqa: F811
    await page.context.add_cookies([
        {"name": "sid", "value": "s" * 20, "domain": ".mail.test", "path": "/", "httpOnly": True},
        {"name": "lang", "value": "de", "domain": "mail.test", "path": "/"},
        {"name": "sid", "value": "t" * 20, "domain": "bank.test", "path": "/", "httpOnly": True},
    ])  # fmt: skip
    await page.evaluate("""async () => {
      const folder = await chrome.bookmarks.create({ parentId: "1", title: "Work" });
      const add = (parentId, title, url) => chrome.bookmarks.create({ parentId, title, url });
      await add(folder.id, "Wiki", "https://wiki.test/");
      await add("2", "Script", "javascript:alert(1)");
    }""")
    await page.reload()
    await page.get_by_label("Connection code").fill(page.code)
    await page.get_by_role("button", name="Connect", exact=True).click()
    await expect(page.locator("#connected")).to_contain_text("127.0.0.1")
    await expect(page.locator("#bookmark-count")).to_have_text("1 bookmark, with their folders")

    await page.get_by_role("button", name="Show the sites").click()
    sites = page.locator("#list li")
    await expect(sites).to_have_count(2)
    await expect(sites.last).to_contain_text("Probably signed in")
    await expect(page.locator("#list :checked")).to_have_count(0)  # it is the user who chooses
    await page.get_by_label("Search sites").fill("mail")
    await page.get_by_role("checkbox", name="mail.test").check()
    await page.get_by_role("button", name="Bring over").click()
    await expect(page.locator("#result")).to_contain_text("Done. Signed in to 1 site")

    assert {(c["name"], c["domain"]) for c in browsers.cookies} == {
        ("sid", ".mail.test"), ("lang", "mail.test")
    }  # fmt: skip
    assert browsers.bookmarks == {
        "bar": [{"title": "Work", "children": [{"title": "Wiki", "url": "https://wiki.test/"}]}],
        "other": [],
    }
    assert browsers.settings["languages"] and browsers.settings["timezone"]
    # Everything about the sites is gone afterwards, and so is the permission
    await expect(page.locator("#sites")).to_be_hidden()
    assert await page.evaluate("window.gaveBack") is True
    await page.reload()
    await expect(page.locator("#connected")).to_be_visible()


async def test_logins_stay_fresh(page, flow, browsers):  # noqa: F811
    """A picked site is sent again after the user has signed in there anew."""
    context = page.context

    async def signed_in(value: str, site: str = "mail.test") -> None:
        await context.add_cookies(
            [
                {
                    "name": "sid",
                    "value": value * 20,
                    "domain": f".{site}",
                    "path": "/",
                    "httpOnly": True,
                }
            ]
        )

    async def renew() -> None:  # what the alarm does
        await page.evaluate("import('./fresh.js').then((fresh) => fresh.renew())")

    await signed_in("a")
    await signed_in("x", "bank.test")
    await page.get_by_label("Connection code").fill(page.code)
    await page.get_by_role("button", name="Connect", exact=True).click()
    await page.get_by_role("button", name="Show the sites").click()
    await page.get_by_role("checkbox", name="mail.test").check()
    await page.get_by_role("switch", name="Keep these logins fresh").check()
    await page.get_by_role("button", name="Bring over").click()
    await expect(page.locator("#kept-list li")).to_contain_text("mail.test")
    assert (await page.evaluate("chrome.alarms.getAll()"))[0]["name"] == "fresh"
    assert list(flow.server.settings.fresh) == ["mail.test"]

    browsers.cookies.clear()
    await signed_in("y", "bank.test")
    await renew()
    assert browsers.cookies == []  # nothing new on the sites that were picked
    await signed_in("b")
    await page.wait_for_function("chrome.alarms.get('soon').then(Boolean)")
    flow.server.fleet.leases["main"].user = flow.server.store.create()  # a task has the browser
    await renew()
    assert browsers.cookies == [] and "is using your browser" in (
        await page.evaluate("chrome.storage.local.get('trouble')"))["trouble"]  # fmt: skip
    flow.server.fleet.leases["main"].user = None
    await renew()
    assert [c["value"] for c in browsers.cookies] == ["b" * 20]
    [site] = [s for s in (await flow.http.get("/api/browser/sites")).json() if s["fresh"]]
    assert site["site"] == "mail.test"

    await page.reload()
    await page.get_by_role("button", name="Stop for mail.test").click()
    await expect(page.locator("#kept")).to_be_hidden()
    assert await page.evaluate("chrome.alarms.getAll()") == [] and flow.server.settings.fresh == {}


async def test_a_wrong_code(page, browsers):  # noqa: F811
    field, connect = page.get_by_label("Connection code"), page.locator("#connect-button")
    problem = page.locator("#connect-problem")
    await field.fill("something else")
    await connect.click()
    await expect(problem).to_contain_text("not a connection code")
    await field.fill(page.code[:-4] + "0000")
    await connect.click()
    await expect(problem).to_contain_text("does not accept this code")
    await field.fill("http://127.0.0.1:1/#" + "a" * 40)
    await connect.click()
    await expect(problem).to_contain_text("does not answer")
    assert browsers.settings["languages"] == []
