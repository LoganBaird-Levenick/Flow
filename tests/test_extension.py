"""The extension: it brings logins, bookmarks and settings into Flow, and the page that is open."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import httpx2 as httpx
import pytest
from playwright.async_api import async_playwright, expect

from flow.server.languages import known

from .conftest import find_chrome
from .test_agent import TOKEN, Script, browsers, flow, sandbox, say  # noqa: F401
from .test_browser import site  # noqa: F401
from .test_ui import serve

FOLDER = Path(__file__).parents[1] / "extension"


@pytest.fixture
def language():
    return "en-US"


@pytest.fixture
async def page(flow, tmp_path, language):  # noqa: F811
    """The page of the extension in a browser of its own. `page.code` is what the user pastes."""
    binary = find_chrome(chromium=True)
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
            tmp_path / "profile", executable_path=binary, headless=False, locale=language,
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
    await expect(page.locator("#bookmark-count")).to_have_text("1 bookmark, with its folder")

    await page.get_by_role("button", name="Show the sites").click()
    sites = page.locator("#list li")
    await expect(sites).to_have_count(2)
    await expect(sites.last).to_contain_text("Probably signed in")
    await expect(page.locator("#list :checked")).to_have_count(0)  # it is the user who chooses
    await page.get_by_label("Search sites").fill("mail")
    await page.get_by_role("checkbox", name="mail.test").check()
    await page.get_by_role("button", name="Bring over").click()
    await expect(page.locator("#result")).to_contain_text(
        "Done: signed in to 1 site, 1 new bookmark"
    )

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


@pytest.mark.parametrize("language", ["de-DE"])
async def test_in_german(page):
    """The page speaks the language of the browser, and so does what comes up later."""
    await expect(page.locator("html")).to_have_attribute("lang", "de")
    await expect(page.get_by_role("heading", level=1)).to_have_text("Meinen Browser mitbringen")
    await expect(page.locator("#bookmark-count")).to_have_text("Es gibt keine")
    await expect(page.locator("#settings-text")).to_contain_text("Englisch")
    await page.get_by_label("Verbindungscode").fill("http://localhost:7860")
    await page.get_by_role("button", name="Verbinden", exact=True).click()
    await expect(page.get_by_role("alert")).to_contain_text("Das ist kein Verbindungscode.")


def test_what_chrome_shows_of_it():
    """Its name in the list of extensions. Chrome takes no more than 132 characters about it."""
    folders = sorted((FOLDER / "_locales").iterdir())
    assert {folder.name.split("_")[0] for folder in folders} == set(known())
    for folder in folders:
        texts = json.loads((folder / "messages.json").read_text(encoding="utf-8"))
        assert set(texts) == {"name", "description", "title"}
        assert len(texts["description"]["message"]) <= 132


async def test_connecting_before_the_page_knows_whether_it_is_connected(page):
    """On a slow computer, Chrome takes a while to say what the extension has stored."""
    await page.add_init_script("""
        const get = chrome.storage.local.get.bind(chrome.storage.local);
        let first = true;
        chrome.storage.local.get = async (...what) => {
            const found = await get(...what);
            if (first) { first = false; await new Promise((done) => setTimeout(done, 1500)); }
            return found;
        };
    """)
    await page.reload()
    await page.get_by_label("Connection code").fill(page.code)
    await page.get_by_role("button", name="Connect", exact=True).click()
    await expect(page.locator("#connected")).to_contain_text("127.0.0.1")
    await page.wait_for_timeout(1600)
    await expect(page.locator("#connected")).to_be_visible()


async def test_logins_stay_fresh(page, flow, browsers):  # noqa: F811
    """A picked site is sent again after the user has signed in there anew."""
    context = page.context

    async def signed_in(value: str, on: str = "mail.test") -> None:
        await context.add_cookies(
            [
                {
                    "name": "sid",
                    "value": value * 20,
                    "domain": f".{on}",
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
    [fresh] = [s for s in (await flow.http.get("/api/browser/sites")).json() if s["fresh"]]
    assert fresh["site"] == "mail.test"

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


async def test_handing_over_a_page(page, flow, site, workspace):  # noqa: F811
    """The small window behind the icon, for the tab in front."""
    context = page.context
    shop = await context.new_page()
    await shop.goto(f"{site}/index.html")
    popup = await context.new_page()
    # In a test it is a tab of its own, so the tab in front has to be named.
    await popup.add_init_script(
        f"const real = chrome.tabs.query.bind(chrome.tabs);"
        f"chrome.tabs.query = () => real({{ url: '{site}/*' }});"
    )
    address = page.url.replace("page.html", "popup.html")
    await popup.goto(address)
    await expect(popup.locator("#cannot")).to_contain_text("you hand the page")
    await page.get_by_label("Connection code").fill(page.code)
    await page.get_by_role("button", name="Connect", exact=True).click()
    await expect(page.locator("#connected")).to_be_visible()

    await popup.goto(address)
    await expect(popup.locator("#title")).to_have_text(await shop.title())
    await expect(popup.get_by_role("switch")).not_to_be_checked()
    await shop.evaluate("getSelection().selectAllChildren(document.querySelector('h1'))")
    await popup.goto(address)
    await expect(popup.get_by_role("switch", name="text that you selected")).to_be_checked()
    await popup.get_by_role("button", name="Compare this with other shops").click()
    await context.request.get(
        f"{page.code.split('#')[0]}login?token={TOKEN}"
    )  # so that this browser is signed in to Flow
    async with context.expect_page() as opened:
        await popup.get_by_role("button", name="Continue in Flow").click()
    started = await opened.value
    task = started.get_by_label("Task", exact=True)
    await expect(task).to_have_value(re.compile(f"^Compare this.*“.+”: {re.escape(site)}", re.S))
    await expect(started.locator("#attached")).to_contain_text("127.0.0.1.md")
    assert started.url.endswith("/#/")
    flow.model = Script(say("Done."))
    await started.get_by_role("button", name="Start", exact=True).click()
    await expect(started.locator("#log-slot")).to_contain_text("Done.")
    [file] = workspace.rglob("127.0.0.1.md")
    assert (await shop.locator("h1").inner_text()) in file.read_text()


async def test_what_the_key_of_the_extension_opens(flow):  # noqa: F811
    key = {"Authorization": f"Bearer {flow.server.settings.token_for('import')}"}
    transport = httpx.ASGITransport(app=flow.server.app())
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as other:
        page = {"url": "https://shop.test/lamp", "title": "A  lamp", "task": "Compare"}
        given = await other.post("/api/import", json={"page": page}, headers=key)
        id = given.json()["page"]
        assert (await other.get(f"/api/handed/{id}", headers=key)).status_code == 401
        wrong = {"page": {"url": "javascript:alert(1)"}}
        assert (await other.post("/api/import", json=wrong, headers=key)).status_code == 400
    assert (await flow.http.get(f"/api/handed/{id}")).json()["title"] == "A lamp"
    assert flow.server.store.sessions == {}
    for _ in range(30):
        flow.server.personal.handed.put(page)
    assert (await flow.http.get(f"/api/handed/{id}")).status_code == 404
