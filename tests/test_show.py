"""Showing a task once: what the user does in the browser becomes a script that does the same."""

from __future__ import annotations

import asyncio
import http.server
import json
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

from flow.sandbox.devtools import DevTools
from flow.sandbox.recorder import Recorder, engine
from flow.server.problems import Problem
from flow.server.show import finder, script_of, without_sign_ins, words

from .test_agent import browsers, flow, sandbox  # noqa: F401
from .test_browser import pool  # noqa: F401
from .test_kernel import run
from .test_parts import address

PAGES = {
    "/": """<title>Shop</title><h1>Shop</h1><a href=/orders>My orders</a> <a href=/orders>Help</a>
        <form action=/search><input name=q aria-label=Search></form>
        <a href=/terms target=_blank rel=noopener>Terms</a>
        <iframe src=/frame name=news width=400 height=120></iframe>""",
    "/orders": """<title>Orders</title><h1>Orders</h1>
        <label>Year <select id=year><option>2025<option>This year</select></label>
        <label><input type=checkbox id=paid> Only paid</label>
        <label>Note <textarea id=note></textarea></label>
        <div contenteditable role=textbox aria-label=Remark style="height:30px;width:200px"></div>
        <ul><li>Order 17 <button>Details</button><li>Order 18 <button>Details</button></ul>
        <button id=save>Save</button> <a href=/invoice.txt download>Invoice</a>
        <p id=out></p><script>
        const $ = (s) => document.querySelector(s);
        for (const b of document.querySelectorAll("li button")) b.onclick = () => {
          $("#out").textContent = b.parentElement.firstChild.data; };
        $("#save").onclick = () => { if (confirm("Really?")) $("#out").textContent =
          [$("#year").value, $("#paid").checked, $("#note").value,
           $("[role=textbox]").innerText].join("|"); };</script>""",
    "/frame": "<title>News</title><button onclick='this.textContent=\"Read\"'>More news</button>",
    "/terms": "<title>Terms</title><h1>Terms</h1><button onclick='document.title=\"Yes\"'>Agree</button>",  # noqa: E501
    "/login": """<title>Sign in</title><form action=/home><input name=email aria-label=Email>
        <input type=password aria-label=Password><button>Go</button></form>""",
    "/home": "<title>Home</title><h1>Welcome</h1><a href=/orders>Orders</a>",
}


@pytest.fixture(scope="module")
def shop():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            text = PAGES.get(url.path, "")
            if url.path == "/search":
                word = parse_qs(url.query)["q"][0]
                text = f"<title>Results</title><h1>Results for {word}</h1><p id=n>12 found</p>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            if url.path == "/invoice.txt":
                self.send_header("Content-Disposition", "attachment; filename=invoice.txt")
                text = "42 euros"
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
async def show(pool, chrome, shop, workspace):  # noqa: F811
    """Do something as the user would, and get the steps."""

    settings = DevTools(address(chrome))  # as in the real one. They hold while this is open.
    await settings.__aenter__()
    folder = {"behavior": "allow", "downloadPath": str(workspace / "downloads")}
    await settings.send("Browser.setDownloadBehavior", folder)

    async def show(what: str, start: str = "/") -> list[dict]:
        ready = (
            f"for p in context.pages[1:]: p.close()\ngoto('about:blank')\ngoto({shop + start!r})"
        )
        assert (await run(pool, ready))["status"] == "ok"
        recorder = Recorder(address(chrome))
        try:
            await recorder.open()
            done = await run(pool, f"import time\nBASE = {shop!r}\n{what}\ntime.sleep(.4)")
            await recorder.settle()
        finally:
            await recorder.close()
        assert done["status"] == "ok", done["output"]
        return recorder.steps

    async def again(steps, end: str = "") -> dict:
        script = script_of(steps, end)
        ready = "for p in context.pages[1:]: p.close()\ngoto('about:blank')"
        assert (await run(pool, ready))["status"] == "ok"
        done = await run(pool, script)
        assert done["status"] == "ok", f"{script}\n{done['output']}"
        return done

    show.again = again
    yield show
    await settings.close()


def reported(done: dict):
    return done["reports"][-1]["value"]


def test_the_engine_of_playwright_is_there():
    text = engine()
    assert "generateSelectorSimple" in text and "asLocator" in text and "\\n" in text


async def test_clicks_texts_and_choices(show):
    steps = await show("""
page.get_by_role("link", name="My orders").click()
page.locator("#year").press("t")
page.locator("#paid").check()
page.locator("#note").press_sequentially("one\\ntwo")
page.locator("[role=textbox]").press_sequentially("fine")
page.get_by_role("button", name="Details").nth(1).click()
accept_dialogs()
page.locator("#save").click()""")
    assert [step["kind"] for step in steps] == [
        "open", "click", "choose", "tick", "fill", "fill", "click", "click",
    ]  # fmt: skip
    assert [words(step) for step in steps][1:5] == [
        "Click “My orders”", "Choose “This year” in “Year”", "Tick “Only paid”",
        "Type “one two” into “Note”",
    ]  # fmt: skip
    script = script_of(steps)
    assert "page.get_by_role('link', name='My orders').click()" in script
    assert "accept_dialogs()\npage.get_by_role('button', name='Save').click()" in script
    done = await show.again(steps, "report(page.locator('#out').inner_text())")
    assert reported(done) == "This year|true|one two|fine"


