"""Several people: what each one gets, what they share, and what they cannot reach."""

import asyncio
import contextlib
import json
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

import httpx2 as httpx
import pytest
import uvicorn
from playwright.async_api import expect

from flow import cli
from flow.sandbox import desktop
from flow.sandbox import people as places
from flow.sandbox.daemon import Api
from flow.sandbox.desktop import (
    Browser,
    BrowserError,
    Browsers,
    Identity,
    as_visitor,
    main_number,
    member,
)
from flow.sandbox.kernels import KernelConfig, KernelPool
from flow.server.config import MemberSettings, Settings
from flow.server.sandbox import Sandbox
from flow.server.sessions import Session

from .test_agent import TOKEN, FakeBrowsers, Script, browsers, code, flow, say  # noqa: F401
from .test_desktop import config
from .test_ui import ui  # noqa: F401


class House:
    """The sandbox of several people, with browsers that only count."""

    def __init__(self, folder: Path, first: Api) -> None:
        self.folder, self.apis, self.gone = folder, {0: first}, []
        self.apps = {0: first.app()}

    async def __call__(self, scope, receive, send):
        _, *parts = scope["path"].split("/")
        place = int(parts[1]) if parts[0] == "people" else 0
        rest = "/" + "/".join(parts[2:] if place else parts)
        if rest == "/":
            if scope["method"] == "PUT" and place not in self.apis:
                files = self.folder / str(place)
                files.mkdir()
                pool = KernelPool(KernelConfig(workspace=files, cdp_url="http://127.0.0.1:1"))
                api = self.apis[place] = Api(pool, files, FakeBrowsers(files))
                api.browsers.browsers["main"].version = lambda: asyncio.sleep(0, "Chrome/1")
                self.apps[place] = api.app()
            if scope["method"] == "DELETE" and self.apis.pop(place, None):
                self.gone.append(place)
                shutil.rmtree(self.folder / str(place))
            return await places.Response(status_code=204)(scope, receive, send)
        if place not in self.apis:
            return await places.JSONResponse({"error": "no"}, 404)(scope, receive, send)
        await self.apps[place]({**scope, "path": rest, "raw_path": b""}, receive, send)


@pytest.fixture
async def sandbox(workspace, browsers, tmp_path_factory):  # noqa: F811
    pool = KernelPool(KernelConfig(workspace=workspace, cdp_url="http://127.0.0.1:1"))
    house = House(tmp_path_factory.mktemp("people"), Api(pool, workspace, browsers))
    with tempfile.TemporaryDirectory() as folder:
        control = Path(folder)
        server = uvicorn.Server(
            uvicorn.Config(house, uds=str(control / "sandbox.sock"), log_level="error")
        )
        server.capture_signals = contextlib.nullcontext
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.01)
        client = Sandbox(control)
        client.house = house
        yield client
        await client.close()
        for api in house.apis.values():
            await api.pool.close()
        server.should_exit = True
        await task


@pytest.fixture
async def home(flow):  # noqa: F811
    """The first person's own browser, and a way to sign in others."""
    app, clients = flow.server.app(), []

    def browser(token: str = "", **options) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {token}"} if token else {"Accept": "text/html"}
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost",
            headers=headers, **options,
        )  # fmt: skip
        clients.append(client)
        return client

    first = browser()
    await first.get("/login", params={"token": TOKEN})
    first.browser = browser

    async def add(name: str, **more):
        made = await first.post("/api/people", json={"name": name, **more})
        assert made.status_code == 201, made.text
        return made.json()["id"], flow.server.people.servers[made.json()["id"]]

    async def let_in(id: str) -> httpx.AsyncClient:
        client = browser()
        made = (await first.post(f"/api/people/{id}/invitation", json={})).json()
        assert (await client.post("/login", data={"code": made["code"]})).status_code == 303
        return client

    first.add, first.let_in = add, let_in
    yield first
    await flow.server.people.stop()
    for client in clients:
        await client.aclose()


