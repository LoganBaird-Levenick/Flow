"""Client for the sandbox's control socket."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx2 as httpx


class SandboxError(Exception):
    pass


@dataclass
class CellResult:
    status: str = "died"  # ok | error | interrupted | timeout | timeout-died | died
    output: str = ""
    state: str | None = None  # the page after the cell, if the cell used the browser
    images: list[tuple[str, str]] = field(default_factory=list)  # (mime, base64)
    variables: list[str] = field(default_factory=list)
    duration: float = 0
    fresh: bool = False  # the REPL was started for this cell


def _file_url(path: str) -> str:
    # HTTP clients resolve dot segments, which would lead out of /files/.
    if not all(part not in ("", ".", "..") for part in path.split("/")):
        raise SandboxError(f"Not a valid file name: {path!r}")
    return f"/files/{quote(path)}"


class Sandbox:
    def __init__(
        self, control_dir: Path, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.socket = control_dir / "sandbox.sock"
        self.vnc_socket = control_dir / "vnc" / "vnc.sock"
        self.http = httpx.AsyncClient(
            base_url="http://sandbox",
            transport=transport or httpx.AsyncHTTPTransport(uds=str(self.socket)),
            timeout=httpx.Timeout(30, connect=5),
        )

    async def close(self) -> None:
        await self.http.aclose()

    async def request(self, method: str, path: str, **options: Any) -> httpx.Response:
        try:
            response = await self.http.request(method, path, **options)
        except httpx.HTTPError as error:
            raise SandboxError(f"The sandbox is not reachable: {error}") from None
        if response.status_code >= 400:
            raise SandboxError(response.text)
        return response

    async def health(self) -> dict[str, Any] | None:
        try:
            return (await self.request("GET", "/health", timeout=5)).json()
        except SandboxError:
            return None

    async def execute(
        self,
        kernel: str,
        code: str,
        *,
        timeout: float = 120,
        limit: int = 12_000,
        observe: bool = True,
        on_output: Callable[[str], Awaitable[None]] | None = None,
    ) -> CellResult:
        """Run a cell. Cancelling the call interrupts the cell."""
        body = {"code": code, "timeout": timeout, "limit": limit, "observe": observe}
        result = CellResult()
        parts: list[str] = []
        try:
            async with self.http.stream(
                "POST", f"/kernels/{kernel}/execute", json=body, timeout=httpx.Timeout(timeout + 60)
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise SandboxError(response.text)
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

    async def put_file(self, path: str, content: AsyncIterator[bytes]) -> dict[str, Any]:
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
