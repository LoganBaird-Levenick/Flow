"""Routines: when they run, what they learn, and what they tell the user."""

import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx2 as httpx
import pytest

from flow.server import alerts as alerts_module
from flow.server.models import Message, Reply, ToolCall
from flow.server.routines import RoutineError, as_markdown, changes, clean_schedule, next_time
from flow.server.sandbox import CellResult
from flow.server.scripts import problem, trouble_in

from .test_agent import Script, browsers, flow, sandbox, say  # noqa: F401


def at(text: str, zone: str = "Europe/Berlin") -> float:
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp()


def script(text: str, id: str = "s1") -> Reply:
    call = ToolCall(id, "save_script", {"code": text})
    return Reply(Message("assistant", tool_calls=(call,)), stop="tools")


def test_next_times():
    def after(schedule, moment, zone="Europe/Berlin"):
        when = next_time(clean_schedule(schedule), zone, at(moment, zone))
        return datetime.fromtimestamp(when, ZoneInfo(zone)).strftime("%a %d %b %H:%M")

    daily = {"time": "8:00"}
    assert after(daily, "2026-03-03 07:59") == "Tue 03 Mar 08:00"
    assert after(daily, "2026-03-03 08:00") == "Wed 04 Mar 08:00"
    assert (
        after({"time": "08:00", "days": [0, 1, 2, 3, 4]}, "2026-03-06 09:00") == "Mon 09 Mar 08:00"
    )
    assert after({"time": "08:00", "day": 31}, "2026-02-01 09:00") == "Sat 28 Feb 08:00"
    assert after({"every": 90}, "2026-03-03 08:00") == "Tue 03 Mar 09:30"
    # Clocks go forward on 29 March: still 8 o'clock, 23 hours later.
    assert after(daily, "2026-03-28 08:00") == "Sun 29 Mar 08:00"
    assert next_time(None, "UTC", 5) == 0


def test_bad_schedules():
    for bad in ({"every": 1}, {"time": "25:00"}, {"time": "8:00", "days": [9]}, {"x": 1}, "daily"):
        with pytest.raises(RoutineError):
            clean_schedule(bad)


def test_changes_say_what_is_new():
    old = [{"title": "A", "url": "/a", "price": 10}, {"title": "B", "url": "/b", "price": 5}]
    new = [{"title": "A", "url": "/a", "price": 8}, {"title": "C", "url": "/c", "price": 1}]
    assert changes(old, new) == ["New: C", "A: price 10 → 8", "Gone: B"]
    assert changes(old, old[::-1]) == [] and changes(None, new) == [] and changes([], []) == []
    assert changes(["x", "y"], ["y", "z"]) == ["New: z", "Gone: x"]
    assert changes({"n": 1, "k": 2}, {"n": 3, "k": 2}) == ["n: 1 → 3"]
    assert changes("one", "two") == ["one → two"] and changes(19.99, 17.5) == ["19.99 → 17.5"]
    same = [{"title": "A", "n": 1}, {"title": "A", "n": 2}]  # the titles do not tell them apart
    assert changes(same, [*same, {"title": "A", "n": 3}]) == ["New: A"]


def test_results_are_readable():
    rows = [{"name": "a|b", "url": "https://a.test"}, {"name": "c", "n": 2}]
    assert as_markdown(rows).splitlines() == [
        "| name | url | n |", "|---|---|---|", "| a\\|b | <https://a.test> |  |", "| c |  | 2 |",
    ]  # fmt: skip
    assert as_markdown([]) == "Nothing found." and as_markdown({"a": 1}) == "- **a**: 1"


@pytest.fixture
async def routines(flow, monkeypatch):  # noqa: F811
    """A server with routines, and what it sends to the user's phone."""
    flow.sent = []

    def receive(request: httpx.Request) -> httpx.Response:
        flow.sent.append(json.loads(request.content))
        return httpx.Response(200)

    flow.server.alerts.transport = httpx.MockTransport(receive)
    monkeypatch.setattr(alerts_module, "PATIENCE_S", 0)
    await flow.http.put("/api/alerts", json={"kind": "ntfy", "topic": "t"})

    async def create(**data):
        response = await flow.http.post("/api/routines", json={"task": "Watch it", **data})
        assert response.status_code == 201, response.text
        return response.json()

    async def run(id):
        await flow.http.post(f"/api/routines/{id}/run")
        return await finished(id)

    async def finished(id):
        while session := flow.server.routines.running.get(id):
            await asyncio.wait([session.task], timeout=20)
            await asyncio.sleep(0)
        await asyncio.sleep(0.05)
        return (await flow.http.get(f"/api/routines/{id}")).json()

    flow.create, flow.run, flow.finished = create, run, finished
    return flow


