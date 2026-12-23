"""What routines have found: kept, drawn, exported, passed on, and put on one page a day."""

import asyncio
import csv
import io
import time

import openpyxl
import pytest

from flow.server.history import History, as_csv, as_rows, as_xlsx, series
from flow.server.money import number
from flow.server.routines import RoutineError

from .test_agent import Script, browsers, code, flow, sandbox, say  # noqa: F401
from .test_routines import routines, script  # noqa: F401


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (12, (12, "")), ("€420.00", (420, "€")), ("1.299,00 € inkl. MwSt.", (1299, "€")),
        ("4,5 %", (4.5, "%")), ("-3 °C", (-3, "°C")), ("72 m²", (72, "m²")), ("1,204", (1204, "")),
        ("from €5 to €9", None), ("iPhone 15 Pro", None), ("2026-01-02", None), (True, None),
        ("", None), (None, None), ("12:30", None),
    ],
)  # fmt: skip
def test_numbers_as_people_write_them(text, found):
    assert number(text) == found


def test_every_result_is_kept_and_equal_ones_are_not_repeated(tmp_path):
    history = History(tmp_path)
    rows, before = [{"name": "Desk", "price": "€10"}] * 40, None
    for n in range(3):
        history.add("a", {"time": n, "value": rows}, before)
        before = rows
    history.add("a", {"time": 3, "outcome": "failed", "summary": "broken"}, before)
    history.add("a", {"time": 4, "value": rows}, before)
    file = tmp_path / "a.history.jsonl"
    assert file.stat().st_size < 1700
    file.write_text(file.read_text() + '{"time": 5, "val')  # the power went out
    entries = list(history.read("a"))
    assert [e.get("value") == rows for e in entries] == [True, True, True, False, True]
    assert [e["time"] for e in history.read("a", since=2)] == [2, 3, 4]


def test_lines_for_a_chart():
    def day(n, **prices):
        return {
            "time": n,
            "value": [{"title": k, "price": f"€{v}", "stars": 4} for k, v in prices.items()],
        }

    entries = [day(1, a=5, b=7), day(2, a=5, b=7), day(3, a=4, b=7, c=1), {"time": 4, "text": "x"}]
    charts = series(entries)
    assert [(c["field"], c["moves"]) for c in charts] == [
        ("price", True), ("", True), ("stars", False),
    ]  # fmt: skip
    lines = {line["name"]: line["points"] for line in charts[0]["lines"]}
    assert lines == {"a": [[1, 5], [2, 5], [3, 4]], "b": [[1, 7], [3, 7]], "c": [[3, 1]]}
    assert charts[0]["unit"] == "€" and charts[1]["lines"][0]["points"] == [[1, 2], [2, 2], [3, 3]]
    assert series([{"time": 1, "value": 5}]) == []  # one point is no line
    assert series([{"time": n, "value": {"x": n, "y": "?"}} for n in (1, 2)])[0]["field"] == "x"
    many = series([{"time": n, "value": n % 50} for n in range(5000)])[0]["lines"][0]["points"]
    assert len(many) <= 400 and {p[1] for p in many} >= {0, 49}


def test_tables_for_other_programs():
    entries = [
        {"time": 0, "value": [{"name": "Tisch & Stuhl", "price": 5}, {"name": "=1+1", "n": -2}]},
        {"time": 3600, "text": "No change."},
    ]
    rows = as_rows(entries, "Europe/Berlin")
    assert rows[0] == ["Time", "name", "price", "n", "Result"]
    read = list(csv.reader(io.StringIO(as_csv(rows).decode("utf-8-sig"))))
    assert read[1] == ["1970-01-01 01:00:00", "Tisch & Stuhl", "5", "", ""]
    assert read[2][1] == "'=1+1" and read[2][3] == "-2" and read[3][4] == "No change."
    sheet = openpyxl.load_workbook(io.BytesIO(as_xlsx(rows))).active
    cells = [[cell.value for cell in row] for row in sheet.iter_rows()]
    assert cells[0] == rows[0] and cells[1][:3] == [rows[1][0], "Tisch & Stuhl", 5]
    assert sheet["B3"].data_type == "s" and sheet["B3"].value == "=1+1"  # a text, no formula


