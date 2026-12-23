"""The agent loop and the web API, with real REPLs behind a real socket and a scripted model."""

from __future__ import annotations

import asyncio
import contextlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import httpx2 as httpx
import pytest
import uvicorn

from flow.sandbox.daemon import Api
from flow.sandbox.desktop import BrowserError
from flow.sandbox.kernels import KernelConfig, KernelPool
from flow.sandbox.manners import Pace
from flow.sandbox.settings import DEFAULTS, clean
from flow.server.access import COOKIE
from flow.server.app import Server
from flow.server.config import Settings
from flow.server.models import (
    Capabilities,
    Delta,
    Message,
    ModelConfig,
    ModelError,
    Reply,
    ToolCall,
    Usage,
)
from flow.server.sandbox import Sandbox
from flow.server.sessions import SessionStore

TOKEN = "test-token"


def code(source: str, id: str = "c1", tokens: int = 100, **arguments) -> Reply:
    call = ToolCall(id, "python", {"code": source, **arguments})
    return Reply(Message("assistant", tool_calls=(call,)), Usage(tokens, 10), stop="tools")


def ask(question: str) -> Reply:
    call = ToolCall("q1", "ask_user", {"question": question})
    return Reply(Message("assistant", tool_calls=(call,)), Usage(100, 10), stop="tools")


def say(text: str, stop: str = "end") -> Reply:
    return Reply(Message("assistant", text), Usage(100, 10), stop=stop)


class Script:
    """A model that plays back replies and records what it was shown."""

    def __init__(self, *replies, context_window: int = 100_000, vision: bool = False) -> None:
        self.replies = list(replies)
        self.seen: list[list[Message]] = []
        self.looks: list[str] = []  # what a second look finds. Otherwise all is well
        self.system, self.tools = "", []  # as of the last call
        self.plans: list[str] = []  # what it wants to do, when it is asked for a plan
        self.planned: list[str] = []  # what it was asked then
        self.looked: list[str] = []  # what it was shown
        self.checks: list[str] = []  # what a check of the answer finds. Otherwise no answer
        self.checked: list[str] = []  # what that was shown
        self.notes: list[str] = []  # what it writes down about a site. Otherwise nothing
        self.noted: list[str] = []  # what it was shown for that
        self.caps = Capabilities(context_window, vision, True)
        self.config = ModelConfig("x", "openai", "script")

    async def capabilities(self):
        return self.caps

    async def close(self):
        pass

    async def stream(self, system, messages, tools):
        if system.startswith("You check one step"):
            self.looked.append(messages[0].text)
            yield say(self.looks.pop(0) if self.looks else "YES\nIt belongs to it.")
            return
        if system.startswith("You check the answer"):
            self.checked.append(messages[0].text)
            yield say(self.checks.pop(0)) if self.checks else Reply(Message("assistant"))
            return
        if "tell the user how you will go about it" in system:
            self.planned.append(messages[0].text)
            yield say(self.plans.pop(0))
            return
        if system.startswith("You keep notes about websites"):
            self.noted.append(messages[0].text)
            yield say(self.notes.pop(0) if self.notes else "NOTHING")
            return
        self.seen.append(list(messages))
        self.system, self.tools = system, list(tools)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = await reply()
        if reply.message.text:
            yield Delta("text", reply.message.text)
        yield reply


