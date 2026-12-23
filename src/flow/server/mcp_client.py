"""Speaks to other programs by the Model Context Protocol, to use their tools.

Since the version of July 2026 every request stands for itself and says which version it is in.
Before that, there was a greeting, and often a session. Both kinds are out there, so the new way
is tried first. See https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning.
"""

from __future__ import annotations

import base64
import contextlib
import itertools
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx2 as httpx

from .. import __version__
from .problems import Problem

log = logging.getLogger("flow.mcp_client")

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
MODERN_ERRORS = (-32020, -32021, -32022)  # only a program that knows the new way says these
UNSUPPORTED = -32022
CLIENT = {"name": "flow", "title": "Flow", "version": __version__}
META = "io.modelcontextprotocol/"
TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
ENCODED = re.compile(r"=\?base64\?.*\?=", re.S)
MAX_BYTES = 8_000_000
MAX_TOOLS = 300
TIMEOUT = httpx.Timeout(180, connect=10)


class ServiceError(Problem):
    """What went wrong, for the user and the agent."""


class NotSignedIn(ServiceError):
    """Without a valid key. `challenge` says where to get one."""

    def __init__(self, challenge: str = "") -> None:
        super().__init__("It wants you to sign in, or to give a key.")
        self.challenge = challenge


class _Refused(Exception):
    """An answer that is an error: from the protocol, or only from the web server."""

    def __init__(self, status: int, code: int = 0, message: str = "", data: Any = None) -> None:
        super().__init__(message or f"error {status}")
        self.status, self.code, self.message, self.data = status, code, message, data


