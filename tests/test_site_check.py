"""check_site(): what it finds on a small site with known faults."""

from __future__ import annotations

from .test_browser import pool, site  # noqa: F401
from .test_kernel import run


async def test_a_site_with_faults(pool, site, workspace):  # noqa: F811
    done = await run(pool, f"found = check_site('{site}/shop/')\nreport(found['problems'])")
    assert done["status"] == "ok", done["output"]
    rows = done["reports"][0]["value"]
    found = {(row["kind"], row["page"].rsplit("/", 1)[1]) for row in rows}
    assert {
        ("Broken picture", ""), ("Missing file", ""), ("Broken link", ""),
        ("Too wide for a phone", "wide.html"), ("Error in a script", "wide.html"),
        ("Same title", "wide.html"),
        ("No title", "plain.html"), ("No description", "plain.html"),
        ("No main heading", "plain.html"), ("No language", "plain.html"),
        ("Not made for phones", "plain.html"), ("Pictures", "plain.html"),
        ("Fields", "plain.html"), ("Buttons and links", "plain.html"),
        ("Links in the page", "plain.html"), ("Broken page", "nothing.html"),
    } == found, rows  # fmt: skip
    texts = " ".join(row["title"] for row in rows)
    assert 'because of <div id="banner"> “All tables half price”' in texts
    assert "The link “Old page” leads to /shop/nothing.html, which is broken (/shop/)" in texts
    assert rows[0]["weight"] == "serious" and rows[-1]["weight"] == "minor"

    [file] = workspace.glob("Website check of *.html")
    html = file.read_text()
    assert html.count("data:image/jpeg;base64,") == 6  # three pages, each on two screens
    assert "nothing.html</a>" in html and "log-out.html</a>" not in html  # it does not sign out
    assert "notDefined is not defined" in html
    done = await run(pool, "check_site(notes='- <b>Welcome</b> is spelled right')['pages']")
    assert done["output"].endswith("4\n")
    assert "&lt;b&gt;Welcome&lt;/b&gt; is spelled right" in file.read_text()
    steps = "goto('{0}/shop/plain.html')\ncheck_site(step='Opening it')\n"
    steps += "found = check_site(step='Sending', problem='No button')\nreport(found['problems'])"
    done = await run(pool, steps.format(site))
    assert done["reports"][0]["value"][0]["title"] != "" and "It works." in file.read_text()
    assert "Sending: No button" in [row["title"] for row in done["reports"][0]["value"]]
    assert file.read_text().count("data:image/jpeg;base64,") == 8
    assert len((await run(pool, "len(context.pages)"))["output"]) == 2  # no tab is left over
