"""A part of a page that was clicked becomes a routine, without a model."""

from __future__ import annotations

import pytest

from .test_agent import Script, browsers, flow, sandbox, say  # noqa: F401

CLUES = {
    "kind": "text", "tag": "span", "css": "main > .price", "path": [], "label": "Walnut desk",
    "sample": "€420.00", "names": [], "looks": None,
}  # fmt: skip


@pytest.fixture
def picks(flow, monkeypatch):  # noqa: F811
    """What the sandbox says was clicked."""
    real, found = flow.server.sandbox.request, {"asked": []}

    async def request(method, path, **options):
        if not path.endswith("/pick"):
            return await real(method, path, **options)
        found["asked"].append((method, path))
        return type("Answer", (), {"json": lambda _: found["answer"]})()

    monkeypatch.setattr(flow.server.sandbox, "request", request)
    picture = {"name": "Table", "value": [{"name": "a"}], "clues": {**CLUES, "kind": "table"}}
    found["answer"] = {
        "url": "https://www.shop.test/desk", "title": "Desk",
        "choices": [{"name": "This", "value": "€420.00", "clues": CLUES, "picture": ""}, picture],
    }  # fmt: skip
    return found


async def test_choosing_a_part(flow, picks):  # noqa: F811
    found = (await flow.http.post("/api/browsers/main/pick", json={})).json()
    assert [choice["number"] for choice in found["choices"]] == [True, False]
    await flow.http.delete("/api/browsers/main/pick")
    picks["answer"] = {"stopped": True}
    again = await flow.http.post("/api/browsers/main/pick", json={})
    assert again.json() == {"stopped": True}
    assert picks["asked"][1] == ("DELETE", "/browsers/main/pick")


async def test_a_part_becomes_a_routine(flow):  # noqa: F811
    async def watch(browser="main", **changes):
        body = {"url": "https://www.shop.test/desk", "clues": CLUES, "schedule": {"every": 60}}
        body |= {"zone": "UTC", "notify": "changes"} | changes
        return await flow.http.post(f"/api/browsers/{browser}/watch", json=body)

    # The page does not open here, so the agent has a look at what is wrong.
    flow.model = Script(*[say("The page is gone.")] * 4)
    made = (await watch(alert={"when": "below", "limit": "400"})).json()
    routine = flow.server.routines.store.routines[made["id"]]
    assert (routine.title, routine.logins) == ("Walnut desk on shop.test", True)
    assert routine.schedule == {"every": 60} and made["running"]
    assert "goto('https://www.shop.test/desk')" in routine.script
    assert "'label': 'Walnut desk'" in routine.script and "looks" not in routine.script
    assert "if now < 400.0 else None" in routine.script
    assert "near “Walnut desk”" in routine.task and "it said: “€420.00”" in routine.task
    compile(routine.script, "script", "exec")

    # A browser that belongs to a task without logins gives a routine without them.
    session = flow.server.new_session({"browsers": 1, "logins": False})
    async with flow.server.fleet.use(session):
        made = (await watch(session.browser, title="A desk")).json()
    routine = flow.server.routines.store.routines[made["id"]]
    assert (routine.title, routine.logins) == ("A desk", False)
    assert routine.script.endswith("report(read_part(clues, last))")

    for wrong in ({"url": "file:///etc/passwd"}, {"clues": {"kind": "secret"}}, {"clues": None},
                  {"alert": {"when": "below", "limit": "cheap"}}):  # fmt: skip
        assert (await watch(**wrong)).status_code == 400
    for one in list(flow.server.routines.running.values()):
        await flow.server.stop_session(one)