async def test_a_script_uses_the_browser_that_is_open(routines):
    own = "def sync_playwright(): raise OSError('no such file')\nsync_playwright()\nreport(1)"
    routines.model = Script(script(own), script("report(1)", "s2"), say("Done."))
    routine = await routines.finished((await routines.create())["id"])
    first, second = (m.text for m in routines.model.seen[-1] if m.role == "tool")
    assert "was not saved" in first and "Do not start a browser" in first
    assert "Do not start a browser" not in second and routine["script"] == "report(1)"


async def test_a_routine_learns_once_and_then_works_without_a_model(routines, workspace):
    (workspace / "price.json").write_text("[10]")
    read = "import json\nreport([{'title': 'Desk', 'price': json.load(open('price.json'))[0]}])"
    routines.model = Script(script(read), say("The desk costs 10."))
    created = await routines.create(schedule={"time": "08:00"}, zone="Europe/Berlin")
    routine = await routines.finished(created["id"])
    assert routine["script"] == read and routine["value"] == [{"title": "Desk", "price": 10}]
    assert [(r["how"], r["summary"], r["changed"]) for r in routine["runs"]] == [
        ("agent", "First result", False)
    ]
    assert "save_script" in routines.model.seen[0][0].text
    assert "The script works" in routines.model.seen[1][-1].text
    assert routines.sent == [] and routine["next_run"] > 0

    routines.model = Script()  # from now on, nobody asks it
    routine = await routines.run(created["id"])
    assert (routine["runs"][-1]["how"], routine["runs"][-1]["summary"]) == ("script", "No change")
    (workspace / "price.json").write_text("[8]")
    routine = await routines.run(created["id"])
    assert routine["runs"][-1]["summary"] == "Desk: price 10 → 8" and routine["runs"][-1]["changed"]
    assert [(m["title"], m["message"]) for m in routines.sent] == [
        ("Watch it", "Desk: price 10 → 8")
    ]
    last = routines.server.store.get(routine["runs"][-1]["session"])
    assert "| Desk | 8 |" in last.conclusion
    # Runs do not fill up the list of tasks.
    assert (await routines.http.get("/api/sessions")).json() == []
    listed = await routines.http.get("/api/sessions", params={"routine": created["id"]})
    assert len(listed.json()) == 3


async def test_a_broken_script_is_repaired(routines, workspace):
    routines.model = Script(script("report(open('a').read())"), say("One."))
    (workspace / "a").write_text("one")
    created = await routines.create()
    await routines.finished(created["id"])
    (workspace / "a").rename(workspace / "b")
    routines.model = Script(script("report(open('b').read())"), say("Still one."))
    routine = await routines.run(created["id"])
    told = routines.model.seen[0][0].text
    assert "has failed" in told and "FileNotFoundError" in told and "open('a')" in told
    assert "Last time, your answer was:\nOne." in told
    assert routine["script"] == "report(open('b').read())"
    assert routine["runs"][-1]["how"] == "agent" and routine["runs"][-1]["summary"] == "No change"
    assert routines.sent == []


def test_what_is_wrong_with_a_script():
    ended, failed = CellResult(status="ok"), CellResult(status="error", output="ZeroDivisionError")
    assert "ended with an error:\nZeroDivisionError" in problem("1/0", failed, None)
    assert problem("def go():\n    report(1)", ended, None).endswith("Add a last line: go()")
    helper = "def a(x): return x\ndef b(given):\n    report(a(given))"
    assert problem(helper, ended, None).endswith("Add a last line: b(given)")
    for script in ("x = 1", "def a(): pass\na()", "await x", "def"):
        assert problem(script, ended, None) == "It did not call report(value)."


def test_a_script_that_replaces_what_it_is_given():
    fixed = 'given = {"package": "httpx"}\nreport(given["package"])'
    assert trouble_in(fixed, None).startswith("It sets given itself")
    for script in (
        "given = dict(given)\nreport(given)", "given = given or {}\nreport(1)",
        "given = page.title()",
        "def go(given):\n    given = 1\n    return given\nreport(go(given))", "report(given)",
    ):  # fmt: skip
        assert trouble_in(script, None) == ""


async def test_scripts_that_do_not_work_are_not_saved(routines):
    routines.model = Script(
        script("click(3)\nreport(1)"), script("x = 1", "s2"),
        script("def find(given):\n    return report(1)", "s3"), say("Done."),
    )  # fmt: skip
    created = await routines.create()
    routine = await routines.finished(created["id"])
    answers = [m.text for m in routines.model.seen[-1] if m.role == "tool"]
    assert "element ids" in answers[0] and "did not call report" in answers[1]
    assert answers[2].endswith("Add a last line: find(given)") and routine["script"] == ""
    routines.model = Script(say("No change."))
    routine = await routines.run(created["id"])
    assert "save_script" not in routines.model.seen[0][0].text  # it has had its chances
    assert not routine["runs"][-1]["changed"] and routines.sent == []
    routines.model = Script(say("It is sold out now."))
    await routines.run(created["id"])
    assert routines.sent[0]["message"] == "It is sold out now."


