"""The preloaded browser helpers, driven through the REPL against a real Chrome."""

from __future__ import annotations

import functools
import http.server
import json
import re
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from flow.sandbox.devtools import DevTools
from flow.sandbox.kernels import KernelConfig, KernelPool

from .test_kernel import run


@pytest.fixture(scope="module")
def site():
    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    handler = functools.partial(Handler, directory=Path(__file__).parent / "pages")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
async def pool(workspace, chrome):
    pool = KernelPool(KernelConfig(workspace=workspace, cdp_url=chrome))
    yield pool
    await run(pool, "for p in context.pages[1:]: p.close()\ngoto('about:blank')")
    await pool.close()


def element(state: str, label: str) -> int:
    """The id of the element called `label`."""
    match = re.search(rf'\[(\d+)\] \S+ "{re.escape(label)}"', state)
    assert match, f"{label!r} not in:\n{state}"
    return int(match[1])


async def test_page_state_lists_what_a_person_would_see(pool, site):
    state = (await run(pool, f"goto('{site}')"))["state"]
    assert f"URL: {site}/" in state and "Title: Widget shop" in state
    assert "# Widget shop" in state
    assert "Welcome to the best shop.\nOpen daily." in state
    assert 'link "Second page"' in state
    assert 'textbox "Search widgets" placeholder="blue widget"' in state
    assert 'select "Kind" value="All kinds" options=["All kinds", "Big ones"]' in state
    assert 'checkbox "I agree"' in state  # visually replaced by its label
    assert 'textbox(password) "Password" value="•••"' in state and "hunter2" not in state
    assert 'clickable "Clickable div"' in state
    assert "Blue | $3 |" in state
    assert "Shadow text" in state and 'button "Shadow button"' in state
    assert "--- inside iframe 'Payment frame'" in state and 'button "Pay now"' in state
    assert "cannot see me" not in state
    assert "Footer button" not in state and "Made in Utrecht" not in state  # below the fold


async def test_form_filling(pool, site):
    state = (await run(pool, f"goto('{site}')"))["state"]
    search, kind, agree = (element(state, x) for x in ("Search widgets", "Kind", "I agree"))
    code = f"select({kind}, 'Big ones')\nclick({agree})\nfill({search}, 'red', submit=True)"
    result = await run(pool, code)
    assert result["status"] == "ok", result["output"]
    assert "Searched red in b" in result["state"]
    assert 'checkbox "I agree" checked' in result["state"]
    assert element(result["state"], "Search widgets") == search  # ids are stable


@pytest.mark.parametrize(
    ("label", "after"),
    [
        ("Clickable div", "Div clicked"),
        ("Shadow button", "Shadow clicked"),
        ("Pay now", "Paid"),
    ],
)
async def test_clicks_reach_divs_shadow_dom_and_iframes(pool, site, label, after):
    state = (await run(pool, f"goto('{site}')"))["state"]
    assert after in (await run(pool, f"click({element(state, label)})"))["state"]


async def test_overlay_hides_what_is_behind_it(pool, site):
    state = (await run(pool, f"goto('{site}')"))["state"]
    link = element(state, "Second page")
    state = (await run(pool, f"click({element(state, 'Open overlay')})"))["state"]
    assert 'button "Close overlay"' in state and "covered by an overlay" in state
    assert 'link "Second page"' not in state
    blocked = await run(pool, f"click({link})")
    assert blocked["status"] == "error" and "intercepts pointer events" in blocked["output"]
    assert "Traceback" not in blocked["output"]


async def test_scrolling_and_reading(pool, site):
    await run(pool, f"goto('{site}')")
    assert "Footer button" in (await run(pool, "scroll('bottom')"))["state"]
    text = (await run(pool, "read()"))["output"]
    assert "Made in Utrecht" in text and f"[Second page]({site}/second.html)" in text
    found = (await run(pool, "read('utrecht')"))["output"]
    assert "Made in Utrecht" in found and "Welcome" not in found
    assert (await run(pool, "read('zebra')"))["output"].startswith("Nothing on the page")
    assert (await run(pool, "links()[0]"))["output"] == f"('Second page', '{site}/second.html')\n"


async def test_ids_as_models_write_them(pool, site):
    for form in ("{}", "'{}'", "'[{}]'", "[{}]"):
        state = (await run(pool, f"goto('{site}')"))["state"]
        link = form.format(element(state, "Second page"))
        assert "Title: Second" in (await run(pool, f"click({link})"))["state"], form
    wrong = await run(pool, "click([1, 2])")
    assert wrong["status"] == "error" and "numeric element id" in wrong["output"]


async def test_stale_ids_get_a_helpful_error(pool, site):
    state = (await run(pool, f"goto('{site}')"))["state"]
    link = element(state, "Second page")
    assert "Second page" in (await run(pool, f"click({link})"))["state"]
    stale = await run(pool, f"click({link})")
    assert stale["status"] == "error"
    assert "not on the page any more" in stale["output"] and "Traceback" not in stale["output"]
    assert "Title: Second" in stale["state"]  # and the current ids come along