async def test_searching_going_back_and_typing_an_address(show):
    steps = await show("""
page.get_by_label("Search").press_sequentially("blue desk")
page.keyboard.press("Enter")
page.wait_for_url("**/search**")
time.sleep(1)
cdp = context.new_cdp_session(page)
cdp.send("Page.navigateToHistoryEntry", {"entryId": cdp.send("Page.getNavigationHistory")["entries"][-2]["id"]})
time.sleep(1)
cdp.send("Page.navigate", {"url": BASE + "/terms", "transitionType": "typed"})
time.sleep(.5)
page.get_by_role("button", name="Agree").click()""")  # noqa: E501
    kinds = [step["kind"] for step in steps]
    assert kinds == ["open", "fill", "enter", "back", "open", "click"], steps
    assert steps[4]["url"].endswith("/terms")
    assert reported(await show.again(steps)) == "Done: Yes"


async def test_other_tabs_frames_and_files(show, workspace):
    steps = await show("""
page.frame_locator("iframe").get_by_role("button").click()
with context.expect_page() as opened:
    page.get_by_role("link", name="Terms").click()
terms = opened.value
terms.get_by_role("button", name="Agree").click()
time.sleep(.3)
page.get_by_role("link", name="My orders").click()
page.get_by_role("link", name="Invoice").click()
downloaded()""")
    assert steps[1]["frame"] and steps[2]["opens"] == 2 and steps[3]["page"] == 2
    assert steps[5]["download"] == "invoice.txt"
    script = script_of(steps)
    assert "content_frame.get_by_role('button', name='More news').click()" in script
    assert "page2 = opened.value\npage2.get_by_role('button', name='Agree').click()" in script
    assert reported(await show.again(steps)) == [{"file": "downloads/invoice.txt"}]
    assert (workspace / "downloads/invoice.txt").read_text() == "42 euros"


async def test_a_password_is_never_noted(show):
    steps = await show(
        """
page.get_by_label("Email").fill("ada@example.com")
page.get_by_label("Password").press_sequentially("hunter2")
page.get_by_role("button", name="Go").click()
page.get_by_role("link", name="Orders").click()""",
        start="/login",
    )
    assert "hunter2" not in json.dumps(steps)
    kept, sites = without_sign_ins(steps)
    assert sites == ["127.0.0.1"]
    assert [words(step) for step in kept][1:] == ["Click “Orders”"]


def test_signing_in_is_left_out():
    def steps(*all):
        return [{"id": n, "page": 1, "load": 0, "url": "https://a.test/x", "label": "", **step}
                for n, step in enumerate(all)]  # fmt: skip

    def kept(*all):
        return [step["id"] for step in without_sign_ins(steps(*all))[0]]

    name = {"kind": "fill", "login": True, "value": "ada"}
    secret, click = {"kind": "secret"}, {"kind": "click"}
    opened = {"kind": "open"}
    # A form that opens on the page, and what comes after it
    assert kept(opened, {**click, "label": "Log in"}, name, secret, click, click) == [0, 5]
    # First the name, then the password on the next page
    later = {"load": 1}
    assert kept(opened, name, click, secret | later, {"kind": "enter"} | later, click) == [0, 5]
    # A search before it stays, and a card number is not a login.
    search = {"kind": "fill", "value": "desk"}
    assert kept(opened, search, {"kind": "enter"}, name | later, secret | later) == [0, 1, 2]
    assert kept(opened, {**secret, "card": True}, click) == [0, 1, 2]


def test_only_what_finds_an_element_is_taken():
    assert finder('get_by_role("link", name="A \\"b\\"").first') == (
        "get_by_role('link', name='A \"b\"').first"
    )
    good = 'locator("li").filter(has_text="Order 18").get_by_role("button")'
    assert finder(good).endswith(".get_by_role('button')")
    for bad in ('get_by_role("x"); import os', "evaluate('1')", "locator(open('/etc/passwd'))",
                "", "internal:role=x", "get_by_role(\"x\").click()"):  # fmt: skip
        with pytest.raises(Problem):
            finder(bad)


# -- the server: from the steps to a routine --------------------------------------------------


def step(n: int, kind: str, label: str = "", **more) -> dict:
    where = {"page": 1, "load": 0, "url": "https://www.power.test/bills", "frame": None}
    locator = f'get_by_role("button", name="{label}")'
    return {"id": n, "kind": kind, "label": label, "locator": locator, **where, **more}


