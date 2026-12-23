"""Searching the web through a service that is meant for programs, instead of a search page.

Search pages are made for people. A task that looks up ten things opens ten of them in a row, and
that is where most blocks come from. A service answers at once and does not mind. The key stays
here: neither the model nor the sandbox gets to see it.
"""

from __future__ import annotations

import asyncio
import html
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx2 as httpx
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .config import Settings
from .models.base import pause_in
from .personal import body_of
from .problems import Problem

KINDS = {"brave": "Brave Search", "searxng": "SearXNG"}
BRAVE = "https://api.search.brave.com/res/v1/web/search"
FEW, MANY = 8, 20
LONGEST_PAUSE_S = 20
TAG = re.compile(r"<[^>]+>")


class SearchError(Exception):
    pass


class Search:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.transport: httpx.AsyncBaseTransport | None = None  # for tests
        self._one = asyncio.Lock()  # small plans allow one question per second
        self._next = 0.0

    @property
    def on(self) -> bool:
        return self.settings.search.get("kind") in KINDS

    async def find(self, query: str, count: int = FEW) -> str:
        """What the service has found, for the model to read."""
        query = " ".join(query.split())[:400]
        if not query:
            raise SearchError("Say what to search for.")
        found = await self._ask(self.settings.search, query, min(max(1, count), MANY))
        if not found:
            return f"Nothing was found for: {query}"
        return "\n\n".join(
            "\n".join(filter(None, (f"{n}. {one['title']}", f"   {one['url']}", f"   {one['about']}")))
            for n, one in enumerate(found, 1)
        )  # fmt: skip

    async def _ask(self, using: dict[str, Any], query: str, count: int) -> list[dict[str, str]]:
        name = KINDS[using["kind"]]
        headers = {"Accept": "application/json"}
        if using["kind"] == "brave":
            url, params = BRAVE, {"q": query, "count": count}
            headers["X-Subscription-Token"] = using.get("api_key", "")
        else:
            url, params = f"{using['url']}/search", {"q": query, "format": "json"}
        async with httpx.AsyncClient(timeout=20, transport=self.transport) as http:
            for last in (False, False, True):
                try:
                    async with self._one:
                        await asyncio.sleep(max(0.0, self._next - time.monotonic()))
                        response = await http.get(url, params=params, headers=headers)
                        self._next = time.monotonic() + 1.05 * (using["kind"] == "brave")
                except httpx.HTTPError as error:
                    raise SearchError(f"{name} cannot be reached: {error}") from None
                pause = pause_in(response.headers) or 2
                if response.status_code != 429 or last or pause > LONGEST_PAUSE_S:
                    break
                await asyncio.sleep(pause)
        match response.status_code:
            case 200:
                pass
            case 401 | 422 if using["kind"] == "brave":
                raise SearchError("Brave Search did not accept the key.")
            case 403 if using["kind"] == "searxng":
                raise SearchError(
                    "SearXNG does not answer programs yet. Add json to search.formats in its "
                    "settings.yml, and start it again."
                )
            case 402 | 429:
                raise SearchError(f"The searches that {name} allows are used up for now.")
            case other:
                raise SearchError(f"{name} answered with an error (HTTP {other}).")
        try:
            data = response.json()
            rows = (
                (data.get("web") or {}).get("results") if "web" in data or "type" in data else None
            )
            rows = rows if rows is not None else data.get("results") or []
            return [
                {"title": _plain(row.get("title")), "url": str(row["url"]),
                 "about": _plain(row.get("description") or row.get("content"))[:400]}
                for row in rows[:count]
            ]  # fmt: skip
        except (ValueError, KeyError, AttributeError, TypeError):
            raise SearchError(f"{name} sent something that Flow does not understand.") from None

    # -- for the settings -----------------------------------------------------------------

    def routes(self, first: bool) -> list[Route]:
        """`first`: for the person who has set up Flow, and decides on it for all."""
        show = Route("/api/search", self.show, methods=["GET"])
        if not first:
            return [show]
        return [
            show,
            Route("/api/search", self.put, methods=["PUT"]),
            Route("/api/search", self.remove, methods=["DELETE"]),
        ]

    def public(self) -> dict[str, Any]:
        now = self.settings.search
        return {
            "kind": now.get("kind", ""), "url": now.get("url", ""),
            "has_key": bool(now.get("api_key")),
        }  # fmt: skip

    async def show(self, _: Request) -> JSONResponse:
        return JSONResponse(self.public())

    async def put(self, request: Request) -> JSONResponse:
        """Only kept if a first search works."""
        body = await body_of(request)
        kind, before = body.get("kind"), self.settings.search
        if kind not in KINDS:
            raise Problem("Choose a service from the list.")
        new: dict[str, Any] = {"kind": kind}
        if kind == "brave":
            same = before.get("kind") == kind
            new["api_key"] = str(body.get("api_key") or "").strip() or (
                before.get("api_key", "") if same else ""
            )
            if not new["api_key"]:
                raise Problem("Enter the key.")
        else:
            parts = urlsplit(str(body.get("url") or "").strip())
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise Problem("Enter an address like http://192.168.1.10:8080.")
            new["url"] = f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"
            new["url"] = new["url"].removesuffix("/search")
        try:
            await self._ask(new, "weather", 3)
        except SearchError as error:
            raise Problem(str(error)) from None
        self.settings.search = new
        self.settings.save()
        return JSONResponse(self.public())

    async def remove(self, _: Request) -> JSONResponse:
        self.settings.search = {}
        self.settings.save()
        return JSONResponse(self.public())


def _plain(text: Any) -> str:
    return " ".join(html.unescape(TAG.sub("", str(text or ""))).split())
