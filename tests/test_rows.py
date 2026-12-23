"""One task for every row of a table."""

import asyncio
import io
import json
import re

import pytest

from flow.sandbox.preview import table
from flow.server import rows as rows_module
from flow.server import scripts as scripts_module
from flow.server.models import Message, Reply, ToolCall
from flow.server.rows import Row, clean_names, values_of
from flow.server.scripts import looks_at_given
from flow.server.sessions import SessionStore

from .test_agent import Script, browsers, code, flow, sandbox, say  # noqa: F401
from .test_routines import script
from .test_team import until

# -- reading a table --------------------------------------------------------------------------


def read(name: str, text: str):
    found = table(name, io.BytesIO(text.encode()))
    return found["columns"], found["rows"]


def test_tables_are_read_with_the_names_of_their_columns():
    text = "Company;City;City\nAcme;Oslo;\n\nBolt;Bergen;x\n"
    assert read("a.csv", text) == (
        ["Company", "City", "City 2"],
        [{"Company": "Acme", "City": "Oslo", "City 2": ""},
         {"Company": "Bolt", "City": "Bergen", "City 2": "x"}],
    )  # fmt: skip
    # Without names, the first row is one like the others.
    assert read("a.csv", "Acme,https://acme.example\nBolt,https://b.example\n") == (
        ["Column 1", "Column 2"],
        [{"Column 1": "Acme", "Column 2": "https://acme.example"},
         {"Column 1": "Bolt", "Column 2": "https://b.example"}],
    )  # fmt: skip
    assert read("a.txt", "Acme, Inc.\nBolt\n") == (
        ["Item"], [{"Item": "Acme, Inc."}, {"Item": "Bolt"}]
    )  # fmt: skip
    assert read("a.txt", "Website\nacme.example\n") == (["Website"], [{"Website": "acme.example"}])
    assert read("a.csv", "\n") == ([], [])
    # A single column has names that are known, in several languages.
    for name in ("package", "Company name", "Name der Firma", "Mots", "Siti", "E-mail address"):
        assert read("a.csv", f"{name}\nflask\nrich\n") == (
            [name],
            [{name: "flask"}, {name: "rich"}],
        )
    for first in ("httpx", "Apple Store", "Book a table"):
        assert read("a.csv", f"{first}\nflask\n") == (
            ["Item"],
            [{"Item": first}, {"Item": "flask"}],
        )
    # And who knows better can say so.
    for head, rows in (
        ("yes", [{"httpx": "flask"}]),
        ("no", [{"Item": "httpx"}, {"Item": "flask"}]),
    ):
        found = table("a.csv", io.BytesIO(b"httpx\nflask\n"), head)
        assert (found["rows"], found["head"]) == (rows, head == "yes")


def test_excel_files_are_read_too():
    from openpyxl import Workbook

    book = Workbook()
    for row in (["Product", "Price", None], ["Socks", 4.5, None], [None, None, None], ["Hat", 9]):
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    found = table("a.xlsx", io.BytesIO(out.getvalue()))
    assert found["columns"] == ["Product", "Price"]  # the empty one is left out
    assert found["rows"] == [{"Product": "Socks", "Price": 4.5}, {"Product": "Hat", "Price": 9}]


# -- what is reported for a row -----------------------------------------------------------------


def test_values_become_cells():
    row = Row(1, {"Company": "Acme", "City": "Oslo"})
    assert values_of({"Phone": "123 [1]", "Company": "Acme", "City": "Bergen"}, row) == {
        "Phone": "123", "City (found)": "Bergen",
    }  # fmt: skip
    assert values_of('{"Phone": 5}', row) == {"Phone": 5}
    assert values_of([{"Tags": ["a", "b"], "More": {"x": 1}}], row) == {
        "Tags": "a, b", "More": '{"x": 1}',
    }  # fmt: skip
    assert values_of("just words", row) == {"Result": "just words"} and values_of(None, row) == {}
    assert clean_names("Price, Phone;  Price\n") == ["Price", "Phone"]
    assert Row(1, {"id": 17, "name": "Acme  Inc"}).name == "Acme Inc"


# -- the work -----------------------------------------------------------------------------------


def save(values, note: str = "", id: str = "r1") -> Reply:
    call = ToolCall(id, "save_row", {"values": values, "note": note})
    return Reply(Message("assistant", tool_calls=(call,)), stop="tools")


class Clerks:
    """A model that does rows. What it does for each comes from a function."""

    def __init__(self, work) -> None:
        self.work, self.scripts, self.rows = work, {}, []
        self.config = Script().config

    async def capabilities(self):
        return Script().caps

    async def close(self):
        pass

    async def stream(self, system, messages, tools):
        found = re.search(r'<row number="(\d+)" of="\d+">\n(.*?)\n</row>', messages[0].text, re.S)
        number = int(found[1]) if found else 0
        if number not in self.scripts:
            self.rows.append(number)
            row = json.loads(found[2]) if found else {}
            self.scripts[number] = Script(*self.work(number, row))
            self.scripts[number].first = messages[0].text
        async for event in self.scripts[number].stream(system, messages, tools):
            yield event


