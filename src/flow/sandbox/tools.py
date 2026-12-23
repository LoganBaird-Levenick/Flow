"""Browser helpers that are preloaded into the agent's REPL.

Everything here is a convenience over Playwright: the raw `page`, `context` and `browser`
objects are in the namespace too, for whatever the helpers do not cover.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import re
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlsplit

from ..server.money import number
from . import details, parts, quotes, site_check, traffic
from .bridge import Bridge, LazyProxy, Proxy, unwrap
from .devtools import FAILURES
from .frozen import close_frozen
from .manners import WALL_JS
from .settings import DEFAULTS, engines, site_of

SNAPSHOT_JS = (Path(__file__).parent / "page.js").read_text()
ACTION_TIMEOUT_MS = 6_000
NAVIGATION_TIMEOUT_MS = 30_000
SETTLE_MAX_S = 2.5
DOWNLOADS = Path("downloads")  # where Chrome puts them. See settings.py
MAX_FRAMES = 6
PATIENCE_S = 600  # that a cell may spend on waiting for sites which have asked for a pause
LIMIT_S = 45
CHECK_S = 25  # a site that looks at the browser is done by then, or wants to see a person

# Resolves once the DOM has been quiet for 250 ms, or after two seconds.
SETTLE_JS = """() => new Promise((resolve) => {
  let quiet = setTimeout(finish, 250);
  const limit = setTimeout(finish, 2000);
  const observer = new MutationObserver(() => { clearTimeout(quiet); quiet = setTimeout(finish, 250); });
  observer.observe(document, { childList: true, subtree: true, attributes: true, characterData: true });
  function finish() { observer.disconnect(); clearTimeout(quiet); clearTimeout(limit); resolve(); }
})"""  # noqa: E501


class ToolError(Exception):
    """A mistake the model can fix. Shown to it without a traceback."""


class Text(str):
    """A string that the REPL echoes verbatim instead of as a quoted repr."""

    __slots__ = ()

    def __repr__(self) -> str:
        return str(self)


class BrowserSession:
    """The connection to Chrome. Every coroutine here runs on the bridge's loop."""

    def __init__(self, bridge: Bridge, cdp_url: str) -> None:
        self.bridge = bridge
        self.cdp_url = cdp_url
        self.touched = False  # did the current cell use the browser?
        self.notes: list[str] = []  # things that happened on their own, for the model
        self.accept_dialogs = False
        self.cell_running = False
        self._pending_dialogs: list[Any] = []
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._downloads = _files_in(DOWNLOADS)
        self._old_downloads = self._downloads
        self._opened: Any = None  # a tab that opened by itself during the current cell
        self._target_ids: dict[Any, str] = {}
        self._frames: dict[int, Any] = {}  # element id -> frame that owns it
        self._next_id = 1
        self._connecting = asyncio.Lock()
        self.traffic = traffic.Traffic()
        self.cited = 0  # how many sources the task has so far
        self.details: dict[str, Any] = {}  # what the user has saved about themselves
        self.details_wanted: tuple[str, dict[str, Any]] = ("", {})  # while they are asked
        self.asked_details = 0
        self.site_check: site_check.Check | None = None  # the latest one
        self.marks: dict[tuple[str, str], int] = {}  # (address, words) -> number
        self.emit: Callable[..., None] = lambda **_: None  # to the other side of the REPL
        self.patience = PATIENCE_S
        self.engines = engines(DEFAULTS)
        self.pauses: dict[str, float] = {}  # sites that want to be left alone -> until when
        self.stuck: set[str] = set()  # pages whose check did not end by itself
        bridge.arrived = self.arrive

    # -- connection ---------------------------------------------------------------------

    async def context(self) -> Any:
        async with self._connecting:
            if self._browser is None or not self._browser.is_connected():
                await self._connect()
        self.touched = True
        return self._context

    async def _connect(self) -> None:
        from patchright.async_api import async_playwright

        if self._playwright is None:
            self._playwright = await async_playwright().start()
        for patience in (10, 50):  # seconds. If Chrome is gone, this shows at once.
            try:
                self._browser = await self._playwright.chromium.connect_over_cdp(
                    self.cdp_url, is_local=True, no_defaults=True, timeout=patience * 1000
                )
                break
            except Exception as error:
                first = str(error).splitlines()[0]
                if patience == 50 or "Timeout" not in first:
                    raise ToolError(
                        f"Chrome is not reachable (it may be restarting): {first}"
                    ) from None
            # Either the computer is slow, or a page stands in the way.
            with contextlib.suppress(*FAILURES):
                for address in await close_frozen(self.cdp_url):
                    self.notes.append(
                        f"The page {address} did not respond any more, so its tab was closed. "
                        "Open it again if you need it."
                    )
        self._context = self._browser.contexts[0]
        self._context.set_default_timeout(ACTION_TIMEOUT_MS)
        self._context.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
        self._context.on("page", self._on_page)
        self._context.on("dialog", self._on_dialog)
        self.traffic.watch(self._context)
        self._target_ids.clear()
        self._page = None

    def _on_page(self, page: Any) -> None:
        if self.cell_running:
            self._opened = page

    async def _on_dialog(self, dialog: Any) -> None:
        if self.cell_running:
            await self._answer_dialog(dialog)
        else:
            self._pending_dialogs.append(dialog)  # the human may be using the browser

    async def _answer_dialog(self, dialog: Any) -> None:
        accept = self.accept_dialogs or dialog.type in ("alert", "beforeunload")
        self.notes.append(
            f"The page showed a {dialog.type} dialog: {dialog.message!r}. It was "
            f"{'accepted' if accept else 'dismissed'} automatically"
            + ("." if accept else "; call accept_dialogs() first if you want to accept it.")
        )
        try:
            await (dialog.accept() if accept else dialog.dismiss())
        except Exception:
            self.notes.append("(The dialog was already closed.)")

    async def begin_cell(self) -> None:
        self.touched = False
        self.accept_dialogs = False
        self.cell_running = True
        self.patience = PATIENCE_S
        self.stuck.clear()
        self._page = None  # look up the active tab again: the human may have switched
        self._opened = None
        # What a click in the cell before has started counts as new as well.
        self._old_downloads, self._downloads = self._downloads, _files_in(DOWNLOADS)
        pending, self._pending_dialogs = self._pending_dialogs, []
        for dialog in pending:
            await self._answer_dialog(dialog)

    def new_downloads(self) -> dict[Path, tuple[float, int]]:
        """Files that have arrived and were not asked for yet. None while one is on its way."""
        now = _files_in(DOWNLOADS)
        if any(file.suffix == ".crdownload" for file in now):
            return {}
        return {
            file: state for file, state in now.items() if self._old_downloads.get(file) != state
        }

    def take_download(self) -> str:
        """The first of them. The next call gives the next one."""
        new = self.new_downloads()
        file = min(new, key=lambda file: new[file])
        self._old_downloads[file] = self._downloads[file] = new[file]
        return str(file)

    async def end_cell(self) -> None:
        """Move on to a tab that the cell opened.

        This waits for the end of the cell because code such as `page.click(...)` followed by
        `page.fill(...)` means the same tab both times, whatever popped up in between.
        """
        opened, self._opened = self._opened, None
        if opened is not None and opened is not self._page and not opened.is_closed():
            self._page = opened
            self.notes.append("A new tab opened and is now the active tab.")

    # -- tabs ---------------------------------------------------------------------------

    async def _target_id(self, page: Any) -> str:
        if page not in self._target_ids:
            cdp = await self._context.new_cdp_session(page)
            info = await cdp.send("Target.getTargetInfo")
            await cdp.detach()
            self._target_ids[page] = info["targetInfo"]["targetId"]
        return self._target_ids[page]

    async def page(self) -> Any:
        """The active tab. Chrome lists targets most-recently-active first."""
        context = await self.context()
        if self._page is not None and not self._page.is_closed():
            return self._page
        pages = context.pages
        if not pages:
            self._page = await context.new_page()
            return self._page
        if len(pages) > 1:

            def targets() -> list[dict[str, Any]]:
                with urllib.request.urlopen(f"{self.cdp_url}/json/list", timeout=5) as reply:  # noqa: S310
                    return json.load(reply)

            by_id = {await self._target_id(p): p for p in pages}
            for target in await asyncio.to_thread(targets):
                if target["id"] in by_id:
                    self._page = by_id[target["id"]]
                    return self._page
        self._page = pages[-1]
        return self._page

    async def tabs(self) -> str:
        context, active = await self.context(), await self.page()
        rows = []
        for i, page in enumerate(context.pages):
            try:
                title = await asyncio.wait_for(page.title(), 2)
            except Exception:
                title = "(loading)"
            rows.append(f"{'*' if page is active else ' '} tab {i}: {title!r} {page.url}")
        return "\n".join(rows)

    async def tab_at(self, index: int) -> Any:
        pages = (await self.context()).pages
        if not 0 <= index < len(pages):
            raise ToolError(f"There is no tab {index}. Open tabs: 0 to {len(pages) - 1}.")
        return pages[index]

    async def switch_tab(self, index: int) -> None:
        self._page = await self.tab_at(index)
        await self._page.bring_to_front()

    async def new_tab(self) -> None:
        self._page = await (await self.context()).new_page()
        self._opened = None

    async def close_tab(self, index: int | None) -> None:
        page = await self.page() if index is None else await self.tab_at(index)
        if len(self._context.pages) == 1:
            await page.goto("about:blank")  # closing the last tab would close Chrome
            return
        await page.close()
        self._page = None

    # -- reading ------------------------------------------------------------------------

    async def settle(self) -> None:
        """Give the page a moment to react to what was just done."""
        page = await self.page()
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=8_000)
            await asyncio.wait_for(page.evaluate(SETTLE_JS), SETTLE_MAX_S)
        except Exception:  # navigating, or a page that never settles
            await asyncio.sleep(0.3)
        await self.arrive(page)

    async def wall(self, page: Any, status: int = 0) -> dict[str, Any] | None:
        """What a site shows instead of the page that was asked for. See wall.js."""
        for _ in range(3):
            try:
                script = f"() => ({WALL_JS})({status}, 0)"
                return await asyncio.wait_for(page.evaluate(script), 3)
            except Exception:  # in the middle of a navigation
                await asyncio.sleep(0.2)
        return None

    async def arrive(self, page: Any, answer: Any = None) -> Any:
        """Wait for what passes by itself: a pause that a site wants, or a look at the browser.

        Returns the answer of the site, a new one if the page was loaded again.
        """
        for _ in range(5):
            wall = await self.wall(page, getattr(answer, "status", 0))
            host = urlsplit(page.url).hostname or ""
            if wall is None:
                break
            if wall["kind"] == "wait":
                wait = max(0.0, wall["until"] - time.time()) + 0.1
                if wait > self.patience:
                    break
                self.patience -= wait
                self.emit(type="waiting", host=host, seconds=round(wait, 1), why="limit")
                await asyncio.sleep(wait)
                try:
                    answer = await page.goto(page.url, wait_until="domcontentloaded")
                except Exception:  # it was quicker, and loads itself again
                    await asyncio.sleep(1)
            elif wall["kind"] == "check" and page.url not in self.stuck:
                self.emit(type="waiting", host=host, seconds=CHECK_S, why="check")
                until = time.monotonic() + CHECK_S
                while time.monotonic() < until and wall and wall["kind"] == "check":
                    await asyncio.sleep(0.4)
                    wall = await self.wall(page)
                if wall and wall["kind"] == "check":
                    self.stuck.add(page.url)
                else:
                    with contextlib.suppress(Exception):
                        await page.wait_for_load_state("domcontentloaded", timeout=5_000)
                answer = None
            elif wall["kind"] == "limit" and page.url not in self.stuck:
                # It says so in words only, with an answer that looks like any other.
                self.stuck.add(page.url)
                wait = min(LIMIT_S, self.patience)
                self.patience -= wait
                self.emit(type="limited", host=host, seconds=wait)
                self.emit(type="waiting", host=host, seconds=wait, why="limit")
                await asyncio.sleep(wait)
                with contextlib.suppress(Exception):
                    answer = await page.goto(page.url, wait_until="domcontentloaded")
            else:
                break
        return answer

    async def _snapshot(self, frame: Any, mode: str) -> dict[str, Any]:
        options = {"mode": mode, "next": self._next_id}
        data = await asyncio.wait_for(frame.evaluate(SNAPSHOT_JS, options), 15)
        self._next_id = max(self._next_id, data["next"])
        for element_id in data["ids"]:
            self._frames[element_id] = frame
        return data

    async def _child_frames(self, page: Any, mode: str) -> list[tuple[str, list[str]]]:
        sections: list[tuple[str, list[str]]] = []
        for frame in page.frames[1:]:
            if len(sections) >= MAX_FRAMES:
                break
            try:
                owner = await asyncio.wait_for(frame.frame_element(), 2)
                box = await asyncio.wait_for(owner.bounding_box(), 2)
                if not box or box["width"] < 60 or box["height"] < 30:
                    continue
                if mode == "view":
                    size = await page.evaluate("() => [innerWidth, innerHeight]")
                    if box["y"] > size[1] or box["y"] + box["height"] < 0 or box["x"] > size[0]:
                        continue
                data = await self._snapshot(frame, mode)
            except Exception:  # noqa: S112 - frames come and go; a missing one is not an error
                continue
            if data["lines"]:
                sections.append((data["title"] or frame.name or frame.url[:100], data["lines"]))
        return sections

    async def observe(self, full: bool = False, limit: int = 12_000) -> str:
        page = await self.page()
        mode = "full" if full else "view"
        for attempt in range(3):
            try:
                data = await self._snapshot(page.main_frame, mode)
                break
            except Exception as error:
                if page.is_closed():
                    raise ToolError("The active tab was closed.") from None
                if attempt == 2:
                    raise ToolError(f"Could not read the page: {_brief(error)}") from None
                await asyncio.sleep(0.7)  # most likely in the middle of a navigation

        lines = list(data["lines"])
        for title, frame_lines in await self._child_frames(page, mode):
            lines += [f"--- inside iframe {title!r}", *frame_lines, "--- end of iframe"]

        header = [f"URL: {page.url}", f"Title: {data['title']}"]
        if len(self._context.pages) > 1:
            header.append("Tabs (* is active):\n" + await self.tabs())
        above = data["scrollY"]
        below = max(0, data["scrollHeight"] - data["scrollY"] - data["height"])
        if not full:
            header.append(
                f"Viewport: {data['width']}x{data['height']}, {above}px of page above, "
                f"{below}px below"
            )
        if data["covered"]:
            header.append(f"{data['covered']} elements are covered by an overlay and not listed.")
        if news := self.traffic.news(page):
            header.append(news)
        body = "\n".join(lines) or "(no visible text or controls; try screenshot())"
        if len(body) > limit:
            body = body[:limit].rsplit("\n", 1)[0] + "\n… cut here; use scroll() or read()"
        return "\n".join(header) + "\n\n" + body

    async def read(self) -> str:
        page = await self.page()
        await self.settle()
        lines = (await self._snapshot(page.main_frame, "read"))["lines"]
        for title, frame_lines in await self._child_frames(page, "read"):
            lines += [f"--- inside iframe {title!r}", *frame_lines]
        return "\n".join(lines)

    # -- acting -------------------------------------------------------------------------

    async def element(self, element_id: int) -> Any:
        await self.page()
        if isinstance(element_id, list) and len(element_id) == 1:  # as it looks in the state
            element_id = element_id[0]
        if isinstance(element_id, str) and element_id.strip("[]").isdigit():
            element_id = int(element_id.strip("[]"))
        if not isinstance(element_id, int):
            raise ToolError(
                f"Expected a numeric element id from the page state, got {element_id!r}. "
                "For CSS selectors use page.locator(...)."
            )
        frame = self._frames.get(element_id)
        handle = None
        if frame is not None and not frame.is_detached():
            try:
                handle = (
                    await frame.evaluate_handle(
                        """(id) => {
                          const r = window[Symbol.for("flow.registry")];
                          const el = r && r.els.get(id) && r.els.get(id).deref();
                          return el && el.isConnected ? el : null;
                        }""",
                        element_id,
                    )
                ).as_element()
            except Exception:
                handle = None
        if handle is None:
            raise ToolError(
                f"Element [{element_id}] is not on the page any more. Ids change after a page "
                "loads: use the ids from the latest page state."
            )
        return handle

    async def highlight(self, handle: Any) -> None:
        """Outline an element for whoever is watching. Drawn by DevTools, not in the DOM."""
        try:
            await handle.scroll_into_view_if_needed(timeout=1_500)
            box = await handle.bounding_box()
            if not box:
                return
            cdp = await self._context.new_cdp_session(await self.page())
            await cdp.send("DOM.enable")
            await cdp.send("Overlay.enable")
            await cdp.send(
                "Overlay.highlightRect",
                {
                    "x": int(box["x"]) - 3,
                    "y": int(box["y"]) - 3,
                    "width": int(box["width"]) + 6,
                    "height": int(box["height"]) + 6,
                    "color": {"r": 255, "g": 107, "b": 53, "a": 0.18},
                    "outlineColor": {"r": 255, "g": 107, "b": 53, "a": 1},
                },
            )
            await asyncio.sleep(0.18)
            asyncio.get_running_loop().call_later(
                0.5, lambda: asyncio.ensure_future(_quietly(cdp.detach()))
            )
        except Exception:
            return


