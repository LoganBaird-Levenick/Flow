"""Run async Playwright behind a plain synchronous API.

Playwright's own sync API dies if a cell is interrupted (SIGINT lands inside its event
loop) and processes no events between cells. Here the async API runs on a background
thread instead, so:

* the REPL's main thread only ever waits on a future, which Ctrl-C interrupts cleanly;
* popups, dialogs and downloads are handled even while no cell is running;
* models can write `page.click(...)` or `await page.click(...)` and both work.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
from collections.abc import Callable
from typing import Any

MOST_HANDLERS = 500


class Bridge:
    """An asyncio loop on its own thread."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._serve, name="flow-bridge", daemon=True)
        self._thread.start()
        # Looks at a page that has just been opened. See BrowserSession.arrive().
        self.arrived: Callable[[Any, Any], Any] | None = None
        self.handlers: dict[Any, Any] = {}  # functions of the user -> what Playwright gets

    def _serve(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Call `fn` on the loop thread and wait for its (possibly awaitable) result."""
        if threading.current_thread() is self._thread:
            # Inside an event handler: waiting would deadlock the loop, so schedule instead.
            result = fn(*args, **kwargs)
            return asyncio.ensure_future(result) if inspect.isawaitable(result) else result

        async def run() -> Any:
            result = fn(*args, **kwargs)
            return await result if inspect.isawaitable(result) else result

        future = asyncio.run_coroutine_threadsafe(run(), self.loop)
        try:
            return future.result()
        except BaseException:
            future.cancel()
            raise


EVALUATE = ("evaluate", "evaluate_all", "evaluate_handle")
OPEN = ("goto", "reload", "go_back", "go_forward")


def _is_playwright(value: Any) -> bool:
    return type(value).__module__.split(".")[0] == "patchright" and not isinstance(
        value, BaseException
    )


class Proxy:
    """Synchronous view of an async Playwright object."""

    __slots__ = ("_bridge", "_target")

    def __init__(self, bridge: Bridge, target: Any) -> None:
        object.__setattr__(self, "_bridge", bridge)
        object.__setattr__(self, "_target", target)

    def _resolve(self) -> Any:
        return self._target

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        value = getattr(self._resolve(), name)
        if inspect.isawaitable(value):  # e.g. `download_info.value`
            value = self._bridge.call(lambda: value)
        return wrap(self._bridge, value)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._resolve(), name, unwrap(self._bridge, value))

    def __enter__(self) -> Any:
        return wrap(self._bridge, self._bridge.call(self._resolve().__aenter__))

    def __exit__(self, *exc: Any) -> Any:
        return self._bridge.call(self._resolve().__aexit__, *exc)

    def __eq__(self, other: object) -> bool:
        return self._resolve() == (other._resolve() if isinstance(other, Proxy) else other)

    def __hash__(self) -> int:
        return hash(self._resolve())

    def __repr__(self) -> str:
        return repr(self._resolve())

    def __dir__(self) -> list[str]:
        return dir(self._resolve())


class LazyProxy(Proxy):
    """A proxy whose target is looked up on every use, such as "the active tab"."""

    __slots__ = ()

    def _resolve(self) -> Any:
        return self._target()


def _in_the_page(name: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Code that is given to `page.evaluate()` may use the variables of the page.

    Flow's own scripts look at a page from a world beside it, where it cannot notice them.
    """
    return {"isolated_context": False, **kwargs} if name in EVALUATE else kwargs


def wrap(bridge: Bridge, value: Any) -> Any:
    """Turn Playwright values coming back to user code into synchronous proxies."""
    if isinstance(value, Proxy):
        return value
    if _is_playwright(value):
        return Proxy(bridge, value)
    if type(value) in (list, tuple):
        return type(value)(wrap(bridge, v) for v in value)
    if type(value) is dict:
        return {k: wrap(bridge, v) for k, v in value.items()}
    if inspect.ismethod(value) and _is_playwright(value.__self__):

        def method(*args: Any, **kwargs: Any) -> Any:
            args = tuple(unwrap(bridge, a) for a in args)
            kwargs = {k: unwrap(bridge, v) for k, v in kwargs.items()}
            kwargs = _in_the_page(value.__name__, kwargs)
            result = bridge.call(value, *args, **kwargs)
            opens = value.__name__ in OPEN and type(value.__self__).__name__ == "Page"
            if opens and bridge.arrived and threading.current_thread() is not bridge._thread:
                result = bridge.call(bridge.arrived, value.__self__, result)
            return wrap(bridge, result)

        method.__name__ = value.__name__
        method.__doc__ = value.__doc__
        return method
    return value


def unwrap(bridge: Bridge, value: Any) -> Any:
    """Turn arguments from user code into what Playwright expects."""
    if isinstance(value, Proxy):
        return value._resolve()
    if type(value) in (list, tuple):
        return type(value)(unwrap(bridge, v) for v in value)
    if type(value) is dict:
        return {k: unwrap(bridge, v) for k, v in value.items()}
    if inspect.isfunction(value) or inspect.ismethod(value):
        # An event handler. Playwright inspects its arity, so keep the signature visible. Always
        # the same one for the same function, or it could not be taken away again.
        handler = value
        if handler in bridge.handlers:
            return bridge.handlers[handler]

        def callback(*args: Any) -> Any:
            return unwrap(bridge, handler(*(wrap(bridge, a) for a in args)))

        callback.__signature__ = inspect.signature(handler)  # type: ignore[attr-defined]
        bridge.handlers[handler] = callback
        if len(bridge.handlers) > MOST_HANDLERS:
            del bridge.handlers[next(iter(bridge.handlers))]
        return callback
    return value
