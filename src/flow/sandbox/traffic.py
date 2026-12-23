"""data(): the plain data that pages load in the background to fill themselves.

A table or a list on a page often arrives as JSON. Taking it from there is faster and more exact
than reading it off the page, and it has rows that are not on the screen yet.
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any

MAX_ANSWERS = 60
MAX_BYTES = 3_000_000  # of one answer
MAX_ALL = 40_000_000
EMBEDDED_JS = """() => [...document.querySelectorAll(
    'script[type="application/json"], script[type="application/ld+json"]')]
  .filter((s) => s.textContent.length > 100 && s.textContent.length < 5e6).slice(0, 20)
  .map((s) => [s.id || s.type, s.textContent])"""


@dataclass(eq=False)
class Answer:
    page: Any
    method: str
    url: str
    size: int
    value: Any
    sent: str = ""


@dataclass
class Traffic:
    answers: deque[Answer] = field(default_factory=deque)
    fresh: list[Answer] = field(default_factory=list)  # that the model has not been told about

    def watch(self, context: Any) -> None:
        context.on("response", self._on_response)

    async def _on_response(self, response: Any) -> None:
        request = response.request
        if request.resource_type not in ("xhr", "fetch") or not 200 <= response.status < 300:
            return
        headers = response.headers
        length = headers.get("content-length", "0")
        if "json" not in headers.get("content-type", "") or int(length or 0) > MAX_BYTES:
            return
        try:
            page = request.frame.page
            body = await asyncio.wait_for(response.body(), 20)
            if not 2 < len(body) <= MAX_BYTES:
                return
            value = json.loads(body)
        except Exception:  # the page has moved on, or it is not JSON after all
            return
        answer = Answer(
            page, request.method, response.url, len(body), value, (request.post_data or "")[:300]
        )
        self.answers.append(answer)
        self.fresh = [*self.fresh[-9:], answer]
        while len(self.answers) > MAX_ANSWERS or sum(a.size for a in self.answers) > MAX_ALL:
            self.answers.popleft()

    def of(self, page: Any) -> list[Answer]:
        return [answer for answer in self.answers if answer.page is page]

    def news(self, page: Any) -> str:
        """One line for the page state, when a page has loaded rows of something."""
        found = [(rows(a.value), a) for a in self.fresh if a.page is page]
        self.fresh.clear()
        most, answer = max(found, key=lambda item: item[0], default=(0, None))
        if answer is None or most < 5:
            return ""
        return f"Data behind this page: JSON with {most} rows from {short(answer.url)}. See data()."


def rows(value: Any, depth: int = 0) -> int:
    """How many records the longest list in there has."""
    if isinstance(value, list):
        own = len(value) if value and isinstance(value[0], dict | list) else 0
        return max([own, *(rows(v, depth + 1) for v in value[:3])]) if depth < 6 else own
    if isinstance(value, dict) and depth < 6:
        return max([0, *(rows(v, depth + 1) for v in value.values())])
    return 0


def short(url: str, limit: int = 110) -> str:
    return url if len(url) <= limit else url[: limit - 1] + "…"


def shape(value: Any, depth: int = 0) -> str:
    """What data looks like, in one line."""
    if isinstance(value, dict):
        if depth >= 3:
            return "{…}"
        parts = [f"{k}: {shape(v, depth + 1)}" for k, v in list(value.items())[:14]]
        return "{" + ", ".join(parts + ["…"] * (len(value) > 14)) + "}"
    if isinstance(value, list):
        return f"[{len(value)} × {shape(value[0], depth + 1)}]" if value else "[]"
    if isinstance(value, str):
        return json.dumps(value if len(value) <= 24 else value[:23] + "…", ensure_ascii=False)
    return json.dumps(value)


async def embedded(page: Any) -> list[Answer]:
    """Data that came with the page itself."""
    found = []
    try:
        for name, text in await asyncio.wait_for(page.evaluate(EMBEDDED_JS), 10):
            try:
                value = json.loads(text)
            except ValueError:
                continue
            found.append(Answer(page, "in the page", name, len(text), value))
    except Exception:  # noqa: S110 - in the middle of a navigation
        pass
    return found


def listing(answers: list[Answer], limit: int) -> str:
    if not answers:
        return (
            "This page has loaded no JSON since you opened it. If it was open before, load it "
            "again with page.reload(). Otherwise use read()."
        )
    each = max(200, min(700, limit // len(answers)))
    lines = []
    for number, answer in enumerate(answers):
        sent = f" sent {short(answer.sent, 120)}" if answer.sent else ""
        about = shape(answer.value)
        about = about if len(about) <= each else about[: each - 1] + "…"
        where = f"{answer.method} {short(answer.url)}{sent}"
        lines.append(f"{number}: {where} ({answer.size:,} bytes)\n   {about}")
    lines.append(
        "data(n) returns one of them as Python values. For more pages of it, change the address "
        'and fetch it in the page: page.evaluate("u => fetch(u).then(r => r.json())", url)'
    )
    return "\n".join(lines)
