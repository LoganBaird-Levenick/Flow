"""What makes a result worth something: sources, the data behind a page, a check, and its costs."""

from __future__ import annotations

import asyncio
import base64
import io
from pathlib import Path

import pytest
from PIL import Image

from flow.server import finish
from flow.server.bench import read_tasks
from flow.server.config import Settings
from flow.server.costs import cost_of, dollars, is_local
from flow.server.models import Message, ModelConfig, ModelError, Reply, ToolCall, Usage
from flow.server.sources import in_words, renumber, spot

from .test_agent import (
    TOKEN,  # noqa: F401 - the fixtures use it
    Script,
    browsers,  # noqa: F401
    code,
    flow,  # noqa: F401
    sandbox,  # noqa: F401
    say,
)
from .test_browser import pool, site  # noqa: F401
from .test_kernel import run

# -- sources ----------------------------------------------------------------------------------


async def cell(pool, source: str, **options):  # noqa: F811
    """Run a cell and also return the sources that came with it."""
    found, output, done = [], "", {}
    async for event in pool.execute("k", source, **options):
        if event["type"] == "source":
            found.append(event)
        elif event["type"] == "output":
            output += event["text"]
        elif event["type"] == "done":
            done = event
    return found, output, done


async def test_quotes_are_found_whatever_the_page_does_to_them(pool, site):  # noqa: F811
    await cell(pool, f"goto('{site}/facts.html')")
    found, output, done = await cell(
        pool,
        """price = 'It costs € 1,249.50 in a "sleeping car"'
print(cite("takes **7 hours** and 45 minutes", price))
cite("| Monday | 38 |", "-12 degrees")""",
        cited=3,
    )
    assert done["status"] == "ok", output
    assert output == "[4] [5]\n[6] [7]\n"
    assert [s["quote"] for s in found] == [
        "takes 7 hours and 45 minutes.", "It costs €1,249.50 in a “sleeping car", "Monday 38",
        "-12 degrees",
    ]  # fmt: skip
    assert found[0]["url"] == f"{site}/facts.html" and found[0]["title"] == "Trains to Oslo"
    for source in found:  # the mark is yellow, and gone afterwards
        picture = Image.open(io.BytesIO(base64.b64decode(source["picture"]))).convert("RGB")
        colors = picture.getcolors(1 << 24)
        assert sum(n for n, (r, g, b) in colors if r > 240 and g > 200 and b < 170) > 150
        assert picture.height <= 420
    left = "print(page.evaluate('[CSS.highlights.size, document.adoptedStyleSheets.length]'))"
    assert (await cell(pool, left))[1] == "[0, 0]\n"


async def test_what_the_page_does_not_say_is_no_source(pool, site):  # noqa: F811
    await cell(pool, f"goto('{site}/facts.html')")
    found, output, done = await cell(pool, 'cite("Monday", "It costs €1,249.60", "swordfish")')
    assert done["status"] == "error" and [s["quote"] for s in found] == ["Monday"]
    assert "These are kept: [1]." in output
    assert "does not say: 'It costs €1,249.60'; 'swordfish'" in output
    assert "a few words" in (await cell(pool, 'cite("?")'))[1]
    found, output, _ = await cell(  # the same words once more, and a file
        pool,
        """print(cite("Monday"))
cite("total: 7", url="https://example.com/a.pdf", text="In total: 7 pages")""",
        cited=1,
    )
    assert output == "[1]\n[2]\n" and found[0]["url"] == "https://example.com/a.pdf"


async def test_the_data_behind_a_page(pool, site):  # noqa: F811
    result = await run(pool, f"goto('{site}/facts.html')")
    assert "Data behind this page: JSON with 12 rows from" in result["state"]
    listed = await run(pool, "data()")
    assert f"0: GET {site}/trains.json" in listed["output"]
    assert '{"trains": [12 × {name: "Train 1"' in listed["output"].replace("{trains", '{"trains"')
    assert "1: in the page settings" in listed["output"]
    assert "Data behind" not in listed["state"]  # told once
    rows = await run(pool, "print(sum(t['price'] for t in data(0)['trains']), data(1)['currency'])")
    assert rows["output"] == "1278 EUR\n"
    assert "no data(9)" in (await run(pool, "data(9)"))["output"]
    empty = await run(pool, f"goto('{site}/second.html')\ndata()")
    assert "has loaded no JSON" not in listed["output"] and "data(n)" in listed["output"]
    assert empty["status"] == "ok"


