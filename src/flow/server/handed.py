"""The page that the user is on in another browser, handed over by Flow's extension.

The key of the extension can put a page here and do nothing more: no task starts with it. The
user sees the task in Flow, filled in, and starts it there.
"""

from __future__ import annotations

import re
import secrets
import time
from typing import Any
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException

from .problems import Problem

KEPT_S = 3600
MOST = 20
LONGEST = 200_000


class Handed:
    def __init__(self) -> None:
        self.pages: dict[str, dict[str, Any]] = {}  # only in memory: they are used right away

    def put(self, page: dict[str, Any]) -> str:
        url = str(page.get("url") or "")
        if urlsplit(url).scheme not in ("http", "https") or len(url) > 4000:
            raise Problem("Flow can only work with a page on the web.")
        self._forget()
        id = secrets.token_urlsafe(9)
        self.pages[id] = {
            "url": url,
            "title": re.sub(r"\s+", " ", str(page.get("title") or "")).strip()[:300],
            "task": str(page.get("task") or "").strip()[:4000],
            "text": str(page.get("text") or "")[:LONGEST],
            "when": time.time(),
        }
        return id

    def get(self, id: str) -> dict[str, Any]:
        self._forget()
        if id not in self.pages:
            raise HTTPException(404, "This page is not here any more. Hand it over once more.")
        return self.pages[id]

    def _forget(self) -> None:
        fresh = [i for i, page in self.pages.items() if time.time() - page["when"] < KEPT_S]
        self.pages = {id: self.pages[id] for id in fresh[-MOST:]}
