"""Watch one part of a page: the user clicks it in the live window, and a script reads it later.

The click never reaches the page. Chrome itself marks what is under the mouse and reports it, as
its developer tools do. What is kept is a set of clues (names, places, the heading above it), so
that the part is found again when the page has changed a little.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .devtools import FAILURES
from .pages import Pages

if TYPE_CHECKING:
    from .tools import BrowserSession

PART_JS = (Path(__file__).parent / "part.js").read_text()
PATIENCE_S = float(os.environ.get("FLOW_PART_PATIENCE_S") or 20)  # for a page to show it
ALIKE = 6  # of 64: two pictures that differ in fewer places look the same
LARGEST = 2_000  # pixels of a picture that is shown to the user
FOLDER = "Watched pictures"
TEAL = {"r": 16, "g": 185, "b": 163}
MARK = {
    "contentColor": {**TEAL, "a": 0.22}, "paddingColor": {**TEAL, "a": 0.12},
    "borderColor": {**TEAL, "a": 0.9}, "showInfo": False,
}  # fmt: skip


class Picker(Pages):
    """Waits until the user clicks something on any page of a browser."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.picked: asyncio.Future[tuple[str, int]] = asyncio.get_running_loop().create_future()

    async def enter(self, session: str, kind: str) -> None:
        if kind not in ("page", "iframe"):
            return
        for domain in ("DOM", "Overlay"):
            await self.send(session, f"{domain}.enable")
        await self.send(
            session, "Overlay.setInspectMode", mode="searchForNode", highlightConfig=MARK
        )

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        super().on_event(session, method, params)
        if method == "Overlay.inspectNodeRequested" and not self.picked.done():
            self.picked.set_result((session, params["backendNodeId"]))

    async def leave(self) -> None:
        for session, target in list(self._targets.items()):
            if target["type"] in ("page", "iframe"):
                with contextlib.suppress(*FAILURES):
                    await self.send(
                        session, "Overlay.setInspectMode", mode="none", highlightConfig=MARK
                    )
                    await self.send(session, "Overlay.hideHighlight")
                    await self.send(session, "Overlay.disable")

    async def describe(self) -> dict[str, Any]:
        """What the user has clicked, and what else around it they may have meant."""
        session, node = await self.picked
        await self.leave()
        element = (await self.send(session, "DOM.resolveNode", backendNodeId=node))["object"]
        answer = await self.send(
            session, "Runtime.callFunctionOn", objectId=element["objectId"], returnByValue=True,
            functionDeclaration=f"function() {{ return ({PART_JS}).describe(this) }}",
        )  # fmt: skip
        if "exceptionDetails" in answer:
            raise ValueError("This part of the page cannot be read.")
        found = answer["result"]["value"]
        page = session
        while self._targets[page]["type"] == "iframe":
            page = self._parents[page]
        found["frame"] = page != session
        if page != session:  # the page to open is the one around it
            found["url"] = self._targets[page]["url"]
        for choice in found["choices"]:
            choice["picture"] = await self._photo(session, choice.pop("box"))
        return found

    async def _photo(self, session: str, box: list[float]) -> str:
        x, y, width, height = box
        clip = {
            "x": max(0, x - 6), "y": max(0, y - 6), "scale": 1,
            "width": min(width + 12, LARGEST), "height": min(height + 12, LARGEST),
        }  # fmt: skip
        with contextlib.suppress(*FAILURES):
            shot = await self.send(
                session, "Page.captureScreenshot", format="jpeg", quality=80, clip=clip,
                captureBeyondViewport=True,
            )  # fmt: skip
            return shot["data"]
        return ""


# -- reading it again -------------------------------------------------------------------------


def looks(picture: bytes) -> str:
    """64 bits that say where a picture gets brighter from left to right."""
    from PIL import Image

    small = Image.open(io.BytesIO(picture)).convert("L").resize((9, 8))
    pixels = list(small.getdata())
    bits = [pixels[y * 9 + x] < pixels[y * 9 + x + 1] for y in range(8) for x in range(8)]
    return f"{sum(bit << n for n, bit in enumerate(bits)):016x}"


def alike(one: str, other: str) -> bool:
    return (int(one, 16) ^ int(other, 16)).bit_count() <= ALIKE


async def read(session: BrowserSession, clues: dict[str, Any], last: Any) -> Any:
    """The part as it is now. For a picture, the same as last time if it still looks the same."""
    deadline = time.monotonic() + PATIENCE_S
    before: Any = None
    while True:
        page = await session.page()
        for frame in [page.main_frame, *page.frames[1:]]:
            handle = None
            with contextlib.suppress(Exception):  # frames come and go
                script = f"(clues) => ({PART_JS}).find(clues)"
                handle = await asyncio.wait_for(frame.evaluate_handle(script, clues), 10)
                if clues["kind"] == "picture":
                    element = (await handle.get_property("element")).as_element()
                    if element:
                        await asyncio.sleep(0.6)  # until it has been loaded and drawn
                        return _picture(clues, await element.screenshot(type="png"), last)
                elif found := await handle.json_value():
                    if found["value"] and found["value"] == before:
                        return before  # twice the same, so it is complete
                    before = found["value"] or before
                    break
        if time.monotonic() > deadline:
            if before:
                return before
            what = clues["sample"][:60] or clues["label"] or "the picture"
            raise LookupError(f"The part of the page that was watched is not there: “{what}”")
        await asyncio.sleep(0.5)


def _picture(clues: dict[str, Any], picture: bytes, last: Any) -> dict[str, str]:
    look = looks(picture)
    if isinstance(last, dict) and last.get("look") and alike(look, last["look"]):
        return last
    name = re.sub(r"[^\w -]+", "", clues["names"].get("alt") or clues["label"] or "Picture")[:50]
    folder = Path(FOLDER)
    folder.mkdir(exist_ok=True)
    file = folder / f"{name.strip() or 'Picture'} {time.strftime('%Y-%m-%d %H.%M.%S')}.png"
    file.write_bytes(picture)
    return {"picture": str(file), "look": look}
