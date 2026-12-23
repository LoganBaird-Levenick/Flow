"""The API for everything that happens without the user: routines, alerts, checks, programs."""

from __future__ import annotations

import asyncio
import hmac
import json
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .access import HOOKS
from .choices import choices_of
from .history import as_csv, as_rows, as_xlsx, series
from .mcp import configurations
from .personal import body_of
from .routines import LEARN, Routine, next_time

if TYPE_CHECKING:
    from .app import Server


SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SENT_SIZE = 200_000
WAIT_S = 600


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
            Route("/api/routines/{id}/try", self.try_script, methods=post),
            Route("/api/routines/{id}/history", self.history),
            Route("/api/routines/{id}/history.{kind:str}", self.download_history),
            Route(HOOKS + "{id}/{key}", self.start_from_outside, methods=post),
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
            "title": source.title,
            "task": "\n\n".join(source.user_messages[:3]),
            **choices_of(source),
        }
        routine = store.edit({**own, **body, "script": ""})
        source.routine = routine.id
        if not routine.services:  # the agent does it each time then, as it has just done
            source.emit("user", text="Make this a routine.")
            server.start(source, LEARN)
        return JSONResponse(self._public(routine), 201)

    async def get_routine(self, request: Request) -> JSONResponse:
        routine = self._routine(request)
        key = self.server.routines.key(routine)
        return JSONResponse({
            **self._public(routine), "value": routine.value, "versions": routine.versions,
            "hook": f"{self.server.alerts.link(None)}{HOOKS}{routine.id}/{key}" if key else "",
        })  # fmt: skip

    async def change_routine(self, request: Request) -> JSONResponse:
        routine, body = self._routine(request), await body_of(request)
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

    async def try_script(self, request: Request) -> JSONResponse:
        routine, body = self._routine(request), await body_of(request)
        script = str(body.get("script") or "").strip()
        if not script:
            raise HTTPException(400, "There is no script to try.")
        return JSONResponse(await self.server.routines.try_out(routine, script))

    async def history(self, request: Request) -> JSONResponse:
        """What can be drawn over time."""
        store = self.server.routines.store
        entries = list(store.history.read(self._routine(request).id))
        found = [e for e in entries if e.get("value") is not None or e.get("text")]
        return JSONResponse({
            "results": len(found), "since": found[0]["time"] if found else 0,
            "charts": await asyncio.to_thread(series, entries),
        })  # fmt: skip

    async def download_history(self, request: Request) -> Response:
        routine, kind = self._routine(request), request.path_params["kind"]
        if kind not in ("csv", "xlsx"):
            raise HTTPException(404, "There is only csv and xlsx.")
        entries = [
            e for e in self.server.routines.store.history.read(routine.id)
            if e.get("value") is not None or e.get("text")
        ]  # fmt: skip
        write = as_csv if kind == "csv" else as_xlsx
        body = await asyncio.to_thread(lambda: write(as_rows(entries, routine.zone)))
        name = "".join(c if c.isascii() and c.isalnum() else "-" for c in routine.title)
        name = "-".join(filter(None, name.split("-")))[:60] or "results"
        return Response(
            body, media_type="text/csv; charset=utf-8" if kind == "csv" else SHEET,
            headers={"Content-Disposition": f'attachment; filename="{name}.{kind}"'},
        )  # fmt: skip

    async def start_from_outside(self, request: Request) -> JSONResponse:
        """Another program or device starts a routine. The key in the address is all it needs."""
        routines = self.server.routines
        routine = routines.store.routines.get(request.path_params["id"])
        key = routines.key(routine) if routine else ""
        if not key or not hmac.compare_digest(key.encode(), request.path_params["key"].encode()):
            raise HTTPException(404, "There is no routine at this address.")
        assert routine is not None
        if not routine.enabled:
            raise HTTPException(409, "This routine is paused.")
        if routine.id in routines.running:
            raise HTTPException(409, "This routine is running already.")
        session = routines.run(routine, await _sent(request))
        try:
            wait = min(float(request.query_params.get("wait") or 0), WAIT_S)
        except ValueError:
            wait = 0
        if not wait or session.task is None:
            return JSONResponse({"started": True}, 202)
        await asyncio.wait([session.task], timeout=wait)
        if not session.task.done():
            return JSONResponse({"started": True, "finished": False}, 202)
        await asyncio.sleep(0)  # until what it found has been noted
        run = next((r for r in routine.runs if r["session"] == session.id), {})
        return JSONResponse({
            "started": True, "finished": True, "outcome": run.get("outcome", ""),
            "changed": run.get("changed", False), "summary": run.get("summary", ""),
            "result": routine.value if routine.value is not None else session.conclusion,
        })  # fmt: skip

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
            self.server.checks.start(model, str(body.get("which") or "quick"))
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


async def _sent(request: Request) -> Any:
    """What came with a request that starts a routine: JSON, a form or a text."""
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > SENT_SIZE:
            raise HTTPException(413, "This is too much data.")
    text = body.decode(errors="replace").strip()
    if not text:
        return None
    if request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        return dict(parse_qsl(text))
    try:
        return json.loads(text)
    except ValueError:
        return text
