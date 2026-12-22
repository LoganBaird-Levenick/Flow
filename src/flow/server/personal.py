"""What users bring along: their logins, their browser's settings, and exports of other browsers."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import importer
from .fleet import MAIN
from .importer import ImportProblem
from .vault import host_of

if TYPE_CHECKING:
    from .app import Server

MAX_SITES = 50


async def body_of(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def clean_sites(value: Any) -> list[str]:
    """Host names, from whatever people type: addresses, several in a line."""
    items = re.split(r"[\s,;]+", value) if isinstance(value, str) else value or []
    if not isinstance(items, list):
        raise HTTPException(400, "The sites have to be a list.")
    sites = []
    for item in items:
        if not str(item).strip():
            continue
        host = host_of(str(item))
        if not host or ("." not in host and host != "localhost"):
            raise HTTPException(400, f"“{item}” is not the address of a site.")
        sites.append(host)
    if len(sites) > MAX_SITES:
        raise HTTPException(400, f"Choose at most {MAX_SITES} sites.")
    return list(dict.fromkeys(sites))


class Personal:
    def __init__(self, server: Server) -> None:
        self.server = server

    def routes(self) -> list[Route]:
        post, put, delete = ["POST"], ["PUT"], ["DELETE"]
        return [
            Route("/api/logins", self.list_logins),
            Route("/api/logins", self.put_login, methods=post),
            Route("/api/logins", self.clear_logins, methods=delete),
            Route("/api/logins/{id}", self.delete_login, methods=delete),
            Route("/api/browser/settings", self.get_settings),
            Route("/api/browser/settings", self.put_settings, methods=put),
            Route("/api/browser/sites", self.list_sites),
            Route("/api/browser/sites/{site}", self.forget_site, methods=delete),
            Route("/api/import", self.import_bundle, methods=post),
            Route("/api/import/file", self.import_file, methods=post),
        ]

    # -- logins ---------------------------------------------------------------------------

    async def list_logins(self, _: Request) -> JSONResponse:
        return JSONResponse(self.server.vault.public())

    async def put_login(self, request: Request) -> JSONResponse:
        entry = self.server.vault.put(await body_of(request))
        return JSONResponse(entry.public(), 201)

    async def delete_login(self, request: Request) -> Response:
        self.server.vault.remove(request.path_params["id"])
        return Response(status_code=204)

    async def clear_logins(self, _: Request) -> Response:
        self.server.vault.clear()
        return Response(status_code=204)

    # -- the browser ----------------------------------------------------------------------

    def _not_while_in_use(self) -> None:
        """Some changes restart the browser, or take its logins away."""
        user = self.server.fleet.leases[MAIN].user
        if user is not None:
            title = (user.lead or user).title
            raise HTTPException(409, f"“{title}” is using your browser. Try again when it is done.")

    async def get_settings(self, _: Request) -> JSONResponse:
        return JSONResponse(await self.server.sandbox.settings())

    async def put_settings(self, request: Request) -> JSONResponse:
        self._not_while_in_use()
        body = await body_of(request)
        body.pop("bookmarks", None)
        return JSONResponse(await self.server.sandbox.change_settings(body))

    async def list_sites(self, _: Request) -> JSONResponse:
        return JSONResponse(await self.server.sandbox.sites())

    async def forget_site(self, request: Request) -> Response:
        self._not_while_in_use()
        await self.server.sandbox.forget_site(request.path_params["site"])
        return Response(status_code=204)

    # -- imports --------------------------------------------------------------------------

    async def import_bundle(self, request: Request) -> JSONResponse:
        """What Flow's extension collects in another browser."""
        body = await body_of(request)
        if not body:  # the extension wants to know whether its token is right
            return JSONResponse({})
        cookies = importer.cookies(body["cookies"]) if body.get("cookies") else []
        return JSONResponse(
            await self._bring_in(cookies, body.get("bookmarks"), body.get("settings"))
        )

    async def import_file(self, request: Request) -> JSONResponse:
        """A file that some program has exported. Its content says what it is."""
        text = str((await body_of(request)).get("text") or "").lstrip("\ufeff")
        if not text.strip():
            raise ImportProblem("This file is empty.")
        start = text.lstrip()[:2000]
        if start.startswith("<"):
            return JSONResponse(await self._bring_in([], importer.bookmarks(text), None))
        if start.startswith(("{", "[")) or re.search(r"^[^\t\n]+\t(TRUE|FALSE)\t", text, re.M):
            return JSONResponse(await self._bring_in(importer.cookies(text), None, None))
        return JSONResponse({"passwords": self.server.vault.add_many(importer.passwords(text))})

    async def _bring_in(self, cookies: Any, bookmarks: Any, settings: Any) -> dict[str, Any]:
        self._not_while_in_use()
        result: dict[str, Any] = {}
        sandbox = self.server.sandbox
        values = settings if isinstance(settings, dict) else {}
        if isinstance(bookmarks, dict):
            values = {**values, "bookmarks": bookmarks}
        if values:
            saved = await sandbox.change_settings(values)
            if isinstance(bookmarks, dict):
                result["bookmarks"] = {"added": saved["bookmarks_added"]}
            if isinstance(settings, dict):
                result["settings"] = sorted(settings)
        if cookies:
            result["cookies"] = await sandbox.add_cookies(cookies)
            hosts = {cookie["domain"].lstrip(".") for cookie in cookies}
            result["cookies"]["sites"] = len(hosts)
        return result
