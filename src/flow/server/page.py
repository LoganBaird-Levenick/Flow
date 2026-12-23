"""A result as one file that can be kept or sent: the answer, its sources, and their pictures.

What a model writes can be steered by the pages it has read. So nothing of it is taken as HTML,
nothing is loaded from anywhere, and links lead to web pages only.
"""

from __future__ import annotations

import base64
import re
import time
import unicodedata
from html import escape
from typing import Any
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

from .sessions import Session
from .sources import MARK, used

STYLE = """
:root { color-scheme: light dark; --ink: #1c1b19; --soft: #6b6862; --line: #e4e1da; --paper: #fff;
  --shade: #f6f5f1; --link: #1f5fbf; }
@media (prefers-color-scheme: dark) { :root { --ink: #ecebe7; --soft: #a3a099; --line: #3a3935;
  --paper: #1b1b19; --shade: #262522; --link: #8fb8ff; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink);
  font: 16px/1.6 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 46rem; margin: 0 auto; padding: 3rem 1.25rem 4rem; }
h1 { font-size: 1.75rem; line-height: 1.25; margin: 0 0 .35rem; }
h2 { font-size: 1.25rem; margin: 2.2rem 0 .6rem; } h3, h4 { margin: 1.6rem 0 .4rem; }
a { color: var(--link); overflow-wrap: anywhere; }
.when, small, figcaption { color: var(--soft); font-size: .875rem; }
details { margin: 1.25rem 0 2rem; padding: .6rem .9rem; background: var(--shade); border-radius: .5rem; }
summary { cursor: pointer; color: var(--soft); font-size: .875rem; }
details p { white-space: pre-wrap; margin: .5rem 0 .2rem; }
.scroll { overflow-x: auto; margin: 1rem 0; }
table { border-collapse: collapse; width: 100%; font-size: .9375rem; }
th, td { text-align: left; vertical-align: top; padding: .45rem .7rem; border-bottom: 1px solid var(--line); }
th { color: var(--soft); font-weight: 600; }
pre { overflow-x: auto; padding: .8rem; background: var(--shade); border-radius: .5rem; font-size: .85rem; }
blockquote { margin: 1rem 0; padding-left: 1rem; border-left: 3px solid var(--line); color: var(--soft); }
sup a { text-decoration: none; padding: 0 .1em; }
.sources { padding-left: 1.4rem; } .sources li { margin: 0 0 1.2rem; } .sources q { display: block; margin: .2rem 0 .5rem; }
.sources img { display: block; max-width: 100%; border: 1px solid var(--line); border-radius: .4rem; }
footer { margin-top: 3rem; padding-top: .8rem; border-top: 1px solid var(--line); }
@media print { :root { --ink: #000; --soft: #555; --line: #ccc; --paper: #fff; --shade: #f5f5f5; --link: #1f4f9f; }
  main { max-width: none; padding: 0; } body { font-size: 11pt; } details { display: none; }
  .scroll { overflow: visible; } tr, .sources li, pre { break-inside: avoid; } h2, h3, h4 { break-after: avoid; } }
@page { margin: 18mm 16mm; }
"""  # noqa: E501

reader = (
    MarkdownIt("commonmark", {"html": False}).enable(["table", "linkify"], True).disable("image")
)


def _is_web(url: str) -> bool:
    return urlsplit(url).scheme.lower() in ("http", "https", "mailto")


reader.validateLink = _is_web  # type: ignore[method-assign]


def in_html(text: str) -> str:
    html = reader.render(text)
    html = html.replace("<a ", '<a rel="noopener noreferrer" ')
    return html.replace("<table>", '<div class="scroll"><table>').replace(
        "</table>", "</table></div>"
    )


def page(session: Session) -> str:
    """The last answer of a task, as a whole page in one file."""
    answer = session.conclusion
    sources = used(answer, session.sources)
    known = {source["n"] for source in sources}

    def mark(found: re.Match[str]) -> str:
        n = int(found[1])
        return f'<sup><a href="#source-{n}">[{n}]</a></sup>' if n in known else found[0]

    body = MARK.sub(mark, in_html(answer))
    shown = "".join(_source(session, source) for source in sources)
    if shown:
        shown = f'<h2>Sources</h2><ol class="sources">{shown}</ol>'
    asked = session.user_messages[0] if session.user_messages else ""
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(session.finished or session.updated))
    title = escape(session.title or "Result")
    return (
        '<!doctype html>\n<html><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; '
        "style-src 'unsafe-inline'\">"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{title}</title><style>{STYLE}</style></head>\n<body><main>"
        f'<h1>{title}</h1><p class="when">{when}</p>'
        f"<details><summary>What was asked</summary><p>{escape(asked)}</p></details>\n"
        f"{body}\n{shown}"
        "<footer><small>Written by an AI agent with Flow. Check what matters before you rely on it."
        "</small></footer></main></body></html>\n"
    )


def _source(session: Session, source: dict[str, Any]) -> str:
    host = urlsplit(source["url"]).hostname or source["url"]
    name = escape(source["title"] or host)
    if _is_web(source["url"]):
        link = escape(source.get("link") or source["url"], quote=True)
        name = f'<a rel="noopener noreferrer" href="{link}">{name}</a>'
    picture = ""
    if source.get("image"):
        data = session.image(source["image"])
        if data:
            code = base64.b64encode(data).decode()
            picture = f'<img alt="The place on the page" src="data:image/jpeg;base64,{code}">'
    return (
        f'<li id="source-{source["n"]}" value="{source["n"]}">{name} <small>{escape(host)}</small>'
        f"<q>{escape(source['quote'])}</q>{picture}</li>"
    )


def file_name(session: Session, ending: str) -> str:
    """The title, in letters that every system takes in a file name."""
    plain = unicodedata.normalize("NFKD", session.title).encode("ascii", "ignore").decode()
    words = re.sub(r"[^A-Za-z0-9]+", "-", plain).strip("-")[:60].strip("-")
    return f"{words or 'result'}.{ending}"
