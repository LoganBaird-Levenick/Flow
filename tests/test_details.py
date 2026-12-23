"""Name, address and the like: saved by the user, and put into forms after a yes."""

from __future__ import annotations

import functools
import http.server
import json
import threading

import pytest

from flow.sandbox.details import choose, written
from flow.sandbox.kernels import KernelConfig
from flow.server.details import Details, is_card, slug
from flow.server.problems import Problem

from .test_agent import Script, browsers, code, flow, sandbox, say  # noqa: F401

ME = {
    "name": "Me", "country_names": ["DE", "Germany", "Deutschland"],
    "values": {
        "first_name": "Ada", "last_name": "Lind", "email": "ada@example.com",
        "birthday": "1990-05-17", "street": "Lange Gasse 12a", "city": "Basel",
        "country": "Germany",
    },
    "own": [{"label": "Customer number", "value": "K-2207"}],
}  # fmt: skip
PAGE = """<!doctype html><html lang=de><title>Order</title><form action=/sent>
<label>First name <input name=first></label>
<label>Street <input name=street></label> <input name=number placeholder=No.>
<label>Birthday <input name=day placeholder=TT.MM.JJJJ></label>
<label>Month <select name=month><option>Januar<option>Februar<option>März<option>April<option>Mai
<option>Juni<option>Juli<option>August<option>September<option>Oktober<option>November<option>Dezember
</select></label>
<label>Land <select name=country><option value=AT>Österreich<option value=DE>Deutschland</select></label>
<label>Customer <input name=customer></label>
<button>Send the order</button></form>"""  # noqa: E501


def test_what_is_saved(tmp_path):
    details = Details(tmp_path)
    saved = details.put(ME)
    text = (tmp_path / "details.json").read_text()
    assert "Ada" not in text and "Basel" not in text
    details = Details(tmp_path)
    [one] = details.sets
    values = details.values(one)
    assert values["full_name"] == "Ada Lind" and values["customer_number"] == "K-2207"
    assert (values["street_name"], values["house_number"]) == ("Lange Gasse", "12a")
    assert values["birth_month"] == ["5", "05", "May"] and values["birth_year"] == "1990"
    assert details.names()["Me"][:3] == ["first_name", "last_name", "full_name"]
    assert "Ada" not in details.prompt() and "customer_number" in details.prompt()

    details.put({"id": saved["id"], "name": "Me", "values": {"city": "Bern"}})
    details.put({"name": "Work", "values": {"company": "Lind AG", "street": "7 High Street"}})
    assert [one["name"] for one in details.sets] == ["Me", "Work"]
    assert details.values(details.sets[1])["house_number"] == "7"
    assert 'profile="…"' in details.prompt() and "- Work: company" in details.prompt()
    for wrong in ({"name": "work", "values": {"city": "Bern"}}, {"name": "x"},
                  {"name": "x", "values": {"birthday": "soon"}},
                  {"name": "x", "own": [{"label": "Card", "value": "4111-1111-1111-1111"}]},
                  ):  # fmt: skip
        with pytest.raises(Problem):
            details.put(wrong)
    details.remove(saved["id"])
    assert [one["name"] for one in Details(tmp_path).sets] == ["Work"]


def test_small_things():
    assert (
        slug("Kundennummer (Straße)") == "kundennummer_strasse"
        and slug("2. Name") == "number_2_name"
    )
    assert is_card("4111-1111-1111-1111") and not is_card("4111 1111 1111 1112")
    assert not is_card("+41 79 123 45 67")
    assert written("1990-05-17", "TT.MM.JJJJ", "") == "17.05.1990"
    assert written("1990-05-17", "MM/DD/YYYY", "de") == "05/17/1990"
    assert written("1990-05-17", "", "en-US") == "05/17/1990"
    assert written("1990-05-17", "Geburtstag", "de-CH") == "17.05.1990"
    options = [["", "Please choose"], ["ch", "Switzerland"], ["de", "Germany (Deutschland)"]]
    assert choose(options, ["Germany", "DE"]) == 2 and choose(options, ["Peru", "PE"]) is None
    assert choose([["1", "01"], ["2", "02"]], ["2", "02", "February"], "birth_month") == 1


@pytest.fixture
def form(browsers, chrome, workspace):  # noqa: F811
    """A form on a site of its own, open to the agent of the flow fixture. Gives its address."""

    class Site(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGE.encode())
            log.append(self.path)

        def log_message(self, *_):
            pass

    log: list[str] = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Site))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = browsers._add

    def add(id: str):  # all of them are the same Chrome here
        browser = real(id)
        browser.kernel_config = KernelConfig(workspace, cdp_url=chrome)
        return browser

    browsers._add = add
    browsers.browsers["main"].kernel_config = KernelConfig(workspace, cdp_url=chrome)
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