def test_sources_in_words_and_links():
    source = {"n": 2, "url": "https://a.example/x", "title": "X", "quote": "one-two three"}
    assert spot(source) == "https://a.example/x#:~:text=one%2Dtwo%20three"
    long = source | {"quote": "a b c d e f g h i j"}
    assert spot(long).endswith("text=a%20b%20c%20d,g%20h%20i%20j")
    text = "It is 5 [2], not 6 [3](https://b.example)."
    assert in_words(text, [source | {"n": 1}, source]).endswith(
        "\n\nSources:\n[2] X: “one-two three” https://a.example/x"
    )
    assert in_words("No facts", [source]) == "No facts"
    assert renumber("a [1] b [2] c [9]", {1: 2, 2: 1}) == "a [2] b [1] c [9]"


async def test_sources_are_kept_with_the_task(flow):  # noqa: F811
    cite = 'cite("total: 7", url="https://example.com/a", text="total: 7")'
    session = await flow.begin("count", code(cite), code(cite, "c2"), say("There are 7 [1]."))
    await flow.finish()
    assert [e["output"] for e in flow.events("result")] == ["[1]\n", "[1]\n"]
    [source] = flow.events("source")
    assert source["n"] == 1 and source["quote"] == "total: 7"
    assert session.conclusion_with_sources.endswith("Sources:\n[1] https://example.com/a: "
                                                    "“total: 7” https://example.com/a")  # fmt: skip
    assert type(session).load(session.folder).sources == session.sources


# -- the check of the answer --------------------------------------------------------------------


async def test_an_answer_with_a_gap_goes_back(flow):  # noqa: F811
    session = await flow.begin(
        "find two prices", code("print('A costs 5')"), say("A costs 5."),
        code("print('B costs 6')", "c2"), say("A costs 5, B costs 6."),
    )  # fmt: skip
    flow.model.checks = ["MISSING\nThe price of B.", "**DONE**"]
    await flow.finish()
    first, second = flow.model.checked
    assert "find two prices" in first and "<answer>\nA costs 5.\n</answer>" in first
    assert "- print('A costs 5')" in first and "- print('B costs 6')" in second
    assert [e["final"] for e in flow.events("reply")] == [False, False, False, True]
    assert [(e["outcome"], e["missing"]) for e in flow.events("final_check")] == [
        ("missing", "The price of B."), ("done", ""),
    ]  # fmt: skip
    assert session.outcome == "done" and session.conclusion == "A costs 5, B costs 6."
    back = flow.model.seen[2][-1]
    assert back.role == "user" and "The price of B." in back.text


async def test_the_check_gives_up_and_keeps_out_of_the_way(flow):  # noqa: F811
    session = await flow.begin("x", code("1"), *[say(f"Answer {n}") for n in range(3)])
    flow.model.checks = ["MISSING\nAll."] * 5
    await flow.finish()
    assert len(flow.model.checked) == finish.ROUNDS and session.conclusion == "Answer 2"

    await flow.begin("hello", say("Hello!"))  # nothing was done, so there is nothing to check
    await flow.finish()
    assert not flow.model.checked

    await flow.http.put("/api/models/roles", json={"final_check": False})
    await flow.begin("x", code("1"), say("One"))
    await flow.finish()
    assert not flow.model.checked


def test_the_steps_are_told_in_short():
    events = [
        {"type": "user", "text": "old"}, {"type": "code", "code": "old"},
        {"type": "user", "text": "new"},
        *({"type": "code", "code": f"step{n}\nmore"} for n in range(60)),
        {"type": "decision", "approved": False},
    ]  # fmt: skip
    text = finish.steps_of(events)
    assert "old" not in text and "- step0 / more" in text and "… 21 more steps …" in text
    assert text.endswith("- the user did not allow that step")


# -- several models -----------------------------------------------------------------------------


async def test_a_second_model_takes_over(flow, monkeypatch):  # noqa: F811
    monkeypatch.setattr("flow.server.agent.RETRY_DELAYS", ())
    settings = flow.server.settings
    settings.models.append(ModelConfig("y", "openai", "second"))
    second = Script(code("print(x)", "c2"), say("It is 1."))
    second.config = settings.models[1]

    async def connect(config):
        return second if config.id == "y" else flow.model

    flow.server.connect = connect
    assert (await flow.http.put("/api/models/roles", json={"roles": {"fallback": "y"}})).is_success
    first = Reply(
        Message(
            "assistant", tool_calls=(ToolCall("c1", "python", {"code": "x = 1"}),),
            native=["thoughts"], native_model="script",
        ),
        stop="tools",
    )  # fmt: skip
    session = await flow.begin("x", first, ModelError("The server is down.", retryable=True))
    await flow.finish()
    assert session.outcome == "done" and session.conclusion == "It is 1."
    [notice] = flow.events("notice")
    assert notice["text"] == "script failed: The server is down. Going on with second."
    assert second.seen[0][1].native is None and second.seen[0][1].tool_calls

    second.replies = [ModelError("No credit.")]  # and when that one fails as well
    session = await flow.begin("x", ModelError("Wrong key."))
    await flow.finish()
    assert session.outcome == "failed" and session.trouble == "No credit."