async def test_everybody_has_their_own_things(flow, home, sandbox):  # noqa: F811
    await flow.begin("Find a present for Anna", say("A scarf."))
    await flow.finish()
    await home.put("/api/files/secret.txt", content=b"for the first one")
    id, server = await home.add("Anna", me="Jo")
    anna = await home.let_in(id)

    status = (await anna.get("/api/status")).json()
    assert status["person"]["name"] == "Anna" and not status["person"]["first"]
    assert [place["name"] for place in status["places"]] == ["Anna"] and status["people"] == 2
    assert status["sandbox"]["max_browsers"] == 3  # the browser of the other one is open, too
    for path in ("sessions", "files", "logins", "routines"):
        assert (await anna.get(f"/api/{path}")).json() in ([], {"logins": []}), path
    [device] = (await anna.get("/api/devices")).json()["devices"]
    assert device["this"]
    [other] = (await home.get("/api/devices")).json()["devices"]
    assert (await anna.delete(f"/api/devices/{other['id']}")).status_code == 400
    assert (await anna.get(f"/api/sessions/{flow.session.id}")).status_code == 404

    # Her tasks run in her own folder, with the model that is there for all.
    flow.model = Script(code("print(open('list.txt').read())"), say("Milk."))
    await anna.put("/api/files/list.txt", content=b"milk")
    session = server.new_session({})
    server.say(session, "What is on the list?")
    await asyncio.wait_for(asyncio.shield(session.task), 30)
    assert session.events_of("result")[0]["output"] == "milk\n"
    [task] = (await anna.get("/api/sessions")).json()
    assert task["title"] == "What is on the list?"
    [mine] = (await home.get("/api/sessions")).json()
    assert mine["title"] == "Find a present for Anna"
    assert server.costs is flow.server.costs
    assert (server.settings.data_dir / "sessions").is_dir()


async def test_the_first_person_sets_up_what_is_shared(flow, home):  # noqa: F811
    id, server = await home.add("Anna")
    anna = await home.let_in(id)
    new = {"provider": "ollama", "model": "small"}
    assert (await anna.post("/api/models", json=new)).status_code == 403
    assert (await anna.delete("/api/models/test")).status_code == 403
    assert (await anna.put("/api/devices/address", json={"address": "x"})).status_code == 403
    limits = {"limits": {"month": 5}}
    assert (await anna.put("/api/models/roles", json=limits)).status_code == 400
    added = (await home.post("/api/models", json=new)).json()["id"]
    assert added in {model["id"] for model in (await anna.get("/api/status")).json()["models"]}
    # But each chooses for themselves, and it is kept.
    before = flow.server.settings.active
    assert (await anna.post(f"/api/models/{added}/activate")).json()["active"] == added
    assert (await home.get("/api/status")).json()["active"] == before != added
    again = MemberSettings.open(flow.server.settings, server.settings.data_dir)
    assert again.active == added and again.models is flow.server.settings.models
    assert "models" not in json.loads(again.file.read_text())
    await home.delete(f"/api/models/{added}")
    assert again.active == before
    # Nobody else lets people in, or sees who has how many devices.
    assert (await anna.post("/api/people", json={"name": "Bo"})).status_code == 400
    assert (await anna.delete(f"/api/people/{id}")).status_code == 400
    assert [p["name"] for p in (await anna.get("/api/people")).json()["all"]] == ["Anna"]


async def test_a_second_place_of_ones_own(flow, home):  # noqa: F811
    anna, _ = await home.add("Anna")
    work, server = await home.add("Work", mine=True)
    names = [place["name"] for place in (await home.get("/api/status")).json()["places"]]
    assert names == ["", "Work"]
    assert (await home.post(f"/api/people/{anna}/enter")).status_code == 400
    assert (await home.post(f"/api/people/{work}/invitation", json={})).status_code == 400
    assert (await home.post(f"/api/people/{work}/enter")).status_code == 204
    status = (await home.get("/api/status")).json()
    assert status["person"]["id"] == work and status["people"] == 3
    await home.put("/api/files/plan.txt", content=b"x")
    assert [file["path"] for file in (await home.get("/api/files")).json()] == ["plan.txt"]
    assert len((await home.get("/api/devices")).json()["devices"]) == 1  # still theirs

    # A tab that does not know of it yet is not to put things into the wrong place.
    late = await home.get("/api/files", headers={"Flow-Person": "first"})
    assert late.status_code == 409 and late.json()["moved"]
    assert (await home.get("/api/files", params={"in": "first"})).json() == []
    refused = await home.get("/api/files", params={"in": anna})
    assert refused.status_code == 403
    # A link leads there and back, and never to somebody else.
    back = await home.get("/", params={"in": "first", "from": "alert"})
    assert back.status_code == 303 and back.headers["location"] == "/?from=alert"
    assert (await home.get("/api/status")).json()["person"]["id"] == "first"
    assert (await home.get("/", params={"in": anna})).status_code == 303
    assert (await home.get("/api/status")).json()["person"]["id"] == "first"
    # In the terminal it goes by name.
    terminal = home.browser(TOKEN, params={"in": "work"})
    assert (await terminal.get("/api/status")).json()["person"]["id"] == work
    await home.get("/", params={"in": work})
    await home.delete(f"/api/people/{work}")
    assert (await home.get("/api/status")).json()["person"]["id"] == "first"
    assert not server.settings.data_dir.exists()