FILL = """fill_details(
    first_name=page.get_by_label("First name"), street_name=page.get_by_label("Street"),
    house_number=page.get_by_placeholder("No."), birthday=page.get_by_label("Birthday"),
    birth_month=page.get_by_label("Month"), country=page.get_by_label("Land"),
    customer_number=page.get_by_label("Customer"),
)"""
LOOK = (
    "print(page.evaluate('[...document.querySelectorAll(\"input, select\")].map((x) => x.value)'))"
)


async def test_a_form_is_filled_in_after_a_yes(flow, form):  # noqa: F811
    assert (await flow.http.post("/api/details", json=ME)).status_code == 200
    await flow.begin(
        "Order it",
        code(f"goto({form!r})\n{FILL}\nprint('not reached')"),
        code("observe()"),
        code(LOOK),
        code(f"goto({form!r})\n{FILL}"),
        code('fill_details(email=page.get_by_label("Street"))'),
        code('fill_details(shoe_size=page.get_by_label("Street"))'),
        say("Done."),
    )
    await flow.until("waiting")
    [asked] = flow.events("hold")
    assert (asked["kind"], asked["label"], asked["scopes"]) == (
        "details",
        "127.0.0.1",
        ["task", "always"],
    )
    assert ["First name", "first_name"] in asked["fields"] and ["No.", "house_number"] in asked[
        "fields"
    ]
    shown = (await flow.http.get(f"/api/sessions/{flow.session.id}")).json()
    assert shown["pending"]["question"].startswith("May Flow fill in your first name, street name,")
    await flow.post("answer", approved=True, scope="task")

    # The same again needs no question, but another detail does.
    await flow.until_asked(2)
    assert flow.events("hold")[1]["fields"] == [["Street", "email"]]
    await flow.post("answer", approved=False, text="Not my mail")
    await flow.finish()

    told = [message.text for message in flow.model.seen[-1] if message.role == "tool"]
    assert "not reached" not in told[0] and "are filled in now" in told[0]
    assert "value=(the user's first_name)" in told[1] and "value=(the user's country)" in told[1]
    assert "['Ada', 'Lange Gasse', '12a', '17.05.1990', 'Mai', 'DE', 'K-2207']" in told[2]
    assert "Filled in: first_name" in told[3]
    assert "They said: Not my mail" in told[4]
    assert "There is no shoe_size among the user's details" in told[5]
    # What was typed in is not written down with the task.
    recorded = json.dumps([e for e in flow.session.events if e["type"] in ("hold", "decision")])
    assert "Ada" not in recorded and "Lange" not in recorded


async def test_who_gets_details(flow, form):  # noqa: F811
    """Not a task without logins, and what was allowed for good can be taken back."""
    await flow.http.post("/api/details", json=ME)
    await flow.begin(
        "Order it", code(f"goto({form!r})\n{FILL}"), say("Hm."), choices={"logins": False}
    )
    await flow.finish()
    assert "saved no details for this task" in flow.model.seen[-1][-1].text
    assert "fill_details" not in flow.model.seen[0][0].text

    await flow.begin("Order it", code(f"goto({form!r})\n{FILL}"), say("Done."))
    assert "fill_details" in flow.model.seen[0][0].text if flow.model.seen else True
    await flow.until("waiting")
    await flow.post("answer", approved=True, scope="always")
    await flow.finish()
    rules = (await flow.http.get("/api/safety")).json()["always"]
    assert len(rules) == 7 and {rule["kind"] for rule in rules} == {"details"}
    await flow.http.delete(f"/api/safety/always/{rules[0]['id']}")

    # A script does it by itself, with what was allowed.
    session = flow.server.new_session({"browsers": 1})
    script = f"goto({form!r})\nfill_details(city=page.get_by_label('Street'))\nreport('ok')"
    result = await flow.server.scripts.try_out(session, script)
    assert result.status == "error" and "is asked whether" in result.output
    session.allowed.append("fill\n127.0.0.1\nMe\ncity")
    result = await flow.server.scripts.try_out(session, script)
    assert result.status == "ok", result.output


async def test_what_is_sent_is_shown_without_them(flow):  # noqa: F811
    await flow.http.post("/api/details", json=ME)
    fields = [["Name", "Ada Lind"], ["Note", "Ring twice"], ["Land", "Deutschland"]]
    shown = flow.server.details.hidden(fields)
    assert shown == [
        ["Name", "(your full_name)"],
        ["Note", "Ring twice"],
        ["Land", "(your country)"],
    ]