async def test_history_in_the_api(routines, workspace):  # noqa: F811
    (workspace / "n").write_text("10")
    routines.model = Script(script("report(int(open('n').read()))"), say("10"))
    id = (await routines.create(title="Größe & Preis"))["id"]
    await routines.finished(id)
    routines.model = Script()
    (workspace / "n").write_text("8")
    await routines.run(id)
    found = (await routines.http.get(f"/api/routines/{id}/history")).json()
    assert found["results"] == 2
    assert [p[1] for p in found["charts"][0]["lines"][0]["points"]] == [10, 8]
    answer = await routines.http.get(f"/api/routines/{id}/history.xlsx")
    assert 'filename="Gr-e-Preis.xlsx"' in answer.headers["content-disposition"]
    assert (await routines.http.get(f"/api/routines/{id}/history.csv")).text.count("\r\n") == 3
    assert (await routines.http.get(f"/api/routines/{id}/history.pdf")).status_code == 404
    saved = routines.server.routines.store.export()
    await routines.http.delete(f"/api/routines/{id}")
    assert not list(routines.server.routines.store.root.iterdir())
    routines.server.routines.store.restore(saved)
    again = (await routines.http.get(f"/api/routines/{id}/history")).json()
    assert again == found


# -- the script ---------------------------------------------------------------------------------


async def test_scripts_can_be_changed_tried_and_taken_back(routines):  # noqa: F811
    routines.model = Script(script("report([1])"), say("1"))
    id = (await routines.create())["id"]
    await routines.finished(id)

    async def attempt(text):
        return (await routines.http.post(f"/api/routines/{id}/try", json={"script": text})).json()

    tried = await attempt("print('hello')\nreport([1, 2])")
    assert tried["value"] == [1, 2] and tried["changes"] == ["New: 2"] and not tried["trouble"]
    assert "hello" in tried["output"]
    assert "NameError" in (await attempt("report(x)"))["trouble"]
    assert "did not call report" in (await attempt("1"))["trouble"]
    assert not (await routines.http.get("/api/sessions")).json()

    path = f"/api/routines/{id}"
    assert (await routines.http.get(path)).json()["script"] == "report([1])"  # nothing was saved
    await routines.http.patch(path, json={"script": "report([1, 2])"})
    routine = (await routines.http.get(path)).json()
    versions = [(v["by"], v["script"]) for v in routine["versions"]]
    assert versions == [("agent", "report([1])"), ("you", "report([1, 2])")]
    routines.model = Script()
    assert (await routines.run(id))["runs"][-1]["summary"] == "New: 2"


# -- chains and other programs ------------------------------------------------------------------


async def test_one_routine_starts_the_next(routines, workspace):  # noqa: F811
    (workspace / "n").write_text("1")
    routines.model = Script(script("report([int(open('n').read())])"), say("1"))
    first = (await routines.create(title="First"))["id"]
    await routines.finished(first)
    use = "report(f'{sum(given)} came in')"
    routines.model = Script(script(use), say("1 came in"))
    second = await routines.create(
        title="Second", task="Add up", schedule={"after": first}, run=False
    )
    assert second["next_run"] == 0
    # What it was given is only known when the first one has run.
    (workspace / "n").write_text("5")
    await routines.run(first)
    after = await routines.finished(second["id"])
    told = routines.model.seen[0][0].text
    assert "started by the routine “First”" in told and "<given>\n[\n 5\n]" in told
    assert "variable `given`" in told and after["value"] == "5 came in"
    routines.model = Script()
    await routines.run(first)  # nothing new, so the second one has nothing to do
    assert len((await routines.finished(second["id"]))["runs"]) == 1
    (workspace / "n").write_text("7")
    await routines.run(first)
    assert (await routines.finished(second["id"]))["value"] == "7 came in"

    path = f"/api/routines/{first}"
    answer = await routines.http.patch(path, json={"schedule": {"after": second["id"]}})
    assert answer.status_code == 400 and "for ever" in answer.text
    with pytest.raises(RoutineError):
        routines.server.routines.store.edit({"task": "x", "schedule": {"after": "nowhere"}})
    await routines.http.delete(path)
    assert (await routines.finished(second["id"]))["schedule"] is None


