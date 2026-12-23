"""check_site(): goes through a website like a visitor, and writes a report with pictures.

It looks at what a page does in a real browser, on a large screen and on a phone. Whether the
texts are right and the pages look good is for the agent to judge, who can add to the report.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import re
import time
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urldefrag, urlsplit

from .settings import site_of

if TYPE_CHECKING:
    from .tools import BrowserSession

SITE_JS = (Path(__file__).parent / "site.js").read_text()
PHONE = {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True}
MOST_PAGES = 60
MOST_LINKS = 80
MOST_OWN_LINKS = 20  # to the site itself, which would take this for an attack otherwise
AT_ONCE = 4
SLOW_S, HEAVY_BYTES = 4, 5_000_000
# What is broken for sure. Others, such as 403 or 429, often only mean: no robots here.
BROKEN = (404, 410, 500, 502, 503, 504)
FILES = re.compile(
    r"\.(pdf|zip|docx?|xlsx?|pptx?|jpe?g|png|gif|svg|webp|mp[34]|ics|csv|xml)$", re.I
)
LEAVES = re.compile(r"log-?out|sign-?out|abmelden|delete|remove|unsubscribe|add-to-cart", re.I)
WEIGHTS = {"serious": "Broken or in the way", "minor": "Could be better"}


@dataclass
class Page:
    url: str
    problems: list[tuple[str, str, str]] = field(default_factory=list)  # weight, kind, text
    title: str = ""
    seconds: float = 0
    pictures: list[tuple[str, bytes]] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def path(self) -> str:
        parts = urlsplit(self.url)
        return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


@dataclass
class Step:
    """Something that a visitor does, such as signing in, and how it went."""

    name: str
    problem: str
    picture: bytes


@dataclass
class Check:
    start: str
    steps: list[Step] = field(default_factory=list)
    pages: list[Page] = field(default_factory=list)
    links: dict[str, str] = field(default_factory=dict)  # address -> what is wrong with it
    unknown: int = 0  # links that did not let themselves be checked
    left_out: int = 0  # pages that were found but not opened
    notes: str = ""


def _same_site(url: str, start: str) -> bool:
    ours, theirs = (urlsplit(u).netloc.lower().removeprefix("www.") for u in (start, url))
    return ours == theirs


def _short(url: str, start: str) -> str:
    parts = urlsplit(url)
    text = (parts.path or "/") if _same_site(url, start) else url
    return text if len(text) <= 90 else text[:89] + "…"


async def picture_of(session: BrowserSession) -> bytes:
    page = await session.page()
    return await page.screenshot(type="jpeg", quality=60, scale="css")


async def check(session: BrowserSession, url: str, most: int) -> Check:
    context = (await session.page()).context
    result = Check(url)
    queue, known = [url], {_key(url)}
    links: dict[str, str] = {}  # address -> the page that it was first seen on
    page = await context.new_page()
    try:
        while queue and len(result.pages) < min(most, MOST_PAGES):
            seen = await _look_at(page, queue.pop(0), url)
            if not result.pages and seen.facts:  # it may have led to another address
                result.start = url = page.url
                known.add(_key(page.url))
            result.pages.append(seen)
            for address, _ in seen.facts.get("links", []):
                address = urldefrag(address)[0]
                if _key(address) in known:
                    continue
                own = _same_site(address, url)
                if own and not FILES.search(urlsplit(address).path) and not LEAVES.search(address):
                    known.add(_key(address))
                    queue.append(address)
                links.setdefault(address, seen.path)
    finally:
        await page.close()
    result.left_out = len(queue)
    opened = {_key(p.url) for p in result.pages}
    rest = [a for a in links if _key(a) not in opened]
    home = site_of(urlsplit(result.start).hostname or "")
    own = [a for a in rest if site_of(urlsplit(a).hostname or "") == home][:MOST_OWN_LINKS]
    rest = own + [a for a in rest if a not in own and site_of(urlsplit(a).hostname or "") != home]
    rest = rest[:MOST_LINKS]
    await _try_links(context, rest, result)
    _compare(result, links)
    return result


def _key(url: str) -> str:
    return urldefrag(url)[0].rstrip("/").replace("://www.", "://").lower()


async def _look_at(page: Any, url: str, start: str) -> Page:
    seen = Page(url)
    add = lambda weight, kind, text: seen.problems.append((weight, kind, text))  # noqa: E731
    errors: list[str] = []
    failed: list[str] = []
    left_out: set[str] = set()  # by Flow's own browser, so that is no fault of the site

    def on_failure(request: Any) -> None:
        if "BLOCKED_BY_CLIENT" in (request.failure or ""):
            left_out.add(request.url)

    def on_error(event: dict[str, Any]) -> None:
        details = event["exceptionDetails"]
        text = details.get("exception", {}).get("description") or details.get("text", "")
        errors.append((text.splitlines() or ["Error"])[0][:200])

    def on_response(answer: Any) -> None:
        if answer.status >= 400 and answer.url != page.url and answer.frame == page.main_frame:
            failed.append(f"{answer.status} for {_short(answer.url, start)}")

    console = await page.context.new_cdp_session(page)
    console.on("Runtime.exceptionThrown", on_error)
    await console.send("Runtime.enable")
    page.on("response", on_response)
    page.on("requestfailed", on_failure)
    began = time.monotonic()
    try:
        answer = await page.goto(url, wait_until="load", timeout=30_000)
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("networkidle", timeout=4_000)
        if answer and answer.status >= 400:
            add("serious", "Broken page", f"This page answers with error {answer.status}")
            return seen
        facts = seen.facts = await page.evaluate(SITE_JS, False)
        seen.title, seen.seconds = facts["title"], round(facts["whole"] / 1000, 1)
        with contextlib.suppress(Exception):
            picture = await page.screenshot(type="jpeg", quality=60, scale="css")
            seen.pictures.append(("On a large screen", picture))
        phone = await _as_phone(page, seen)
    except Exception as error:
        text = str(error).splitlines()[0]
        after = round(time.monotonic() - began)
        add("serious", "Broken page", f"This page did not open within {after} s: {text[:150]}")
        return seen
    finally:
        with contextlib.suppress(Exception):
            await console.detach()
        page.remove_listener("response", on_response)
        page.remove_listener("requestfailed", on_failure)

    for text in dict.fromkeys(errors):
        add("serious", "Error in a script", text)
    for text in list(dict.fromkeys(failed))[:10]:
        add("serious", "Missing file", f"Something that this page needs did not come: {text}")
    for address in [url for url in facts["broken"] if url not in left_out][:10]:
        add("serious", "Broken picture", f"A picture does not show: {_short(address, start)}")
    if phone.get("wide"):
        cause = f", because of {phone['cause']}" if phone["cause"] else ""
        text = f"On a phone the page is {phone['wide']} pixels too wide{cause}"
        add("serious", "Too wide for a phone", text)
    if facts["open"]:
        text = f"The page is encrypted, but this is not: {_short(facts['open'][0], start)}"
        add("serious", "Not encrypted", text)
    if seen.seconds > SLOW_S:
        add("serious", "Slow", f"It took {seen.seconds} s until the page was complete")
    if facts["weight"] > HEAVY_BYTES:
        text = f"The page loads {facts['weight'] / 1e6:.0f} MB"
        if facts["heavy"]:
            address, size = max(facts["heavy"], key=lambda one: one[1])
            text += f", {size / 1e6:.1f} MB of it for {_short(address, start)}"
        add("minor", "Large", text)
    if not facts["viewport"]:
        add("minor", "Not made for phones", "There is no viewport tag, so phones show it tiny")
    if phone.get("tiny"):
        add("minor", "Small text", f"On a phone, much of the text is very small: “{phone['tiny']}”")
    if not facts["title"]:
        add("minor", "No title", "The page has no title for tabs and search results")
    if not facts["description"]:
        add("minor", "No description", "There is no description for search results")
    if not facts["headings"]:
        add("minor", "No main heading", "There is no first-level heading (h1)")
    if not facts["lang"]:
        add("minor", "No language", "The page does not say which language it is in")
    if n := len(facts["unnamed"]):
        text = f"{n} without a description for people who cannot see them, such as "
        add("minor", "Pictures", text + _short(facts["unnamed"][0], start))
    if n := len(facts["fields"]):
        add("minor", "Fields", f"{n} without a label, such as {facts['fields'][0]}")
    if n := len(facts["buttons"]):
        add("minor", "Buttons and links", f"{n} without a name, such as {facts['buttons'][0]}")
    if facts["anchors"]:
        add("minor", "Links in the page", f"{facts['anchors'][0]} leads nowhere")
    return seen


async def _as_phone(page: Any, seen: Page) -> dict[str, Any]:
    chrome = await page.context.new_cdp_session(page)
    try:
        await chrome.send("Emulation.setDeviceMetricsOverride", PHONE)
        await asyncio.sleep(0.5)
        found = await page.evaluate(SITE_JS, True)
        shot = await chrome.send("Page.captureScreenshot", {"format": "jpeg", "quality": 60})
        seen.pictures.append(("On a phone", base64.b64decode(shot["data"])))
        return found
    except Exception:
        return {}
    finally:
        with contextlib.suppress(Exception):
            await chrome.send("Emulation.clearDeviceMetricsOverride")
            await chrome.detach()


async def _try_links(context: Any, links: list[str], result: Check) -> None:
    """Open them in the browser, only until they answer."""
    waiting = list(links)

    async def work() -> None:
        page = await context.new_page()
        try:
            while waiting:
                url = waiting.pop(0)
                try:
                    answer = await page.goto(url, wait_until="commit", timeout=30_000)
                    if answer and answer.status in BROKEN:
                        result.links[url] = f"error {answer.status}"
                    elif answer and answer.status >= 400:
                        result.unknown += 1
                except Exception as error:
                    text = str(error)
                    if "ERR_NAME_NOT_RESOLVED" in text or "ERR_CONNECTION_REFUSED" in text:
                        result.links[url] = "there is no such server"
                    elif "ERR_CERT" in text:
                        result.links[url] = "its certificate is not valid"
                    elif "Download is starting" not in text:
                        result.unknown += 1
        finally:
            await page.close()

    await asyncio.gather(*(work() for _ in range(min(AT_ONCE, len(waiting)))))


def _compare(result: Check, links: dict[str, str]) -> None:
    """What only shows when all pages are known."""
    by_path = {page.path: page for page in result.pages}
    for url, trouble in result.links.items():
        if page := by_path.get(links[url]):
            text = f"The link to {_short(url, result.start)} is broken: {trouble}"
            page.problems.append(("serious", "Broken link", text))
    broken = {_key(p.url): p for p in result.pages if not p.facts and p is not result.pages[0]}
    for page in result.pages:
        for address, words in page.facts.get("links", []):
            if broken.pop(_key(address), None):
                text = (
                    f"The link “{words}” leads to {_short(address, result.start)}, which is broken"
                )
                page.problems.append(("serious", "Broken link", text))
    titles: dict[str, Page] = {}
    for page in result.pages:
        if page.title and (first := titles.setdefault(page.title, page)) is not page:
            text = f"It has the same title as {first.path}: “{page.title[:80]}”"
            page.problems.append(("minor", "Same title", text))


# -- the report -------------------------------------------------------------------------------


def rows(result: Check) -> list[dict[str, str]]:
    """One line for each problem. The same sentence each time, so that routines can compare."""
    found = [
        {"title": f"{text} ({page.path})", "kind": kind, "weight": weight, "page": page.url}
        for page in result.pages for weight, kind, text in page.problems
        if kind != "Slow"  # how slow it is differs each time
    ]  # fmt: skip
    found += [
        {"title": f"{step.name}: {step.problem}", "kind": "Step", "weight": "serious", "page": ""}
        for step in result.steps
        if step.problem
    ]
    slow = [p for p in result.pages if any(kind == "Slow" for _, kind, _ in p.problems)]
    found += [
        {"title": f"Slow: {p.path}", "kind": "Slow", "weight": "serious", "page": p.url}
        for p in slow
    ]
    return sorted(found, key=lambda row: row["weight"] != "serious")


CSS = """
:root{color-scheme:light dark;--line:light-dark(#dfe6e4,#26312f);
--muted:light-dark(#566965,#95a7a3)}
body{max-width:980px;margin:0 auto;padding:32px 20px 80px;font:15px/1.55 system-ui,sans-serif;
background:light-dark(#fff,#101716);color:light-dark(#0e1c1a,#e8efed)}
h1{font-size:28px;margin:0 0 4px}h2{font-size:19px;margin:44px 0 4px;overflow-wrap:anywhere}
p{margin:6px 0}small,.muted{color:var(--muted)}ul{padding-left:20px;margin:10px 0}li{margin:5px 0;
overflow-wrap:anywhere}.serious::marker{content:"● ";color:#c0392b}.minor::marker{content:"○ ";
color:#b7791f}section{border-top:1px solid var(--line)}.pictures{display:flex;gap:14px;
align-items:flex-start;margin:14px 0}figure{margin:0;min-width:0}img{display:block;max-width:100%;
max-height:420px;border:1px solid var(--line);border-radius:8px}figcaption{font-size:13px;
color:var(--muted);margin-top:4px}.notes{border:1px solid var(--line);border-radius:12px;
padding:4px 18px;margin:20px 0}@media print{section{break-inside:avoid}}
"""


def as_html(result: Check) -> str:
    counts = {w: sum(p[0] == w for page in result.pages for p in page.problems) for w in WEIGHTS}
    counts["serious"] += sum(bool(step.problem) for step in result.steps)
    host = urlsplit(result.start).netloc
    parts = [
        f"<h1>Website check of {escape(host)}</h1>",
        f"<p class=muted>{time.strftime('%d %B %Y, %H:%M')}. "
        + (
            f"{len(result.pages)} pages in a real browser, on a large screen and on a phone."
            if result.pages
            else "In a real browser."
        )
        + (f" {result.left_out} more pages were found and not opened." if result.left_out else "")
        + (f" {result.unknown} links could not be checked." if result.unknown else "")
        + "</p>",
        f"<p><strong>{counts['serious']}</strong> broken or in the way, "
        f"<strong>{counts['minor']}</strong> could be better.</p>",
    ]
    if result.notes:
        lines = [escape(line.lstrip("-* ")) for line in result.notes.splitlines() if line.strip()]
        parts.append(f"<div class=notes>{''.join(f'<p>{line}</p>' for line in lines)}</div>")
    for step in result.steps:
        kind, text = ("serious", step.problem) if step.problem else ("", "It works.")
        parts.append(
            f"<section><h2>{escape(step.name)}</h2><ul><li class='{kind}'>{escape(text)}</li></ul>"
            f"<div class=pictures>{_figure(step.name, '', step.picture)}</div></section>"
        )
    for page in result.pages:
        parts.append(
            f"<section><h2>{escape(page.title or page.path)}</h2>"
            f"<p><a href='{escape(page.url, True)}'>{escape(page.url)}</a> "
            + (f"<small>{page.seconds} s</small>" if page.seconds else "")
            + "</p>"
        )
        problems = sorted(page.problems, key=lambda one: one[0] != "serious")
        parts.append(
            "<ul>" + "".join(
                f"<li class={weight}><strong>{escape(kind)}.</strong> {escape(text)}</li>"
                for weight, kind, text in problems
            ) + "</ul>" if problems else "<p class=muted>Nothing found.</p>"
        )  # fmt: skip
        figures = "".join(_figure(page.path, name, data) for name, data in page.pictures)
        parts.append(f"<div class=pictures>{figures}</div></section>")
    return (
        "<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport "
        f"content='width=device-width'><title>Website check of {escape(host)}</title>"
        f"<style>{CSS}</style>{''.join(parts)}</html>"
    )


def _figure(what: str, name: str, data: bytes) -> str:
    alt = escape(f"{what}, {name.lower()}" if name else what, True)
    caption = f"<figcaption>{name}</figcaption>" if name else ""
    source = f"data:image/jpeg;base64,{base64.b64encode(data).decode()}"
    return f"<figure><img alt='{alt}' src='{source}'>{caption}</figure>"


def write(result: Check) -> str:
    host = re.sub(r"[^\w.-]", "-", urlsplit(result.start).netloc)
    name = f"Website check of {host}.html"
    Path(name).write_text(as_html(result), encoding="utf-8")
    return name
