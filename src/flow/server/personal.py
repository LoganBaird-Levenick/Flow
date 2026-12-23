"""What users bring along: their logins, their browser's settings, and exports of other browsers."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import importer
from .fleet import MAIN
from .handed import Handed
from .importer import ImportProblem

if TYPE_CHECKING:
    from .app import Server


async def body_of(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


class Personal:
    def __init__(self, server: Server) -> None:
        self.server = server
        self.handed = Handed()

    def routes(self) -> list[Route]:
        post, put, delete = ["POST"], ["PUT"], ["DELETE"]
        return [
            Route("/api/logins", self.list_logins),
            Route("/api/logins", self.put_login, methods=post),
            Route("/api/logins", self.clear_logins, methods=delete),
            Route("/api/logins/{id}", self.delete_login, methods=delete),
            Route("/api/passkeys", self.get_passkeys),
            Route("/api/passkeys", self.use_passkeys, methods=put),
            Route("/api/passkeys", self.put_passkeys_away, methods=delete),
            Route("/api/mailbox", self.get_mailbox),
            Route("/api/mailbox", self.put_mailbox, methods=put),
            Route("/api/mailbox", self.delete_mailbox, methods=delete),
            Route("/api/manager", self.get_manager),
            Route("/api/manager", self.put_manager, methods=put),
            Route("/api/manager", self.delete_manager, methods=delete),
            Route("/api/browser/settings", self.get_settings),
            Route("/api/browser/settings", self.put_settings, methods=put),
            Route("/api/browser/passes", self.forget_passes, methods=delete),
            Route("/api/browser/sites", self.list_sites),
            Route("/api/browser/sites/{site}", self.forget_site, methods=delete),
            Route("/api/import", self.import_bundle, methods=post),
            Route("/api/import/file", self.import_file, methods=post),
            Route("/api/handed/{id}", self.get_handed),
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

    # -- passkeys, in the user's own window -----------------------------------------------

    def _passkeys(self, state: dict[str, Any]) -> JSONResponse:
        """Keep what is new. The page only learns the names."""
        vault = self.server.vault
        known = {passkey["credentialId"] for passkey in vault.passkeys()}
        new = [
            vault.keep_passkey(passkey).public()
            for passkey in state["changed"] if passkey["credentialId"] not in known
        ]  # fmt: skip
        for passkey in state["changed"]:
            if passkey["credentialId"] in known:
                vault.keep_passkey(passkey)
        return JSONResponse({"on": state["on"], "new": new, "saved": len(vault.passkeys())})

    async def get_passkeys(self, _: Request) -> JSONResponse:
        return self._passkeys(await self.server.sandbox.changed_passkeys())

    async def use_passkeys(self, _: Request) -> JSONResponse:
        self._not_while_in_use()
        return self._passkeys(await self.server.sandbox.passkeys(self.server.vault.passkeys()))

    async def put_passkeys_away(self, _: Request) -> JSONResponse:
        return self._passkeys(await self.server.sandbox.passkeys(None))

    # -- help with signing in -------------------------------------------------------------

    async def get_mailbox(self, _: Request) -> JSONResponse:
        return JSONResponse(self.server.mailbox.public())

    async def put_mailbox(self, request: Request) -> JSONResponse:
        await self.server.mailbox.put(await body_of(request))
        return JSONResponse(self.server.mailbox.public())

    async def delete_mailbox(self, _: Request) -> Response:
        self.server.mailbox.remove()
        return Response(status_code=204)

    async def get_manager(self, _: Request) -> JSONResponse:
        return JSONResponse(self.server.manager.public())

    async def put_manager(self, request: Request) -> JSONResponse:
        await self.server.manager.put(await body_of(request))
        return JSONResponse(self.server.manager.public())

    async def delete_manager(self, _: Request) -> Response:
        await self.server.manager.remove()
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

    async def forget_passes(self, _: Request) -> Response:
        await self.server.sandbox.forget_passes()
        return Response(status_code=204)

    async def list_sites(self, _: Request) -> JSONResponse:
        fresh = self.server.settings.fresh
        sites = await self.server.sandbox.sites()
        return JSONResponse([{**site, "fresh": fresh.get(site["site"], 0)} for site in sites])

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
        if isinstance(body.get("page"), dict):
            return JSONResponse({"page": self.handed.put(body["page"])})
        cookies = importer.cookies(body["cookies"]) if body.get("cookies") else []
        result = await self._bring_in(cookies, body.get("bookmarks"), body.get("settings"))
        if isinstance(body.get("kept"), list):
            self._note_fresh(body["kept"], body.get("renewed") or [])
        return JSONResponse(result)

    def _note_fresh(self, kept: list[Any], renewed: list[Any]) -> None:
        """The extension sends these again when they change. Remembered to be shown."""
        settings, now = self.server.settings, time.time()
        settings.fresh = {
            str(site): now if site in renewed else settings.fresh.get(str(site), now)
            for site in kept[:500]
        }
        settings.save()

    async def get_handed(self, request: Request) -> JSONResponse:
        return JSONResponse(self.handed.get(request.path_params["id"]))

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
        if cookies or bookmarks or settings:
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
                result["settings"] = sorted(name for name in settings if name in saved)
        if cookies:
            result["cookies"] = await sandbox.add_cookies(cookies)
        return result
