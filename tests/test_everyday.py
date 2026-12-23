"""A plan before the start, doing a task again, its film, its result as a page, looking into files,
and examples of one's own."""

import asyncio
import base64
import csv
import io
import zipfile

import pytest

from flow.sandbox.preview import look
from flow.sandbox.viewer import Viewer
from flow.server import plan
from flow.server.page import in_html

from .conftest import find_chrome
from .test_agent import Script, browsers, code, flow, sandbox, say  # noqa: F401

DOT = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)

# -- plan first ---------------------------------------------------------------------------


def test_a_plan_is_read_however_it_is_written():
    text = "Here is my plan:\n1. Open **shop.example**.\n   Search there.\n2) Compare.\n\n"
    text += "QUESTION: Which size?"
    made = plan.read(text)
    assert made.steps == ["Open **shop.example**. Search there.", "Compare."]
    assert made.question == "Which size?"
    assert plan.read("Open the page.\nRead it.").steps == ["Open the page.", "Read it."]
    assert plan.read("").steps == []
    assert plan.clean(["  a  b ", "", "c"]) == ["a b", "c"] and plan.clean("no") == []


async def begin(flow, model, text="buy socks"):  # noqa: F811
    flow.model = model
    session = (await flow.http.post("/api/sessions", json={"plan": True})).json()
    flow.session = flow.server.store.get(session["id"])
    await flow.post("message", text=text)
    await flow.until("waiting")


async def test_nothing_starts_before_the_plan_is_agreed_to(flow):  # noqa: F811
    model = Script(code("print(1)"), say("Done."))
    model.plans = ["1. Look at shop.example.\n2. Say what they cost.", "1. Look at other.example."]
    await begin(flow, model)
    session = flow.session
    assert not session.history and not session.windows  # it has taken no browser
    pending = session.summary()["pending"]
    assert pending["kind"] == "plan" and "2. Say what they cost." in pending["question"]

    await flow.post("message", text="Not that shop.")  # like any other remark
    while len(flow.events("plan")) < 2 or not session.pending:
        await asyncio.sleep(0.01)
    assert "Look at shop.example" in model.planned[1] and "Not that shop." in model.planned[1]

    await flow.post("answer", approved=True, steps=["Look at other.example.", "Take the red ones."])
    await flow.finish()
    told = model.seen[0][0].text
    assert "buy socks" in told and "2. Take the red ones." in told and "agreed" in told
    assert [e["type"] for e in flow.events()][:6] == [
        "user", "usage", "plan", "user", "planned", "usage",
    ]  # fmt: skip
    # Whoever checks the clicks later on knows that the user has agreed to this.
    assert "Take the red ones." in session.user_messages[-1]

    flow.model = Script(say("Yes."))
    await flow.post("message", text="Sure?")  # no plan for what comes after that
    await flow.finish()
    assert len(flow.events("plan")) == 2


async def test_a_plan_can_be_turned_down(flow):  # noqa: F811
    model = Script()
    model.plans = [""]
    await begin(flow, model)
    assert flow.events("plan")[0]["steps"] == []  # it wrote nothing, and the user decides
    await flow.post("answer", approved=False)
    await flow.finish()
    session = flow.session
    assert session.outcome == "stopped" and not model.seen
    assert flow.events("notice")[-1]["text"] == "Not started."


# -- again --------------------------------------------------------------------------------


async def test_a_task_is_done_again_with_the_same_choices(flow):  # noqa: F811
    flow.model = Script(say("It is 4."))
    choices = {"browsers": 2, "sites": ["a.example"]}
    first = (await flow.http.post("/api/sessions", json=choices)).json()
    flow.session = flow.server.store.get(first["id"])
    await flow.post("message", text="count them")
    await flow.finish()
    flow.model = Script(say("I said 4."), say("Still 4."))
    await flow.post("message", text="really?")
    await flow.finish()
    answer = await flow.http.post(f"/api/sessions/{flow.session.id}/again")
    assert answer.status_code == 201
    other = flow.server.store.get(answer.json()["id"])
    await other.task
    assert other.id != first["id"] and other.user_messages == ["count them"]
    assert other.browsers == 2 and other.sites == ["a.example"] and other.conclusion == "Still 4."


