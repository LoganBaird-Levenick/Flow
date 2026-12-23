"""Flow as an MCP server for programs that speak the version of July 2026."""

import asyncio
import json

import httpx2 as httpx
import pytest

from .test_agent import Script, ask, browsers, code, flow, sandbox, say  # noqa: F401

META = "io.modelcontextprotocol/"
MODERN = "2026-07-28"
FORMS = {"elicitation": {"form": {}}}
SEND = {"id": "h2", "label": "Send message", "url": "https://shop.test/chat"}
PAY = {
    "id": "h1", "label": "Buy now", "url": "https://shop.test/cart", "money": "yes",
    "prices": [[["Total", "€49.90"]]],
}  # fmt: skip


class Program:
    """Another agent. `can` is what it can do."""

    def __init__(self, http, can) -> None:
        self.http, self.can, self.count = http, can, 0

    async def post(self, method, params=None, version=MODERN, headers=(), **body):
        self.count += 1
        about = {META + "protocolVersion": version, META + "clientCapabilities": self.can}
        params = {"_meta": about, **(params or {})}
        sent = {"MCP-Protocol-Version": version, "Mcp-Method": method}
        if "name" in params:
            sent["Mcp-Name"] = params["name"]
        message = {"jsonrpc": "2.0", "id": self.count, "method": method, "params": params, **body}
        sent = {name: value for name, value in {**sent, **dict(headers)}.items() if value}
        return await self.http.post("/mcp", json=message, headers=sent)

    async def call(self, name, answer=None, before=None, **arguments):
        """Call a tool, or call it again with the user's answer to what came before."""
        params = {"name": name, "arguments": arguments}
        if before:
            params["requestState"] = before["requestState"]
        if answer:
            params["inputResponses"] = {next(iter(before["inputRequests"])): answer}
        response = await self.post("tools/call", params)
        assert response.status_code == 200, response.text
        return response.json()["result"]

    async def refused(self, *args, **options):
        response = await self.post(*args, **options)
        return response.status_code, response.json()["error"]["code"]


@pytest.fixture
async def program(flow):  # noqa: F811
    token = (await flow.http.get("/api/connections")).json()["mcp_token"]
    app = httpx.ASGITransport(app=flow.server.app())
    async with httpx.AsyncClient(transport=app, base_url="http://localhost") as http:
        http.headers["Authorization"] = f"Bearer {token}"
        yield Program(http, FORMS)


def asked(result) -> dict:
    assert result["resultType"] == "input_required", result
    [request] = result["inputRequests"].values()
    assert request["method"] == "elicitation/create" and request["params"]["mode"] == "form"
    return request["params"]


def text(result) -> str:
    assert result["resultType"] == "complete", result
    return result["content"][0]["text"]


async def test_no_greeting_is_needed(program):
    found = (await program.post("server/discover")).json()["result"]
    assert found["supportedVersions"][:2] == [MODERN, "2025-11-25"]
    assert found["capabilities"] == {"tools": {}} and "browse_task" in found["instructions"]
    assert found["_meta"][META + "serverInfo"]["name"] == "flow"
    listed = (await program.post("tools/list")).json()["result"]
    assert listed["ttlMs"] > 0 and listed["cacheScope"] == "public"
    assert listed["resultType"] == "complete" and len(listed["tools"]) == 4


async def test_what_does_not_follow_the_rules(program):
    assert await program.refused("ping") == (404, -32601)  # it is gone since this version
    assert await program.refused("tools/call", {"name": "nope"}) == (400, -32602)
    old = await program.post("tools/list", version="2030-01-01")
    assert old.status_code == 400 and old.json()["error"]["code"] == -32022
    assert old.json()["error"]["data"]["supported"][0] == MODERN
    wrong = [("Mcp-Method", "tools/call")], [("Mcp-Method", None)]
    wrong += [("MCP-Protocol-Version", "2025-11-25")], [("MCP-Protocol-Version", None)]
    for headers in wrong:
        assert await program.refused("tools/list", headers=headers) == (400, -32020), headers
    call = {"name": "stop_task", "arguments": {"id": "x"}}
    assert await program.refused("tools/call", call, headers=[("Mcp-Name", "x")]) == (400, -32020)
    encoded = [("Mcp-Name", "=?base64?c3RvcF90YXNr?=")]
    assert (await program.post("tools/call", call, headers=encoded)).status_code == 200
    assert await program.refused("tools/list", {"_meta": {}}) == (400, -32602)
    about = {META + "protocolVersion": MODERN}  # not what it can do
    assert await program.refused("tools/list", {"_meta": about}) == (400, -32602)


async def test_a_question_goes_through_the_program(program, flow):  # noqa: F811
    flow.model = Script(ask("Which colour?"), say("Ordered in blue."))
    first = await program.call("browse_task", task="Order a pen")
    form = asked(first)
    assert "Which colour?" in form["message"] and form["requestedSchema"]["required"] == ["answer"]
    # The user closes the form. The task goes on waiting, and is not started again.
    closed = await program.call("browse_task", {"action": "cancel"}, first, task="Order a pen")
    assert "still waits" in text(closed) and len(flow.server.store.sessions) == 1
    [session] = flow.server.store.sessions.values()
    again = await program.call("wait_for_task", id=session.id)
    answer = {"action": "accept", "content": {"answer": "Blue"}}
    done = await program.call("wait_for_task", answer, again, id=session.id)
    assert text(done) == "Ordered in blue." and len(flow.server.store.sessions) == 1
    assert "Blue" in str(flow.model.seen[-1])


