"""The same manners for code that asks websites without a browser: requests, urllib and httpx.

This runs in the REPL, so code that wants to be rude can go around it. It is there for the many
scripts that are only quick.
"""

from __future__ import annotations

import asyncio
import http.client
import importlib.abc
import importlib.util
import threading
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

from .manners import Pace, is_local, seconds_in
from .pages import host_of
from .settings import site_of

PATIENCE_S = 600
FASTER = 4  # asking for data is lighter than a page with everything on it


class LightPace(Pace):
    def _distance(self, host: str, visits: Any, speed: str = "") -> tuple[float, float]:
        distance, spare = super()._distance(host, visits, speed)
        return distance / FASTER, spare


class Courtesy:
    def __init__(self, emit: Callable[..., None]) -> None:
        self.emit = emit
        self.pace: Pace = LightPace()
        self.asked: Counter[str] = Counter()  # site -> how often in this cell
        self.lock = threading.Lock()

    def begin_cell(self, speed: str, pauses: dict[str, float]) -> None:
        """What the browsers have found out."""
        self.pace.speed = speed
        self.asked.clear()
        for site, until in pauses.items():
            visits = self.pace._of(site)
            visits.until = max(visits.until, until)

    def end_cell(self) -> None:
        if self.asked:
            self.emit(type="asked", sites=dict(self.asked.most_common(20)))

    def before(self, host: str) -> float:
        """How long to wait before asking."""
        if not host or is_local(host):
            return 0
        with self.lock:
            wait = self.pace.wait(host, PATIENCE_S)
            self.asked[site_of(host)] += 1
        if wait > PATIENCE_S:
            until = time.strftime("%H:%M UTC", time.gmtime(time.time() + wait))
            raise ConnectionError(f"{host} wants to be left alone until {until}. Do not ask it.")
        if wait > 2:
            self.emit(type="waiting", host=host, seconds=round(wait, 1), why="limit")
        return wait

    def after(self, host: str, status: int, header: str | None) -> None:
        if is_local(host) or not (status == 429 or (status == 503 and header)):
            return
        with self.lock:
            until = self.pace.limited(host, seconds_in(header) if header else None)
        self.emit(type="limited", host=host, seconds=round(until - time.time(), 1))

    # -- where it gets in -----------------------------------------------------------------

    def attend(self) -> importlib.abc.MetaPathFinder:
        """From now on. Returns what has to look at imports, for libraries that come later."""
        connection: Any = http.client.HTTPConnection
        put, get = connection.putrequest, connection.getresponse

        def host_at(one: Any, url: str = "") -> str:
            return getattr(one, "_tunnel_host", None) or host_of(url) or one.host or ""

        def putrequest(one: Any, method: str, url: str, *rest: Any, **more: Any) -> Any:
            one.flow_host = host_at(one, url)
            time.sleep(self.before(one.flow_host))
            return put(one, method, url, *rest, **more)

        def getresponse(one: Any, *rest: Any, **more: Any) -> Any:
            answer = get(one, *rest, **more)
            self.after(
                getattr(one, "flow_host", ""), answer.status, answer.getheader("retry-after")
            )
            return answer

        connection.putrequest, connection.getresponse = putrequest, getresponse
        return Newcomers(self._httpx)

    def _httpx(self, module: Any) -> None:
        send, asend = module.Client.send, module.AsyncClient.send

        def sync(client: Any, request: Any, **options: Any) -> Any:
            host = request.url.host
            time.sleep(self.before(host))
            answer = send(client, request, **options)
            self.after(host, answer.status_code, answer.headers.get("retry-after"))
            return answer

        async def later(client: Any, request: Any, **options: Any) -> Any:
            host = request.url.host
            await asyncio.sleep(self.before(host))
            answer = await asend(client, request, **options)
            self.after(host, answer.status_code, answer.headers.get("retry-after"))
            return answer

        module.Client.send, module.AsyncClient.send = sync, later


class Newcomers(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Changes httpx right after somebody has imported it."""

    def __init__(self, change: Callable[[Any], None]) -> None:
        self.change = change
        self.loaders: dict[str, Any] = {}

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name not in ("httpx", "httpx2") or name in self.loaders:
            return None
        self.loaders[name] = None  # so that the next line does not end up here again
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            self.loaders.pop(name)
            return None
        self.loaders[name], spec.loader = spec.loader, self
        return spec

    def create_module(self, spec: Any) -> Any:
        return self.loaders[spec.name].create_module(spec)

    def exec_module(self, module: Any) -> None:
        self.loaders[module.__name__].exec_module(module)
        self.change(module)
