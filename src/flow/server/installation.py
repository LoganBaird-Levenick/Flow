"""What keeps an installation going: backups, clean-up, and new models to run on this computer."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .backup import Backup
from .downloads import Downloads
from .personal import body_of
from .problems import Problem

if TYPE_CHECKING:
    from .app import Server

log = logging.getLogger("flow.installation")

DAY_S = 86400
KEEP_DAYS = (0, 7, 30, 90, 365)


class Installation:
    def __init__(self, server: Server) -> None:
        self.server = server
        self.backup = Backup(server)
        self.downloads = Downloads(server.settings)

    def routes(self) -> list[Route]:
        post = ["POST"]
        return [
            Route("/api/upkeep", self.get_upkeep),
            Route("/api/upkeep", self.put_upkeep, methods=["PUT"]),
            Route("/api/backup", self.make_backup, methods=post),
            Route("/api/restore", self.restore_backup, methods=post),
            Route("/api/models/download", self.get_download),
            Route("/api/models/download", self.start_download, methods=post),
            Route("/api/models/download", self.stop_download, methods=["DELETE"]),
        ]

    # -- clean-up -------------------------------------------------------------------------

    async def tidy_forever(self) -> None:
        while True:
            try:
                await self.tidy(time.time())
            except Exception:
                log.exception("could not clean up")
            await asyncio.sleep(3600)

    async def tidy(self, now: float) -> int:
        """Delete tasks that nobody has touched for as long as the user has chosen."""
        days = self.server.settings.keep_days
        old = [
            session for session in self.server.store.sessions.values()
            if days
            and not session.busy
            and not session.parent
            and session.origin != "routine"  # these go when newer runs take their place
            and session.updated < now - days * DAY_S
        ]  # fmt: skip
        for session in old:
            await self.server.remove_session(session)
        return len(old)

    async def get_upkeep(self, _: Request) -> JSONResponse:
        return JSONResponse(
            {"keep_days": self.server.settings.keep_days, "choices": list(KEEP_DAYS)}
        )

    async def put_upkeep(self, request: Request) -> JSONResponse:
        days = (await body_of(request)).get("keep_days")
        if days not in KEEP_DAYS:
            raise Problem("Choose how long finished tasks are kept.")
        self.server.settings.keep_days = days
        self.server.settings.save()
        return JSONResponse({"deleted": await self.tidy(time.time())})

    # -- backups --------------------------------------------------------------------------

    async def make_backup(self, request: Request) -> Response:
        body = await body_of(request)
        blob = await self.backup.make(str(body.get("password") or ""), body.get("browser", True))
        name = f"flow-{time.strftime('%Y-%m-%d')}.backup"
        return Response(
            blob,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    async def restore_backup(self, request: Request) -> JSONResponse:
        """The password is the first line, as JSON. The file follows."""
        first, _, blob = (await request.body()).partition(b"\n")
        try:
            options: Any = json.loads(first)
            password = str(options["password"])
        except (ValueError, KeyError, TypeError):
            raise Problem("Enter the password of the backup.") from None
        return JSONResponse(await self.backup.restore(blob, password))

    # -- models ---------------------------------------------------------------------------

    async def get_download(self, _: Request) -> JSONResponse:
        return JSONResponse(await self.downloads.options())

    async def start_download(self, request: Request) -> JSONResponse:
        await self.downloads.start(str((await body_of(request)).get("model") or "").strip())
        return JSONResponse(self.downloads.state, 201)

    async def stop_download(self, _: Request) -> JSONResponse:
        await self.downloads.stop()
        return JSONResponse(self.downloads.state)