async def test_keys_of_programs_lead_to_their_person(flow, home):  # noqa: F811
    id, server = await home.add("Anna")
    anna = await home.let_in(id)
    keys = (await anna.get("/api/connections")).json()
    program = home.browser(keys["import_token"])
    sent = await program.post("/api/import", json={"settings": {"zoom": 125}})
    assert sent.status_code == 200, sent.text
    zoom = [(await one.sandbox.settings())["zoom"] for one in (server, flow.server)]
    assert zoom == [125, 100]
    assert (await program.get("/api/status")).status_code == 401
    assert server.keys["/mcp"] == keys["mcp_token"] != flow.server.keys["/mcp"]

    routine = (
        await anna.post("/api/routines", json={"title": "R", "task": "t", "run": False})
    ).json()
    outside = home.browser()
    changed = await anna.patch(f"/api/routines/{routine['id']}", json={"hook": "on"})
    assert changed.status_code == 200, changed.text
    hook = (await anna.get(f"/api/routines/{routine['id']}")).json()["hook"]
    flow.model = Script(say("Done."))
    assert (await outside.post(hook.split("7860")[1])).status_code == 202
    assert [s.routine for s in server.store.sessions.values()] == [routine["id"]]
    server.services.waiting["abc"] = {}
    assert flow.server.people.with_sign_in("abc") == id


async def test_alerts_find_their_person(flow, home):  # noqa: F811
    seen = []
    id, server = await home.add("Anna")
    _, at_work = await home.add("Work", mine=True)
    await home.let_in(id)
    for one in (flow.server, server, at_work):

        async def deliver(device, message, urgent, one=one):
            told = json.loads(message)["notification"]
            seen.append((one.person, device.person, told["navigate"].split("localhost")[1]))

        one.push._deliver = deliver
    for device in flow.server.devices.known.values():
        device.push = {"home": "http://localhost"}
    for one in (flow.server, server, at_work):
        session = one.new_session({})
        await one.alerts.deliver("Hello", "you", session)
        assert seen.pop() == (
            one.person, id if one is server else "first",
            f"/?in={one.person}#/task/{session.id}",
        )  # fmt: skip
        assert not seen


async def test_somebody_leaves(flow, home, sandbox):  # noqa: F811
    id, server = await home.add("Anna")
    anna = await home.let_in(id)
    assert "can add others" in (await home.post(f"/api/people/{id}/invitation", json={})).text
    flow.model = Script(code("import time; time.sleep(60)"))
    session = server.new_session({})
    server.say(session, "Wait")
    while not session.events_of("code"):
        await asyncio.sleep(0.02)
    folder = server.settings.data_dir
    assert (await home.delete(f"/api/people/{id}")).status_code == 204
    assert session.status == "idle" and not folder.exists() and sandbox.house.gone == [1]
    assert (await anna.get("/api/status")).status_code == 401
    assert len(flow.server.fleet.family) == 1
    assert (await home.delete("/api/people/first")).status_code == 400
    # Whoever comes next finds the place empty. If all devices are lost, a new one can come in.
    id, _ = await home.add("Bo")
    bo = await home.let_in(id)
    assert (await home.delete(f"/api/people/{id}/devices")).status_code == 204
    assert (await bo.get("/api/status")).status_code == 401
    assert (await (await home.let_in(id)).get("/api/files")).json() == []