STEPS = [
    step(1, "open", url="https://www.power.test/"),
    step(2, "fill", "Email", value="ada@example.com", login=True, load=1),
    step(3, "secret", "Password", load=1),
    step(4, "click", "Sign in", load=1),
    step(5, "click", "Offers", load=2),
    step(6, "choose", "Year", values=["2026"], load=3),
    step(7, "click", "November", load=3, download="bill.pdf"),
]


@pytest.fixture
def shown(flow, monkeypatch):  # noqa: F811
    """What the sandbox says was done in the browser."""
    real, state = flow.server.sandbox.request, {"steps": None, "asked": []}

    async def request(method, path, **options):
        if not path.endswith("/record"):
            return await real(method, path, **options)
        state["asked"].append((method, path))
        if method == "POST":
            state["steps"] = STEPS[:1]
        steps = state["steps"]
        if method == "DELETE":
            state["steps"] = None
        return type("Answer", (), {"json": lambda _: {"steps": steps}})()

    monkeypatch.setattr(flow.server.sandbox, "request", request)
    return state


async def test_steps_become_a_routine(flow, shown):  # noqa: F811
    path = "/api/browsers/main/record"
    first = (await flow.http.post(path)).json()
    assert [one["words"] for one in first["steps"]] == ["Open https://www.power.test/"]
    assert flow.server.fleet.leases["main"].held  # no task takes the browser meanwhile

    shown["steps"] = STEPS
    now = (await flow.http.get(path)).json()
    assert [one["id"] for one in now["steps"] if one["signs_in"]] == [2, 3, 4]
    assert now["unsaved"] == ["power.test"] == now["sites"]

    login = {"site": "power.test", "username": "ada@example.com", "password": "secret"}
    assert (await flow.http.post("/api/logins", json=login)).status_code < 300
    assert (await flow.http.get(path)).json()["unsaved"] == []

    for wrong in ({}, {"title": " "}, {"title": "x", "drop": [1, 5, 6, 7]}):
        assert (await flow.http.post(f"{path}/routine", json=wrong)).status_code == 400
    body = {"title": "The  bill", "drop": [5], "schedule": {"every": 60}, "zone": "UTC"}
    body |= {"notify": "always", "run": False}
    made = await flow.http.post(f"{path}/routine", json=body)
    assert made.status_code == 201 and not made.json()["running"]
    routine = flow.server.routines.store.routines[made.json()["id"]]
    assert (routine.title, routine.sign_in, routine.logins) == ("The bill", ["power.test"], True)
    assert routine.schedule == {"every": 60} and routine.notify == "always"
    assert "3. Click “November”, which saves bill.pdf" in routine.task
    for text in ("ada@example.com", "Offers", "Password"):
        assert text not in routine.task + routine.script
    compile(routine.script, "script", "exec")
    assert not flow.server.fleet.leases["main"].held and shown["steps"] is None

    # A second time it is over, and says so.
    assert (await flow.http.get(path)).json() == {"steps": None}
    again = await flow.http.post(f"{path}/routine", json=body)
    assert again.status_code == 400 and "show it again" in again.text


async def test_what_is_typed_about_oneself_is_not_in_the_script(flow, shown):  # noqa: F811
    details = {"name": "Me", "values": {"street": "Lange Gasse 12", "city": "Basel"}}
    await flow.http.post("/api/details", json=details)
    path = "/api/browsers/main/record"
    await flow.http.post(path)
    shown["steps"] = [*STEPS[:1], step(2, "fill", "Street", value="Lange Gasse 12"),
                      step(3, "fill", "Note", value="Ring twice")]  # fmt: skip
    made = await flow.http.post(f"{path}/routine", json={"title": "Order", "run": False})
    routine = flow.server.routines.store.routines[made.json()["id"]]
    assert "fill_details('Me', street=page.get_by_role(" in routine.script
    assert "Lange" not in routine.script + routine.task and "Ring twice" in routine.script
    assert "2. Fill in your street" in routine.task
    assert routine.allowed == ["fill\npower.test\nMe\nstreet"]


async def test_tasks_take_another_browser_meanwhile(flow, shown, monkeypatch):  # noqa: F811
    path = "/api/browsers/main/record"
    await flow.http.post(path)
    session = flow.server.new_session({"browsers": 1})
    async with flow.server.fleet.use(session):
        assert session.browser != "main"
    await flow.http.delete(path)
    async with flow.server.fleet.use(session := flow.server.new_session({"browsers": 1})):
        assert session.browser == "main"

    # A user who has gone away does not block it for ever.
    monkeypatch.setattr("flow.server.show.FORGOTTEN_S", 0.05)
    await flow.http.post(path)
    await asyncio.sleep(0.3)
    assert not flow.server.fleet.leases["main"].held and shown["steps"] is None