class McpClient:
    """One program. `headers` gives what it wants to see with each request, such as a key."""

    def __init__(self, url: str, headers: Callable[[], Awaitable[dict[str, str]]]) -> None:
        self.url = url
        self.headers = headers
        self.version = ""  # not known yet
        self.session = ""
        self.ids = itertools.count(1)
        self.http = httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)

    async def close(self) -> None:
        await self.http.aclose()

    # -- what it can do -------------------------------------------------------------------

    async def tools(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        cursor = None
        while True:
            answer = await self._request("tools/list", {"cursor": cursor} if cursor else {})
            tools = answer.get("tools")
            found += [tool for tool in tools or [] if isinstance(tool, dict) and _usable(tool)]
            cursor = answer.get("nextCursor")
            if not cursor or len(found) >= MAX_TOOLS:
                return found[:MAX_TOOLS]

    async def call(
        self, name: str, arguments: dict[str, Any], schema: dict[str, Any]
    ) -> dict[str, Any]:
        """The result, as it came: {content, structuredContent, isError}."""
        params: dict[str, Any] = {"name": name, "arguments": arguments}
        for _ in range(4):
            result = await self._request("tools/call", params, _param_headers(schema, arguments))
            if result.get("resultType", "complete") == "complete":
                return result
            # It may ask for another try, but not for an answer: we have not offered to ask.
            if result.get("inputRequests") or "requestState" not in result:
                break
            params["requestState"] = result["requestState"]
        raise ServiceError("It has a question that Flow cannot pass on.")

    # -- requests, in the way that the program understands --------------------------------

    async def _request(
        self, method: str, params: dict[str, Any], headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        try:
            if not self.version:
                return await self._first(method, params, headers)
            try:
                return await self._send(method, params, headers)
            except _Refused as error:
                # A session does not last for ever, and an update can bring the new way.
                if self.version == MODERN or error.status not in (400, 404):
                    raise
                self.version = ""
                return await self._first(method, params, headers)
        except _Refused as error:
            if error.message:
                raise ServiceError(f"It says: {error.message[:500]}") from None
            if error.status in (404, 405):
                raise ServiceError("There is no MCP server at this address.") from None
            raise ServiceError(f"It answered with the error {error.status}.") from None
        except httpx.TimeoutException:
            raise ServiceError("It did not answer in time.") from None
        except (httpx.HTTPError, httpx.InvalidURL, OSError) as error:
            raise ServiceError(f"It cannot be reached: {error}") from None

    async def _first(
        self, method: str, params: dict[str, Any], headers: dict[str, str] | None
    ) -> dict[str, Any]:
        """Find out which version it speaks."""
        self.version, self.session = MODERN, ""
        try:
            return await self._send(method, params, headers)
        except _Refused as error:
            if error.code in MODERN_ERRORS:
                known = error.data.get("supported") if isinstance(error.data, dict) else None
                if error.code != UNSUPPORTED or not set(known or []) & set(LEGACY):
                    self.version = ""
                    raise
            self.version = ""
        except BaseException:
            self.version = ""
            raise
        await self._greet()
        return await self._send(method, params)

    async def _greet(self) -> None:
        hello = {"protocolVersion": LEGACY[0], "capabilities": {}, "clientInfo": CLIENT}
        answer = await self._send("initialize", hello)
        version = str(answer.get("protocolVersion") or LEGACY[0])
        self.version = version if version in LEGACY else LEGACY[-1]
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def _send(
        self, method: str, params: dict[str, Any], headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        id, extra = next(self.ids), {}
        if self.version == MODERN:
            meta = {"protocolVersion": MODERN, "clientInfo": CLIENT, "clientCapabilities": {}}
            params = {**params, "_meta": {META + name: value for name, value in meta.items()}}
            extra = {"Mcp-Method": method, **(headers or {})}
            if "name" in params:
                extra["Mcp-Name"] = as_header(params["name"])
        message = {"jsonrpc": "2.0", "id": id, "method": method, "params": params}
        answer = await self._post(message, extra)
        if answer is None:
            raise _Refused(0, message="nothing")
        if isinstance(error := answer.get("error"), dict):
            code = error.get("code")
            raise _Refused(
                200, code if isinstance(code, int) else 0, str(error.get("message") or "an error"),
                error.get("data"),
            )  # fmt: skip
        result = answer.get("result")
        return result if isinstance(result, dict) else {}

    async def _post(
        self, message: dict[str, Any], extra: dict[str, str] | None = None
    ) -> dict[str, Any] | None:
        """Send a message. Returns the answer to it, or nothing if none is expected."""
        headers = {
            "Accept": "application/json, text/event-stream", "Content-Type": "application/json",
            **(extra or {}), **await self.headers(),
        }  # fmt: skip
        if self.version:
            headers["MCP-Protocol-Version"] = self.version
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        body = json.dumps(message).encode()
        async with self.http.stream("POST", self.url, content=body, headers=headers) as response:
            if response.status_code == 401:
                raise NotSignedIn(response.headers.get("www-authenticate", ""))
            if message.get("method") == "initialize":
                self.session = response.headers.get("mcp-session-id", "")
            if response.is_redirect:
                raise ServiceError(
                    f"It has moved to {response.headers.get('location', 'another address')}."
                )
            stream = "text/event-stream" in response.headers.get("content-type", "")
            if stream and response.is_success:
                async for said in _events(response):
                    if said.get("id") == message.get("id") and "method" not in said:
                        return said
                    if said.get("method") == "ping" and "id" in said:
                        await self._pong(said["id"])
                raise ServiceError("It broke off without an answer.")
            said = _parse(await _read(response))
            if response.is_error:
                error = said.get("error") if said else None
                error = error if isinstance(error, dict) else {}
                code = error.get("code")
                raise _Refused(
                    response.status_code, code if isinstance(code, int) else 0,
                    str(error.get("message") or ""), error.get("data"),
                )  # fmt: skip
            if "id" in message and said is None:
                raise ServiceError("What answers at this address is not an MCP server.")
            return said

    async def _pong(self, id: Any) -> None:
        with contextlib.suppress(_Refused, ServiceError):
            await self._post({"jsonrpc": "2.0", "id": id, "result": {}})


async def _read(response: httpx.Response) -> bytes:
    data = b""
    async for piece in response.aiter_bytes():
        data += piece
        if len(data) > MAX_BYTES:
            raise ServiceError("Its answer is too long.")
    return data


def _parse(data: bytes) -> dict[str, Any] | None:
    try:
        said = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return said if isinstance(said, dict) else None


async def _events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """The messages in a stream of server-sent events."""
    data: list[str] = []
    size = 0
    async for line in response.aiter_lines():
        size += len(line)
        if size > MAX_BYTES:
            raise ServiceError("Its answer is too long.")
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line.strip() and data:
            if said := _parse("\n".join(data).encode()):
                yield said
            data = []
    if data and (said := _parse("\n".join(data).encode())):
        yield said


# -- values that also have to be in a header --------------------------------------------------


def as_header(value: Any) -> str:
    text = str(value).lower() if isinstance(value, bool) else str(value)
    plain = all(" " <= c <= "~" or c == "\t" for c in text)
    if plain and text == text.strip() and not ENCODED.fullmatch(text):
        return text
    return f"=?base64?{base64.b64encode(text.encode()).decode()}?="


def from_header(value: str) -> str:
    if ENCODED.fullmatch(value):
        with contextlib.suppress(ValueError):
            return base64.b64decode(value[9:-2], validate=True).decode()
    return value


def _marked(schema: Any, path: tuple[str, ...] = ()) -> list[tuple[str, tuple[str, ...], Any]]:
    """The parameters that belong into a header: (its name, where the value is, the type)."""
    found = []
    properties = schema.get("properties") if isinstance(schema, dict) else None
    for name, one in properties.items() if isinstance(properties, dict) else ():
        if isinstance(one, dict):
            if "x-mcp-header" in one:
                found.append((str(one["x-mcp-header"]), (*path, name), one.get("type")))
            found += _marked(one, (*path, name))
    return found


def _usable(tool: dict[str, Any]) -> bool:
    """A tool whose marks are wrong must not be used, says the protocol."""
    if not isinstance(tool.get("name"), str) or not tool["name"]:
        return False
    schema = tool.get("inputSchema")
    marks = _marked(schema)
    names = [name.lower() for name, _, _ in marks]
    good = (
        all(TOKEN.fullmatch(name) for name in names)
        and len(set(names)) == len(names)
        and all(type in ("string", "integer", "boolean") for _, _, type in marks)
        and json.dumps(schema).count('"x-mcp-header":') == len(marks)  # none in other places
    )
    if not good:
        log.warning("the tool %s has wrong x-mcp-header marks and is left out", tool["name"])
    return good


def _param_headers(schema: dict[str, Any], arguments: dict[str, Any]) -> dict[str, str]:
    headers = {}
    for name, path, _ in _marked(schema):
        value: Any = arguments
        for step in path:
            value = value.get(step) if isinstance(value, dict) else None
        if isinstance(value, str | int | bool):
            headers[f"Mcp-Param-{name}"] = as_header(value)
    return headers
