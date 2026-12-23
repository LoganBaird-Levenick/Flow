"""Watching one part of a page: it is clicked once, and found again when the page has changed."""

from __future__ import annotations

import asyncio
import json
import urllib.request

import pytest

from flow.sandbox.devtools import DevTools
from flow.sandbox.parts import Picker
from flow.server.watch import script_for

from .test_browser import pool, site  # noqa: F401
from .test_kernel import run

STYLE = "<meta charset=utf-8><style>body{font:16px sans-serif;margin:20px} td{padding:4px}</style>"
BEFORE = f"""{STYLE}<title>Desks</title><nav><a href=/a>Home</a> <a href=/b>Shop</a></nav>
<h1>Walnut desk</h1><div class="css-1a2b3c box"><h2>Price</h2>
<p class="price">€<span id=now>420.00</span></p><p class=note>incl. VAT, delivery 4 days</p></div>
<h2>Sizes</h2><table id=sizes><tr><th>Width<th>In stock<tr><td>120 cm<td>4<tr><td>160 cm<td>0
</table><h2>News</h2><div class=news><article><a href=/n1>New legs</a> today</article>
<article><a href=/n2>Winter sale</a></article><article>No link here</article></div>
<h2>Photo</h2><svg id=photo width=90 height=90><rect width=90 height=90 fill=#ddd></rect>
<circle cx=30 cy=45 r=22 fill=#111></circle></svg>"""
# The same shop after a small change: other classes, a banner on top, another price.
AFTER = f"""{STYLE}<title>Desks</title><div class=banner><p>€5 off with a voucher</p></div>
<nav><a href=/a>Home</a></nav><h1>Walnut desk</h1>
<div class="css-9z8y7x box"><h2>Price</h2><p class="price">€<span>389.00</span></p>
<p class=note>incl. VAT, delivery 2 days</p></div>
<h2>Sizes</h2><table><tr><th>Width<th>In stock<tr><td>120 cm<td>3<tr><td>160 cm<td>0</table>
<h2>News</h2><div class=news><article><a href=/n3>Spring sale</a></article>
<article><a href=/n1>New legs</a></article><article>No link here</article></div>
<h2>Photo</h2><svg id=photo width=90 height=90><rect width=90 height=90 fill=#ddd></rect>
<circle cx=60 cy=45 r=22 fill=#111></circle></svg>"""
GONE = f"{STYLE}<title>Desks</title><h1>Chairs</h1><p>All desks are sold out.</p>"


def address(chrome: str) -> str:
    with urllib.request.urlopen(f"{chrome}/json/version") as answer:
        return json.load(answer)["webSocketDebuggerUrl"]


async def pick(pool, chrome, selector: str) -> dict:  # noqa: F811
    """What a click on this element gives. It goes in the way a mouse would."""
    where = f"""\
part = page.locator({selector!r}).first
part.scroll_into_view_if_needed()
b = part.bounding_box()
b['x'] + 3, b['y'] + b['height'] / 2"""
    x, y = eval((await run(pool, where))["output"])
    picker = Picker(address(chrome))
    await picker.open()
    try:
        found = asyncio.create_task(picker.describe())
        async with DevTools(address(chrome)) as mouse:
            targets = (await mouse.send("Target.getTargets", {}))["targetInfos"]
            id = next(t["targetId"] for t in targets if t["type"] == "page")
            attached = await mouse.send("Target.attachToTarget", {"targetId": id, "flatten": True})
            for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
                event = {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1}
                await mouse.send("Input.dispatchMouseEvent", event, session=attached["sessionId"])
        return await asyncio.wait_for(found, 10)
    finally:
        await picker.leave()
        await picker.close()


async def show(pool, html: str) -> None:  # noqa: F811
    done = await run(pool, f"for p in context.pages[1:]: p.close()\npage.set_content({html!r})")
    assert done["status"] == "ok", done


async def read(pool, clues: dict, last=None):  # noqa: F811
    done = await run(pool, f"report(read_part({clues!r}, {last!r}))")
    assert done["status"] == "ok", done["output"]
    return done["reports"][0]["value"]


@pytest.fixture(autouse=True)
def quickly(monkeypatch):
    monkeypatch.setenv("FLOW_PART_PATIENCE_S", "2")


async def test_a_price_is_found_again(pool, chrome):  # noqa: F811
    await run(pool, "clicks = 0\npage.on('framenavigated', lambda f: None)")
    await show(pool, BEFORE)
    found = await pick(pool, chrome, "#now")
    text, *others = found["choices"]
    assert (text["name"], text["value"]) == ("This text", "€420.00")  # not only "420.00"
    assert text["clues"]["label"] == "Price" and text["picture"]
    assert others[-1]["name"] == "The area around it" and "4 days" in others[-1]["value"]
    assert await read(pool, text["clues"]) == "€420.00"
    await show(pool, AFTER)
    assert await read(pool, text["clues"]) == "€389.00"  # and not the €5 in the banner
    await show(pool, GONE)
    done = await run(pool, f"read_part({text['clues']!r})")
    assert done["status"] == "error" and "is not there: “€420.00”" in done["output"]


async def test_tables_lists_and_pictures(pool, chrome):  # noqa: F811
    await show(pool, BEFORE)
    table = next(
        c for c in (await pick(pool, chrome, "#sizes td"))["choices"] if "table" in c["name"]
    )
    assert table["value"][0] == {"Width": "120 cm", "In stock": "4"}
    news = next(c for c in (await pick(pool, chrome, ".news a"))["choices"] if "list" in c["name"])
    assert [n["title"] for n in news["value"]] == ["New legs today", "Winter sale", "No link here"]
    photo = (await pick(pool, chrome, "#photo"))["choices"][0]
    assert photo["name"] == "This picture"
    first = await read(pool, photo["clues"])
    assert first["picture"].startswith("Watched pictures/Photo ")
    assert await read(pool, photo["clues"], first) == first  # it looks the same
    await show(pool, AFTER)
    assert (await read(pool, table["clues"]))[0]["In stock"] == "3"
    assert (await read(pool, news["clues"]))[0]["title"] == "Spring sale"
    assert (await read(pool, photo["clues"], first))["look"] != first["look"]


async def test_the_click_does_not_reach_the_page(pool, chrome):  # noqa: F811
    await show(pool, f"{STYLE}<button onclick=\"document.title='clicked'\">Buy</button>")
    found = await pick(pool, chrome, "button")
    assert found["choices"][0]["value"] == "Buy"
    assert "clicked" not in (await run(pool, "page.title()"))["output"]
    await run(pool, "page.locator('button').click()")  # and afterwards everything works again
    assert "clicked" in (await run(pool, "page.title()"))["output"]


async def test_the_script_of_a_watched_part(pool, chrome, site):  # noqa: F811
    await run(pool, f"goto('{site}/facts.html')\nlast = None")
    found = await pick(pool, chrome, "p")
    clues = found["choices"][0]["clues"]
    done = await run(pool, script_for(found["url"], clues, None))
    assert done["reports"][0]["value"] == found["choices"][0]["value"]
    await show(pool, BEFORE)
    clues = (await pick(pool, chrome, "#now"))["choices"][0]["clues"]
    below = script_for("http://x.test", clues, {"when": "below", "limit": "400"})
    below = below.replace("goto('http://x.test')\n", "")
    assert (await run(pool, below))["reports"][0]["alert"] == ""
    await show(pool, AFTER)
    assert (await run(pool, below))["reports"][0]["alert"] == "Now €389.00"
