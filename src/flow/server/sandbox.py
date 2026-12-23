"""Client for the sandbox's control socket."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx2 as httpx

from ..sandbox.kernels import MAX_WAITING_S


class SandboxError(Exception):
    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status  # for the user: 4xx if something was wrong with the request


@dataclass
class CellResult:
    status: str = "died"  # ok | error | interrupted | timeout | timeout-died | died | waiting
    output: str = ""
    state: str | None = None  # the page after the cell, if the cell used the browser
    images: list[tuple[str, str]] = field(default_factory=list)  # (mime, base64)
    variables: list[str] = field(default_factory=list)
    duration: float = 0
    fresh: bool = False  # the REPL was started for this cell
    held: list[dict[str, Any]] = field(default_factory=list)  # clicks and visits to decide on
    stopped: dict[str, str] = field(default_factory=dict)  # sites that may only be read
    reports: list[dict[str, Any]] = field(default_factory=list)  # what report() was called with
    sources: list[dict[str, Any]] = field(default_factory=list)  # what cite() was called with
    walls: list[dict[str, Any]] = field(default_factory=list)  # what stands in the way in tabs
    missed: list[dict[str, Any]] = field(default_factory=list)  # pages that were not given out
    # What became of those two, see walls.py:
    again: bool = False  # it is worth another try
    blocked: str = ""  # why the result is not to be trusted
    until: float = 0  # when a site can be asked again


def _reason(response: httpx.Response) -> str:
    try:
        return response.json()["error"]
    except (ValueError, KeyError, TypeError):
        return response.text


def _file_url(path: str) -> str:
    # HTTP clients resolve dot segments, which would lead out of /files/.
    if not all(part not in ("", ".", "..") for part in path.split("/")):
        raise SandboxError(f"Not a valid file name: {path!r}")
    return f"/files/{quote(path)}"


class Sandbox:
    def __init__(
        self, control_dir: Path, transport: httpx.AsyncBaseTransport | None = None, place: int = 0
    ) -> None:
        self.socket = control_dir / "sandbox.sock"
        self.control_dir = control_dir
        self.transport = transport
        self.place = place  # 0 is the first person's. See flow.sandbox.people.
        self.http = httpx.AsyncClient(
            base_url=f"http://sandbox/people/{place}" if place else "http://sandbox",
            transport=transport or httpx.AsyncHTTPTransport(uds=str(self.socket)),
            timeout=httpx.Timeout(30, connect=5),
        )
        self._settling: asyncio.Task[None] | None = None
        # Sites that want to see a person: one task at a time asks the user, see walls.py.
        self.doors: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.opened: dict[str, float] = {}  # host -> when that was done

    async def close(self) -> None:
        if self._settling:
            self._settling.cancel()
        await self.http.aclose()

    # -- several people -------------------------------------------------------------------

    def of(self, place: int) -> Sandbox:
        """The part of the sandbox that belongs to another person."""
        return Sandbox(self.control_dir, self.transport, place)

    async def settle(self) -> None:
        """Have a browser and folders for this person, if they are not there."""
        await self.request("PUT", "", timeout=90)

    async def leave(self) -> None:
        """Erase everything that this person has in the sandbox."""
        await self.request("DELETE", "", timeout=90)

    async def request(self, method: str, path: str, **options: Any) -> httpx.Response:
        try:
            response = await self.http.request(method, path, **options)
        except httpx.HTTPError as error:
            raise SandboxError(f"The sandbox is not reachable: {error}") from None
        if response.status_code >= 400:
            status = response.status_code if response.status_code < 500 else 502
            raise SandboxError(_reason(response), status)
        return response

    async def health(self, patience: float = 5) -> dict[str, Any] | None:
        """None if it cannot be reached. That it is gone shows at once: patience is for a slow
        computer, which may stand still for a few seconds."""
        try:
            return (await self.request("GET", "/health", timeout=patience)).json()
        except SandboxError as error:
            settling = self._settling and not self._settling.done()
            if error.status == 404 and self.place and not settling:
                self._settling = asyncio.create_task(self._settle_again())
            return None

    async def _settle_again(self) -> None:
        """The sandbox has lost its folders, or never had them, as after moving house."""
        with contextlib.suppress(SandboxError):
            await self.settle()

    # -- browsers -------------------------------------------------------------------------

    async def create_browser(
        self, logins: bool = False, sites: Sequence[str] = (), login_sites: Sequence[str] = (),
        use_sites: Sequence[str] = (),
    ) -> str:  # fmt: skip
        body = {
            "logins": logins, "sites": list(sites), "login_sites": list(login_sites),
            "use_sites": list(use_sites),
        }  # fmt: skip
        response = await self.request("POST", "/browsers", json=body, timeout=90)
        return response.json()["id"]

    async def enter_code(self, id: str, site: str, code: str) -> dict[str, Any]:
        """Type a one-time code into the page of a site that asks for one."""
        path = f"/browsers/{quote(id, safe='')}/code"
        body = {"site": site, "code": code}
        return (await self.request("POST", path, json=body, timeout=90)).json()

    async def passkeys(self, wanted: list[dict[str, Any]] | None) -> dict[str, Any]:
        """Let the user's own window use these passkeys, and hear about new ones. None: stop."""
        if wanted is None:
            return (await self.request("DELETE", "/passkeys")).json()
        return (await self.request("PUT", "/passkeys", json={"passkeys": wanted})).json()

    async def changed_passkeys(self) -> dict[str, Any]:
        """Those that were made or used since the last time."""
        return (await self.request("GET", "/passkeys")).json()

    async def sign_in(self, id: str, login: dict[str, Any]) -> dict[str, Any]:
        """Type a saved password into a page. Closes the REPLs of this browser."""
        path = f"/browsers/{quote(id, safe='')}/sign_in"
        return (await self.request("POST", path, json=login, timeout=120)).json()

    async def decide(self, id: str, held: str, allowed: bool) -> bool:
        """Carry out a click that was held back, or drop it."""
        path = f"/browsers/{quote(id, safe='')}/held/{quote(held, safe='')}"
        return (await self.request("POST", path, json={"allowed": allowed})).json()["done"]

    # -- the user's browser ---------------------------------------------------------------

    async def settings(self) -> dict[str, Any]:
        return (await self.request("GET", "/settings")).json()

    async def change_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        return (await self.request("PUT", "/settings", json=values, timeout=90)).json()

    async def forget_passes(self) -> None:
        """Sites want to see again that the user is a person."""
        await self.request("DELETE", "/passes")

    async def profile(self) -> dict[str, Any]:
        """Settings, bookmarks and cookies, for a backup."""
        return (await self.request("GET", "/profile")).json()

    async def sites(self) -> list[dict[str, Any]]:
        return (await self.request("GET", "/cookies")).json()

    async def add_cookies(self, cookies: list[dict[str, Any]]) -> dict[str, int]:
        body = {"cookies": cookies}
        return (await self.request("PUT", "/cookies", json=body, timeout=120)).json()

    async def forget_site(self, site: str) -> None:
        await self.request("DELETE", f"/cookies/{quote(site, safe='')}", timeout=90)

    async def remove_browser(self, id: str) -> None:
        await self.request("DELETE", f"/browsers/{quote(id, safe='')}")

    async def walls(self, id: str) -> list[dict[str, Any]]:
        """What sites show instead of their pages, in the tabs of a browser."""
        path = f"/browsers/{quote(id, safe='')}/walls"
        return (await self.request("GET", path, timeout=15)).json()["walls"]

    async def screenshot(self, id: str) -> bytes:
        path = f"/browsers/{quote(id, safe='')}/screenshot"
        return (await self.request("GET", path, timeout=12)).content

    def vnc_socket(self, id: str) -> Path:
        own = self.control_dir / "people" / str(self.place) if self.place else self.control_dir
        return own / "vnc" / id / "vnc.sock"

    # -- REPLs ----------------------------------------------------------------------------

    async def execute(
        self,
        kernel: str,
        code: str,
        *,
        browser: str = "main",
        timeout: float = 120,
        limit: int = 12_000,
        observe: bool = True,
        guard: dict[str, Any] | None = None,
        cited: int = 0,
        details: dict[str, Any] | None = None,
        on_output: Callable[[str], Awaitable[None]] | None = None,
        on_wait: Callable[[dict[str, Any]], None] | None = None,
    ) -> CellResult:
        """Run a cell. Cancelling the call interrupts the cell.

        `cited` is how many sources the task has already, so that cite() can go on counting.
        `guard` are the rules for what is held back, see flow.sandbox.guard. Without them
        nothing is. `details` are what fill_details() may use, see flow.sandbox.details.
        """
        body = {
            "code": code, "browser": browser, "timeout": timeout, "limit": limit,
            "observe": observe, "guard": guard, "cited": cited, "details": details,
        }  # fmt: skip
        result = CellResult()
        parts: list[str] = []
        try:
            async with self.http.stream(
                "POST", f"/kernels/{kernel}/execute", json=body,
                timeout=httpx.Timeout(timeout + 60 + MAX_WAITING_S),
            ) as response:  # fmt: skip
                if response.status_code != 200:
                    await response.aread()
                    raise SandboxError(_reason(response))
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    event = json.loads(line)
                    match event["type"]:
                        case "start":
                            result.fresh = event["fresh"]
                        case "output":
                            parts.append(event["text"])
                            if on_output:
                                await on_output(event["text"])
                        case "image":
                            result.images.append((event["mime"], event["data"]))
                        case "held":
                            result.held.append({k: v for k, v in event.items() if k != "type"})
                        case "walls":
                            result.walls = event["walls"]
                        case "missed":
                            result.missed = event["pages"]
                        case "waiting" if on_wait:
                            on_wait(event)
                        case "stopped":
                            result.stopped = event["sites"]
                        case "report":
                            result.reports.append({k: event[k] for k in ("value", "alert")})
                        case "source":
                            result.sources.append({k: v for k, v in event.items() if k != "type"})
                        case "done":
                            result.status = event["status"]
                            result.state = event.get("state")
                            result.variables = event.get("variables") or []
                            result.duration = event.get("duration") or 0
        except httpx.HTTPError as error:
            raise SandboxError(f"The sandbox is not reachable: {error}") from None
        result.output = "".join(parts)
        return result

    async def remove_kernel(self, kernel: str) -> None:
        await self.request("DELETE", f"/kernels/{kernel}")

    async def list_files(self) -> list[dict[str, Any]]:
        return (await self.request("GET", "/files")).json()

    async def rows(
        self, name: str, content: AsyncIterator[bytes] | bytes, head: str = ""
    ) -> dict[str, Any]:
        """The rows of a table in a file: {"columns", "rows", "cut", "head"}."""
        response = await self.request(
            "POST", "/rows", params={"name": name, "head": head}, content=content, timeout=90
        )
        return response.json()

    async def put_file(self, path: str, content: AsyncIterator[bytes] | bytes) -> dict[str, Any]:
        response = await self.request("PUT", _file_url(path), content=content, timeout=600)
        return response.json()

    async def delete_file(self, path: str) -> None:
        await self.request("DELETE", _file_url(path))

    async def open_file(self, path: str) -> tuple[dict[str, str], AsyncIterator[bytes]]:
        """Headers and a stream of the content."""
        request = self.http.build_request("GET", _file_url(path))
        try:
            response = await self.http.send(request, stream=True)
        except httpx.HTTPError as error:
            raise SandboxError(f"The sandbox is not reachable: {error}") from None
        if response.status_code != 200:
            await response.aread()
            await response.aclose()
            raise SandboxError(response.text)

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_bytes():
                    yield chunk
            finally:
                await response.aclose()

        return dict(response.headers), body()