@pytest.fixture
def rows(flow, monkeypatch, workspace):  # noqa: F811
    monkeypatch.setattr(scripts_module, "OPEN_TAB", "")
    monkeypatch.setattr(scripts_module, "CLOSE_TABS", "")

    async def begin(work, count: int = 5, **choices):
        flow.model = Clerks(work)
        lines = [f"Company {n},{n}" for n in range(1, count + 1)]
        content = "\n".join(["Company,Number", *lines]).encode()
        await flow.http.put("/api/files/firms.csv", content=content)
        body = {"text": "Double the number", "file": "firms.csv", "browsers": 2, **choices}
        made = await flow.http.post("/api/rows", json=body)
        assert made.status_code == 201, made.text
        flow.session = flow.server.store.get(made.json()["id"])
        return flow.session

    async def table_now():
        return (await flow.http.get(f"/api/sessions/{flow.session.id}/rows")).json()

    flow.rows, flow.table = begin, table_now
    return flow


DOUBLE = "report({'Double': given['Number'] * 2 if isinstance(given['Number'], int) else int(given['Number']) * 2})"  # noqa: E501


async def test_one_row_teaches_the_others(rows, workspace):
    def work(number, row):
        assert number == 1  # nobody else needs a model
        return [code("print(1)"), save({"Double": 2}), script(DOUBLE), say("Done.")]

    session = await rows.rows(work)
    await rows.finish()
    table = await rows.table()
    assert [row["result"] for row in table["rows"]] == [{"Double": n * 2} for n in range(1, 6)]
    assert [row["how"] for row in table["rows"]] == ["agent"] + ["script"] * 4
    assert table["columns"] == ["Company", "Number"] and table["found"] == ["Double"]
    assert table["script"] == DOUBLE

    clerk = rows.model.scripts[1]
    assert (
        "Double the number" in clerk.first and "save it with the tool `save_script`" in clerk.first
    )
    tried = clerk.seen[-1][-1].text
    assert "works for this row" in tried and "Tried with row 2" in tried and '"Double": 4' in tried
    assert session.outcome == "done" and session.rows_done == 5
    assert "All 5 rows are done. 4 of them needed no model." in session.conclusion
    saved = (workspace / "firms - done.csv").read_text("utf-8-sig").splitlines()
    assert saved[:2] == ["Company,Number,Double", "Company 1,1,2"]
    sheet = await rows.http.get(f"/api/sessions/{session.id}/rows.xlsx")
    assert sheet.content[:2] == b"PK"


async def test_a_script_for_one_row_only_is_not_kept(rows):
    """It would write the result of the first row into all of them."""
    fixed = "def double(n):\n    return n * 2\nreport({'Double': double(1)})"

    def work(number, row):
        assert number == 1
        return [script(fixed, "s1"), script(DOUBLE, "s2"), say("Done.")]

    await rows.rows(work, count=3)
    await rows.finish()
    told = [m.text for m in rows.model.scripts[1].seen[-1] if m.role == "tool"]
    assert "never looks at `given`" in told[0] and 'given["Company"]' in told[0]
    table = await rows.table()
    assert [row["result"] for row in table["rows"]] == [{"Double": n * 2} for n in (1, 2, 3)]


def test_where_a_script_gets_its_data_from():
    for looks in (
        "report(given['a'])", "def go():\n    return given['a']\nreport(go())",
        "report([given[k] for k in 'ab'])", "for x in given.values(): report(x)", "await given",
    ):  # fmt: skip
        assert looks_at_given(looks), looks
    for blind in (
        "report(1)", "def go(given):\n    return given['a']\nreport(go({'a': 1}))",
        "given = 1", "# given\nreport('given')",
    ):  # fmt: skip
        assert not looks_at_given(blind), blind


async def test_without_a_script_every_row_gets_an_agent(rows):
    seen = []

    def work(number, row):
        seen.append(number)
        if number == 3:
            return [save({}, "This company does not exist."), say("Not found.")]
        return [say(json.dumps({"Double": number * 2}))]  # it forgets the tool

    await rows.rows(work, count=4, columns="Double, Triple")
    await rows.finish()
    table = await rows.table()
    assert sorted(seen) == [1, 2, 3, 4]
    assert [row["result"].get("Double") for row in table["rows"]] == [2, 4, None, 8]
    assert table["rows"][2]["note"] == "This company does not exist."
    assert table["found"] == ["Double", "Triple"]
    assert "exactly these names: Double, Triple" in rows.model.scripts[1].first