class FakeBrowsers:
    """Stands in for the real ones: it counts, and nothing appears on any screen."""

    sandboxed = True
    built = 1_790_000_000

    def __init__(self, workspace: Path) -> None:
        self.maximum = 4
        self.workspace = workspace
        self.browsers = {}
        self.log: list[str] = []
        self.holds: list[dict] = []  # clicks that the next guarded cell makes
        self.rules: list[dict] = []  # what the guard was told to hold back
        self.tabs: list[dict] = []  # sensitive pages that are open
        self.stopped: dict[str, str] = {}  # sites that wanted to send something
        self.passes = SimpleNamespace(sites={"shop.test": {}}, forget=self._forget_pass)
        self.walls: list[list[dict]] = []  # what is in the way, each time that somebody looks
        self.new_passkeys: list[dict] = []  # that the user makes next
        self.sign_in_result = {"status": "signed_in", "url": "", "detail": ""}
        self.settings, self.untouched = dict(DEFAULTS), True
        self.bookmarks: dict = {}
        self.cookies: list[dict] = []
        self._add("main")

    def _forget_pass(self, site="") -> None:
        self.passes.sites = {}

    async def look(self, browser) -> list[dict]:
        """A cell can put something in the way by writing it into a file."""
        with contextlib.suppress(FileNotFoundError):
            text = (self.workspace / "walls.json").read_text()
            (self.workspace / "walls.json").unlink()
            return json.loads(text)
        return self.walls.pop(0) if self.walls else []

    def _add(self, id: str) -> SimpleNamespace:
        # Port 1: nobody answers there, so the page state is an error message.
        config = KernelConfig(self.workspace, cdp_url="http://127.0.0.1:1", env={"WHERE": id})
        browser = self.browsers[id] = SimpleNamespace(
            id=id, kernel_config=config, settings=self.settings, cells=0, manners=None,
            pace=Pace(),
        )  # fmt: skip
        browser.describe = lambda: {"id": id}
        browser.version = browser.screenshot = self._nothing
        browser.free = asyncio.Event()
        browser.free.set()
        browser.ready = self._nothing
        browser.keyring = None

        async def put_passkeys_away():
            keyring, browser.keyring = browser.keyring, None
            return keyring.take_changed() if keyring else []

        async def use_passkeys(passkeys):
            new, self.new_passkeys = self.new_passkeys, []
            self.log.append(f"use {len(passkeys)} passkeys")
            browser.keyring = SimpleNamespace(take_changed=lambda: new)

        async def enter_code(site, code):
            self.log.append(f"code {site} {code}")
            return {"status": "signed_in", "url": "", "detail": ""}

        browser.put_passkeys_away, browser.use_passkeys = put_passkeys_away, use_passkeys
        browser.enter_code = enter_code
        browser.guard = SimpleNamespace(disarm=self._nothing, decide=self._decide)

        def take_stopped():
            stopped, self.stopped = self.stopped, {}
            return stopped

        browser.fence = SimpleNamespace(take_stopped=take_stopped)

        async def watch(on_held, rules):
            self.rules.append(vars(rules))
            holds = self.holds.pop(0) if self.holds else []
            for held in holds if isinstance(holds, list) else [holds]:
                on_held({"type": "held", "kind": "click", "known": True, **held})
            return browser.guard

        async def sensitive_tabs(rules):
            return [
                {"type": "held", "kind": "visit", "url": f"https://{tab}/", "label": tab,
                 "why": "bank", "id": f"open-{tab}"}
                for tab in self.tabs if tab not in rules.approved
            ]  # fmt: skip

        async def leave(host):
            self.log.append(f"leave {host}")
            self.tabs = [tab for tab in self.tabs if tab != host]

        browser.sensitive_tabs, browser.leave = sensitive_tabs, leave

        async def sign_in(login):
            self.log.append(f"sign in {login.site} {login.username} {login.password} {login.code}")
            return self.sign_in_result

        async def add_cookies(cookies):
            self.cookies += cookies
            return len(cookies)

        async def known_sites():
            hosts = sorted({cookie["domain"].lstrip(".") for cookie in self.cookies})
            return [{"site": host, "cookies": 1, "login": True, "expires": 0} for host in hosts]

        async def cookies():
            return self.cookies

        async def forget(site):
            self.cookies = [c for c in self.cookies if c["domain"].lstrip(".") != site]

        browser.watch, browser.sign_in, browser.cookies = watch, sign_in, cookies
        browser.bookmarks = lambda: self.bookmarks or {"bar": [], "other": []}
        browser.add_cookies, browser.known_sites, browser.forget = add_cookies, known_sites, forget
        return browser

    async def change_settings(self, values, bookmarks=None) -> int:
        self.settings |= clean(values)
        self.untouched = False
        self.bookmarks = bookmarks or self.bookmarks
        return len((bookmarks or {}).get("bar", []))

    async def _decide(self, held: str, allowed: bool) -> bool:
        self.log.append(f"{'press' if allowed else 'drop'} {held}")
        return allowed

    async def _nothing(self) -> bytes:
        return b"jpeg"

    def get(self, id: str) -> SimpleNamespace:
        if id not in self.browsers:
            raise BrowserError("This browser is closed.")
        return self.browsers[id]

    async def create(self, logins: bool, sites=(), login_sites=(), use_sites=()) -> SimpleNamespace:
        if len(self.browsers) >= self.maximum:
            raise BrowserError("full")
        id = f"b{len(self.log)}"
        text = f"open {id}{' with logins' if logins else ''}"
        text += f" of {', '.join(login_sites)}" if login_sites else ""
        text += f" for {', '.join(sites)}" if sites else ""
        text += f" using {', '.join(use_sites)}" if use_sites else ""
        self.log.append(text)
        return self._add(id)

    async def remove(self, id: str) -> None:
        self.log.append(f"close {id}")
        await asyncio.sleep(0.05)  # until it is closed, it takes up room
        del self.browsers[id]