def _files_in(folder: Path) -> dict[Path, tuple[float, int]]:
    """The files in a folder, with what changes when they do."""
    try:
        return {file: ((s := file.stat()).st_mtime, s.st_size) for file in folder.iterdir()}
    except OSError:
        return {}


async def _quietly(awaitable: Any) -> None:
    try:
        await awaitable
    except Exception:
        return


def _brief(error: BaseException, max_lines: int = 12) -> str:
    """Playwright errors carry long call logs; keep the part that explains the failure."""
    lines = [line for line in str(error).splitlines() if line.strip()]
    if len(lines) > max_lines:
        lines = [*lines[: max_lines - 1], "…"]
    return re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(lines))[:1500]


def plain_data(value: Any) -> Any:
    """Whatever code reports, as something that fits into JSON."""
    if hasattr(value, "to_dict") and type(value).__name__ == "DataFrame":
        value = value.to_dict("records")
    return json.loads(json.dumps(value, default=str))


def build_namespace(
    session: BrowserSession, emit_image: Callable[[bytes, str], None], limit: Callable[[], int],
    emit: Callable[..., None] = lambda **_: None,
) -> dict[str, Any]:  # fmt: skip
    """The names available in the REPL from the start."""
    bridge = session.bridge
    call = bridge.call

    def act(what: str, action: Callable[[Any], Any], element_id: int, settle: bool = True) -> None:
        async def run() -> None:
            handle = await session.element(element_id)
            await session.highlight(handle)
            try:
                await action(handle)
            except Exception as error:
                raise ToolError(f"Could not {what} [{element_id}]: {_brief(error)}") from None
            if settle:
                await session.settle()

        call(run)

    def goto(url: str, new_tab: bool = False) -> None:
        """Open a URL in the active tab, or in a new one."""
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", url) or re.match(r"^[^/]+:\d+(/|$)", url):
            local = re.match(r"^(localhost|127\.|\[::1\])", url)
            url = ("http://" if local else "https://") + url

        async def run() -> None:
            if new_tab:
                await session.new_tab()
            page = await session.page()
            for last_try in (False, False, True):
                try:
                    await page.goto(url, wait_until="domcontentloaded")
                    break
                except Exception as error:
                    message = str(error)
                    if "Download is starting" in message or "ERR_ABORTED" in message:
                        session.notes.append(
                            "The URL did not open as a page; it may be a download."
                        )
                        await asyncio.sleep(1.5)
                        return
                    if "ERR_BLOCKED_BY_CLIENT" in message:
                        raise ToolError(
                            f"{url} was not opened: Flow has stopped this. End the cell here, "
                            "and you are told why."
                        ) from None
                    if "interrupted by another navigation" in message:
                        if not re.search(r'to "(chrome-error|about):', message):
                            break  # the site redirects by script
                        if not last_try:  # the error page of an earlier attempt got in the way
                            await asyncio.sleep(0.3)
                            continue
                    raise ToolError(f"Could not open {url}: {_brief(error, 2)}") from None
            await session.settle()

        call(run)

    def search(query: str, new_tab: bool = False) -> None:
        """Open what the user's search engine finds, or another one if that wants a pause."""
        words = quote_plus(" ".join(str(query).split()))
        urls = [engine.replace("{searchTerms}", words) for engine in session.engines]
        sites = {url: site_of(urlsplit(url).hostname or "") for url in urls}
        free = [url for url in urls if session.pauses.get(sites[url], 0) < time.time()]
        patience, session.patience = session.patience, 0

        async def stopped() -> dict[str, Any] | None:
            wall = await session.wall(await session.page())
            return wall if wall and wall["whole"] else None

        try:
            for url in free:
                goto(url, new_tab)
                if not (wall := call(stopped)):
                    return
                session.pauses[sites[url]] = wall["until"] or time.time() + 900
                new_tab = False
        finally:
            session.patience = patience
        goto(urls[0], new_tab)  # none is free, so this waits, or the user is asked

    def click(element_id: int, double: bool = False, button: str = "left") -> None:
        """Click an element by its id."""
        count = 2 if double else 1
        act("click", lambda h: h.click(click_count=count, button=button), element_id)

    def fill(element_id: int, text: str, submit: bool = False) -> None:
        """Replace the content of a text field. submit=True presses Enter afterwards."""

        async def run(handle: Any) -> None:
            await handle.fill(str(text))
            if submit:
                await handle.press("Enter")

        act("fill", run, element_id, settle=submit)

    def fill_details(profile: str = "", **fields: Any) -> str:
        """Fill in what the user has saved about themselves, as in first_name=12, city=15.

        A field is an element id or a locator. Without any, those that the user was asked about.
        """
        if not fields:
            (profile, fields), session.details_wanted = session.details_wanted, ("", {})
        try:
            return Text(call(details.fill, session, emit, profile, unwrap(bridge, fields)))
        except details.NotFilled as error:
            raise ToolError(str(error)) from None

    def select(element_id: int, option: str | list[str]) -> None:
        """Choose option(s) of a select by visible label or by value."""

        async def run(handle: Any) -> None:
            try:
                await handle.select_option(label=option, timeout=1_500)
            except Exception:
                await handle.select_option(value=option, timeout=1_500)

        act("select in", run, element_id)

    def hover(element_id: int) -> None:
        """Move the mouse over an element."""
        act("hover", lambda h: h.hover(), element_id)

    def upload(element_id: int, *paths: str) -> None:
        """Put files into a file input."""
        for path in paths:
            if not Path(path).is_file():
                raise ToolError(f"There is no file {path!r}.")
        files = [str(Path(p).resolve()) for p in paths]
        act("upload to", lambda h: h.set_input_files(files), element_id)

    def press(keys: str) -> None:
        """Press a key or a chord, e.g. "Enter", "Escape", "Control+a"."""

        async def run() -> None:
            await (await session.page()).keyboard.press(keys)
            await session.settle()

        call(run)

    def type_text(text: str) -> None:
        """Type into whatever has the focus, key by key."""

        async def run() -> None:
            await (await session.page()).keyboard.type(str(text), delay=12)
            await session.settle()

        call(run)

    def click_at(x: float, y: float, double: bool = False) -> None:
        """Click a point of the viewport, for canvases and maps. Use with screenshot()."""

        async def run() -> None:
            page = await session.page()
            await page.mouse.click(x, y, click_count=2 if double else 1)
            await session.settle()

        call(run)

    def scroll(where: str | int = "down", pages: float = 0.8) -> None:
        """Scroll "down", "up", "top", "bottom", or to an element id."""

        async def run() -> None:
            page = await session.page()
            if isinstance(where, int):
                await (await session.element(where)).scroll_into_view_if_needed()
            elif where in ("top", "bottom"):
                await page.evaluate(
                    "(end) => scrollTo(0, end ? document.scrollingElement.scrollHeight : 0)",
                    where == "bottom",
                )
            elif where in ("down", "up"):
                # A wheel event scrolls whichever pane is under the middle of the viewport.
                width, height = await page.evaluate("() => [innerWidth, innerHeight]")
                await page.mouse.move(width / 2, height / 2)
                await page.mouse.wheel(0, height * pages * (1 if where == "down" else -1))
            else:
                raise ToolError('scroll() takes "down", "up", "top", "bottom" or an element id.')
            await asyncio.sleep(0.25)
            await session.settle()

        call(run)

    def back() -> None:
        """Go back in the tab's history."""

        async def run() -> None:
            await (await session.page()).go_back(wait_until="domcontentloaded")
            await session.settle()

        call(run)

    def observe(full: bool = False) -> Text:
        """The page state: visible text and elements with ids. full=True ignores the viewport."""
        return Text(call(session.observe, full, limit()))

    def read(query: str | None = None, start: int = 0) -> Text:
        """The page's text as markdown. With a query, only the passages that mention it."""
        text = call(session.read)
        size = max(2_000, int(limit() * 0.9))
        if query:
            words = [w for w in query.lower().split() if len(w) > 1] or [query.lower()]
            lines = text.splitlines()
            hits = [i for i, line in enumerate(lines) if query.lower() in line.lower()]
            hits = hits or [i for i, li in enumerate(lines) if all(w in li.lower() for w in words)]
            hits = hits or [i for i, li in enumerate(lines) if any(w in li.lower() for w in words)]
            if not hits:
                return Text(f"Nothing on the page mentions {query!r}.")
            keep = sorted({j for i in hits for j in range(max(0, i - 2), min(len(lines), i + 4))})
            text, previous = "", -1
            for j in keep:
                text += ("…\n" if j != previous + 1 else "") + lines[j] + "\n"
                previous = j
        part = text[start : start + size]
        end = start + len(part)
        if end < len(text):
            part += f"\n… {len(text) - end} more characters; continue with read(start={end})"
        return Text(part or "(no text)")

    def links() -> list[tuple[str, str]]:
        """All links on the page as (text, url)."""
        found = call(
            lambda: _evaluate(
                session,
                """() => [...document.querySelectorAll("a[href]")]
                  .map((a) => [(a.innerText || a.getAttribute("aria-label") || "").replace(/\\s+/g, " ").trim(), a.href])
                  .filter(([text, href]) => text && /^https?:/.test(href))""",  # noqa: E501
            )
        )
        return list(dict.fromkeys((text, href) for text, href in found))

    def cite(*words: str, url: str = "", text: str = "") -> Text:
        """Keep words from the open page as the source of a fact. Returns a mark such as [1].

        For a file or an API, give its address as `url` and what it says as `text`.
        """
        marks, missing = [], []
        for quote in words:
            quote = quotes.plain(str(quote))
            if len(quotes.essence(quote)) < 2 or len(quote) > quotes.LONGEST:
                raise ToolError(
                    "Give cite() a sentence or a few words, exactly as the page has it."
                )
            if text:
                if not url:
                    raise ToolError("Give the address, too: cite(words, url=…, text=…).")
                known = quotes.essence(quote) in quotes.essence(str(text))
                source = {"url": url, "title": "", "quote": quote, "picture": ""} if known else None
            else:
                source = call(quotes.find, session, quote)
            if source is None:
                missing.append(quote)
                continue
            key = (source["url"], source["quote"])
            if key not in session.marks:
                session.cited += 1
                session.marks[key] = session.cited
                emit(type="source", **source)
            marks.append(f"[{session.marks[key]}]")
        if missing:
            done = f"These are kept: {' '.join(marks)}. " if marks else ""
            raise ToolError(
                f"{done}This page does not say: {'; '.join(repr(m) for m in missing)}. Open the "
                "page that does, and use its words exactly as read() shows them."
            )
        return Text(" ".join(marks))

    def data(number: int | None = None) -> Any:
        """The JSON that the page has loaded: a list of it, or one as Python values."""

        async def found() -> list[traffic.Answer]:
            page = await session.page()
            return session.traffic.of(page) + await traffic.embedded(page)

        answers = call(found)
        if number is None:
            return Text(traffic.listing(answers, limit()))
        if not 0 <= number < len(answers):
            raise ToolError(f"There is no data({number}). Look at data() first.")
        return answers[number].value

    def screenshot(full_page: bool = False, path: str | None = None) -> None:
        """Show the page as an image (only useful if you can see images)."""

        async def run() -> bytes:
            page = await session.page()
            return await page.screenshot(full_page=full_page, type="jpeg", quality=75, scale="css")

        data = call(run)
        if path:
            Path(path).write_bytes(data)
        emit_image(data, "image/jpeg")

    def downloaded(timeout: float = 60) -> str:
        """Wait for the file that a click has started to download, and give its path."""
        end, before = time.monotonic() + timeout, None
        while time.monotonic() < end:
            new = session.new_downloads()
            if new and new == before:  # nothing is added to it any more
                return session.take_download()
            before = new
            time.sleep(0.25)
        raise ToolError("No download came. Did the click start one?")

    def display(value: Any) -> None:
        """Show a matplotlib figure, a PIL image, or anything else."""
        if hasattr(value, "savefig"):
            buffer = io.BytesIO()
            value.savefig(buffer, format="png", bbox_inches="tight", dpi=110)
            emit_image(buffer.getvalue(), "image/png")
        elif hasattr(value, "save") and hasattr(value, "convert"):
            buffer = io.BytesIO()
            value.convert("RGB").save(buffer, format="JPEG", quality=80)
            emit_image(buffer.getvalue(), "image/jpeg")
        else:
            print(value if isinstance(value, str) else repr(value))

    def report(value: Any, alert: str | None = None) -> None:
        """The result of a routine: a list of dicts, a text or a number.

        Flow compares it with the last one. `alert` is a message for the user right now.
        """
        emit(type="report", value=plain_data(value), alert=str(alert) if alert else "")

    def read_part(clues: dict[str, Any], last: Any = None) -> Any:
        """The part of a page that the user has clicked, for a routine that watches it."""
        return call(parts.read, session, clues, last)

    def check_site(
        url: str = "", pages: int = 12, notes: str = "", step: str = "", problem: str = ""
    ) -> dict[str, Any]:
        """Go through a website, and write a report with pictures about what is wrong.

        Call it again with only `notes` to add what you have seen yourself to the report, or with a
        `step` such as "Signing in" to add a picture of the open page, and the `problem` with it.
        """
        if step and not url:
            found = session.site_check = session.site_check or site_check.Check(
                call(session.page).url
            )
            picture = call(site_check.picture_of, session)
            found.steps.append(site_check.Step(step, problem, picture))
        elif url:
            session.site_check = call(
                site_check.check, session, url if "://" in url else f"https://{url}", pages
            )
        found = session.site_check
        if found is None:
            raise ToolError("Give the address of the website, or the name of a step.")
        found.notes = notes or found.notes
        file = site_check.write(found)
        print(f"The report is in the file “{file}”.")
        return {
            "report": file, "pages": len(found.pages), "problems": site_check.rows(found),
        }  # fmt: skip

    def amount(text: Any) -> float | None:
        """The number in a price or a size, such as "€1,299.00". None if there is not just one."""
        found = number(text)
        return found[0] if found else None

    def el(element_id: int) -> Proxy:
        """The Playwright ElementHandle behind an id."""
        return Proxy(bridge, call(session.element, element_id))

    def tabs() -> Text:
        """List the open tabs."""
        return Text(call(session.tabs))

    def switch_tab(index: int) -> None:
        """Make another tab the active one."""
        call(session.switch_tab, index)

    def close_tab(index: int | None = None) -> None:
        """Close a tab, by default the active one."""
        call(session.close_tab, index)

    def accept_dialogs(accept: bool = True) -> None:
        """Accept confirm() and prompt() dialogs for the rest of this cell."""
        session.accept_dialogs = accept

    def wait(seconds: float) -> None:
        """Wait, then let the page settle."""
        time.sleep(min(float(seconds), 60))
        call(session.settle)

    async def browser() -> Any:
        await session.context()
        return session._browser

    helpers = [
        goto, search, click, fill, fill_details, select, hover, upload, press, type_text, click_at,
        scroll, back, observe, read, cite, data, links, screenshot, downloaded, display, report,
        read_part, check_site, amount, el, tabs, switch_tab, close_tab,
        accept_dialogs, wait,
    ]  # fmt: skip
    return {
        **{helper.__name__: helper for helper in helpers},
        "page": LazyProxy(bridge, lambda: call(session.page)),
        "context": LazyProxy(bridge, lambda: call(session.context)),
        "browser": LazyProxy(bridge, lambda: call(browser)),
    }


async def _evaluate(session: BrowserSession, script: str) -> Any:
    return await (await session.page()).evaluate(script)


def encode_image(data: bytes) -> str:
    return base64.b64encode(data).decode()