# -- the film -----------------------------------------------------------------------------


async def test_the_film_shows_each_step_with_its_picture(flow, browsers):  # noqa: F811
    pictures = [b"one", b"one", b"two", b"two"]

    async def screenshot():
        return pictures.pop(0) if pictures else b"two"

    browsers.browsers["main"].screenshot = screenshot
    await flow.begin("add", code("# First\nx = 1"), code("# Second\nx = 2", "c2"), code("x", "c3"),
                     say("All done."))  # fmt: skip
    await flow.finish()
    film = (await flow.http.get(f"/api/sessions/{flow.session.id}/film")).json()
    assert [(s["kind"], s["text"], bool(s["image"])) for s in film] == [
        ("user", "add", False), ("step", "First", True), ("step", "Second", False),
        ("step", "x", True), ("answer", "All done.", False),
    ]  # fmt: skip
    assert film[0]["at"] == 0 and film[-1]["at"] >= film[1]["at"]
    assert (await flow.http.get(f"/api/{film[3]['image']}")).content == b"two"

    await flow.http.put("/api/models/roles", json={"film": False})
    flow.model = Script(code("y = 1", "c4"), say("Again."))
    pictures[:] = [b"three"]
    await flow.post("message", text="and now without")
    await flow.finish()
    assert len(flow.events("picture")) == 2


# -- the result as a page -----------------------------------------------------------------


def test_nothing_in_an_answer_becomes_part_of_the_page():
    html = in_html("<script>alert(1)</script> [a](javascript:x) ![p](https://e.example/p.png)\n\n"
                   "| a |\n|---|\n| <b>1</b> |")  # fmt: skip
    assert "<script" not in html and 'href="javascript' not in html and "<img" not in html
    assert "<table>" in html and "&lt;b&gt;1" in html


async def test_a_result_is_one_file_with_its_sources(flow):  # noqa: F811
    await flow.begin("What does it cost? <b>", code("1"), say("It costs **5 €** [1]. [2]"))
    empty = await flow.http.get(f"/api/sessions/{flow.session.id}/page")
    assert empty.status_code == 400
    await flow.finish()
    session = flow.session
    source = {"url": "https://shop.example/x", "title": "The <shop>", "quote": "only 5 €"}
    session.add_source(source, session.keep_picture(b"JPEG"))
    page = await flow.http.get(f"/api/sessions/{flow.session.id}/page")
    assert page.headers["content-disposition"] == 'attachment; filename="What-does-it-cost-b.html"'
    text = page.text
    assert "<strong>5 €</strong>" in text and 'href="#source-1"' in text and "[2]" in text
    assert "The &lt;shop&gt;" in text and "only 5 €" in text and "task? <b>" not in text
    assert base64.b64encode(b"JPEG").decode() in text and "default-src 'none'" in text


# -- looking into files -------------------------------------------------------------------


def seen(name: str, data: bytes, first: int = 0):
    return look(name, io.BytesIO(data), first)


def test_tables_are_shown_as_tables():
    out = io.StringIO()
    csv.writer(out, delimiter=";").writerows([["Name", "Price"], ["Äpfel", "1,50"]])
    sheet = seen("prices.csv", out.getvalue().encode("cp1252"))["sheets"][0]
    assert sheet["rows"] == [["Name", "Price"], ["Äpfel", "1,50"]] and sheet["count"] == 2
    long = seen("long.csv", b"a,b\n" + b"1,2\n" * 1000)["sheets"][0]
    assert len(long["rows"]) == 300 and long["count"] == 1001

    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["Day", "Sum"])
    book.active.append([__import__("datetime").date(2026, 1, 2), 3.5])
    book.create_sheet("More").append(["x"])
    data = io.BytesIO()
    book.save(data)
    sheets = seen("book.xlsx", data.getvalue())["sheets"]
    assert [s["name"] for s in sheets] == ["Sheet", "More"]
    assert sheets[0]["rows"][1][0].startswith("2026-01-02") and sheets[0]["rows"][1][1] == 3.5


