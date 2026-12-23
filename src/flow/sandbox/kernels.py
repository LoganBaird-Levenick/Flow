"""Start, talk to, interrupt and replace REPL processes."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import json
import os
import secrets
import signal
import sys
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

START_TIMEOUT_S = 30
INTERRUPT_GRACE_S = 4
MAX_KERNELS = 24  # memory is the limit that counts: closing a browser closes its REPLs
MAX_KERNELS_PER_BROWSER = 3
EVENT_LINE_LIMIT = 32 * 1024 * 1024  # images travel as one line of base64


@dataclass(frozen=True)
class KernelConfig:
    workspace: Path
    home: Path | None = None  # None: inside the workspace
    cdp_url: str = "http://127.0.0.1:9222"
    uid: int | None = None  # None: run as the current user (development and tests)
    gid: int | None = None
    groups: tuple[int, ...] = ()
    lockdown: bool = True
    env: dict[str, str] = field(default_factory=dict)

    def environment(self) -> dict[str, str]:
        """A fresh environment: nothing of the daemon's own leaks into agent code."""
        home = self.home or self.workspace / ".home"
        return {
            "PATH": f"{home}/.local/bin:" + os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(home),
            "USER": "agent",
            "LANG": "C.UTF-8",
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),  # noqa: S108
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PIP_USER": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_ROOT_USER_ACTION": "ignore",
            "FLOW_CDP_URL": self.cdp_url,
            "FLOW_LOCKDOWN": "1" if self.lockdown else "0",
            **self.env,
        }


MAX_WAITING_S = 900  # that a cell may spend on sites which want a pause


class OutputLimiter:
    """Pass output through until a limit, then keep only a tail."""

    def __init__(self, limit: int) -> None:
        self.head_room = limit * 2 // 3
        self.tail_size = limit - self.head_room
        self.tail = ""
        self.dropped = 0

    def feed(self, text: str) -> str:
        head, rest = text[: self.head_room], text[self.head_room :]
        self.head_room -= len(head)
        if rest:
            self.tail += rest
            excess = len(self.tail) - self.tail_size
            if excess > 0:
                self.dropped += excess
                self.tail = self.tail[excess:]
        return head

    def finish(self) -> str:
        if not self.tail:
            return ""
        notice = f"\n… {self.dropped} characters omitted …\n" if self.dropped else ""
        return notice + self.tail


class KernelDied(Exception):
    pass


