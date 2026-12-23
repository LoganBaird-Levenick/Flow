"""The languages of the interface: that nothing is missing, and that they are used."""

import importlib.util
import re
from pathlib import Path

import pytest

from flow.server.languages import known, say

from .test_agent import browsers, flow, sandbox  # noqa: F401

ROOT = Path(__file__).parent.parent
STATIC = ROOT / "src" / "flow" / "server" / "static"
spec = importlib.util.spec_from_file_location("words", ROOT / "scripts" / "words.py")
words = importlib.util.module_from_spec(spec)
spec.loader.exec_module(words)


@pytest.mark.parametrize("language", known()[1:])
def test_every_text_is_translated(language):
    """If this fails, see `python scripts/words.py`."""
    assert words.problems(language) == []


def test_the_texts_are_found():
    code = """
        t("Save"); t`Open ${site}`; t`Tap ${h("b", {}, t(`Add ${"}"}`))}.`; at("no"); this.t("no");
        plural(n, "1 file", "{0} files"); plural(list.length, "1 \\"x\\"", "{0} y", a, b);
    """
    assert sorted(words.in_script(code)) == sorted(
        ["Save", "Open {0}", "Tap {0}.", "1 file", "{0} files", '1 "x"', "{0} y"]
    )
    page = '<p title="Hint">Under <b>Settings</b>\n  or here.</p><i>Flow</i><img alt="">'
    assert words.in_page(page) == ["Hint", "Settings", "Under {0} or here."]


def test_the_same_languages_everywhere():
    listed = re.search(r"LANGUAGES = \{(.*?)\}", (STATIC / "words.js").read_text())[1]
    assert sorted(re.findall(r"(\w+):", listed)) == sorted(known())
    early = re.search(r"\^\(([\w|]+)\)", (STATIC / "theme.js").read_text())[1]
    assert sorted(early.split("|")) == sorted(known())


def test_what_the_server_says():
    assert say("Refuse", "de") == "Ablehnen"
    assert say("Needs you: Buy a lamp", "de") == "Braucht dich: Buy a lamp"
    asked = "May Flow press “Buy” on shop.test? It costs €20."
    assert say(asked, "de") == "Darf Flow “Buy” auf shop.test drücken? Es kostet €20."
    # What is put in may be a text of Flow as well.
    assert say("That did not work. This file is empty.", "de") == (
        "Das hat nicht geklappt. Diese Datei ist leer."
    )
    assert say("An answer of the agent.", "de") == "An answer of the agent."
    for language in ("en", "", "xx", "../x"):
        assert say("Refuse", language) == "Refuse"


async def test_the_page_tells_its_language(flow):  # noqa: F811
    assert (await flow.http.get("/api/status")).json()["language"] == "en"
    assert (await flow.http.put("/api/language", json={"language": "de"})).status_code == 204
    assert flow.server.settings.language == "de"
    refused = await flow.http.put("/api/language", json={"language": "../de"})
    assert refused.status_code == 400
    assert (await flow.http.get("/api/status")).json()["language"] == "de"