async def test_they_are_there_after_a_restart(flow, home, sandbox):  # noqa: F811
    id, _ = await home.add("Anna")
    await flow.server.people.stop()
    settings = Settings(flow.server.settings.data_dir, sandbox.control_dir)
    from flow.server.app import Server

    del sandbox.house.apis[1]  # the sandbox has lost its folders
    shutil.rmtree(sandbox.house.folder / "1")
    again = Server(settings, Sandbox(sandbox.control_dir), flow.connect)
    async with again.app().router.lifespan_context(None):
        anna = again.people.servers[id]
        assert again.people.known[id].name == "Anna" and anna.settings.first is settings
        for _ in range(100):
            if health := await anna.sandbox.health():
                break
            await asyncio.sleep(0.05)
        assert health["max_browsers"] == 4


async def test_browsers_are_shared_fairly(flow, home, sandbox):  # noqa: F811
    """Four fit, and two are the main ones. A browser that nobody uses makes room for others."""
    _, server = await home.add("Anna")
    mine, hers = flow.server.fleet, server.fleet
    tasks = [flow.server.new_session({"logins": False}) for _ in range(3)]
    await mine._acquire(tasks[0], wait=False)
    await mine._acquire(tasks[1], wait=False)
    assert mine.taken == hers.taken == 4
    task = server.new_session({"logins": False})
    waiting = asyncio.create_task(hers._acquire(task, wait=True))
    await asyncio.sleep(0.2)
    assert task.status == "queued" and not waiting.done()
    mine.release(tasks[0])  # it stays open for a while, unless somebody needs it
    await asyncio.wait_for(waiting, 5)
    assert len(mine.leases) == 2 and len(hers.leases) == 2
    with pytest.raises(Exception, match="in use"):
        await mine._acquire(tasks[2], wait=False)
    assert isinstance(task, Session)


# -- the sandbox itself -------------------------------------------------------------------


def test_the_groups_of_others():
    first = Identity(1002, 1002, (1002, 1100))
    assert member(first, 0) is first
    assert member(Identity(1318, 1318, (1318, 1100)), 3).groups == (1318, 2030, 2031)
    assert member(Identity(1318, 1318, (1318, 1100)), 3, visitor=True).groups[-1] == 2032
    assert member(Identity(), 3) == Identity() == as_visitor(Identity())
    assert [main_number(person) for person in (0, 1, 7)] == [0, 16, 22]


async def test_places_in_the_sandbox(tmp_path, monkeypatch):
    started = []

    async def start(self):
        started.append((self.number, self.main, self.id, self.workspace, self.vnc_socket))

    async def version(self):
        return "Chrome/1"

    monkeypatch.setattr(Browser, "start", start)
    monkeypatch.setattr(Browser, "version", version)
    for module in (desktop, places):  # the users are in the image only
        monkeypatch.setattr(module, "identity_of", lambda user: Identity())
    settings = replace(config(tmp_path, max_browsers=4), workspace=tmp_path / "work")
    settings.workspace.mkdir(exist_ok=True)
    settings.control_dir.mkdir(exist_ok=True)
    first = Browsers(settings)
    await first.start()
    pool = KernelPool(KernelConfig(workspace=settings.workspace))
    root = tmp_path / "homes"  # not where the sockets are
    root.mkdir()
    people = places.People(Api(pool, settings.workspace, first), root)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=people), base_url="http://sandbox"
    ) as http:
        assert (await http.get("/people/2/health")).status_code == 404
        assert (await http.put("/people/2/")).status_code == 204
        own = root / "2"
        assert started[-1] == (
            17, True, "main", own / "workspace",
            settings.control_dir / "people" / "2" / "vnc" / "main" / "vnc.sock",
        )  # fmt: skip
        assert (own / "workspace" / "downloads").is_dir() and own.stat().st_mode & 0o777 == 0o750
        health = (await http.get("/people/2/health")).json()
        assert [b["number"] for b in health["browsers"]] == [17]
        assert (await http.put("/people/2/files/a.txt", content=b"hi")).status_code == 200
        assert (await http.get("/files")).json() == []
        assert (own / "workspace" / "a.txt").read_text() == "hi"
        made = (await http.post("/people/2/browsers", json={})).json()
        assert made["number"] == 1 and started[-1][3] == own / "without-logins"
        assert (await http.get("/health")).json()["browsers"][0]["number"] == 0
        # The room is for all together.
        assert (await http.post("/browsers", json={})).json()["number"] == 2
        assert (await http.post("/browsers", json={})).status_code == 409
        assert "no memory left" in (await http.put("/people/3")).json()["error"]
        assert (await http.put("/people/8")).status_code == 409
        assert (await http.delete("/people/2")).status_code == 204
        assert not own.exists() and first.numbers == {0, 2}
        assert (await http.put("/people/3")).status_code == 204

    # They are there again after a restart, whatever a program has put in the way.
    downloads = root / "3" / "workspace" / "downloads"
    downloads.rmdir()
    downloads.symlink_to(tmp_path)
    before = tmp_path.stat().st_mode
    again = places.People(people.first, root)
    await again.start()
    assert list(again.places) == [3] and not downloads.is_symlink()
    assert tmp_path.stat().st_mode == before
    await again.stop()
    with pytest.raises(BrowserError):
        await places.People(people.first, None).add(1)