async def test_a_script_that_fails_for_one_row_is_repaired(rows):
    narrow = "if int(given['Number']) == 3: raise ValueError('no such page')\n" + DOUBLE

    def work(number, row):
        if number == 1:
            return [script(narrow), say("Done.")]
        assert number == 3
        return [script(DOUBLE), say("Done.")]

    await rows.rows(work)
    await rows.finish()
    table = await rows.table()
    assert [row["result"]["Double"] for row in table["rows"]] == [2, 4, 6, 8, 10]
    assert table["script"] == DOUBLE and rows.model.rows == [1, 3]
    assert "no such page" in rows.model.scripts[3].first


async def test_what_the_user_says_in_between_counts_from_then_on(rows):
    go = asyncio.Event()

    def work(number, row):
        async def wait():
            await go.wait()
            return say(f"{number}")

        return [wait]

    session = await rows.rows(work, count=2, browsers=1)
    await until(lambda: rows.model.rows == [1])
    await rows.post("message", text="Add the city as well.")
    go.set()
    await rows.finish()
    assert "Add the city" not in rows.model.scripts[1].first
    assert "Double the number\n\nAdd the city as well." in rows.model.scripts[2].first
    assert session.outcome == "done"


async def test_it_stops_when_nothing_works(rows, monkeypatch):
    monkeypatch.setattr(rows_module, "FAILURES", 2)

    def work(number, row):
        raise RuntimeError("the shop is closed")

    session = await rows.rows(work, browsers=1)
    await rows.finish()
    states = [row["state"] for row in (await rows.table())["rows"]]
    assert states == ["failed", "failed", "waiting", "waiting", "waiting"]
    assert session.outcome == "failed" and "2 rows in a row did not work" in session.trouble
    assert "the shop is closed" in (await rows.table())["rows"][0]["note"]

    # Then it works again.
    rows.model = Clerks(lambda number, row: [save({"Double": number * 2}), say("ok")])
    url = f"/api/sessions/{session.id}/rows/continue"
    assert (await rows.http.post(url, json={"again": "failed"})).status_code == 200
    await rows.finish()
    assert [row["state"] for row in (await rows.table())["rows"]] == ["done"] * 5
    assert (await rows.http.post(url, json={})).status_code == 400  # nothing is left
    rows.model = Clerks(lambda number, row: [save({"Double": number * 2}), say("ok")])
    assert (await rows.http.post(url, json={"again": [2]})).status_code == 200
    await rows.finish()
    assert rows.model.rows == [2] and session.outcome == "done"


async def test_a_break_loses_nothing(rows):
    go = asyncio.Event()

    def work(number, row):
        async def wait():
            await go.wait()
            return say("x")

        return [save({"Double": number * 2}), say("ok")] if number < 3 else [wait]

    session = await rows.rows(work, browsers=2)
    await until(lambda: len(rows.model.rows) == 4)  # two are done, two have begun
    server = rows.server
    server.rows.closing = True
    await server.stop_session(session)

    # Flow starts again.
    server.store = SessionStore(server.store.root)
    server.rows.jobs, server.rows.closing = {}, False
    session = rows.session = server.store.get(session.id)
    job = server.rows.job(session)
    assert job.going and [row.state for row in job.rows] == ["done"] * 2 + ["broken"] * 2 + [
        "waiting"
    ]
    rows.model = Clerks(lambda number, row: [save({"Double": number * 2}), say("ok")])
    await server.rows.resume()
    await rows.finish()
    # What was in the middle of something is left to the user.
    assert rows.model.rows == [5]
    assert [row.state for row in job.rows] == ["done", "done", "broken", "broken", "done"]
    assert "3 of 5 rows are done." in session.conclusion


async def test_the_same_again_and_questions_afterwards(rows):
    session = await rows.rows(lambda n, row: [save({"Double": n * 2}), say("ok")], count=2)
    await rows.finish()
    rows.model = Script(say("Company 2 has more."))
    await rows.post("message", text="Which has more?")
    await rows.finish()
    asked = rows.model.seen[0][0].text
    assert "firms - done.csv" in asked and "Double the number" in asked
    assert session.conclusion == "Company 2 has more."

    rows.model = Clerks(lambda n, row: [save({"Double": 0}), say("ok")])
    copy = (await rows.http.post(f"/api/sessions/{session.id}/again")).json()
    assert copy["rows"] == 2 and copy["id"] != session.id
    await rows.server.store.get(copy["id"]).task


async def test_what_cannot_be_a_table(rows):
    http = rows.http
    await http.put("/api/files/empty.csv", content=b"\n")
    for body in ({"text": "x"}, {"file": "empty.csv"}, {"text": "x", "file": "empty.csv"}):
        assert (await http.post("/api/rows", json=body)).status_code == 400
    look = await http.post("/api/rows/look?name=a.csv", content=b"Name,City\nAnna,Oslo\nBo,Rome\n")
    assert look.json()["count"] == 2 and look.json()["columns"] == ["Name", "City"]
    broken = (await http.post("/api/rows/look?name=a.xlsx", content=b"nonsense")).json()
    assert broken["count"] == 0 and broken["trouble"]