class Kernel:
    def __init__(self, config: KernelConfig) -> None:
        self.config = config
        self.process: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()
        self.last_used = time.monotonic()
        self._requests: Any = None
        self._events: asyncio.StreamReader | None = None
        self._event_transport: Any = None
        self._background = ""  # printed by threads while no cell was running
        self._interrupted = False

    @property
    def alive(self) -> bool:
        return self.process is not None and self.process.returncode is None

    async def start(self) -> None:
        request_read, request_write = os.pipe()
        event_read, event_write = os.pipe()
        config = self.config
        identity: dict[str, Any] = {}
        if config.uid is not None:
            identity = {"user": config.uid, "group": config.gid, "extra_groups": config.groups}

        try:
            self.process = await asyncio.create_subprocess_exec(
                # -P: a file called random.py in the workspace must not replace the real module.
                sys.executable, "-P", "-m", "flow.sandbox.kernel",
                str(request_read), str(event_write),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                pass_fds=(request_read, event_write),
                cwd=config.workspace,
                env=config.environment(),
                start_new_session=True,
                limit=1024 * 1024,
                **identity,
            )  # fmt: skip
        finally:
            os.close(request_read)
            os.close(event_write)
        self._requests = os.fdopen(request_write, "w", encoding="utf-8")
        self._events = asyncio.StreamReader(limit=EVENT_LINE_LIMIT)
        protocol = asyncio.StreamReaderProtocol(self._events)
        self._event_transport, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: protocol, os.fdopen(event_read, "rb")
        )
        try:
            ready = await asyncio.wait_for(self._events.readline(), START_TIMEOUT_S)
        except TimeoutError:
            ready = b""
        if not ready:
            assert self.process.stdout is not None
            self._kill()
            detail = (await self.process.stdout.read(4000)).decode(errors="replace").strip()
            await self.close()
            raise KernelDied(f"The Python REPL did not start. {detail}")

    async def execute(
        self, code: str, *, timeout: float, limit: int, observe: bool, cited: int = 0,
        details: dict[str, Any] | None = None, pace: str = "normal",
        pauses: dict[str, float] | None = None, engines: Sequence[str] = (),
    ) -> AsyncIterator[dict[str, Any]]:  # fmt: skip
        """Run a cell. Yields `output` and `image` events, then exactly one `done`."""
        assert self.process is not None and self.process.stdout is not None
        assert self._events is not None
        started = time.monotonic()
        self._interrupted = False
        marker = secrets.token_hex(12)
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        limiter = OutputLimiter(limit)
        request = {
            "code": code, "marker": marker, "limit": limit, "observe": observe, "cited": cited,
            "details": details, "pace": pace, "pauses": pauses or {},
            "engines": list(engines),
        }  # fmt: skip
        readers = [
            asyncio.create_task(self._read_output(marker, queue)),
            asyncio.create_task(self._read_events(queue)),
        ]
        timed_out = False
        done: dict[str, Any] | None = None
        output_complete = False
        deadline = started + timeout
        waited = 0.0  # because a site wanted it. That does not count.
        try:
            try:
                await asyncio.to_thread(self._send, request)
            except (BrokenPipeError, ValueError):
                queue.put_nowait(("eof", None))
            while done is None or not output_complete:
                remaining = deadline - time.monotonic()
                try:
                    kind, value = await asyncio.wait_for(queue.get(), max(0.0, remaining))
                except TimeoutError:
                    if done is not None:  # finished, but a child still holds the pipe
                        break
                    if timed_out or self._interrupted:  # the interrupt was ignored
                        self._kill()
                        deadline = time.monotonic() + 5
                        continue
                    timed_out = True
                    self.interrupt()
                    deadline = time.monotonic() + INTERRUPT_GRACE_S
                    continue
                if kind == "output":
                    if text := limiter.feed(value):
                        yield {"type": "output", "text": text}
                elif kind == "output-end":
                    output_complete = True
                elif kind == "event" and value["type"] == "done":
                    done = value
                    deadline = time.monotonic() + 1
                elif kind == "event":
                    if value["type"] == "waiting" and not timed_out and not self._interrupted:
                        more = min(max(0.0, float(value["seconds"])), MAX_WAITING_S - waited)
                        waited, deadline = waited + more, deadline + more
                    yield value
                elif kind == "eof":
                    break
                if self._interrupted and not timed_out and done is None:
                    deadline = min(deadline, time.monotonic() + INTERRUPT_GRACE_S)
        finally:
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            self.last_used = time.monotonic()

        if tail := limiter.finish():
            yield {"type": "output", "text": tail}
        result = {
            "type": "done",
            "status": done["status"] if done else "died",
            "state": done.get("state") if done else None,
            "variables": done.get("variables", []) if done else [],
            "duration": round(time.monotonic() - started, 2),
        }
        if timed_out and result["status"] == "interrupted":
            result["status"] = "timeout"
        if done is None:
            result["status"] = "timeout-died" if timed_out else "died"
            await self.close()
        yield result

    def _send(self, request: dict[str, Any]) -> None:
        self._requests.write(json.dumps(request) + "\n")
        self._requests.flush()

    async def _read_output(self, marker: str, queue: asyncio.Queue[tuple[str, Any]]) -> None:
        assert self.process is not None and self.process.stdout is not None
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        end = f"\x1e{marker}\x1e"
        pending = self._background
        self._background = ""
        while True:
            if end in pending:
                before, _, after = pending.partition(end)
                self._background = after
                if before:
                    queue.put_nowait(("output", before))
                queue.put_nowait(("output-end", None))
                return
            # Hold back anything that could be the start of the marker.
            cut = pending.rfind("\x1e")
            ready = pending if cut < 0 or len(pending) - cut > len(end) else pending[:cut]
            if ready:
                queue.put_nowait(("output", ready))
                pending = pending[len(ready) :]
            chunk = await self.process.stdout.read(65536)
            if not chunk:
                if pending:
                    queue.put_nowait(("output", pending))
                queue.put_nowait(("eof", None))
                return
            pending += decoder.decode(chunk)

    async def _read_events(self, queue: asyncio.Queue[tuple[str, Any]]) -> None:
        assert self._events is not None
        while line := await self._events.readline():
            event = json.loads(line)
            queue.put_nowait(("event", event))
            if event["type"] == "done":
                return
        queue.put_nowait(("eof", None))

    def interrupt(self) -> None:
        self._interrupted = True
        if self.alive:
            assert self.process is not None
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.process.pid, signal.SIGINT)

    def _kill(self) -> None:
        if self.process is not None:
            # A Mac refuses for a process that has ended but has not been waited for.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.process.pid, signal.SIGKILL)

    async def close(self) -> None:
        self._kill()
        if self.process is not None:
            await self.process.wait()
        if self._requests is not None:
            with contextlib.suppress(OSError):
                self._requests.close()
        if self._event_transport is not None:
            self._event_transport.close()


