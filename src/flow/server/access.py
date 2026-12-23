"""The door: only who has a key gets in, and a page where a new device can show a code."""

from __future__ import annotations

import hmac
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

from .devices import Device, Devices, is_at_home, is_secure, name_for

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


class Guard:
    """Lets only requests with a key through, and adds security headers.

    The server listens on localhost, where any web page can send requests to it. The key sits
    in a SameSite=Strict cookie, so requests that other sites cause do not carry it. To the
    browser, all ports of localhost are the same site, hence the look at the origin.
    """

    def __init__(self, app: ASGIApp, token: str, narrow: dict[str, str], devices: Devices) -> None:
        self.app = app
        self.token = token  # opens everything
        self.narrow = narrow  # tokens that open a single path
        self.devices = devices

    def _from_here(self, connection: HTTPConnection) -> bool:
        origin = connection.headers.get("origin")
        return origin is None or urlsplit(origin).netloc == connection.headers.get("host")

    def _admit(self, connection: HTTPConnection) -> Device | bool:
        """The device that asks, or whether it has another key that fits."""
        path = connection.scope["path"]
        header = connection.headers.get("authorization", "")
        bearer = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
        if not self._from_here(connection):
            # Flow's own extension. It has to show a token, which no web page can know.
            origin = urlsplit(connection.headers["origin"])
            extension = origin.scheme in ("chrome-extension", "moz-extension")
            if not (extension and bearer and path == IMPORT_PATH):
                return False
        given = bearer or connection.cookies.get(COOKIE, "")
        good = [self.token, *([self.narrow[path]] if path in self.narrow else [])]
        if any([hmac.compare_digest(given.encode(), token.encode()) for token in good]):
            return True
        return self.devices.find(given) or False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        admitted = self._admit(HTTPConnection(scope))
        if isinstance(admitted, Device):
            scope.setdefault("state", {})["device"] = admitted
        if scope["type"] == "websocket":
            if admitted:
                await self.app(scope, receive, send)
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
        elif path == "/" and admitted is True and COOKIE in request.cookies:
            # Let in by an older version, which gave the same key to everybody.
            response = self._let_in(request, "/")
        elif not (admitted or path in OPEN or path.startswith(("/static/", HOOKS))):
            # A person sees the page with the code, a program a sentence.
            wants_page = path == "/" and "text/html" in request.headers.get("accept", "")
            response = self._page(request, 401) if wants_page else PlainTextResponse(HELP, 401)
        await (response or self.app)(scope, receive, send_with_headers)

    async def _sign_in(self, request: Request, admitted: bool) -> Response:
        """By link with the token, by code, or as the first visitor of a new home server."""
        if request.method == "POST":
            if not self._from_here(request):
                return PlainTextResponse("This came from another site.", 403)
            form = parse_qs((await request.body()).decode(errors="replace"))
            code = form.get("code", [""])[0].strip()
            if "first" in form:
                if self._may_be_first(request):
                    return self._let_in(request, "/")
                return self._page(request, 403, "This Flow belongs to somebody already.")
            if hmac.compare_digest(code.encode(), self.token.encode()):
                return self._let_in(request, "/")
            if self.devices.redeem(code):
                return self._let_in(request, "/#/settings/devices")
            return self._page(request, 401, "This code is wrong or too old. Get a new one.")
        given = request.query_params.get("token")
        if given is not None and hmac.compare_digest(given.encode(), self.token.encode()):
            return RedirectResponse("/", 303) if admitted else self._let_in(request, "/")
        # A code in a link is not used right away: whatever shows a preview would use it up.
        code = request.query_params.get("code", "")
        return self._page(request, 200 if code or given is None else 401, code=code)

    def _may_be_first(self, request: Request) -> bool:
        """A web page could make its own name lead to this computer, and so be the first here.
        It cannot do that with an address or a name of the home network."""
        host = request.url.hostname or ""
        return self.devices.first_visit and is_at_home(host)

    def _let_in(self, request: Request, to: str) -> Response:
        key = self.devices.add(name_for(request.headers.get("user-agent", "")))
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
