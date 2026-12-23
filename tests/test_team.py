"""Several browsers and several agents, with a model that plays all the roles."""

from __future__ import annotations

import asyncio
import re

import pytest

from flow.server import fleet as fleet_module
from flow.server.agent import read_parts
from flow.server.models import Message, ModelError, Reply, ToolCall, Usage
from flow.server.models.text_tools import _to_text, parse
from flow.server.sessions import SessionStore

from .test_agent import Script, ask, browsers, code, flow, sandbox, say  # noqa: F401


def delegate(*names: str) -> Reply:
    parts = [{"title": name, "task": f"Look up {name}"} for name in names]
    call = ToolCall("d1", "delegate", {"parts": parts})
    return Reply(Message("assistant", tool_calls=(call,)), Usage(100, 10), stop="tools")


class Crew:
    """Gives every agent its own script. Helpers are told apart by what they look up."""

    def __init__(self, lead: list, **helpers: list) -> None:
        self.lead = Script(*lead)
        self.helpers = {name: Script(*replies) for name, replies in helpers.items()}
        self.seen = self.lead.seen
        self.config = self.lead.config
        self.tools: list[str] = []

    async def capabilities(self):
        return self.lead.caps

    async def close(self):
        pass

    async def stream(self, system, messages, tools):
        if part := re.search(r"<your_part>\nLook up (\w+)", messages[0].text):
            script = self.helpers[part[1]]
        else:
            script = self.lead
            self.tools = [tool.name for tool in tools] or self.tools
        async for event in script.stream(system, messages, tools):
            yield event


@pytest.fixture
def team(flow):  # noqa: F811
    async def begin(crew: Crew, browsers: int = 2, **options):  # noqa: F811
        flow.model = crew
        body = {"browsers": browsers, **options}
        created = await flow.http.post("/api/sessions", json=body)
        flow.session = flow.server.store.get(created.json()["id"])
        await flow.post("message", text="Compare them")
        return flow.session

    flow.team = begin
    return flow


async def until(condition):
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.02)
    pytest.fail("it never happened")


WHERE = "import os, time; time.sleep(.3); print(os.environ['WHERE'])"


async def test_parts_are_done_side_by_side(team, browsers):  # noqa: F811
    crew = Crew(
        [delegate("a", "b", "c"), code("'combining'"), say("a wins")],
        a=[code(WHERE), say("a is 1")],
        b=[code(WHERE), say("b is 2")],
        c=[code(WHERE), say("c is 3")],
    )
    session = await team.team(crew, browsers=2)
    await team.finish()

    assert crew.tools == ["delegate", "python", "ask_user"]
    assert session.conclusion == "a wins" and session.outcome == "done"
    # Two browsers for three parts, and the lead's own is one of them.
    assert browsers.log == ["open b0 with logins"]
    places = [h.events_of("result")[0]["output"].strip() for h in session.helpers]
    assert sorted(places[:2]) == ["b0", "main"] and places[2] in ("b0", "main")

    first, second = crew.lead.seen[0][0].text, crew.lead.seen[1][-1].text
    assert "You have 2 browsers" in first
    reports = re.findall(r'<part number="(\d)" title="(\w)">\n(.*)\n</part>', second)
    assert reports == [("1", "a", "a is 1"), ("2", "b", "b is 2"), ("3", "c", "c is 3")]
    told = crew.helpers["b"].seen[0][0].text
    assert "Compare them" in told and "Other agents do these parts: a; c\n" in told
    assert "You have 2 browsers" not in told

    assert [e["type"] for e in team.events()][:4] == ["user", "reply", "delegate", "delegated"]
    listed = (await team.http.get("/api/sessions")).json()
    assert [(s["id"], s["parts"], s["parts_done"]) for s in listed] == [(session.id, 3, 3)]
    assert listed[0]["answer"] == "a wins"
    state = (await team.http.get(f"/api/sessions/{session.id}")).json()["team"]
    assert [h["outcome"] for h in state["helpers"]] == ["done"] * 3
    assert {w["browser"] for w in state["windows"]} == {"main", "b0"}
    photo = await team.http.get(f"/api/sessions/{session.helpers[0].id}/photo")
    assert photo.content == b"jpeg"

    restored = SessionStore(team.server.store.root).get(session.id)
    assert [h.title for h in restored.helpers] == ["a", "b", "c"]
    assert restored.helpers[0].lead is restored