class KernelPool:
    """REPLs by session id. The least recently used one makes room for a new one."""

    def __init__(self, config: KernelConfig) -> None:
        self.config = config
        self.kernels: OrderedDict[str, Kernel] = OrderedDict()
        self._starting = asyncio.Lock()

    async def _get(self, name: str, config: KernelConfig) -> tuple[Kernel, bool]:
        """The kernel for a session, and whether it had to be started."""
        async with self._starting:
            kernel = self.kernels.get(name)
            if kernel is not None and kernel.alive and kernel.config == config:
                self.kernels.move_to_end(name)
                return kernel, False
            if kernel is not None:  # it crashed, or the session moved to another browser
                await self.kernels.pop(name).close()
            idle = [n for n, k in self.kernels.items() if not k.lock.locked()]
            neighbours = [n for n in idle if self.kernels[n].config == config]
            if len(neighbours) >= MAX_KERNELS_PER_BROWSER:
                await self.kernels.pop(neighbours[0]).close()
            elif len(self.kernels) >= MAX_KERNELS and idle:
                await self.kernels.pop(idle[0]).close()
            kernel = Kernel(config)
            await kernel.start()
            self.kernels[name] = kernel
            return kernel, True

    async def execute(
        self, name: str, code: str, *, timeout: float = 120, limit: int = 12_000,
        observe: bool = True, config: KernelConfig | None = None, cited: int = 0,
        details: dict[str, Any] | None = None, pace: str = "normal",
        pauses: dict[str, float] | None = None, engines: Sequence[str] = (),
    ) -> AsyncIterator[dict[str, Any]]:  # fmt: skip
        try:
            kernel, fresh = await self._get(name, config or self.config)
        except KernelDied as error:
            yield {"type": "output", "text": str(error)}
            yield {"type": "done", "status": "died", "state": None, "variables": [], "duration": 0}
            return
        async with kernel.lock:
            yield {"type": "start", "fresh": fresh}
            async for event in kernel.execute(
                code, timeout=timeout, limit=limit, observe=observe, cited=cited, details=details,
                pace=pace, pauses=pauses, engines=engines,
            ):  # fmt: skip
                yield event

    def interrupt(self, name: str) -> bool:
        kernel = self.kernels.get(name)
        if kernel is None or not kernel.lock.locked():
            return False
        kernel.interrupt()
        return True

    async def remove(self, name: str) -> None:
        kernel = self.kernels.pop(name, None)
        if kernel is not None:
            await kernel.close()

    async def remove_all(self, config: KernelConfig) -> None:
        """Close the REPLs of a browser."""
        for name in [n for n, k in self.kernels.items() if k.config == config]:
            await self.remove(name)

    async def close(self) -> None:
        for name in list(self.kernels):
            await self.remove(name)
