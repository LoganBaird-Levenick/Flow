"""Small things for every day: do a task again, watch what it did, keep its result, look into files,
and start from examples of one's own."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .choices import again
from .film import scenes
from .page import file_name, page
from .personal import body_of
from .problems import Problem
from .sessions import Session

if TYPE_CHECKING:
    from .app import Server


def download(content: str | bytes, name: str, kind: str) -> Response:
    # Always as a download: a page with a model's words in it must not open as part of this site.
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    return Response(content, media_type=kind, headers=headers)


class Everyday:
    def __init__(self, server: Server) -> None:
        self.server = server

    def routes(self) -> list[Route]:
        session, post = "/api/sessions/{id}", ["POST"]
        return [
            Route(f"{session}/again", self.again, methods=post),
            Route(f"{session}/film", self.film),
            Route(f"{session}/page", self.page),
            Route("/api/preview/{path:path}", self.preview),
            Route("/api/examples", self.list_examples),
            Route("/api/examples", self.put_example, methods=post),
            Route("/api/examples/file", self.examples_file, methods=["GET"]),
            Route("/api/examples/file", self.add_file, methods=post),
            Route("/api/examples/{id}", self.put_example, methods=["PUT"]),
            Route("/api/examples/{id}", self.delete_example, methods=["DELETE"]),
        ]

    def _session(self, request: Request) -> Session:
        session = self.server.store.get(request.path_params["id"])
        if session is None:
            raise HTTPException(404, "There is no such task.")
        return session

    # -- tasks ----------------------------------------------------------------------------

    async def again(self, request: Request) -> JSONResponse:
        """The same task once more, as it was given at first."""
        old = self._session(request)
        if old.lead or not old.user_messages:
            raise Problem("This can only be done again as a whole.")
        if old.rows:
            return JSONResponse(self.server.rows.repeat(old).summary(), 201)
        session = self.server.new_session(again(old))
        session.title = old.title
        self.server.say(session, old.user_messages[0])
        return JSONResponse(session.summary(), 201)

    async def film(self, request: Request) -> JSONResponse:
        session = self._session(request)
        return JSONResponse(await asyncio.to_thread(scenes, session.lead or session))

    async def page(self, request: Request) -> Response:
        """The result as one file: HTML, or PDF."""
        session = self._session(request)
        if not session.conclusion:
            raise Problem("This task has no result yet.")
        html = await asyncio.to_thread(page, session)
        if request.query_params.get("format") != "pdf":
            return download(html, file_name(session, "html"), "text/html")
        pdf = await self.server.sandbox.request("POST", "/pdf", content=html.encode(), timeout=90)
        return download(pdf.content, file_name(session, "pdf"), "application/pdf")

    # -- files ----------------------------------------------------------------------------

    async def preview(self, request: Request) -> JSONResponse:
        path = quote(request.path_params["path"])
        first = request.query_params.get("first", "0")
        answer = await self.server.sandbox.request(
            "GET", f"/preview/{path}", params={"first": first}, timeout=60
        )
        return JSONResponse(answer.json())

    # -- examples -------------------------------------------------------------------------

    async def list_examples(self, _: Request) -> JSONResponse:
        return JSONResponse(self.server.examples.all)

    async def put_example(self, request: Request) -> JSONResponse:
        id = request.path_params.get("id", "")
        if id and all(example["id"] != id for example in self.server.examples.all):
            raise HTTPException(404, "There is no such example.")
        return JSONResponse(
            self.server.examples.put(await body_of(request), id), 200 if id else 201
        )

    async def delete_example(self, request: Request) -> Response:
        self.server.examples.remove(request.path_params["id"])
        return Response(status_code=204)

    async def examples_file(self, request: Request) -> Response:
        data = self.server.examples.as_file(request.query_params.getlist("id"))
        found: list[Any] = data["examples"]
        if not found:
            raise HTTPException(404, "There is no such example.")
        name = "flow-examples.json" if len(found) > 1 else "flow-example.json"
        return download(json.dumps(data, indent=2, ensure_ascii=False), name, "application/json")

    async def add_file(self, request: Request) -> JSONResponse:
        added = self.server.examples.add_file(await body_of(request))
        return JSONResponse({"added": len(added)}, 201)