async def test_a_question_from_a_helper_reaches_the_task(team):
    crew = Crew([delegate("a"), say("ok")], a=[ask("Which one?"), say("the red one")])
    session = await team.team(crew)
    helper = None
    for _ in range(300):
        pending = (await team.http.get(f"/api/sessions/{session.id}")).json()["pending"]
        if pending:
            helper = pending["session"]
            break
        await asyncio.sleep(0.02)
    assert pending["question"] == "Which one?" and helper == session.helpers[0].id
    reply = await team.http.post(f"/api/sessions/{helper}/answer", json={"text": "red"})
    assert reply.status_code == 200
    await team.finish()
    assert "the red one" in crew.lead.seen[1][-1].text
    late = await team.http.post(f"/api/sessions/{helper}/message", json={"text": "and?"})
    assert late.status_code == 409


async def test_stopping_one_part_and_failing_parts(team):
    slow = code("import time; time.sleep(20)")
    crew = Crew([delegate("a", "b"), say("ok")], a=[slow], b=[ModelError("No credit.")])
    session = await team.team(crew)
    await until(lambda: len(session.helpers) == 2 and session.helpers[0].step)
    await team.http.post(f"/api/sessions/{session.helpers[0].id}/stop")
    await team.finish()
    assert [h.outcome for h in session.helpers] == ["stopped", "failed"]
    report = crew.lead.seen[1][-1].text
    assert "The user stopped this part" in report and "failed: No credit." in report


async def test_stopping_the_task_stops_everyone(team):
    slow = code("import time; time.sleep(20)")
    crew = Crew([delegate("a", "b", "c")], a=[slow], b=[slow], c=[slow])
    session = await team.team(crew)
    await until(lambda: [h.status for h in session.helpers] == ["running", "running", "queued"])
    await team.post("stop")
    assert session.status == "idle" and session.outcome == "stopped"
    assert [h.outcome for h in session.helpers] == ["stopped"] * 3
    assert all(lease.user is None for lease in team.server.fleet.leases.values())
    # The history stays valid for providers that insist on a result for every call.
    assert session.history[-1].role == "tool" and "Stopped" in session.history[-1].text


async def test_tasks_run_at_the_same_time(team, browsers):  # noqa: F811
    first = await team.team(Crew([ask("?")]), browsers=1)
    await team.until("waiting")
    second = await team.team(Crew([ask("?")]), browsers=1)
    await team.until("waiting")
    third = await team.team(Crew([ask("?")]), browsers=1, logins=False)
    await team.until("waiting")
    assert [first.browser, second.browser, third.browser] == ["main", "b0", "b1"]
    assert browsers.log == ["open b0 with logins", "open b1"]
    main = (await team.http.get("/api/status")).json()["main_browser"]["session"]
    assert main["id"] == first.id


async def test_waiting_for_a_free_browser(team, browsers):  # noqa: F811
    browsers.maximum = 2
    first = await team.team(Crew([ask("?"), say("1")]), browsers=1)
    await team.until("waiting")
    second = await team.team(Crew([ask("?"), say("2")]), browsers=1)
    await team.until("waiting")
    third = await team.team(Crew([say("3")]), browsers=1)
    await team.until("queued")
    run = await team.http.post(f"/api/sessions/{third.id}/run", json={"code": "1"})
    assert run.status_code == 409
    second.answer({"text": "go"})
    await asyncio.wait_for(asyncio.shield(third.task), 20)
    assert third.conclusion == "3"
    # The browser of a finished task makes room for a new one, and is not handed on.
    assert browsers.log == ["open b0 with logins", "close b0", "open b2 with logins"]
    assert second.windows == [] and first.windows == [{"browser": "main", "session": first.id}]


