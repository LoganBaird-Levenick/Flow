"""cite(): makes sure that a page says what the agent has read there, and takes a picture of it."""

from __future__ import annotations

import asyncio
import base64
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .tools import BrowserSession

QUOTE_JS = (Path(__file__).parent / "quote.js").read_text()
LONGEST = 500
AROUND = 90  # pixels above and below the words
SMALLEST, HIGHEST, WIDEST = 200, 420, 1_000


def essence(text: str) -> str:
    """The same as in quote.js: what counts when two texts are compared."""
    out = []
    for i, c in enumerate(text):
        before, after = text[i - 1 : i], text[i + 1 : i + 2]
        if c in ".," and before.isdigit() and after.isdigit():
            out.append(".")
        elif c in "-−–" and after.isdigit() and not before.isalnum():
            out.append("-")
        elif c.isalnum() or re.match(r"[%°$€£¥₹₽₩₺₴₫฿]", c):
            out.append(c.lower())
    return "".join(out)


def plain(quote: str) -> str:
    """Without what read() adds: links, bold type, headings and the lines between table cells."""
    quote = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", quote)
    return " ".join(re.sub(r"[*|`]|^#+ ", " ", quote).split())


async def find(session: BrowserSession, quote: str) -> dict[str, Any] | None:
    """The words on the active tab, with a picture. None if the page does not have them."""
    page = await session.page()
    for frame in [page.main_frame, *page.frames[1:]]:
        try:
            found = await asyncio.wait_for(frame.evaluate(QUOTE_JS, quote), 10)
        except Exception:  # noqa: S112 - frames come and go
            continue
        if found:
            break
    else:
        return None
    picture = b""
    try:
        await asyncio.sleep(0.15)  # until it is drawn
        picture = await _picture(page, frame, found)
    except Exception as error:
        session.notes.append(f"There is no picture of the source: {str(error).splitlines()[0]}")
    finally:
        try:
            await asyncio.wait_for(frame.evaluate(QUOTE_JS, None), 5)
        except Exception:  # noqa: S110 - the page is gone, and the mark with it
            pass
    return {
        "url": page.url, "title": (await page.title())[:200], "quote": found["quote"],
        "picture": base64.b64encode(picture).decode(),
    }  # fmt: skip


async def _picture(page: Any, frame: Any, found: dict[str, Any]) -> bytes:
    x, y, width, height = found["box"]
    if frame is not page.main_frame:
        owner = await (await frame.frame_element()).bounding_box()
        x, y = x + owner["x"], y + owner["y"]
    across, down = await page.evaluate("() => [innerWidth, innerHeight]")
    wide = min(WIDEST, across)
    high = min(max(height + 2 * AROUND, SMALLEST), HIGHEST, down)
    left = min(max(0, x + width / 2 - wide / 2), across - wide)
    left = min(left, max(0, x - 20))  # never without the beginning of the words
    top = min(max(0, y - min(AROUND, high / 3)), down - high)
    clip = {"x": left, "y": top, "width": wide, "height": high}
    return await page.screenshot(clip=clip, type="jpeg", quality=72, scale="css", timeout=8_000)