def test_in_the_terminal(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FLOW_DATA_DIR", str(tmp_path))
    asked = []

    def send(self, request):
        asked.append(str(request.url))
        return httpx.Response(200, json=[], request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    assert cli.main(["routines", "--person", "Work"]) == cli.main(["routines"]) == 0
    assert [address.split("/api/")[1] for address in asked] == ["routines?in=Work", "routines"]


async def test_in_the_interface(ui):  # noqa: F811
    people, me = ui.locator("#settings"), ui.locator("#me")
    await expect(me).to_be_hidden()
    await ui.goto(ui.url.split("#")[0] + "#/settings/people")
    await people.get_by_role("button", name="Add somebody").click()
    box = ui.get_by_role("dialog")
    await box.get_by_role("radio", name="Myself, once more").check()
    await box.get_by_label("Name", exact=True).fill("Work")
    await box.get_by_label("Your own name").fill("Jo")
    await box.get_by_role("button", name="Add").click()
    await expect(me).to_contain_text("Jo")
    await people.get_by_role("button", name="Add somebody").click()
    await box.get_by_label("Name", exact=True).fill("Anna")
    await box.get_by_role("button", name="Add").click()
    await expect(box).to_contain_text("Let Anna in")
    code = await box.locator("b.code").inner_text()

    # Anna comes in with another browser.
    other = await ui.context.browser.new_context()
    page = await other.new_page()
    await page.goto(ui.url.split("#")[0])
    await page.get_by_role("textbox").first.fill(code)
    await page.keyboard.press("Enter")
    await expect(page.locator("#me")).to_contain_text("Anna")
    await expect(ui.locator(".toast").last).to_contain_text("Anna is here")
    await page.goto(ui.url.split("#")[0] + "#/settings/models")
    await expect(page.locator("#settings")).to_contain_text("looks after the models")
    await expect(page.locator("#settings").get_by_role("button", name="Add a model")).to_have_count(
        0
    )
    await other.close()

    # The first one goes to work. Another tab notices that, instead of mixing things up.
    tab = await ui.context.new_page()
    await tab.goto(ui.url.split("#")[0] + "#/files")
    await expect(tab.locator("#me")).to_contain_text("Jo")
    await me.get_by_role("button").click()
    await ui.get_by_role("menuitem", name="Work").click()
    await expect(me).to_contain_text("Work")
    await tab.evaluate("dispatchEvent(new Event('flow-changed'))")
    await expect(tab.locator("#me")).to_contain_text("Work")
    await tab.close()
    await ui.goto(ui.url.split("#")[0] + "#/settings/people")
    row = people.locator(".item", has_text="Anna")
    await expect(row).to_contain_text("1 device")
    await row.get_by_role("button", name="More about Anna").click()
    await ui.get_by_role("menuitem", name="Delete").click()
    await box.get_by_role("button", name="Delete everything").click()
    await expect(row).to_have_count(0)
    assert [p.name for p in ui.flow.server.people.known.values()] == ["Jo", "Work"]