async def test_a_team_takes_the_room_of_a_finished_one(team, browsers):  # noqa: F811
    for _ in range(3):
        parts = {name: [code(WHERE), say(name)] for name in "abcdef"}
        session = await team.team(Crew([delegate(*parts), say("ok")], **parts), browsers=4)
        await team.finish()
        assert [(h.outcome, h.trouble) for h in session.helpers] == [("done", "")] * 6
        assert len(browsers.browsers) <= 4


async def test_idle_browsers_are_closed_after_a_while(team, browsers, monkeypatch):  # noqa: F811
    crew = Crew(
        [delegate("a", "b"), say("ok")], a=[code(WHERE), say("1")], b=[code(WHERE), say("2")]
    )
    session = await team.team(crew)
    await team.finish()
    await asyncio.sleep(0)
    await team.server.fleet.tidy()
    assert len(session.windows) == 2
    monkeypatch.setattr(fleet_module, "KEEP_OPEN_S", -1)
    await team.server.fleet.tidy()
    assert browsers.log[-1] == "close b0" and len(session.windows) == 1
    photo = await team.http.get(f"/api/sessions/{session.helpers[1].id}/photo")
    assert photo.status_code == 200  # the last one is kept


async def test_deleting_a_task_closes_its_browsers(team, browsers):  # noqa: F811
    crew = Crew(
        [delegate("a", "b"), say("ok")], a=[code(WHERE), say("1")], b=[code(WHERE), say("2")]
    )
    session = await team.team(crew, logins=False)
    await team.finish()
    part = await team.http.delete(f"/api/sessions/{session.helpers[0].id}")
    assert part.status_code == 409
    assert (await team.http.delete(f"/api/sessions/{session.id}")).status_code == 204
    assert team.server.store.sessions == {} and list(browsers.browsers) == ["main"]


async def test_a_restarted_sandbox_is_noticed(team, browsers):  # noqa: F811
    session = await team.team(Crew([say("1")]), browsers=1, logins=False)
    await team.finish()
    del browsers.browsers[session.browser]
    browsers._add("orphan")
    team.model = Crew([say("2")])
    await team.post("message", text="again")
    await team.finish()
    assert session.conclusion == "2" and session.browser in browsers.browsers
    assert "orphan" not in browsers.browsers


async def test_a_browser_is_free_again_whatever_happens(team, monkeypatch):
    session = await team.team(Crew([ask("?")]), browsers=1)
    await team.until("waiting")
    session.save_photo = lambda _: (_ for _ in ()).throw(PermissionError("disk"))
    await team.post("stop")
    assert session.outcome == "stopped"
    assert [lease.user for lease in team.server.fleet.leases.values()] == [None]


async def test_leftovers_of_an_earlier_server_are_removed(team, browsers):  # noqa: F811
    browsers._add("orphan")
    await team.server.fleet.tidy()
    assert list(browsers.browsers) == ["main"]


async def test_the_number_of_browsers_is_checked(team):
    for wrong in (0, 17, "3", None):
        response = await team.http.post("/api/sessions", json={"browsers": wrong})
        assert response.status_code == 400


def test_parts_in_many_shapes():
    assert read_parts([{"title": "T", "task": "do"}]) == [("T", "do")]
    assert read_parts('[{"title": "T", "task": "do"}]') == [("T", "do")]
    assert read_parts({"parts": ["one", "two"]}) == [("one", "one"), ("two", "two")]
    assert read_parts([{"title": "T", "instructions": "do"}, {"task": "x\ny"}]) == [
        ("T", "do"),
        ("x", "x\ny"),
    ]
    assert read_parts(None) == read_parts("nonsense") == read_parts([{}, ""]) == []


def test_delegating_in_plain_text():
    text = "Splitting it.\n```delegate\n# A\nFind A.\nReport it.\n## B\nFind B.\n```\nThen I wait."
    reply = parse(Reply(Message("assistant", text)))
    (call,) = reply.message.tool_calls
    assert call.name == "delegate" and reply.stop == "tools"
    parts = [("A", "Find A.\nReport it."), ("B", "Find B.")]
    assert read_parts(call.arguments["parts"]) == parts
    again = parse(Reply(_to_text(reply.message)))
    assert read_parts(again.message.tool_calls[0].arguments["parts"]) == parts