@pytest.fixture
async def browsers(workspace):
    fake = FakeBrowsers(workspace)
    # version() ends up in JSON
    fake.browsers["main"].version = lambda: asyncio.sleep(0, "Chrome/1")
    return fake


@pytest.fixture
async def sandbox(workspace, browsers):
    pool = KernelPool(KernelConfig(workspace=workspace, cdp_url="http://127.0.0.1:1"))
    with tempfile.TemporaryDirectory() as folder:  # socket paths must be short
        control = Path(folder)
        config = uvicorn.Config(
            Api(pool, workspace, browsers).app(),
            uds=str(control / "sandbox.sock"),
            log_level="error",
        )
        server = uvicorn.Server(config)
        server.capture_signals = contextlib.nullcontext
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.01)
        client = Sandbox(control)
        yield client
        await client.close()
        await pool.close()
        server.should_exit = True
        await task


@pytest.fixture
async def flow(sandbox, tmp_path, monkeypatch):
    """A server plus a client that is signed in. `flow.model` is the scripted model."""
    monkeypatch.setenv("FLOW_TOKEN", TOKEN)
    settings = Settings(tmp_path / "data", tmp_path, models=[ModelConfig("x", "openai", "script")])
    settings.data_dir.mkdir()
    settings.active = "x"

    class Flow:
        model: Script

        async def connect(self, _):
            return self.model

        async def begin(self, text: str, *replies, approve: bool = False, choices=None, **options):
            self.model = Script(*replies, **options)
            created = await self.http.post(
                "/api/sessions", json={"approve": approve, **(choices or {})}
            )
            self.session = self.server.store.get(created.json()["id"])
            await self.post("message", text=text)
            return self.session

        async def post(self, action: str, **body):
            url = f"/api/sessions/{self.session.id}/{action}"
            response = await self.http.post(url, json=body)
            return response

        async def finish(self):
            await asyncio.wait_for(asyncio.shield(self.session.task), 60)
            return self.events()

        async def asked(self):
            """Wait until the model has been called."""
            while not self.model.seen:
                await asyncio.sleep(0.01)

        async def until(self, status: str):
            for _ in range(1500):
                if self.session.status == status:
                    return
                await asyncio.sleep(0.02)
            pytest.fail(f"never became {status}, but {self.session.status}")

        async def until_asked(self, times: int):
            """Until so many clicks or visits have been held back."""
            for _ in range(1500):
                if len(self.events("hold")) >= times and self.session.pending:
                    return
                await asyncio.sleep(0.02)
            pytest.fail(f"was not asked {times} times: {self.events()[-3:]}")

        def events(self, type: str | None = None):
            return [e for e in self.session.events if type in (None, e["type"])]

    flow = Flow()
    flow.server = Server(settings, sandbox, flow.connect)
    transport = httpx.ASGITransport(app=flow.server.app())
    flow.http = httpx.AsyncClient(
        transport=transport, base_url="http://localhost", cookies={COOKIE: TOKEN}
    )
    yield flow
    for session in flow.server.store.sessions.values():
        await flow.server.stop_session(session)
    await flow.http.aclose()


async def test_a_task_from_start_to_finish(flow, monkeypatch):
    session = await flow.begin("add", code("x = 40"), code("print(x + 2)", "c2"), say("It is 42."))
    await flow.finish()
    assert [e["type"] for e in flow.events()] == [
        "user", "reply", "code", "picture", "result", "reply", "code", "result", "reply",
    ]  # fmt: skip
    assert flow.events("result")[1]["output"] == "42\n"
    assert flow.events("reply")[-1]["final"] and flow.events("reply")[-1]["text"] == "It is 42."
    first, _, third = flow.model.seen
    assert first[0].text.startswith("add\n\n<context>\nToday is ")
    assert third[-1].role == "tool" and third[-1].text == "42" and not third[-1].is_error
    assert third[: len(first)] == first  # histories only ever grow

    restored = SessionStore(session.folder.parent).get(session.id)
    assert restored.history == session.history and restored.events == session.events
    assert restored.title == "add" and restored.variables == ["x"]


