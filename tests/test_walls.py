"""What a task does when a site shows something else than the page that was asked for."""

import asyncio
import json
import time
from collections import defaultdict
from types import SimpleNamespace

import httpx2 as httpx

from flow.server import walls as walls_module
from flow.server.models import ModelConfig, ModelError
from flow.server.models.base import http_error
from flow.server.routines import SPREAD_S, spread
from flow.server.walls import Walls

from .test_agent import Script, browsers, code, flow, sandbox, say  # noqa: F401
from .test_routines import routines, script  # noqa: F401


def put(*walls, id="c1"):
    """A cell that finds something in its way."""
    return code(f"open('walls.json', 'w').write({json.dumps(walls)!r})\n1", id)


def wall(kind="captcha", host="strict.test", **more):
    more = {"by": "", "whole": True, "active": True, "until": 0, **more}
    return {"kind": kind, "url": f"https://{host}/a", **more}


async def test_the_user_shows_that_there_is_a_person(flow, browsers, monkeypatch):  # noqa: F811
    monkeypatch.setattr(walls_module, "LOOK_EVERY_S", 0.05)
    session = await flow.begin("look", put(wall()), say("Done."))
    await flow.until("waiting")
    browsers.walls = [[wall()], [wall()], [], [wall()], [], []]  # gone for a moment, too
    assert session.summary()["pending"]["question"].startswith("strict.test wants to see that you")
    await flow.finish()  # nobody has to press anything
    assert flow.events("answer")[0]["solved"]
    told = flow.model.seen[-1][-1].text
    assert "The user has done that, and the page is open now." in told and "<browser_st" in told


class Window:
    """A task that has run into a CAPTCHA, as `Walls` sees it."""

    origin = "user"

    def __init__(self, box, name):
        self.browser, self.events, self.answered = name, [], asyncio.Event()
        self.walls = Walls(self, box, box.reload(name))

    def emit(self, type, **event):
        self.events.append(type)

    def answer(self, answer):
        self.said = answer
        self.answered.set()

    async def wait_for_user(self, kind, id):
        await self.answered.wait()
        return self.said


async def test_it_does_not_matter_in_which_window_the_user_does_it(monkeypatch):
    monkeypatch.setattr(walls_module, "LOOK_EVERY_S", 0.02)
    shut, reloaded = {"a", "b", "c"}, []

    def reload(name):
        async def run(code):
            reloaded.append(name)
            shut.discard(name)  # as the sandbox has shared the pass

        return run

    async def walls(name):
        return [wall()] if name in shut else []

    doors = defaultdict(asyncio.Lock)
    box = SimpleNamespace(doors=doors, opened={}, walls=walls, reload=reload)
    a, b, c = (Window(box, name) for name in "abc")
    results = [SimpleNamespace(walls=[wall()], missed=[], again=False, blocked="") for _ in "abc"]
    tasks = []
    for window, result in zip((a, b, c), results, strict=True):
        tasks.append(asyncio.create_task(window.walls.face(result)))
        await asyncio.sleep(0.05)
    assert a.events == ["ask"] and b.events == c.events == []
    shut.discard("b")
    told = await asyncio.wait_for(asyncio.gather(*tasks), 5)
    assert all("The user has done that" in notes[0] for notes in told)
    assert a.events == ["ask", "answer"] and b.events == c.events == []
    assert reloaded == ["a", "c"] and not doors["strict.test"].locked()

    shut.add("a")
    box.opened.clear()
    given_up = asyncio.create_task(a.walls.face(results[0]))
    await asyncio.sleep(0.05)
    given_up.cancel()  # the task was stopped
    await asyncio.wait([given_up])
    assert not doors["strict.test"].locked()


async def test_nobody_wants_to_do_that(flow, browsers):  # noqa: F811
    await flow.begin("look", put(wall()), say("Done."))
    await flow.until("waiting")
    browsers.walls = [[wall()]] * 50
    await flow.post("message", text="Take another shop")
    await flow.finish()
    assert "but said: Take another shop" in flow.model.seen[-1][-1].text