async def test_popups_become_the_active_tab(pool, site):
    state = (await run(pool, f"goto('{site}')"))["state"]
    result = await run(pool, f"click({element(state, 'New tab')})")
    assert "Title: Second" in result["state"] and "A new tab opened" in result["state"]
    assert "* tab 1: 'Second'" in result["state"]
    assert "Title: Widget shop" in (await run(pool, "switch_tab(0)"))["state"]
    result = await run(pool, "close_tab(1)\nlen(context.pages)")
    assert result["output"] == "1\n"


async def test_follows_the_tab_the_human_switched_to(pool, site, chrome):
    await run(pool, f"goto('{site}')\ngoto('{site}/second.html', new_tab=True)")
    with urllib.request.urlopen(f"{chrome}/json/list") as reply:
        targets = json.load(reply)
    shop = next(t for t in targets if t["title"] == "Widget shop")
    urllib.request.urlopen(f"{chrome}/json/activate/{shop['id']}").close()
    assert "Title: Widget shop" in (await run(pool, "observe()"))["output"]


async def test_dialogs_are_dismissed_unless_accepted(pool, site):
    state = (await run(pool, f"goto('{site}')"))["state"]
    delete = element(state, "Delete")
    result = await run(pool, f"click({delete})")
    assert "confirm dialog: 'Delete it?'. It was dismissed" in result["state"]
    assert "kept" in result["state"]
    result = await run(pool, f"accept_dialogs()\nclick({delete})")
    assert "deleted" in result["state"]


async def test_upload(pool, site, workspace):
    (workspace / "note.txt").write_text("hello file")
    state = (await run(pool, f"goto('{site}')"))["state"]
    result = await run(pool, f"upload({element(state, 'Attachment')}, 'note.txt')")
    assert "File: hello file" in result["state"], result["output"]


async def test_raw_playwright_in_sync_and_async_style(pool, site):
    code = f"""
page.goto("{site}")
await page.get_by_label("Search widgets").fill("green")
with page.expect_popup() as popup:
    page.get_by_text("New tab").click()
print(popup.value.title())
async with page.expect_popup() as again:
    await page.get_by_text("New tab").click()
print((await again.value).url)
seen = []
note = lambda request: seen.append(request.url)
page.on("request", note)
page.reload()
print(len(seen) > 0, page.locator("nav a").count())
page.remove_listener("request", note); seen.clear(); page.reload(); print(seen)
"""
    result = await run(pool, code)
    assert result["output"] == f"Second\n{site}/second.html\nTrue 2\n[]\n", result["output"]


async def test_playwright_errors_are_short(pool, site):
    await run(pool, f"goto('{site}')")
    result = await run(pool, "page.click('#nope', timeout=300)")
    assert "TimeoutError" in result["output"] and len(result["output"]) < 700


async def test_screenshot_and_interrupt_mid_wait(pool, site):
    result = await run(pool, f"goto('{site}')\nscreenshot()")
    assert result["images"][0]["mime"] == "image/jpeg"
    result = await run(pool, "page.wait_for_selector('#nope', timeout=60000)", timeout=1)
    assert result["status"] == "timeout"
    assert "Widget shop" in (await run(pool, "page.title()"))["output"]  # still connected


async def test_navigation_right_after_a_failed_one(pool, site):
    code = f"""
for _ in range(4):
    try: goto('http://127.0.0.1:1/')
    except Exception as error: print(type(error).__name__)
    goto('{site}/second.html')
    print(page.title())
"""
    result = await run(pool, code)
    assert result["status"] == "ok", result["output"]
    assert result["output"].count("Second") == 4


async def test_starting_another_browser_gets_a_hint(pool):
    code = """
from playwright.sync_api import sync_playwright
sync_playwright().start().chromium.launch()
"""
    result = await run(pool, code)
    assert result["status"] == "error" and "Chrome is already open" in result["output"]


async def test_page_that_redirects_by_script(pool, site):
    result = await run(pool, f"goto('{site}/redirect.html')")
    assert result["status"] == "ok", result["output"]
    assert "Title: Second" in result["state"]


async def test_bad_url(pool):
    result = await run(pool, "goto('http://127.0.0.1:1/')")
    assert "Could not open" in result["output"] and "Traceback" not in result["output"]


async def test_going_back_and_waiting_for_a_download(pool, chrome, site, workspace):
    began = time.monotonic()
    state = await run(pool, f"goto('{site}')\ngoto('{site}/second.html')\nback()\nprint(page.url)")
    assert state["output"].strip() == f"{site}/" and time.monotonic() - began < 15

    folder = {"behavior": "allow", "downloadPath": str(workspace / "downloads")}
    with urllib.request.urlopen(f"{chrome}/json/version") as answer:
        address = json.load(answer)["webSocketDebuggerUrl"]
    async with DevTools(address) as settings:
        await settings.send("Browser.setDownloadBehavior", folder)
        link = "a = document.createElement('a'); a.download = '%s.txt'; "
        link += "a.href = 'data:,hello'; a.click()"
        await run(pool, f"page.evaluate({link % 'one'!r})")
        # One that was started in the cell before, and one of this cell
        both = f"first = downloaded()\npage.evaluate({link % 'two'!r})\nfirst, downloaded()"
        assert "('downloads/one.txt', 'downloads/two.txt')" in (await run(pool, both))["output"]
        done = await run(pool, "downloaded(timeout=1)")
        assert "No download came" in done["output"]