async def test_the_repl_survives_between_messages(flow):
    await flow.begin("one", code("kept = 7"), say("done"))
    await flow.finish()
    flow.model = Script(code("kept"), say("7"))
    await flow.post("message", text="two")
    await flow.finish()
    assert flow.events("result")[-1]["output"] == "7\n"


async def test_errors_and_bad_calls_go_back_to_the_model(flow):
    broken = ToolCall("b", "python", {}, error="The tool arguments were not valid JSON: x")
    unknown = ToolCall("u", "click", {"id": 3})
    both = Reply(Message("assistant", tool_calls=(broken, unknown)), stop="tools")
    await flow.begin("go", both, code("1/0"), code("  ", "c3"), say("ok"))
    await flow.finish()
    results = [m for m in flow.model.seen[-1] if m.role == "tool"]
    assert all(r.is_error for r in results)
    assert "not valid JSON" in results[0].text and "Call `python`" in results[1].text
    assert "ZeroDivisionError" in results[2].text and "missing" in results[3].text


async def test_tools_that_are_written_as_python(flow):
    """Small models do that. What is clear is done, else they are told how it works."""
    clear, not_clear = "# First\nask_user('Which size?')", "x = 'Which colour?'\nask_user(x)"
    await flow.begin("buy it", code(clear), code(not_clear, "c2"), say("Bought M."))
    await flow.until("waiting")
    assert flow.events("ask")[0]["question"] == "Which size?"
    await flow.post("message", text="M")
    await flow.finish()
    first, second = (m for m in flow.model.seen[-1] if m.role == "tool")
    assert first.text.startswith("M\n") and first.tool_name == "python" and not first.is_error
    assert "`ask_user` is not a function in Python" in second.text and second.is_error
    assert len(flow.events("ask")) == 1


async def test_a_browser_of_its_own_is_not_what_the_agent_needs(flow):
    launch = "def sync_playwright(): raise OSError('no such file')\nsync_playwright()"
    await flow.begin("go", code(launch), code("print(2)", "c2"), say("ok"))
    await flow.finish()
    first, second = (m.text for m in flow.model.seen[-1] if m.role == "tool")
    assert "you have one, and it is open" in first and "you have one" not in second


async def test_a_cut_off_reply_runs_nothing(flow, workspace):
    cut = Reply(code("open('oops', 'w')").message, stop="length")
    await flow.begin("go", cut, say("ok"))
    await flow.finish()
    assert not (workspace / "oops").exists()
    assert "cut off" in flow.model.seen[-1][-1].text


async def test_empty_replies_are_nudged_but_not_forever(flow):
    await flow.begin("go", say(""), say(""), say(""))
    await flow.finish()
    assert len(flow.model.seen) == 3
    assert "was empty" in flow.model.seen[1][-1].text


async def test_asking_the_user(flow):
    await flow.begin("buy it", ask("Which size?"), say("Bought M."))
    await flow.until("waiting")
    assert flow.events("ask")[0]["question"] == "Which size?"
    await flow.post("message", text="M")
    await flow.finish()
    assert flow.model.seen[1][-1].text.startswith("M\n\n<browser_state>")
    assert flow.events("answer")[0]["text"] == "M" and len(flow.events("user")) == 1


async def test_approvals(flow, workspace):
    replies = [code("open('a', 'w')"), code("open('b', 'w')", "c2"), say("ok")]
    await flow.begin("go", *replies, approve=True)
    await flow.until("waiting")
    assert not (workspace / "a").exists()
    await flow.post("answer", approved=True)
    while len(flow.events("approval")) < 2:
        await asyncio.sleep(0.02)
    await flow.until("waiting")
    await flow.post("answer", approved=False, text="not that one")
    await flow.finish()
    assert (workspace / "a").exists() and not (workspace / "b").exists()
    assert "They said: not that one" in flow.model.seen[-1][-1].text


async def test_stopping_interrupts_the_code_and_leaves_a_valid_history(flow):
    session = await flow.begin("go", code("y = 1\nimport time\ntime.sleep(60)"))
    while not flow.events("code"):
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.8)
    await flow.post("stop")
    assert session.status == "idle" and flow.events("notice")[-1]["text"] == "Stopped."
    assert session.history[-1].role == "tool" and session.history[-1].tool_call_id == "c1"
    flow.model = Script(code("y", "c2"), say("still there"))
    await flow.post("message", text="again")
    await flow.finish()
    assert flow.events("result")[-1]["output"] == "1\n"  # the REPL was not lost