async def test_a_program_that_cannot_ask(program, flow, monkeypatch):  # noqa: F811
    monkeypatch.setattr("flow.server.mcp.PATIENCE_S", 1.5)
    flow.model = Script(ask("Which colour?"), say("Ordered."))
    program.can = {"elicitation": {"url": {}}}
    waits = text(await program.call("browse_task", task="Order a pen"))
    assert "has to answer in Flow's window: Which colour?" in waits


async def test_a_click_is_allowed_from_there(program, flow, browsers):  # noqa: F811
    flow.server.safety.change({"second_look": False})
    browsers.holds = [{**SEND, "fields": [["Message", "Hello"]]}]
    flow.model = Script(code("1"), say("Sent."))
    first = await program.call("browse_task", task="Say hello")
    form = asked(first)
    assert "press “Send message” on shop.test?" in form["message"]
    assert "Message: Hello" in form["message"]
    choices = [one["const"] for one in form["requestedSchema"]["properties"]["decision"]["oneOf"]]
    assert choices == ["once", "task", "no"]  # not for good
    answer = {"action": "accept", "content": {"decision": "once"}}
    assert text(await program.call("browse_task", answer, first, task="Say hello")) == "Sent."
    assert "press h2" in browsers.log


@pytest.mark.parametrize("answer", [
    {"action": "decline"},
    {"action": "accept", "content": {"decision": "no"}},
    {"action": "accept", "content": {"decision": "always"}},
    {"action": "accept", "content": {"decision": "once", "remark": "Write it in French"}},
])  # fmt: skip
async def test_a_click_is_not_allowed_from_there(program, flow, browsers, answer):  # noqa: F811
    flow.server.safety.change({"second_look": False})
    browsers.holds = [SEND]
    flow.model = Script(code("1"), say("I did not send it."))
    first = await program.call("browse_task", task="Say hello")
    done = await program.call("browse_task", answer, first, task="Say hello")
    assert text(done) == "I did not send it." and "drop h2" in browsers.log
    if "content" in answer and "remark" in answer["content"]:
        assert "in French" in str(flow.model.seen[-1])


async def until_it_waits(program, task: str) -> str:
    """As a program does it that is told to call again. On a busy computer, it is told so."""
    told = text(await program.call("browse_task", task=task))
    for _ in range(20):
        if "still running" not in told:
            break
        told = text(await program.call("wait_for_task", id=told.split()[1]))
    return told


async def test_what_is_only_allowed_in_flow(program, flow, browsers, monkeypatch):  # noqa: F811
    monkeypatch.setattr("flow.server.mcp.PATIENCE_S", 1.5)
    flow.server.safety.change({"second_look": False})
    browsers.holds = [PAY]
    flow.model = Script(code("1"), say("Bought."))
    waits = await until_it_waits(program, "Buy a pen")
    assert "answer in Flow's window" in waits and "€49.90" in waits
    flow.server.safety.change({"programs_allow": False})
    browsers.holds = [SEND]
    flow.model = Script(code("1"), say("Sent."))
    waits = await until_it_waits(program, "Say hello")
    assert "answer in Flow's window: May Flow press “Send message”" in waits


async def test_what_the_program_brings_back_is_checked(program, flow, monkeypatch):  # noqa: F811
    flow.model = Script(ask("Which colour?"), say("Ordered."))
    first = await program.call("browse_task", task="Order a pen")
    answer = {"question": {"action": "accept", "content": {"answer": "Blue"}}}
    call = {"name": "browse_task", "arguments": {"task": "Order a pen"}, "inputResponses": answer}

    async def refused(state, **changes) -> bool:
        return await program.refused(
            "tools/call", {**call, "requestState": state, **changes}
        ) == (400, -32602)  # fmt: skip

    assert await refused("made up") and await refused(first["requestState"][:-3] + "abc")
    assert await refused(first["requestState"], arguments={"task": "Something else"})
    assert await refused(first["requestState"], name="stop_task")
    monkeypatch.setattr("flow.server.mcp.ANSWER_WITHIN_S", -1)
    [session] = flow.server.store.sessions.values()
    late = await program.call("wait_for_task", id=session.id)
    call["name"], call["arguments"] = "wait_for_task", {"id": session.id}
    assert await refused(late["requestState"])
    assert session.pending  # none of these has answered it


async def test_a_question_that_was_answered_in_flow_meanwhile(program, flow):  # noqa: F811
    flow.model = Script(ask("Which colour?"), say("Ordered in red."))
    first = await program.call("browse_task", task="Order a pen")
    [session] = flow.server.store.sessions.values()
    session.answer({"text": "Red"})
    while session.busy:
        await asyncio.sleep(0.01)
    late = {"action": "accept", "content": {"answer": "Blue"}}
    done = await program.call("browse_task", late, first, task="Order a pen")
    assert text(done) == "Ordered in red." and "Blue" not in json.dumps(session.events)
