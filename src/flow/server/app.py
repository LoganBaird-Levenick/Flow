"""The web server: UI, JSON API, event streams and the live view of the browser."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import mimetypes
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import HTTPConnection, Request
from starlette.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect

from .. import __version__
from . import models, prompts
from .agent import Agent
from .alerts import AlertError, Alerts
from .automation import Automation
from .check import Checks
from .config import Settings
from .fleet import MAIN, Fleet
from .importer import ImportProblem
from .mcp import Mcp
from .models import ChatModel, Message, ModelConfig, ModelError
from .personal import Personal, body_of, clean_sites
from .routines import RoutineError, Routines
from .sandbox import Sandbox, SandboxError
from .sessions import Session, SessionStore, approval
from .steps import Steps
from .team import Team
from .vault import Vault, VaultError

log = logging.getLogger("flow.server")

STATIC = Path(__file__).parent / "static"
MAX_BROWSERS = 16
COOKIE = "flow_token"
IMPORT_PATH = "/api/import"
SECURITY_HEADERS = {
    # Model output can be steered by web pages, so the UI must not load anything it names.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
LOGIN_HELP = (
    "Flow is running, but this browser is not signed in.\n\n"
    "Open the link that `./flow url` prints. It contains the access token.\n"
)


class Guard:
    """Lets only requests with the access token through, and adds security headers.

    The server listens on localhost, where any web page can send requests to it. The token
    sits in a SameSite=Strict cookie, so requests that other sites cause do not carry it.
    To the browser, all ports of localhost are the same site, hence the look at the origin.
    """

    def __init__(self, app: ASGIApp, token: str, narrow: dict[str, str]) -> None:
        self.app = app
        self.token = token
        self.narrow = narrow  # tokens that open a single path

    def _allowed(self, connection: HTTPConnection) -> bool:
        path = connection.scope["path"]
        header = connection.headers.get("authorization", "")
        bearer = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
        origin = connection.headers.get("origin")
        if origin is not None and urlsplit(origin).netloc != connection.headers.get("host"):
            # Flow's own extension. It has to show a token, which no web page can know.
            extension = urlsplit(origin).scheme in ("chrome-extension", "moz-extension")
            if not (extension and bearer and path == IMPORT_PATH):
                return False
        given = bearer or connection.cookies.get(COOKIE, "")
        good = [self.token, *([self.narrow[path]] if path in self.narrow else [])]
        return any([hmac.compare_digest(given.encode(), token.encode()) for token in good])

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        connection = HTTPConnection(scope)
        if scope["type"] == "websocket":
            if self._allowed(connection):
                await self.app(scope, receive, send)
            else:
                await WebSocket(scope, receive, send).close(4401)
            return

        async def send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = [(k.lower().encode(), v.encode()) for k, v in SECURITY_HEADERS.items()]
                message["headers"] = [*message["headers"], *headers]
            await send(message)

        if scope["path"] == "/healthz":
            await PlainTextResponse("ok")(scope, receive, send)
        elif scope["path"] == "/login":
            given = connection.query_params.get("token", "")
            if hmac.compare_digest(given.encode(), self.token.encode()):
                response: Response = RedirectResponse("/", 303)
                response.set_cookie(
                    COOKIE, self.token, httponly=True, samesite="strict", max_age=365 * 86400
                )
            else:
                response = PlainTextResponse(LOGIN_HELP, 401)
            await response(scope, receive, send_with_headers)
        elif self._allowed(connection):
            await self.app(scope, receive, send_with_headers)
        else:
            await PlainTextResponse(LOGIN_HELP, 401)(scope, receive, send_with_headers)


class Server:
    def __init__(
        self,
        settings: Settings,
        sandbox: Sandbox,
        connect: Callable[[ModelConfig], Awaitable[ChatModel]] = models.connect,
    ) -> None:
        self.settings = settings
        self.sandbox = sandbox
        self.connect = connect
        self.store = SessionStore(settings.data_dir / "sessions")
        self.fleet = Fleet(sandbox)
        self.team = Team(self.store, self.fleet, self.agent)
        self.vault = Vault(settings.data_dir)
        self.alerts = Alerts(settings)
        self.store.listener = self.alerts.watch
        self.routines = Routines(self, self.alerts)
        self.checks = Checks(self)
        self.mcp = Mcp(self)
        self.personal = Personal(self)
        self.automation = Automation(self)

    # -- running the agent ----------------------------------------------------------------

    def steps(self, session: Session) -> Steps:
        return Steps(session, self.sandbox, self.vault, self.routines, limit=20_000)

    def agent(self, session: Session) -> Agent:
        async def connect() -> ChatModel:
            config = self.settings.model_for(session.model)
            if config is None:
                raise ModelError("No model is set up yet. Add one in the settings.")
            return await self.connect(config)

        return Agent(
            session, self.sandbox, connect, self.fleet, self.team, self.steps(session),
            self.routines, self.settings.max_steps,
        )  # fmt: skip

    def start(self, session: Session, text: str) -> None:
        async def work() -> None:
            message = text
            while message:
                await self.agent(session).run(message)
                # Messages that arrived while the last answer was being written.
                message = "\n\n".join(session.inbox)
                session.inbox.clear()

        session.set_status("running")  # already true for whoever asks before the task runs
        session.task = asyncio.create_task(work(), name=f"agent-{session.id}")
        # Only now may others have its browsers.
        session.task.add_done_callback(lambda _: self.fleet.wake())

    def new_session(self, options: dict[str, Any], origin: str = "") -> Session:
        browsers = options.get("browsers", 1)
        if not isinstance(browsers, int) or not 1 <= browsers <= MAX_BROWSERS:
            raise HTTPException(400, f"Choose between 1 and {MAX_BROWSERS} browsers.")
        return self.store.create(
            approve=approval(options.get("approve")), browsers=browsers,
            logins=bool(options.get("logins", True)), sites=clean_sites(options.get("sites")),
            model=str(options.get("model") or ""), origin=origin,
        )  # fmt: skip

    def say(self, session: Session, text: str) -> None:
        """A message from the user, or from whoever gives the task."""
        if not session.title:
            first = text.splitlines()[0]
            session.title = first if len(first) <= 60 else first[:59] + "…"
        session.user_messages.append(text)
        session.emit("user", text=text)
        if session.pending:  # a remark instead of a yes or no is a no with a reason
            session.answer({"approved": False, "text": text})
        elif session.busy:
            session.inbox.append(text)
        else:
            self.start(session, text)
        session.save()

    def _session(self, request: Request) -> Session:
        session = self.store.get(request.path_params["id"])
        if session is None:
            raise HTTPException(404, "There is no such session.")
        return session

    # -- status and settings --------------------------------------------------------------

    async def status(self, _: Request) -> JSONResponse:
        main = self.fleet.leases[MAIN].user
        return JSONResponse(
            {
                "version": __version__,
                "sandbox": await self.sandbox.health(),
                "main_browser": {"session": main.summary() if main else None},
                "live_view": (STATIC / "vendor" / "novnc" / "core" / "rfb.js").exists(),
                **self.settings.public(),
            }
        )

    async def put_model(self, request: Request) -> JSONResponse:
        try:
            config = self.settings.put_model(await request.json())
        except (ValueError, TypeError) as error:
            raise HTTPException(400, str(error)) from None
        return JSONResponse({"id": config.id, **self.settings.public()})

    async def delete_model(self, request: Request) -> JSONResponse:
        self.settings.remove_model(request.path_params["id"])
        return JSONResponse(self.settings.public())

    async def activate_model(self, request: Request) -> JSONResponse:
        id = request.path_params["id"]
        if id not in {m.id for m in self.settings.models}:
            raise HTTPException(404, "There is no such model.")
        self.settings.active = id
        self.settings.save()
        return JSONResponse(self.settings.public())

    async def test_model(self, request: Request) -> JSONResponse:
        """Have a model say something, and report what it can do."""
        id = request.path_params["id"]
        config = next((m for m in self.settings.models if m.id == id), None)
        if config is None:
            raise HTTPException(404, "There is no such model.")
        model = await self.connect(self.settings.with_key(config))
        try:
            capabilities = await model.capabilities()
            # Only a real request shows whether the address, the key and the name are right.
            hello = [Message("user", "Reply with the word ready.")]
            try:
                async with contextlib.aclosing(
                    model.stream("This is a connection test.", hello, prompts.TOOLS)
                ) as reply:
                    async for _ in reply:
                        break
            except ModelError as error:
                if not error.tools_unsupported:
                    raise
                capabilities = replace(capabilities, tools=False)
        finally:
            await model.close()
        return JSONResponse(vars(capabilities))

    async def available_models(self, request: Request) -> JSONResponse:
        body = await request.json()
        base_url = str(body.get("base_url") or "").strip()
        key = body.get("api_key")
        if not key:
            stored = next((m for m in self.settings.models if m.id == body.get("id")), None)
            if stored and stored.base_url == base_url:
                key = stored.api_key
        config = ModelConfig("", str(body.get("provider")), "", "", base_url, str(key or ""))
        config = self.settings.with_key(config)
        names = await models.list_models(config.provider, config.base_url, config.api_key)
        return JSONResponse(names)

    async def discover(self, _: Request) -> JSONResponse:
        return JSONResponse(await models.discover())

    # -- sessions -------------------------------------------------------------------------

    async def list_sessions(self, request: Request) -> JSONResponse:
        return JSONResponse(self.store.list(request.query_params.get("routine", "")))

    async def create_session(self, request: Request) -> JSONResponse:
        body = await body_of(request)
        return JSONResponse(self.new_session(body).summary(), 201)

    async def get_session(self, request: Request) -> JSONResponse:
        session = self._session(request)
        return JSONResponse(
            {**session.summary(), "events": len(session.events), "team": session.team()}
        )

    async def patch_session(self, request: Request) -> JSONResponse:
        session, body = self._session(request), await body_of(request)
        if "approve" in body:
            for one in (session, *session.helpers):
                one.approve = approval(body["approve"])
        if title := str(body.get("title") or "").strip():
            session.title = title[:120]
        session.save()
        return JSONResponse(session.summary())

    async def delete_session(self, request: Request) -> Response:
        session = self._session(request)
        if session.lead:
            raise HTTPException(409, "This is part of a task. Delete the task instead.")
        await self.stop_session(session)
        self.store.delete(session.id)
        await self.fleet.close_all(session)
        for one in (session, *session.helpers):
            with contextlib.suppress(SandboxError):
                await self.sandbox.remove_kernel(one.id)
        return Response(status_code=204)

    async def events(self, request: Request) -> StreamingResponse:
        session = self._session(request)
        after = request.headers.get("last-event-id") or request.query_params.get("after") or "0"

        async def stream() -> AsyncIterator[str]:
            async for event in session.follow(int(after) if after.isdigit() else 0):
                if event is None:
                    yield ": still here\n\n"
                else:
                    seq = f"id: {event['seq']}\n" if "seq" in event else ""
                    yield f"{seq}data: {json.dumps(event)}\n\n"

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def message(self, request: Request) -> JSONResponse:
        """A message from the user: a new task, a correction, or an answer."""
        session, body = self._session(request), await body_of(request)
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "The message is empty.")
        if session.pending and session.pending.kind == "ask":
            session.answer({"text": text})
            return JSONResponse(session.summary())
        if session.lead and not session.busy:
            raise HTTPException(409, "This part is finished. Continue in the task itself.")
        self.say(session, text)
        return JSONResponse(session.summary())

    async def answer(self, request: Request) -> JSONResponse:
        """The reply to a question or an approval request."""
        session, body = self._session(request), await body_of(request)
        if not session.answer(body):
            raise HTTPException(409, "The agent is not waiting for an answer.")
        return JSONResponse(session.summary())

    async def stop(self, request: Request) -> JSONResponse:
        session = self._session(request)
        await self.stop_session(session)
        return JSONResponse(session.summary())

    async def stop_session(self, session: Session) -> None:
        if session.busy:
            assert session.task is not None
            session.task.cancel()
            await asyncio.wait([session.task], timeout=15)

    async def pause(self, request: Request) -> JSONResponse:
        """The user takes over the browser. The agent stops before its next action."""
        session = self._session(request)
        if session.busy:
            session.unpaused.clear()
            session.emit("notice", level="info", text="You have the controls.")
        return JSONResponse(session.summary())

    async def resume(self, request: Request) -> JSONResponse:
        session, body = self._session(request), await body_of(request)
        if session.busy and not session.unpaused.is_set():
            note = str(body.get("text") or "").strip()
            session.emit("notice", level="info", text="The agent has the controls again.")
            said = f" They say: {note}" if note else ""
            session.inbox.append(
                f"(The user took over the browser for a while and has handed it back.{said})"
            )
            session.unpaused.set()
        return JSONResponse(session.summary())

    async def run_code(self, request: Request) -> JSONResponse:
        """The user runs a cell in the agent's REPL."""
        session, body = self._session(request), await body_of(request)
        code = str(body.get("code") or "")
        if not code.strip():
            raise HTTPException(400, "There is no code to run.")
        if session.busy and session.status in ("running", "queued"):
            raise HTTPException(409, "The agent is using the REPL. Pause or stop it first.")
        id = f"user_{len(session.events)}"
        session.emit("code", id=id, code=code, by="user")

        async def show(text: str) -> None:
            session.stream("output", text)

        async with (
            contextlib.nullcontext() if session.busy else self.fleet.use(session, wait=False)
        ):
            result = await self.sandbox.execute(
                session.id, code, browser=session.browser, timeout=600, limit=40_000,
                observe=False, on_output=show,
            )  # fmt: skip
        images = [session.save_image(mime, data)[1] for mime, data in result.images]
        event = session.emit(
            "result", id=id, status=result.status, output=result.output, state=None,
            images=images, duration=result.duration,
        )  # fmt: skip
        session.variables = result.variables
        session.notes.append(
            f"(The user ran this in the REPL:\n{code[:2000]}\nOutput:\n{result.output[:2000]})"
        )
        session.save()
        return JSONResponse(event)

    async def interrupt_code(self, request: Request) -> JSONResponse:
        session = self._session(request)
        await self.sandbox.request("POST", f"/kernels/{session.id}/interrupt")
        return JSONResponse({})

    async def image(self, request: Request) -> Response:
        session = self._session(request)
        path = session.folder / "images" / Path(request.path_params["name"]).name
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "private, max-age=31536000"})

    # -- files ----------------------------------------------------------------------------

    async def list_files(self, _: Request) -> JSONResponse:
        return JSONResponse(await self.sandbox.list_files())

    async def get_file(self, request: Request) -> StreamingResponse:
        path = request.path_params["path"]
        headers, body = await self.sandbox.open_file(path)
        kept = {k: v for k, v in headers.items() if k in ("content-length", "content-disposition")}
        # Always a download: a page saved by the agent must not run as part of this site.
        kept.setdefault("content-disposition", "attachment")
        kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if kind.startswith("text/html") or "xml" in kind or "javascript" in kind:
            kind = "application/octet-stream"
        return StreamingResponse(body, media_type=kind, headers=kept)

    async def put_file(self, request: Request) -> JSONResponse:
        path = request.path_params["path"]
        return JSONResponse(await self.sandbox.put_file(path, request.stream()))

    async def delete_file(self, request: Request) -> Response:
        await self.sandbox.delete_file(request.path_params["path"])
        return Response(status_code=204)

    # -- live view ------------------------------------------------------------------------

    async def photo(self, request: Request) -> Response:
        """A small picture of what a session's browser shows, or showed at the end."""
        photo = await self.fleet.photo(self._session(request))
        if photo is None:
            raise HTTPException(404, "There is no picture yet.")
        return Response(photo, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})

    async def vnc(self, socket: WebSocket) -> None:
        """Carry the VNC protocol between noVNC in the page and a display in the sandbox."""
        id = socket.path_params["id"]
        if id not in self.fleet.leases:
            await socket.close(4404)
            return
        offered = socket.scope.get("subprotocols") or []
        await socket.accept("binary" if "binary" in offered else None)
        try:
            reader, writer = await asyncio.open_unix_connection(str(self.sandbox.vnc_socket(id)))
        except OSError:
            await socket.close(4502, "The display is not available.")
            return

        async def to_browser() -> None:
            while data := await reader.read(65536):
                await socket.send_bytes(data)

        async def to_display() -> None:
            while True:
                writer.write(await socket.receive_bytes())
                await writer.drain()

        tasks = [asyncio.create_task(to_browser()), asyncio.create_task(to_display())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            for outcome in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(outcome, Exception) and not isinstance(
                    outcome, WebSocketDisconnect | OSError | RuntimeError
                ):
                    log.warning("live view: %r", outcome)
            writer.close()
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await socket.close()

    # -- assembly -------------------------------------------------------------------------

    async def index(self, _: Request) -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    def app(self) -> Starlette:
        session = "/api/sessions/{id}"
        post, put, delete = ["POST"], ["PUT"], ["DELETE"]

        async def failed(_: Request, error: Exception) -> Response:
            known = isinstance(error, HTTPException)
            status = error.status_code if known else getattr(error, "status", 502)
            detail = error.detail if isinstance(error, HTTPException) else str(error)
            return JSONResponse({"error": detail}, status)

        async def refused(_: Request, error: Exception) -> Response:
            return JSONResponse({"error": str(error)}, 400)

        @contextlib.asynccontextmanager
        async def lifespan(_: Starlette) -> AsyncIterator[None]:
            clocks = [
                asyncio.create_task(self.fleet.tidy_forever()),
                asyncio.create_task(self.routines.keep_time()),
            ]
            yield
            for clock in clocks:
                clock.cancel()
            await self.checks.stop()
            for running in list(self.store.sessions.values()):
                await self.stop_session(running)
            await self.sandbox.close()

        return Starlette(
            routes=[
                Route("/", self.index),
                Route("/api/status", self.status),
                Route("/api/models", self.put_model, methods=post),
                Route("/api/models/available", self.available_models, methods=post),
                Route("/api/models/discover", self.discover),
                Route("/api/models/{id}", self.delete_model, methods=delete),
                Route("/api/models/{id}/activate", self.activate_model, methods=post),
                Route("/api/models/{id}/test", self.test_model, methods=post),
                Route("/api/sessions", self.list_sessions, methods=["GET"]),
                Route("/api/sessions", self.create_session, methods=post),
                Route(session, self.get_session, methods=["GET"]),
                Route(session, self.patch_session, methods=["PATCH"]),
                Route(session, self.delete_session, methods=delete),
                Route(f"{session}/events", self.events),
                Route(f"{session}/message", self.message, methods=post),
                Route(f"{session}/answer", self.answer, methods=post),
                Route(f"{session}/stop", self.stop, methods=post),
                Route(f"{session}/pause", self.pause, methods=post),
                Route(f"{session}/resume", self.resume, methods=post),
                Route(f"{session}/run", self.run_code, methods=post),
                Route(f"{session}/interrupt", self.interrupt_code, methods=post),
                Route(f"{session}/images/{{name}}", self.image),
                Route(f"{session}/photo", self.photo),
                Route("/api/files", self.list_files),
                Route("/api/files/{path:path}", self.get_file, methods=["GET"]),
                Route("/api/files/{path:path}", self.put_file, methods=put),
                Route("/api/files/{path:path}", self.delete_file, methods=delete),
                WebSocketRoute("/api/browsers/{id}/vnc", self.vnc),
                *self.personal.routes(),
                *self.automation.routes(),
                Route("/mcp", self.mcp.handle, methods=["GET", "POST", "DELETE"]),
                Mount("/static", StaticFiles(directory=STATIC)),
            ],
            middleware=[
                Middleware(Guard, token=self.settings.token(), narrow={
                    IMPORT_PATH: self.settings.token_for("import"),
                    "/mcp": self.settings.token_for("mcp"),
                })
            ],
            exception_handlers={
                HTTPException: failed, ModelError: failed, SandboxError: failed,
                VaultError: refused, RoutineError: refused, AlertError: refused,
                ImportProblem: refused,
            },
            lifespan=lifespan,
        )  # fmt: skip


def build() -> Starlette:
    settings = Settings.load()
    return Server(settings, Sandbox(settings.control_dir)).app()