async def test_messages_while_working_reach_the_model(flow):
    gate = asyncio.Event()

    async def slow():
        await gate.wait()
        return code("1")

    await flow.begin("go", slow, say("ok"))
    await flow.asked()
    await flow.post("message", text="hurry up")
    gate.set()
    await flow.finish()
    last = flow.model.seen[1][-1]
    assert last.role == "user" and last.text.startswith("hurry up")


async def test_taking_over_the_browser_holds_the_agent(flow):
    gate = asyncio.Event()

    async def slow():
        await gate.wait()
        return code("print('ran')")

    await flow.begin("go", slow, say("ok"))
    await flow.asked()
    await flow.post("pause")
    gate.set()
    await flow.until("paused")
    assert not flow.events("result")
    await flow.post("resume", text="logged in")
    await flow.finish()
    assert flow.events("result")[0]["output"] == "ran\n"
    assert "They say: logged in" in flow.model.seen[1][-1].text


async def test_retries_passing_errors_and_reports_others(flow, monkeypatch):
    monkeypatch.setattr("flow.server.agent.RETRY_DELAYS", (0, 0))
    await flow.begin("go", ModelError("busy", retryable=True), say("ok"))
    await flow.finish()
    assert flow.events("reply")[-1]["text"] == "ok"
    flow.model = Script(ModelError("no such key"))
    await flow.post("message", text="again")
    await flow.finish()
    last = flow.events()[-1]
    assert (last["type"], last["level"], last["text"]) == ("notice", "error", "no such key")


async def test_long_conversations_are_summarized(flow):
    await flow.begin(
        "find the thing",
        code("found = 'gold'", tokens=100),
        code("1", "c2", tokens=9_000),  # above 75 % of the window
        say("SUMMARY: found gold"),
        say("Gold."),
        context_window=10_000,
    )
    await flow.finish()
    assert "summary" in flow.model.seen[2][-1].text
    (after,) = flow.model.seen[3]
    assert after.text.startswith("find the thing") and "SUMMARY: found gold" in after.text
    assert "Variables you defined: found" in after.text


async def test_context_overflow_is_recovered(flow):
    replies = [code("1"), ModelError("too long", context_overflow=True), say("S"), say("ok")]
    await flow.begin("go", *replies)
    await flow.finish()
    assert flow.events("reply")[-1]["text"] == "ok"


async def test_falls_back_to_text_when_the_server_has_no_tools(flow):
    replies = [
        ModelError("no tools", tools_unsupported=True),
        say("```python\nprint(5)\n```"),
        say("5"),
    ]
    await flow.begin("go", *replies)
    await flow.finish()
    assert flow.events("result")[0]["output"] == "5\n" and flow.events("reply")[-1]["final"]


async def test_images_only_go_to_models_that_can_see(flow):
    draw = "from PIL import Image\ndisplay(Image.new('RGB', (4, 4)))"
    await flow.begin("draw", code(draw), say("ok"), vision=True)
    await flow.finish()
    assert len(flow.model.seen[1][-1].images) == 1
    name = flow.events("result")[0]["images"][0]
    image = await flow.http.get(f"/api/sessions/{flow.session.id}/images/{name}")
    assert image.headers["content-type"] == "image/jpeg"
    await flow.begin("draw", code(draw), say("ok"))
    await flow.finish()
    result = flow.model.seen[1][-1]
    assert not result.images and "cannot see images" in result.text


async def test_repeating_the_same_step_gets_a_hint(flow):
    await flow.begin("go", *(code("1", f"c{i}") for i in range(3)), say("ok"))
    await flow.finish()
    assert "three times" in flow.model.seen[-1][-1].text


async def test_the_user_can_use_the_repl(flow):
    await flow.begin("go", code("shared = 1"), say("ok"))
    await flow.finish()
    result = (await flow.post("run", code="shared + 1")).json()
    assert result["output"] == "2\n"
    flow.model = Script(say("I saw"))
    await flow.post("message", text="look")
    await flow.finish()
    assert "The user ran this in the REPL:\nshared + 1" in flow.model.seen[0][-1].text