async def test_conditions_decide_what_the_user_hears(routines, workspace):
    code = (
        "p = float(open('p').read())\n"
        "report(p, alert=f'Only {p}!' if p < 5 else None)"
    )  # fmt: skip
    (workspace / "p").write_text("9")
    routines.model = Script(script(code), say("9"))
    created = await routines.create()
    await routines.finished(created["id"])
    for price in (8, 4, 4, 6):
        (workspace / "p").write_text(str(price))
        await routines.run(created["id"])
    assert [m["message"] for m in routines.sent] == ["Only 4.0!"]  # once, and only below 5


async def test_an_empty_result_is_not_believed(routines, workspace):
    (workspace / "l").write_text('["a"]')
    routines.model = Script(script("import json\nreport(json.load(open('l')))"), say("a"))
    created = await routines.create()
    await routines.finished(created["id"])
    (workspace / "l").write_text("[]")
    routines.model = Script(say("Really nothing."))
    routine = await routines.run(created["id"])
    assert "found nothing" in routines.model.seen[0][0].text
    assert routine["runs"][-1]["how"] == "agent"


async def test_a_task_becomes_a_routine(routines):
    routines.model = Script(say("It costs 5."))
    created = await routines.http.post("/api/sessions", json={"sites": ["a.test"]})
    session = routines.server.store.get(created.json()["id"])
    await routines.http.post(f"/api/sessions/{session.id}/message", json={"text": "Price of A?"})
    await asyncio.wait([session.task])
    routines.model = Script(script("report(5)"), say("Saved."))
    routine = await routines.create(session=session.id, task="Price of A?", schedule={"every": 60})
    await asyncio.wait([session.task])
    routine = (await routines.http.get(f"/api/routines/{routine['id']}")).json()
    assert routine["script"] == "report(5)" and routine["value"] == 5 and routine["runs"] == []
    assert routine["sites"] == ["a.test"] and routine["title"] == "Price of A?"
    assert (await routines.http.get("/api/sessions")).json()[0]["id"] == session.id


async def test_due_routines_start_once(routines):
    routines.model = Script(script("report(1)"), say("1"))
    created = await routines.create(schedule={"every": 5})
    await routines.finished(created["id"])
    service = routines.server.routines
    routine = service.store.routines[created["id"]]
    now = routine.next_run + 3 * 86400  # the computer was off for three days
    service.start_due(now)
    service.start_due(now + 1)
    done = await routines.finished(created["id"])
    assert len(done["runs"]) == 2 and done["next_run"] == now + 300
    await routines.http.patch(f"/api/routines/{routine.id}", json={"enabled": False})
    service.start_due(now + 9999)
    assert not service.running


async def test_failures_and_questions_reach_the_user(routines):
    routines.model = Script(RuntimeError("no such model"))
    created = await routines.create()
    routine = await routines.finished(created["id"])
    assert routine["runs"][-1]["outcome"] == "failed"
    assert routines.sent[0]["title"] == "Did not finish: Watch it"
    question = Reply(
        Message("assistant", tool_calls=(ToolCall("q", "ask_user", {"question": "Which?"}),)),
        stop="tools",
    )
    routines.model = Script(question, say("ok"))
    await routines.http.post(f"/api/routines/{created['id']}/run")
    while len(routines.sent) < 2:
        await asyncio.sleep(0.02)
    assert routines.sent[1]["message"] == "Which?" and routines.sent[1]["priority"] == 4
    session = routines.server.routines.running[created["id"]]
    assert routines.sent[1]["click"].endswith(f"/#/task/{session.id}")
    listed = (await routines.http.get("/api/routines")).json()[0]
    assert listed["needs_you"] and listed["running"] == session.id
    await routines.http.post(f"/api/sessions/{session.id}/answer", json={"text": "that"})
    await routines.finished(created["id"])


async def test_deleting_a_routine_deletes_its_runs(routines):
    routines.model = Script(script("import time\nreport(1)"), say("1"))
    created = await routines.create()
    await routines.finished(created["id"])
    assert len(routines.server.store.sessions) == 1
    await routines.http.delete(f"/api/routines/{created['id']}")
    assert not routines.server.store.sessions
    assert not list(routines.server.routines.store.root.iterdir())


async def test_changing_the_task_forgets_the_script(routines):
    routines.model = Script(script("report(1)"), say("1"))
    created = await routines.create()
    await routines.finished(created["id"])
    path = f"/api/routines/{created['id']}"
    changed = (await routines.http.patch(path, json={"title": "New name"})).json()
    assert changed["script"] and changed["title"] == "New name"
    changed = (await routines.http.patch(path, json={"task": "Something else"})).json()
    assert changed["script"] == ""
    bad = await routines.http.patch(path, json={"schedule": {"every": 1}})
    assert bad.status_code == 400 and "5 minutes" in bad.json()["error"]
