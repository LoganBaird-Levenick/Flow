"""A small client for Chrome's DevTools protocol, for what the daemon does by itself."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable
from typing import Any

from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as connect_websocket
from websockets.exceptions import WebSocketException

log = logging.getLogger("flow.devtools")

# What can go wrong when talking to a Chrome that may be busy, restarting or gone.
FAILURES = (OSError, ValueError, KeyError, IndexError, TimeoutError, WebSocketException)

Listener = Callable[[str, str, dict[str, Any]], None]  # session, method, params


class DevTools:
    """One connection for many commands, and for events."""

    def __init__(self, url: str, on_event: Listener | None = None) -> None:
        self.url = url
        self.on_event = on_event
        self._socket: ClientConnection | None = None
        self._reader: asyncio.Task[None] | None = None
        self._waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._last = 0

    async def __aenter__(self) -> DevTools:
        self._socket = await connect_websocket(self.url, max_size=None, open_timeout=10)
        self._reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    async def close(self) -> None:
        if self._socket is not None:
            with contextlib.suppress(*FAILURES):
                await self._socket.close()
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)

    async def closed(self) -> None:
        """Until the other side hangs up."""
        if self._reader is not None:
            await asyncio.wait([self._reader])

    async def _read(self) -> None:
        assert self._socket is not None
        try:
            async for message in self._socket:
                data = json.loads(message)
                if waiting := self._waiting.pop(data.get("id", 0), None):
                    if waiting.done():
                        continue
                    if "error" in data:
                        text = data["error"].get("message", "unknown error")
                        waiting.set_exception(ValueError(text))
                    else:
                        waiting.set_result(data["result"])
                elif self.on_event and "method" in data:
                    self.on_event(data.get("sessionId", ""), data["method"], data["params"])
        except WebSocketException:
            pass
        finally:
            for future in self._waiting.values():
                if not future.done():
                    future.set_exception(ValueError("Chrome closed the connection"))

    async def send(
        self, method: str, params: dict[str, Any] | None = None, *,
        session: str = "", timeout: float | None = 10,
    ) -> dict[str, Any]:  # fmt: skip
        assert self._socket is not None
        if self._reader is None or self._reader.done():
            raise ValueError("Chrome closed the connection")
        self._last += 1
        id = self._last
        message: dict[str, Any] = {"id": id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        future = self._waiting[id] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(timeout):
                await self._socket.send(json.dumps(message))
                return await future
        except TimeoutError:
            log.info("no answer to %s within %g seconds", method, timeout)
            raise TimeoutError(f"Chrome did not answer in time ({method})") from None
        finally:
            self._waiting.pop(id, None)

    async def call(
        self, function: str, *arguments: Any, session: str, context: int, gesture: bool = False,
        timeout: float = 10,
    ) -> Any:  # fmt: skip
        """Call a JavaScript function in one execution context, which may no longer exist.

        Arguments travel beside the code, never as a part of it.
        """
        reply = await self.send(
            "Runtime.callFunctionOn",
            {
                "functionDeclaration": function,
                "executionContextId": context,
                "arguments": [{"value": value} for value in arguments],
                "returnByValue": True,
                "awaitPromise": True,
                "userGesture": gesture,
            },
            session=session,
            timeout=timeout,
        )
        if "exceptionDetails" in reply:
            details = reply["exceptionDetails"]
            text = details.get("exception", {}).get("description") or details.get("text")
            raise ValueError(f"The page failed: {text}")
        return reply["result"].get("value")


async def devtools(url: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Send a single command."""
    async with DevTools(url) as chrome:
        return await chrome.send(method, params)