async def test_what_the_model_is_told(flow):  # noqa: F811
    cells = [
        put(wall("refused"), id="1"),
        put(wall(whole=False, by="hCaptcha"), id="2"),
        put(wall("wait", until=time.time() + 7200), id="3"),
        put(wall("captcha", active=False), id="4"),
    ]
    await flow.begin("look", *cells, say("Done."))
    await flow.finish()
    told = [m.text for m in flow.model.seen[-1] if m.role == "tool"]
    assert "does not let Flow in" in told[0] and "a CAPTCHA (hCaptcha) on this page" in told[1]
    assert "left alone for 120 more minutes" in told[2] and "strict.test" not in told[3]


async def test_a_short_pause_is_waited_for(flow):  # noqa: F811
    until = time.time() + 1.5
    await flow.begin("look", put(wall("wait", until=until)), say("Done."))
    await flow.finish()
    [event] = flow.events("wait")
    assert event["host"] == "strict.test" and event["until"] == until < time.time()
    assert "Flow has waited" in flow.model.seen[-1][-1].text


FINDS = """import os
if os.path.exists("next.json"): os.rename("next.json", "walls.json")
report(1)"""


async def test_a_routine_does_not_repair_what_is_not_broken(routines, workspace):  # noqa: F811
    routines.model = Script(script(FINDS), say("1"))
    created = await routines.create(schedule={"time": "08:00"})
    await routines.finished(created["id"])
    routine = routines.server.routines.store.routines[created["id"]]
    due, routines.model = routine.next_run, Script()  # nobody asks it from now on

    def finds(*walls):
        (workspace / "next.json").write_text(json.dumps(walls))

    finds(wall("refused"))
    done = await routines.run(created["id"])
    assert done["runs"][-1]["outcome"] == "failed" and done["value"] == 1
    assert done["runs"][-1]["summary"] == "strict.test does not let Flow in."
    assert "Did not finish" in routines.sent[-1]["title"] and routine.next_run == due

    until = time.time() + 2 * 3600
    finds(wall("wait", until=until))
    routine.next_run = until + 9 * 3600
    await routines.run(created["id"])
    assert until + 60 <= routine.next_run <= until + 600  # it comes back when it may

    finds(wall("wait", until=time.time() + 0.5))
    done = await routines.run(created["id"])  # the same script once more after the pause
    assert done["runs"][-1]["outcome"] == "done" and routine.script == FINDS


async def test_not_all_routines_start_at_the_same_moment(routines):  # noqa: F811
    routines.model = Script(*[say("x")] * 9)
    for _ in range(3):
        await routines.finished((await routines.create(schedule={"time": "08:00"}))["id"])
    every = (await routines.create(schedule={"every": 30}))["id"]
    await routines.finished(every)
    store = routines.server.routines.store.routines
    moments = {spread(one) for one in store.values() if one.id != every}
    assert len(moments) > 1 and all(0 <= moment < SPREAD_S for moment in moments)
    assert spread(store[every]) == 0


async def test_a_model_that_wants_a_pause(flow, monkeypatch):  # noqa: F811
    busy = ModelError("Too many requests", retryable=True, after=0.3)
    began = time.monotonic()
    await flow.begin("add", busy, busy, busy, busy, busy, say("42"))  # as often as it says so
    await flow.finish()
    assert flow.events("reply")[-1]["text"] == "42" and time.monotonic() - began > 1.4


def test_how_long_a_model_wants_to_be_left_alone():
    config = ModelConfig("x", "openai", "m")

    def after(**headers):
        headers = httpx.Headers({k.replace("_", "-"): v for k, v in headers.items()})
        return http_error(429, "slow down", config, headers).after

    assert after(retry_after="12") == 12 and after(retry_after_ms="1500") == 1.5
    assert after() is None and after(retry_after="soon") is None
    assert http_error(400, "no", config).after is None