async def test_roles(flow):  # noqa: F811
    settings = flow.server.settings
    settings.models += [ModelConfig("y", "openai", "small"), ModelConfig("z", "openai", "strict")]
    asked = []

    async def connect(config):
        asked.append(config.model)
        return Script(say("part done") if config.id == "y" else say("all done"))

    flow.server.connect = connect
    roles = {"helpers": "y", "checks": "z"}
    status = (await flow.http.put("/api/models/roles", json={"roles": roles})).json()
    assert status["roles"] == {"helpers": "y", "fallback": "", "checks": "z"}
    lead = flow.server.new_session({"browsers": 2})
    helper = flow.server.store.create_helper(lead, "part")
    await flow.server.agent(helper).run("do it")
    assert asked == ["small"] and helper.conclusion == "part done"
    model = await flow.server.connection(lead, "checks")()
    assert model.config.model == "script" and asked == ["small", "strict"]
    bad = await flow.http.put("/api/models/roles", json={"roles": {"helpers": "nope"}})
    assert bad.status_code == 400
    await flow.http.delete("/api/models/y")
    assert settings.role("helpers") is None


# -- costs ----------------------------------------------------------------------------------------


def used(text: str, tokens: tuple[int, int], **more) -> Reply:
    return Reply(Message("assistant", text=text), Usage(*tokens, **more))


def test_what_a_reply_costs():
    opus = ModelConfig("x", "anthropic", "claude-opus-5-6")
    usage = Usage(1_000_000, 100_000, cached=800_000, written=100_000)
    # 100,000 new at $4, 100,000 written at $5, 800,000 cached at $0.20, 100,000 out at $20
    assert cost_of(opus, usage, None) == pytest.approx(0.4 + 0.5 + 0.16 + 2)
    dated = ModelConfig("x", "anthropic", "claude-haiku-4-5-20251001")
    assert cost_of(dated, Usage(1_000_000, 0), None) == 1
    haiku = ModelConfig("x", "anthropic", "claude-haiku-5-5")
    assert cost_of(haiku, Usage(100_000, 0), None) == pytest.approx(0.01)
    assert cost_of(haiku, Usage(200_000, 0), None) == pytest.approx(0.1)
    cloud = ModelConfig("x", "openai", "m", base_url="https://api.example.com/v1")
    assert cost_of(cloud, usage, None) is None
    assert cost_of(cloud, Usage(5, 5, cost=0.25), (1, 1, 1)) == 0.25
    assert cost_of(cloud, Usage(1_000_000, 0), (3, 4, 1)) == 3
    own = ModelConfig("x", "openai", "m", base_url=cloud.base_url, price_input=2, price_output=0)
    assert cost_of(own, Usage(1_000_000, 500, cached=500_000), (9, 9, 9)) == 2
    assert [dollars(n) for n in (0, 0.0042, 0.5, 1234)] == [
        "$0.00",
        "$0.0042",
        "$0.50",
        "$1,234.00",
    ]


@pytest.mark.parametrize(
    ("provider", "url", "local"),
    [
        ("ollama", "", True), ("ollama", "http://host.docker.internal:11434", True),
        ("openai", "http://192.168.1.5:8000/v1", True), ("openai", "http://nas.local/v1", True),
        ("openai", "https://openrouter.ai/api/v1", False), ("openai", "", False),
        ("anthropic", "", False), ("openai", "https://8.8.8.8/v1", False),
    ],
)  # fmt: skip
def test_models_at_home_are_free(provider, url, local):
    config = ModelConfig("x", provider, "m", base_url=url)
    assert is_local(config) is local
    assert (cost_of(config, Usage(10, 10), None) == 0) is local


