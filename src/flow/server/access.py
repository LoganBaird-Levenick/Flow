"""The door: only who has a key gets in, and a page where a new device can show a code."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlencode, urlsplit

from starlette.requests import HTTPConnection, Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

from .devices import FIRST, Device, Devices, is_at_home, is_secure, name_for

if TYPE_CHECKING:
    from .people import People

PAGE = Path(__file__).parent / "static" / "login.html"
COOKIE = "flow_token"
IMPORT_PATH = "/api/import"
YEAR_S = 365 * 86400
# The source of the interface is no secret, and phones fetch an app's icons without a cookie.
OPEN = (
    "/healthz", "/sw.js", "/manifest.webmanifest",
    "/connected", "/oauth-client.json",  # see services.py
)  # fmt: skip
HOOKS = "/hooks/"  # these addresses have their own keys in them, see automation.py
SECURITY_HEADERS = {
    # Model output can be steered by web pages, so the UI must not load anything it names.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
        "manifest-src 'self'; worker-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    # Not "no-referrer", which would hide from us where a form was sent from.
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
HELP = (
    "Flow is running, but this browser is not signed in.\n\n"
    "Open the link that `./flow url` prints. It contains the access token.\n"
)


MOVED = "This device has gone to another place in the meantime. Reload the page."


@dataclass
class Visitor:
    """Whoever has a key that fits."""

    home: str  # the person
    device: Device | None = None


class Guard:
    """Lets only requests with a key through, takes them to the right person's part of Flow, and
    adds security headers.

    The server listens on localhost, where any web page can send requests to it. The key sits
    in a SameSite=Strict cookie, so requests that other sites cause do not carry it. To the
    browser, all ports of localhost are the same site, hence the look at the origin.
    """

    def __init__(self, app: ASGIApp, people: People, devices: Devices) -> None:
        self.app = app  # of the first person
        self.people = people
        self.devices = devices

    def _from_here(self, connection: HTTPConnection) -> bool:
        origin = connection.headers.get("origin")
        return origin is None or urlsplit(origin).netloc == connection.headers.get("host")

    def _admit(self, connection: HTTPConnection) -> Visitor | None:
        """Whoever has a key that fits."""
        path = connection.scope["path"]
        header = connection.headers.get("authorization", "")
        bearer = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
        if not self._from_here(connection):
            # Flow's own extension. It has to show a token, which no web page can know.
            origin = urlsplit(connection.headers["origin"])
            extension = origin.scheme in ("chrome-extension", "moz-extension")
            if not (extension and bearer and path == IMPORT_PATH):
                return None
        given = bearer or connection.cookies.get(COOKIE, "")
        for person, server in self.people.servers.items():
            narrow = server.keys.get(path)  # a token that opens a single path
            fits = hmac.compare_digest(given.encode(), server.keys[""].encode())
            if (narrow and hmac.compare_digest(given.encode(), narrow.encode())) or fits:
                return Visitor(person)
        device = self.devices.find(given)
        return Visitor(device.person, device) if device else None

    def _with_token(self, given: str) -> str:
        """Whose token this is, which opens everything of this person."""
        for person, server in self.people.servers.items():
            if hmac.compare_digest(given.encode(), server.keys[""].encode()):
                return person
        return ""

    def _place(self, connection: HTTPConnection, visitor: Visitor | None) -> tuple[str, str]:
        """Which person's part of Flow a request is for, and what is wrong with it."""
        path, query = connection.scope["path"], connection.query_params
        # These have a key of their own, which only one person knows.
        if path.startswith(HOOKS):
            return self.people.with_routine(path.split("/")[2]), ""
        if path == "/connected":
            return self.people.with_sign_in(query.get("state", "")), ""
        if visitor is None:
            return FIRST, ""
        home, device = visitor.home, visitor.device
        at = device.at if device and self.people.may(home, device.at) else home
        if wanted := query.get("in", ""):
            place = self.people.find(wanted)
            if self.people.may(home, place):
                return place, ""
            return at, "This belongs to somebody else, or to nobody any more."
        if connection.headers.get("flow-person", at) != at:
            return at, MOVED
        return at, ""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        connection = HTTPConnection(scope)
        admitted = self._admit(connection)
        place, trouble = self._place(connection, admitted)
        state = scope.setdefault("state", {})
        state |= {"home": admitted.home if admitted else FIRST, "person": place}
        if admitted and admitted.device:
            state["device"] = admitted.device
        app = self.people.apps.get(place, self.app)
        if scope["type"] == "websocket":
            if admitted and not trouble:
                await app(scope, receive, send)
            else:
                await WebSocket(scope, receive, send).close(4401)
            return

        async def send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = [(k.lower().encode(), v.encode()) for k, v in SECURITY_HEADERS.items()]
                message["headers"] = [*message["headers"], *headers]
            await send(message)

        path = scope["path"]
        request = Request(scope, receive)
        response: Response | None = None
        if path == "/healthz":
            response = PlainTextResponse("ok")
        elif path == "/login":
            response = await self._sign_in(request, bool(admitted))
        elif path == "/" and admitted and not admitted.device and COOKIE in request.cookies:
            # Let in by an older version, which gave the same key to everybody.
            response = self._let_in(request, "/", admitted.home)
        elif path == "/" and admitted and admitted.device and "in" in request.query_params:
            self.devices.move(admitted.device, place)
            rest = {k: v for k, v in request.query_params.items() if k != "in"}
            response = RedirectResponse(f"/?{urlencode(rest)}" if rest else "/", 303)
        elif not (admitted or path in OPEN or path.startswith(("/static/", HOOKS))):
            # A person sees the page with the code, a program a sentence.
            wants_page = path == "/" and "text/html" in request.headers.get("accept", "")
            response = self._page(request, 401) if wants_page else PlainTextResponse(HELP, 401)
        elif trouble:
            moved = trouble == MOVED
            response = JSONResponse({"error": trouble, "moved": moved}, 409 if moved else 403)
        await (response or app)(scope, receive, send_with_headers)

    async def _sign_in(self, request: Request, admitted: bool) -> Response:
        """By link with the token, by code, or as the first visitor of a new home server."""
        if request.method == "POST":
            if not self._from_here(request):
                return PlainTextResponse("This came from another site.", 403)
            form = parse_qs((await request.body()).decode(errors="replace"))
            code = form.get("code", [""])[0].strip()
            if "first" in form:
                if self._may_be_first(request):
                    return self._let_in(request, "/", FIRST)
                return self._page(request, 403, "This Flow belongs to somebody already.")
            if person := self._with_token(code):
                return self._let_in(request, "/", person)
            if person := self.devices.redeem(code):
                return self._let_in(request, "/#/settings/devices", person)
            return self._page(request, 401, "This code is wrong or too old. Get a new one.")
        given = request.query_params.get("token")
        if given is not None and (person := self._with_token(given)):
            return RedirectResponse("/", 303) if admitted else self._let_in(request, "/", person)
        # A code in a link is not used right away: whatever shows a preview would use it up.
        code = request.query_params.get("code", "")
        return self._page(request, 200 if code or given is None else 401, code=code)

    def _may_be_first(self, request: Request) -> bool:
        """A web page could make its own name lead to this computer, and so be the first here.
        It cannot do that with an address or a name of the home network."""
        host = request.url.hostname or ""
        return self.devices.first_visit and is_at_home(host)

    def _let_in(self, request: Request, to: str, person: str) -> Response:
        key = self.devices.add(name_for(request.headers.get("user-agent", "")), person)
        response = RedirectResponse(to, 303)
        response.set_cookie(
            COOKIE, key, httponly=True, samesite="strict", max_age=YEAR_S,
            secure=is_secure(request),
        )  # fmt: skip
        return response

    def _page(
        self, request: Request, status: int, trouble: str = "", code: str = ""
    ) -> Response:  # fmt: skip
        text = PAGE.read_text()
        first = self._may_be_first(request)
        for name, value in {
            "trouble": trouble, "code": code[:80],
            "no_trouble": "" if trouble else "hidden",
            "first": "" if first else "hidden",
            "not_first": "hidden" if first else "",
        }.items():  # fmt: skip
            text = text.replace("{" + name + "}", escape(value))
        return HTMLResponse(text, status, headers={"Cache-Control": "no-store"})