def test_pictures_and_pages_come_as_pictures():
    small = seen("dot.png", DOT)
    assert small["kind"] == "pictures" and small["note"] == "1 × 1" and small["count"] == 1
    from pypdf import PdfWriter

    writer, data = PdfWriter(), io.BytesIO()
    for _ in range(6):
        writer.add_blank_page(200, 300)
    writer.write(data)
    pages = seen("doc.pdf", data.getvalue(), 4)
    assert pages["count"] == 6 and pages["first"] == 4 and len(pages["pictures"]) == 2


def test_texts_archives_and_unknown_files():
    assert seen("a.md", b"# Hi") == {"kind": "markdown", "text": "# Hi", "cut": False}
    assert seen("a.py", "ü".encode())["text"] == "ü"
    assert seen("a.bin", b"\0\1\2") == {"kind": "none"}
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("word/document.xml", "<w:p><w:r><w:t>One &amp; two</w:t></w:r></w:p>")
    assert seen("a.docx", data.getvalue())["text"] == "One & two"
    assert seen("a.zip", data.getvalue())["sheets"][0]["rows"][1][0] == "word/document.xml"


async def test_files_are_opened_in_a_process_of_their_own(flow):  # noqa: F811
    await flow.http.put("/api/files/notes/list%20one.csv", content=b"a,b\n1,2\n")
    shown = (await flow.http.get("/api/preview/notes/list%20one.csv")).json()
    assert shown["sheets"][0]["rows"] == [["a", "b"], ["1", "2"]]
    await flow.http.put("/api/files/bad.pdf", content=b"not a pdf")
    bad = (await flow.http.get("/api/preview/bad.pdf")).json()
    assert bad["kind"] == "none" and bad["trouble"]
    assert (await flow.http.get("/api/preview/missing.txt")).status_code == 404


# -- examples of one's own ----------------------------------------------------------------


async def test_examples_are_kept_and_shared(flow):  # noqa: F811
    http = flow.http
    text = "Look for [what] on [site]."
    given = {"text": text, "browsers": 3, "logins": True, "approve": "never"}
    made = (await http.post("/api/examples", json=given)).json()
    assert made["title"] == text and "approve" not in made
    changed = {**made, "title": "Look"}
    assert (await http.put(f"/api/examples/{made['id']}", json=changed)).json()["title"] == "Look"
    file = (await http.get("/api/examples/file", params={"id": made["id"]})).json()
    assert file["kind"] == "flow-example" and "id" not in file["examples"][0]

    assert (await http.post("/api/examples/file", json=file)).json() == {"added": 0}  # is here
    await http.delete(f"/api/examples/{made['id']}")
    assert (await http.get("/api/examples")).json() == []
    assert (await http.post("/api/examples/file", json=file)).json() == {"added": 1}
    assert (await http.get("/api/examples")).json()[0]["browsers"] == 3
    for wrong in ({}, {"kind": "flow-example", "examples": []}, {"text": "x"}):
        assert (await http.post("/api/examples/file", json=wrong)).status_code == 400
    assert (await http.post("/api/examples", json={"text": " "})).status_code == 400


async def test_a_page_becomes_a_pdf(tmp_path):
    binary = find_chrome()
    if binary is None:
        pytest.skip("Chrome is not installed")
    pdf = await Viewer(binary).pdf(
        '<!doctype html><meta charset="utf-8"><title>x</title><h1>Désk</h1>'.encode()
    )
    assert pdf.startswith(b"%PDF")
    from pypdf import PdfReader

    assert "Désk" in PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