async def test_costs_add_up_and_stop_at_the_limit(flow):  # noqa: F811
    settings = flow.server.settings
    settings.models[0] = ModelConfig("x", "openai", "script", price_input=1, price_output=10)
    call = Message("assistant", tool_calls=(ToolCall("c", "python", {"code": "1"}),))
    session = await flow.begin(
        "x", Reply(call, Usage(500_000, 0), stop="tools"), used("Never seen", (1, 1))
    )
    flow.model.config = settings.models[0]
    session.budget = 0.5
    await flow.finish()
    assert session.cost == 0.5 and session.tokens == {"input": 500_000, "output": 0}
    [limit] = flow.events("limit")
    assert limit["kind"] == "task" and session.trouble.endswith("limit of $0.50 for the model.")
    assert session.outcome == "failed" and flow.events("reply")[0]["usage"]["cost"] == 0.5

    more = await flow.http.patch(f"/api/sessions/{session.id}", json={"budget": "$1,5"})
    assert more.json()["budget"] == 1.5 and more.json()["cost"] == 0.5
    flow.model.replies = [used("Done", (0, 100_000))]
    await flow.post("message", text="Go on")
    await flow.finish()
    assert session.cost == 1.5 and session.conclusion == "Done"

    costs = (await flow.http.get("/api/costs")).json()
    assert costs["spent"] == 1.5
    assert list(costs["months"].values()) == [
        {"script": {"input": 500_000, "output": 100_000, "cost": 1.5}}
    ]
    await flow.http.put("/api/models/roles", json={"limits": {"month": "1", "task": 7}})
    assert flow.server.costs.limit_for(flow.server.new_session({})) == 7
    session = await flow.begin("x", say("no"))
    await flow.finish()
    assert "for all models in this month" in session.trouble and not flow.model.seen


async def test_helpers_count_for_the_task(flow):  # noqa: F811
    lead = flow.server.new_session({"browsers": 2})
    helper = flow.server.store.create_helper(lead, "part")
    cloud = ModelConfig("c", "openai", "m", base_url="https://api.example.com/v1")
    flow.server.costs.note(helper, cloud, Usage(10, 5), None)
    flow.server.costs.note(lead, cloud, Usage(1, 1), 0.25)
    assert helper.tokens == {"input": 10, "output": 5, "unpriced": 1} and helper.cost == 0
    assert lead.tokens == {"input": 11, "output": 6, "unpriced": 1} and lead.cost == 0.25


def test_prices_survive_a_restart(tmp_path, monkeypatch):
    settings = Settings(tmp_path, tmp_path)
    model = {"provider": "openai", "model": "m", "price_input": "0.5", "price_output": ""}
    settings.put_model(model)
    settings.limits["month"] = 20
    settings.save()
    monkeypatch.setenv("FLOW_DATA_DIR", str(tmp_path))
    again = Settings.load()
    assert again.models[0].price_input == 0.5 and again.models[0].price_output is None
    assert again.public()["limits"] == {"task": 0, "month": 20}


# -- benchmarks ---------------------------------------------------------------------------------


def test_lists_of_tasks_from_elsewhere():
    found = read_tasks([{"task_id": 7, "confirmed_task": "a", "answer": "b"}, "c", {"x": 1}])
    assert found == [
        {"id": "7", "task": "a", "answer": "b"},
        {"id": "2", "task": "c", "answer": ""},
    ]
    assert (
        read_tasks({"tasks": [{"id": "x", "task": "y", "rubric": ["z"]}]})[0]["answer"] == '["z"]'
    )
    assert read_tasks("nothing") == []


async def test_a_benchmark_is_judged_and_goes_on(flow):  # noqa: F811
    class Judged(Script):
        async def stream(self, system, messages, tools):
            text = messages[0].text
            if system.startswith("You judge"):
                right = "<answer>\n4\n" in text and "<expected>\n4\n" in text
                yield say("PASS\nIt is 4." if right else "FAIL\nIt is 6.")
            elif "broken" in text:
                raise ModelError("The server is down.")
            else:
                yield say("4") if tools else say("")

    flow.model = Judged()
    tasks = [
        {"task_id": "a", "confirmed_task": "2 + 2?", "answer": "4"},
        {"task_id": "b", "confirmed_task": "3 + 3?", "answer": "6"},
        {"task_id": "c", "confirmed_task": "broken", "answer": "6"},
    ]
    for before in (0, 2):  # what did not run is tried again, and nothing else
        body = {"tasks": tasks, "parallel": 2}
        state = (await flow.http.post("/api/bench", json=body)).json()
        assert state["before"] == before
        await asyncio.wait_for(asyncio.shield(flow.server.bench.running), 20)
    state = (await flow.http.get("/api/bench")).json()
    assert {k: r["passed"] for k, r in state["results"].items()} == {"a": 1, "b": 0, "c": 0}
    assert state["results"]["b"]["reason"] == "It is 6."
    assert state["results"]["c"]["trouble"] == "The server is down."
    assert state["summary"] | {"seconds": 0} == {
        "passed": 1, "judged": 2, "troubled": 1, "cost": 0, "seconds": 0,
    }  # fmt: skip
    kept = Path(state["file"]).read_text()
    assert "2 + 2" not in kept and not flow.server.store.sessions
    assert (await flow.http.post("/api/bench", json={"tasks": []})).status_code == 400
