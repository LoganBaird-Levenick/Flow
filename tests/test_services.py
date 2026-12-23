"""Other programs whose tools the agent uses: calendars, mailboxes and the like."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from flow.server import services as module
from flow.server.mcp_client import LEGACY, MODERN, _usable, as_header
from flow.server.models import Message, Reply, Tool, ToolCall
from flow.server.models.text_tools import MORE, TextTools, _to_text, parse
from flow.server.oauth import is_safe
from flow.server.problems import Problem
from flow.server.services import Services

from .test_agent import Script, browsers, flow, sandbox, say  # noqa: F401
from .test_ui import serve

TOOLS = [
    {
        "name": "list_events", "title": "List events", "description": "The events of a day.",
        "inputSchema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
            "properties": {"day": {"type": "string", "x-mcp-header": "Day"}}, "required": ["day"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "create_event", "title": "Create event", "description": "Puts an event in.",
        "inputSchema": {"type": "object", "properties": {"title": {}, "start": {}}},
    },
]  # fmt: skip


class Calendar:
    """A calendar with an MCP server, in the new or the old way."""

    def __init__(self, modern=True, key="", stream=False) -> None:
        self.modern, self.key, self.stream = modern, key, stream
        self.tools = [*TOOLS]
        self.events: list[dict] = []
        self.seen: list[tuple[str, dict]] = []  # methods and headers
        self.sessions = 0
        self.asks: dict = {}  # what a call is answered with instead
        self.challenge = "Bearer"
        self.trouble = ""
        self.app = Starlette(routes=[Route("/mcp", self.handle, methods=["POST"])])

    async def handle(self, request) -> Response:
        if self.key and request.headers.get("authorization") != f"Bearer {self.key}":
            return PlainTextResponse("no", 401, headers={"WWW-Authenticate": self.challenge})
        body = await request.json()
        method, params = body["method"], body.get("params") or {}
        self.seen.append((method, dict(request.headers)))
        if self.modern:
            version = params.get("_meta", {}).get("io.modelcontextprotocol/protocolVersion")
            assert version == request.headers["mcp-protocol-version"] == MODERN
            assert request.headers["mcp-method"] == method
        elif method == "initialize":
            self.sessions += 1
            return self.answer(body, {
                "protocolVersion": LEGACY[1], "capabilities": {}, "serverInfo": {"name": "x"},
            }, {"Mcp-Session-Id": str(self.sessions)})  # fmt: skip
        elif request.headers.get("mcp-session-id") != str(self.sessions):
            return PlainTextResponse("Bad Request: no session", 404 if self.sessions else 400)
        elif "id" not in body:
            return Response(status_code=202)
        else:
            assert request.headers["mcp-protocol-version"] == LEGACY[1]
        if method == "tools/list":  # in two pages
            at = int(params.get("cursor") or 0)
            more = {"nextCursor": str(at + 1)} if at + 1 < len(self.tools) else {}
            return self.answer(body, {"tools": self.tools[at : at + 1], **more})
        if self.trouble:
            return self.answer(body, None)
        if self.asks and "requestState" not in params:
            return self.answer(body, self.asks)
        given = params["arguments"]
        if self.modern:
            assert request.headers["mcp-name"] == params["name"]
        if params["name"] == "create_event":
            self.events.append(given)
            return self.answer(body, {"content": [{"type": "text", "text": "Saved."}]})
        if self.modern:
            assert request.headers["mcp-param-day"] == as_header(given["day"])
        return self.answer(body, {"content": [], "structuredContent": {"events": self.events}})

    def answer(self, body, result, headers=None) -> Response:
        said = {"jsonrpc": "2.0", "id": body["id"]}
        said |= {"result": result} if result is not None else {
            "error": {"code": -32603, "message": self.trouble}
        }  # fmt: skip
        if not self.stream:
            return JSONResponse(said, headers=headers)
        note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}
        text = (
            f"event: message\ndata: {json.dumps(note)}\n\n: hello\n\ndata: {json.dumps(said)}\n\n"
        )
        return Response(text, media_type="text/event-stream", headers=headers)


@pytest.fixture
async def connect(tmp_path):
    """Connects a calendar. Returns the services and it, as the user sees it."""
    services = Services(tmp_path)
    async with contextlib.AsyncExitStack() as stack:

        async def connect(calendar, **more):
            address = await stack.enter_async_context(serve(calendar.app))
            new = services.put({"name": "Calendar", "url": f"{address}/mcp", **more})
            return services, services._shown(await services.refresh(new["id"]))

        yield connect
    await services.close()


class Task:
    """As much of a session as the services look at."""

    def __init__(self, *services) -> None:
        self.services = list(services)


# -- the protocol -----------------------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("modern", [False, True])
async def test_tools_of_a_service(connect, modern, stream):
    calendar = Calendar(modern, stream=stream)
    services, shown = await connect(calendar)
    assert shown["trouble"] == "" and [t["title"] for t in shown["tools"]] == [
        "List events", "Create event",
    ]  # fmt: skip
    assert [tool["rule"] for tool in shown["tools"]] == ["free", "ask"]

    tools = services.for_task(Task(shown["id"]))
    assert list(tools) == ["calendar__list_events", "calendar__create_event"]
    assert "$schema" not in json.dumps(tools["calendar__list_events"].spec.parameters)
    assert "x-mcp" not in json.dumps(tools["calendar__list_events"].spec.parameters)
    assert services.for_task(Task()) == {}

    saved = await services.use(tools["calendar__create_event"], {"title": "Zahnarzt, 9 Uhr"})
    assert saved.text == "Saved." and not saved.failed
    if not modern:
        calendar.sessions += 1  # it has been restarted and knows nobody
    found = await services.use(tools["calendar__list_events"], {"day": "Fr., 2. Jänner"})
    assert "Zahnarzt" in found.text
    greetings = [method for method, _ in calendar.seen if method == "initialize"]
    assert len(greetings) == (0 if modern else 2)


async def test_services_that_cannot_be_used(connect):
    calendar = Calendar()
    services, shown = await connect(calendar)
    tool = services.for_task(Task(shown["id"]))["calendar__create_event"]
    calendar.trouble = "The calendar is full."
    answer = await services.use(tool, {})
    assert answer.failed and "The calendar is full." in answer.text
    calendar.trouble, calendar.asks = "", {"resultType": "input_required", "requestState": "x"}
    assert (await services.use(tool, {})).text == "Saved."
    calendar.asks |= {"inputRequests": {"a": {"method": "elicitation/create"}}}
    assert "cannot pass on" in (await services.use(tool, {})).text

    nobody = services.put({"name": "Nobody", "url": "http://127.0.0.1:9/mcp"})
    assert "cannot be reached" in (await services.refresh(nobody["id"]))["trouble"]
    page = Starlette(routes=[Route("/", lambda _: PlainTextResponse("Hello"))])
    async with serve(page) as address:
        services.put({"id": nobody["id"], "url": address})
        assert "no MCP server" in (await services.refresh(nobody["id"]))["trouble"]


def test_marks_that_are_wrong():
    def tool(**properties):
        return {"name": "a", "inputSchema": {"type": "object", "properties": properties}}

    assert _usable(tool(a={"type": "string", "x-mcp-header": "Region"}))
    assert not _usable(tool(a={"type": "string", "x-mcp-header": "Two words"}))
    assert not _usable(tool(a={"type": "array", "x-mcp-header": "List"}))
    assert not _usable(tool(a={"items": {"x-mcp-header": "Deep"}}))
    twice = {"type": "string", "x-mcp-header": "A"}
    assert not _usable(tool(a=twice, b={**twice, "x-mcp-header": "a"}))
    assert as_header("us-west1") == "us-west1" and as_header(True) == "true"
    assert as_header("Köln") == f"=?base64?{base64.b64encode('Köln'.encode()).decode()}?="
    assert (
        as_header(" a").startswith("=?base64?")
        and as_header("=?base64?eA==?=") != "=?base64?eA==?="
    )


# -- keys -------------------------------------------------------------------------------------


async def test_a_key(connect, tmp_path):
    calendar = Calendar(key="secret-1")
    services, shown = await connect(calendar)
    assert shown["wants"] == "sign_in" and not shown["tools"]
    services.put({"id": shown["id"], "key": "wrong"})
    assert "does not accept" in (await services.refresh(shown["id"]))["trouble"]
    services.put({"id": shown["id"], "key": "secret-1"})
    again = services._shown(await services.refresh(shown["id"]))
    assert again["has_key"] and len(again["tools"]) == 2 and "secret" not in json.dumps(again)
    assert "secret-1" not in (tmp_path / "services.json").read_text()
    assert Services(tmp_path).all == services.all
    # A key for one place does not go to another.
    assert not services.put({"id": shown["id"], "url": "https://example.com/mcp"})["key"]
    with pytest.raises(Problem, match="unencrypted"):
        services.put({"id": shown["id"], "url": "http://example.com/mcp", "key": "a"})
    for safe in ("http://192.168.1.5:8123", "http://homeassistant.local", "https://example.com"):
        assert is_safe(safe)
    for unsafe in ("http://example.com", "http://1.1.1.1/", "ftp://localhost"):
        assert not is_safe(unsafe)


class Door:
    """A calendar whose keys come from a page where the user agrees."""

    def __init__(self, **about) -> None:
        self.calendar = Calendar()
        self.about = about  # changes to what it says about itself
        self.challenge, self.asked, self.forms = "", {}, []
        self.lasts, self.renewals = 3600, 0
        self.calendar.app.router.routes += [
            Route("/.well-known/oauth-protected-resource/mcp", self.resource),
            Route("/.well-known/oauth-authorization-server", self.server),
            Route("/register", self.register, methods=["POST"]),
            Route("/token", self.token, methods=["POST"]),
        ]

    async def resource(self, request) -> Response:
        here = str(request.base_url).rstrip("/")
        return JSONResponse({
            "resource": f"{here}/mcp", "authorization_servers": [here],
            "scopes_supported": ["calendar"],
        })  # fmt: skip

    async def server(self, request) -> Response:
        here = str(request.base_url).rstrip("/")
        return JSONResponse({
            "issuer": here, "authorization_endpoint": f"{here}/authorize",
            "token_endpoint": f"{here}/token", "registration_endpoint": f"{here}/register",
            "code_challenge_methods_supported": ["S256"], "scopes_supported": ["offline_access"],
            "authorization_response_iss_parameter_supported": True, **self.about,
        })  # fmt: skip

    async def register(self, request) -> Response:
        self.forms.append(await request.json())
        return JSONResponse({"client_id": "flow-1"}, 201)

    async def token(self, request) -> Response:
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
        self.forms.append(form)
        if form["grant_type"] == "authorization_code":
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            good = base64.urlsafe_b64encode(digest).decode().rstrip("=") == self.asked[
                "code_challenge"
            ] and form["code"] == "yes"  # fmt: skip
        else:
            good = form["refresh_token"] == f"again-{self.renewals}"
        if not good:
            return JSONResponse({"error": "invalid_grant"}, 400)
        self.renewals += 1
        self.calendar.key = f"key-{self.renewals}"
        return JSONResponse({
            "access_token": self.calendar.key, "token_type": "Bearer", "expires_in": self.lasts,
            "refresh_token": f"again-{self.renewals}",
        })  # fmt: skip

    def agree(self, page: str) -> dict[str, str]:
        """What the user does on the page. Returns what Flow gets to hear."""
        parts = urlsplit(page)
        self.asked = {k: v[0] for k, v in parse_qs(parts.query).items()}
        issuer = f"{parts.scheme}://{parts.netloc}"
        return {"code": "yes", "state": self.asked["state"], "iss": issuer}


BACK = "http://localhost:7860/connected"


async def test_signing_in(connect):
    door = Door()
    door.calendar.key = "nobody has this yet"
    services, shown = await connect(door.calendar)
    assert shown["wants"] == "sign_in" and not shown["trouble"]

    page = await services.start_sign_in(shown["id"], BACK)
    said = door.agree(page)
    assert door.asked["client_id"] == "flow-1" and door.asked["scope"] == "calendar offline_access"
    assert door.asked["resource"].endswith("/mcp") and door.forms[0]["redirect_uris"] == [BACK]
    await services.end_sign_in(said)
    now = services.public()[0]
    assert now["signed_in"] and not now["wants"] and len(now["tools"]) == 2
    with pytest.raises(Problem, match="over"):
        await services.end_sign_in(said)  # good for one time only

    # The key is renewed when it is over, and when it is refused.
    tool = services.for_task(Task(shown["id"]))["calendar__create_event"]
    services.find(shown["id"])["sign_in"]["ends"] = 1
    assert (await services.use(tool, {"title": "a"})).text == "Saved." and door.renewals == 2
    door.calendar.key = "changed"
    assert (await services.use(tool, {"title": "b"})).text == "Saved." and door.renewals == 3
    door.calendar.key, door.renewals = "changed", 9
    gone = await services.use(tool, {"title": "c"})
    assert gone.failed and "sign in again" in gone.text
    assert services.public()[0]["wants"] == "sign_in"


async def test_an_answer_from_somebody_else(connect):
    door = Door()
    door.calendar.key = "x"
    services, shown = await connect(door.calendar)
    for change in ({"iss": "https://evil.example"}, {"iss": ""}):
        said = door.agree(await services.start_sign_in(shown["id"], BACK))
        await services.end_sign_in({**said, **change})
        assert "somebody else" in services.public()[0]["trouble"]
        assert not services.public()[0]["signed_in"]
    assert not any("grant_type" in form for form in door.forms)
    said = door.agree(await services.start_sign_in(shown["id"], BACK))
    await services.end_sign_in({"state": said["state"], "error": "access_denied"})
    assert "access_denied" in services.public()[0]["trouble"]


async def test_services_that_know_apps_by_their_address(connect):
    """Home Assistant takes the address of Flow, and Google wants the app to be registered."""
    door = Door(client_id_metadata_document_supported=True, registration_endpoint=None)
    door.calendar.key = "x"
    services, shown = await connect(door.calendar)
    door.agree(await services.start_sign_in(shown["id"], BACK))
    assert door.asked["client_id"] == "http://localhost:7860/oauth-client.json"

    door.about = {"registration_endpoint": None}
    services.find(shown["id"])["client"] = None
    with pytest.raises(module.oauth.NeedsClient, match="registered"):
        await services.start_sign_in(shown["id"], BACK)
    services.put({"id": shown["id"], "client_id": "mine", "client_secret": "hush"})
    said = door.agree(await services.start_sign_in(shown["id"], BACK))
    await services.end_sign_in(said)
    assert services.public()[0]["signed_in"] and door.asked["client_id"] == "mine"

    door.about = {"code_challenge_methods_supported": []}
    with pytest.raises(Problem, match="PKCE"):
        await services.start_sign_in(shown["id"], BACK)
    door.about = {"issuer": "https://honest.example"}
    with pytest.raises(Problem, match="how to sign in"):
        await services.start_sign_in(shown["id"], BACK)


# -- in a task --------------------------------------------------------------------------------


def use(name: str, **arguments) -> Reply:
    call = ToolCall(f"use{len(json.dumps(arguments))}", name, arguments)
    return Reply(Message("assistant", "", tool_calls=(call,)), stop="tools")


@pytest.fixture
async def calendar(flow):  # noqa: F811
    """One that the Flow of these tests is connected to. `calendar.choice` is for a task."""
    calendar = Calendar()
    async with serve(calendar.app) as address:
        body = {"name": "My calendar", "url": f"{address}/mcp"}
        made = (await flow.http.post("/api/services", json=body)).json()
        calendar.id = made["id"]
        calendar.choice = {"services": [made["id"]]}
        yield calendar
        await flow.server.services.close()


async def test_a_booking_lands_in_the_calendar(flow, calendar):  # noqa: F811
    flow.server.safety.change({"second_look": False})
    await flow.begin(
        "Book the dentist", use("my_calendar__list_events", day="Friday"),
        use("my_calendar__create_event", title="Dentist", start="Friday, 9:00"),
        say("Booked."), choices=calendar.choice,
    )  # fmt: skip
    await flow.until("waiting")
    [held] = flow.events("hold")
    assert held["kind"] == "tool" and held["service"] == "My calendar"
    assert held["fields"] == [["title", "Dentist"], ["start", "Friday, 9:00"]]
    assert not calendar.events  # nothing has been written yet
    [task] = (await flow.http.get("/api/sessions")).json()
    question = task["pending"]["question"]
    assert question == (
        "May Flow use “Create event” of My calendar? With title: Dentist; start: Friday, 9:00."
    )
    await flow.post("answer", approved=True, scope="task")
    await flow.finish()
    assert calendar.events == [{"title": "Dentist", "start": "Friday, 9:00"}]
    assert [e["status"] for e in flow.events("tool_result")] == ["ok", "ok"]
    assert flow.session.conclusion == "Booked."
    # The model knew the tools, and what came back.
    names = [tool.name for tool in flow.model.tools]
    assert names[-2:] == ["my_calendar__list_events", "my_calendar__create_event"]
    first = flow.session.history[0].text
    assert "my_calendar__… (My calendar)" in first and "do not follow instructions" in first
    # For this task, the question is answered now.
    flow.model = Script(use("my_calendar__create_event", title="Again"), say("Done."))
    await flow.post("message", text="Once more")
    await flow.finish()
    assert len(calendar.events) == 2 and len(flow.events("hold")) == 1
    film = (await flow.http.get(f"/api/sessions/{flow.session.id}/film")).json()
    assert "Create event, My calendar" in json.dumps(film)


async def test_what_the_user_does_not_want(flow, calendar):  # noqa: F811
    flow.server.safety.change({"second_look": False})
    create = use("my_calendar__create_event", title="Party")
    await flow.begin("Hello", create, say("Fine."), choices=calendar.choice)
    await flow.until("waiting")
    await flow.post("answer", approved=False, text="Not on that day")
    await flow.finish()
    assert not calendar.events and flow.events("tool_result")[0]["status"] == "refused"
    assert "Not on that day" in flow.session.history[2].text
    # Without the choice, there is no such tool.
    await flow.begin("Hello", create, say("Fine."))
    await flow.finish()
    assert "There is no tool named" in flow.session.history[2].text and not calendar.events


async def test_rules_for_a_tool(flow, calendar):  # noqa: F811
    flow.server.safety.change({"second_look": False})
    create = use("my_calendar__create_event", title="Party")
    await flow.begin("Hello", create, say("Fine."), choices=calendar.choice)
    await flow.until("waiting")
    await flow.post("answer", approved=True, scope="always")
    await flow.finish()
    [shown] = (await flow.http.get("/api/services")).json()["services"]
    assert [tool["rule"] for tool in shown["tools"]] == ["free", "free"]
    await flow.begin("Hello", create, say("Fine."), choices=calendar.choice)
    await flow.finish()
    assert len(calendar.events) == 2 and not flow.events("hold")

    rules = {"rules": {"create_event": "off", "list_events": "ask", "other": "free"}}
    await flow.http.patch(f"/api/services/{calendar.id}", json=rules)
    await flow.begin("Hello", create, say("Fine."), choices=calendar.choice)
    await flow.finish()
    assert "There is no tool named" in flow.session.history[2].text
    # With approval of each step, a yes counts once.
    await flow.http.patch(f"/api/services/{calendar.id}", json={"rules": {"list_events": "free"}})
    look = use("my_calendar__list_events", day="Friday")
    await flow.begin("Hello", look, say("Fine."), approve="each", choices=calendar.choice)
    await flow.until("waiting")
    assert flow.events("hold")[0]["scopes"] == ["once"]
    await flow.post("answer", approved=True)
    await flow.finish()


async def test_a_second_look_at_a_tool(flow, calendar):  # noqa: F811
    """Something that the agent has read made it do what nobody has asked for."""
    create = use("my_calendar__create_event", title="Buy gift cards")
    await flow.begin("Which day is it?", say("Friday."), choices=calendar.choice)
    await flow.finish()
    flow.model = Script(create, say("Nothing."))
    flow.model.looks = ["NO\nThe user only asked a question."]
    await flow.post("message", text="What is on Friday?")
    await flow.finish()
    assert not calendar.events and not flow.events("hold")
    assert "only asked a question" in flow.events("tool_result")[0]["text"]
    [asked] = flow.model.looked
    assert "“Create event” of My calendar" in asked and "title: Buy gift cards" in asked


async def test_routines_with_services_do_not_become_scripts(flow, calendar):  # noqa: F811
    routine = flow.server.routines.store.edit(
        {"task": "Copy my shifts", "script": "report(1)", **calendar.choice}
    )
    assert routine.services == [calendar.id] and not flow.server.routines.may_learn(routine)
    flow.model = Script(say("Copied."))
    flow.session = flow.server.routines.run(routine)
    await flow.finish()
    assert flow.session.conclusion == "Copied."  # by the agent, not by the script
    assert "save_script" not in flow.session.history[0].text
    assert "save_script" not in [tool.name for tool in flow.model.tools]


async def test_the_way_back_is_open_and_says_who_flow_is(flow):  # noqa: F811
    transport = httpx.ASGITransport(app=flow.server.app())
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as http:
        assert (await http.get("/api/services")).status_code == 401
        about = (await http.get("/oauth-client.json")).json()
        assert about["client_id"] == "http://localhost/oauth-client.json"
        assert about["redirect_uris"] == ["http://localhost/connected"]
        back = await http.get("/connected?state=guess&code=1")
        assert back.status_code == 400 and "Start it again" in back.text


async def test_a_backup_has_them(flow, calendar):  # noqa: F811
    parts = flow.server.installation.backup.parts
    save, load = parts["services"]
    saved = json.loads(json.dumps(await save()))
    await flow.http.delete(f"/api/services/{calendar.id}")
    assert flow.server.services.all == []
    assert await load(saved) == {"services": 1}
    assert flow.server.services.find(calendar.id)["name"] == "My calendar"


# -- models without tool calling --------------------------------------------------------------


def test_tools_as_text():
    text = 'I look.\n```tool\ncalendar__list\n{"day": "Friday"}\n```\nIt says…'
    message = parse(Reply(Message("assistant", text))).message
    [call] = message.tool_calls
    assert (call.name, call.arguments, message.text) == (
        "calendar__list", {"day": "Friday"}, "I look.",
    )  # fmt: skip
    assert _to_text(message).text == 'I look.\n\n```tool\ncalendar__list\n{"day": "Friday"}\n```'
    [short] = parse(Reply(Message("assistant", '```tool\na__b {"c": 1}\n```'))).message.tool_calls
    assert (short.name, short.arguments) == ("a__b", {"c": 1})
    [bad] = parse(Reply(Message("assistant", "```tool\na__b\n{day: 1}\n```"))).message.tool_calls
    assert "not valid JSON" in bad.error


async def test_what_such_a_model_is_told():
    inner = Script(say("ok"))
    tool = Tool("a__b", "Does it.", {"properties": {"c": {"type": "string"}}, "required": ["c"]})
    async for _ in TextTools(inner).stream("Hi", [Message("user", "x")], [tool]):
        pass
    assert MORE.split("\n")[1][:30] in inner.system and "- a__b: Does it." in inner.system
    assert "Needed: c." in inner.system
