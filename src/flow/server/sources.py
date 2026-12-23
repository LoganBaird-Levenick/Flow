"""Where the facts in an answer come from: a quoted sentence, its page, and a picture of the spot.

The agent calls cite("words") in the REPL. The sandbox makes sure that the page really says so,
and takes the picture. The mark that comes back, such as [1], goes into the answer.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

MARK = re.compile(r"\[(\d{1,4})\](?!\()")


def spot(source: dict[str, Any]) -> str:
    """The address of the page, with the words to jump to. Chrome and Safari understand that."""
    words = source["quote"].split()
    if not source["url"].startswith("http") or "#" in source["url"] or not words:
        return source["url"]
    ends = [" ".join(words)] if len(words) <= 8 else [" ".join(words[:4]), " ".join(words[-4:])]
    text = ",".join(quote(end, safe="").replace("-", "%2D") for end in ends)
    return f"{source['url']}#:~:text={text}"


def used(text: str, sources: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Those that an answer refers to, in the order of their numbers."""
    marks = {int(n) for n in MARK.findall(text)}
    return [source for source in sources if source["n"] in marks]


def in_words(text: str, sources: Sequence[dict[str, Any]]) -> str:
    """An answer with its sources below it, for places that show only text."""
    shown = used(text, sources)
    if not shown:
        return text
    lines = [f"[{s['n']}] {s['title'] or s['url']}: “{s['quote']}” {s['url']}" for s in shown]
    return f"{text}\n\nSources:\n" + "\n".join(lines)


def renumber(text: str, numbers: dict[int, int]) -> str:
    """The marks of a helper, as the numbers they have in the whole task."""
    return MARK.sub(lambda m: f"[{numbers.get(int(m[1]), m[1])}]", text)
