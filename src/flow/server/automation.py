"""The API for everything that happens without the user: routines, alerts, checks, programs."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .mcp import configurations
from .personal import body_of, clean_sites
from .routines import LEARN, Routine, next_time

if TYPE_CHECKING:
    from .app import Server


class Automation:
    def __init__(self, server: Server) -> None:
        self.server = server

    def routes(self) -> list[Route]:
        post, put, delete = ["POST"], ["PUT"], ["DELETE"]
        return [
            Route("/api/routines", self.list_routines),
            Route("/api/routines", self.create_routine, methods=post),
            Route("/api/routines/{id}", self.get_routine),
            Route("/api/routines/{id}", self.change_routine, methods=["PATCH"]),
            Route("/api/routines/{id}", self.delete_routine, methods=delete),
            Route("/api/routines/{id}/run", self.run_routine, methods=post),
            Route("/api/alerts", self.get_alerts),
            Route("/api/alerts", self.put_alerts, methods=put),
            Route("/api/alerts/{kind}", self.delete_alert, methods=delete),
            Route("/api/alerts/{kind}/test", self.test_alert, methods=post),
            Route("/api/check", self.get_check),
            Route("/api/check", self.start_check, methods=post),
            Route("/api/check", self.stop_check, methods=delete),
            Route("/api/connections", self.connections),
        ]

    # -- routines -------------------------------------------------------------------------

    def _routine(self, request: Request) -> Routine:
        routine = self.server.routines.store.routines.get(request.path_params["id"])
        if routine is None:
            raise HTTPException(404, "There is no such routine.")
        return routine

    def _public(self, routine: Routine) -> dict[str, Any]:
        return self.server.routines.public([routine])[0]

    async def list_routines(self, _: Request) -> JSONResponse:
        routines = self.server.routines
        return JSONResponse(routines.public(routines.store.routines.values()))

    async def create_routine(self, request: Request) -> JSONResponse:
        """A new routine, from a description or from a task that has been done."""
        body, server = await body_of(request), self.server
        if body.get("sites"):
            body["sites"] = clean_sites(body["sites"])
        store = server.routines.store
        source = server.store.get(str(body.get("session") or ""))
        if source is None:
            routine = store.edit({**body, "script": ""})
            if body.get("run", True):
                server.routines.run(routine)
            return JSONResponse(self._public(routine), 201)

        if source.busy or source.lead:
            raise HTTPException(409, "Wait until the task is finished.")
        own = {
            "title": source.title, "task": "\n\n".join(source.user_messages[:3]),
            "browsers": source.browsers, "logins": source.logins, "sites": source.sites,
            "approve": source.approve, "model": source.model,
        }  # fmt: skip
        routine = store.edit({**own, **body, "script": ""})
        source.routine = routine.id
        source.emit("user", text="Make this a routine.")
        server.start(source, LEARN)
        return JSONResponse(self._public(routine), 201)

    async def get_routine(self, request: Request) -> JSONResponse:
        routine = self._routine(request)
        return JSONResponse({**self._public(routine), "value": routine.value})

    async def change_routine(self, request: Request) -> JSONResponse:
        routine, body = self._routine(request), await body_of(request)
        if body.get("sites"):
            body["sites"] = clean_sites(body["sites"])
        body.pop("run", None)
        return JSONResponse(self._public(self.server.routines.store.edit(body, routine.id)))

    async def delete_routine(self, request: Request) -> Response:
        await self.server.routines.delete(self._routine(request))
        return Response(status_code=204)

    async def run_routine(self, request: Request) -> JSONResponse:
        routine = self._routine(request)
        self.server.routines.run(routine)
        if routine.schedule and "every" in routine.schedule:
            routine.next_run = next_time(routine.schedule, routine.zone, time.time())
            self.server.routines.store.save(routine)
        return JSONResponse(self._public(routine))

    # -- alerts ---------------------------------------------------------------------------

    async def get_alerts(self, _: Request) -> JSONResponse:
        return JSONResponse(self.server.alerts.public())

    async def put_alerts(self, request: Request) -> JSONResponse:
        self.server.alerts.put(await body_of(request))
        return JSONResponse(self.server.alerts.public())

    async def delete_alert(self, request: Request) -> JSONResponse:
        self.server.alerts.remove(request.path_params["kind"])
        return JSONResponse(self.server.alerts.public())

    async def test_alert(self, request: Request) -> JSONResponse:
        await self.server.alerts.test(request.path_params["kind"])
        return JSONResponse({})

    # -- checks ---------------------------------------------------------------------------

    async def get_check(self, _: Request) -> JSONResponse:
        return JSONResponse(self.server.checks.state)

    async def start_check(self, request: Request) -> JSONResponse:
        body = await body_of(request)
        model = str(body.get("model") or self.server.settings.active)
        if model not in {m.id for m in self.server.settings.models}:
            raise HTTPException(404, "There is no such model.")
        try:
            self.server.checks.start(model, bool(body.get("quick", True)))
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        return JSONResponse(self.server.checks.state, 201)

    async def stop_check(self, _: Request) -> JSONResponse:
        await self.server.checks.stop()
        return JSONResponse(self.server.checks.state)

    # -- other programs -------------------------------------------------------------------

    async def connections(self, _: Request) -> JSONResponse:
        """How to connect programs, with tokens that open nothing else."""
        settings = self.server.settings
        address = self.server.alerts.link(None)
        return JSONResponse({
            "address": address, "mcp_token": settings.token_for("mcp"),
            "mcp": configurations(address, settings.token_for("mcp")),
            "import_token": settings.token_for("import"),
        })  # fmt: skip