async def test_other_programs_start_a_routine(routines):  # noqa: F811
    routines.model = Script(script("report(given)"), say("Hi"))
    id = (await routines.create())["id"]
    await routines.finished(id)
    path = f"/api/routines/{id}"
    assert (await routines.http.get(path)).json()["hook"] == ""
    await routines.http.patch(path, json={"hook": "on"})
    address = (await routines.http.get(path)).json()["hook"].split(":7860")[1]
    routines.model = Script()
    routines.http.cookies.clear()  # whoever has the address needs no other key
    answer = await routines.http.post(address, params={"wait": 20}, json={"door": "open"})
    assert answer.json()["result"] == {"door": "open"} and answer.json()["outcome"] == "done"
    assert (await routines.http.post(address, content="just text")).status_code == 202
    assert (await routines.http.post(address)).status_code == 409  # it is running
    session = routines.server.routines.running[id]
    await asyncio.wait([session.task])
    assert (await routines.http.get(address)).status_code == 405  # a preview starts nothing
    assert (await routines.http.post(address[:-1] + "x")).status_code == 404
    assert (await routines.http.get("/api/routines")).status_code == 401
    routine = routines.server.routines.store.routines[id]
    assert routine.given == "just text"
    routines.server.routines.store.edit({"hook": "off"}, id)
    assert (await routines.http.post(address)).status_code == 404
    routines.server.routines.store.edit({"hook": "on"}, id)
    assert (await routines.http.post(address)).status_code == 404  # it is another key now


# -- a page a day -------------------------------------------------------------------------------


async def test_everything_of_a_day_on_one_page(routines, workspace):  # noqa: F811
    (workspace / "n").write_text("1")
    routines.model = Script(script("report(int(open('n').read()))"), say("1"))
    id = (await routines.create(title="Count", notify="daily"))["id"]
    await routines.finished(id)
    routines.model = Script(say("Nothing."), say("Nothing."))
    quiet = await routines.create(title="Quiet")
    await routines.finished(quiet["id"])
    (workspace / "n").write_text("2")
    routines.model = Script()
    await routines.run(id)
    assert routines.sent == []  # it is told once a day, not now
    history = routines.server.routines.store.history
    old = list(history.read(id))
    history.write(id, [{**old[0], "time": time.time() - 3 * 86400}, *old])

    page = (await routines.http.get("/api/today", params={"zone": "Asia/Tokyo"})).json()
    assert [(r["title"], r["runs"], r["value"]) for r in page["routines"]] == [
        ("Count", 2, 2), ("Quiet", 1, None),
    ]  # fmt: skip
    assert page["routines"][0]["changes"][0]["text"] == "1 → 2"
    assert page["before"] and not page["after"] and page["routines"][1]["text"] == "Nothing."
    earlier = await routines.http.get(
        "/api/today", params={"day": page["before"], "zone": "Asia/Tokyo"}
    )
    assert earlier.json()["routines"][0]["runs"] == 1

    settings = {"time": "7:30", "zone": "Asia/Tokyo"}
    assert (await routines.http.put("/api/today", json=settings)).json()["time"] == "07:30"
    due = routines.server.settings.daily["next"]
    routines.server.daily.start_due(due - 1)
    routines.server.daily.start_due(due)
    await asyncio.sleep(0.1)
    [sent] = routines.sent
    assert sent["message"].splitlines()[0] == "Count: 1 → 2" and "/#/today/20" in sent["click"]
    routines.server.daily.start_due(due + 5)
    await asyncio.sleep(0.05)
    assert len(routines.sent) == 1
    assert (await routines.http.put("/api/today", json={})).json() == {}


async def test_a_task_that_fits_is_offered_again_once(flow):  # noqa: F811
    replies = (code("1"), say("It costs 5."), code("2"), say("Still 5."))

    class Checked(Script):
        def __init__(self, *_, **options):
            super().__init__(*replies, **options)
            self.checks = ["DONE\nREPEAT day", "DONE\nREPEAT week"]

    flow.model = Checked()
    created = await flow.http.post("/api/sessions", json={})
    flow.session = flow.server.store.get(created.json()["id"])
    await flow.post("message", text="What does it cost?")
    await flow.finish()
    [offer] = flow.events("offer")
    assert offer["every"] == "day"
    assert [e["outcome"] for e in flow.events("final_check")] == ["done"]
    await flow.post("message", text="And now?")
    await flow.finish()
    assert len(flow.events("offer")) == 1