async def test_files(flow, workspace):
    put = await flow.http.put("/api/files/in/a b.html", content=b"<script>1</script>")
    assert put.json() == {"path": "in/a b.html", "size": 18}
    assert [f["path"] for f in (await flow.http.get("/api/files")).json()] == ["in/a b.html"]
    got = await flow.http.get("/api/files/in/a b.html")
    assert got.content == b"<script>1</script>"
    assert got.headers["content-type"] == "application/octet-stream"
    assert got.headers["content-disposition"].startswith("attachment")
    (workspace / "link").symlink_to("/etc/passwd")
    for path in ("..%2f..%2fetc%2fpasswd", "..%2fhealth", "link", "%2e", "missing"):
        assert (await flow.http.get(f"/api/files/{path}")).status_code >= 400, path
    await flow.http.delete("/api/files/in")
    assert not (workspace / "in").exists()


async def test_only_the_token_opens_the_door(flow):
    stranger = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=flow.server.app()), base_url="http://localhost"
    )
    for path in ("/", "/api/status", "/api/sessions", "/files/a", "/login?token=wrong"):
        assert (await stranger.get(path)).status_code == 401
    assert (await stranger.post("/api/sessions", json={})).status_code == 401
    assert (await stranger.get("/healthz")).text == "ok"
    login = await stranger.get(f"/login?token={TOKEN}")
    assert login.status_code == 303 and "samesite=strict" in login.headers["set-cookie"].lower()
    assert "httponly" in login.headers["set-cookie"].lower()
    assert (await stranger.get("/api/sessions")).status_code == 200
    bearer = {"Authorization": f"Bearer {TOKEN}"}
    stranger.cookies.clear()
    assert (await stranger.get("/api/sessions", headers=bearer)).status_code == 200


@pytest.mark.parametrize(
    ("origin", "status"),
    [("http://localhost", 200), ("http://localhost:3000", 401), ("null", 401)],
)
async def test_other_web_apps_on_localhost_are_kept_out(flow, origin, status):
    """Browsers send them the same cookies, whatever their port."""
    response = await flow.http.get("/api/sessions", headers={"Origin": origin})
    assert response.status_code == status


async def test_keys_never_leave_the_server(flow):
    body = {"provider": "openai", "model": "m", "base_url": "https://a.test/v1", "api_key": "sk-1"}
    created = (await flow.http.post("/api/models", json=body)).json()
    assert "sk-1" not in str(created) and "sk-1" not in (await flow.http.get("/api/status")).text
    settings, id = flow.server.settings, created["id"]

    def stored():
        return next(m for m in settings.models if m.id == id).api_key

    del body["api_key"]
    await flow.http.post("/api/models", json={**body, "id": id, "model": "m2"})
    assert stored() == "sk-1"  # kept when only other fields change
    await flow.http.post("/api/models", json={**body, "id": id, "base_url": "https://evil.test"})
    assert stored() == ""  # but not carried over to another server
    assert settings.file.stat().st_mode & 0o077 == 0
    bad = await flow.http.post("/api/models", json={**body, "provider": "nope"})
    assert bad.status_code == 400


def test_environment_model(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_DATA_DIR", str(tmp_path))
    for name in ("ANTHROPIC_API_KEY", "FLOW_MODEL"):
        monkeypatch.delenv(name, raising=False)
    assert Settings.load().model is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert Settings.load().model.provider == "anthropic"
    monkeypatch.setenv("FLOW_MODEL", "qwen3:8b")
    monkeypatch.setenv("FLOW_CONTEXT_WINDOW", "8192")
    model = Settings.load().model
    assert (model.provider, model.model, model.context_window) == ("ollama", "qwen3:8b", 8192)


@pytest.mark.parametrize(
    ("first", "status", "expected"),
    [
        (say("ready"), 200, {"context_window": 100_000, "vision": False, "tools": True}),
        (ModelError("no tools", tools_unsupported=True), 200, {"tools": False}),
        (ModelError("The key is wrong."), 502, {"error": "The key is wrong."}),
    ],
)
async def test_trying_a_model_makes_a_real_request(flow, first, status, expected):
    flow.model = Script(first)
    response = await flow.http.post("/api/models/x/test")
    assert response.status_code == status
    assert response.json().items() >= expected.items()
    assert flow.model.seen


async def test_pages_belong_into_the_browser(flow):
    scrape = "from bs4 import BeautifulSoup\nif 0: BeautifulSoup(requests.get('x').text)"
    api = "if 0: requests.get('https://api.test').json()"
    await flow.begin("Look", code(api), code(scrape), code(scrape), say("Done"))
    await flow.finish()
    results = [message.text for message in flow.model.seen[-1] if message.role == "tool"]
    assert ["use goto(url)" in text for text in results] == [False, True, False]
