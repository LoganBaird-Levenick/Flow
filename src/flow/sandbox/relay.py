"""The way into the virtual machine: the control sockets inside of it, outside of it.

The server talks to the sandbox through Unix sockets in a shared folder. A virtual machine cannot
share those, so there is a program on both sides. `Inside` runs in the virtual machine, as root,
and connects to its sockets for whoever knows the key. `Outside` offers the same sockets in the
folder of the container, and passes on what goes through them. It does not trust what comes from
inside: only sockets with the names that Flow uses appear outside.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import re
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

log = logging.getLogger("flow.relay")

ADDRESS, PORT = "10.0.2.15", 7861  # what QEMU gives to its virtual machine
KEY_FILE = Path("/sys/firmware/qemu_fw_cfg/by_name/opt/flow/key/raw")  # only root can read it
SOCKETS = re.compile(r"sandbox\.sock|(people/[1-9]/)?vnc/[A-Za-z0-9_-]{1,64}/vnc\.sock")
MOST = 64  # sockets
WATCH, STOP = "!watch", "!stop"


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(1 << 16):
        writer.write(data)
        await writer.drain()
    with contextlib.suppress(OSError, RuntimeError):
        writer.write_eof()  # the other direction may go on


Side = tuple[asyncio.StreamReader, asyncio.StreamWriter]


async def join(one: Side, other: Side) -> None:
    """Pass everything on in both directions, until both are done or one breaks off."""
    ways = [
        asyncio.create_task(_copy(one[0], other[1])),
        asyncio.create_task(_copy(other[0], one[1])),
    ]
    try:
        await asyncio.wait(ways, return_when=asyncio.FIRST_EXCEPTION)
    finally:
        for way in ways:
            way.cancel()
        await asyncio.gather(*ways, return_exceptions=True)
        for _, writer in (one, other):
            writer.close()


class Inside:
    def __init__(self, folder: Path, key: str) -> None:
        self.folder = folder
        self.key = key
        self.stopped = asyncio.Event()

    def sockets(self) -> list[str]:
        names = (
            path.relative_to(self.folder).as_posix()
            for pattern in ("sandbox.sock", "vnc/*/vnc.sock", "people/*/vnc/*/vnc.sock")
            for path in self.folder.glob(pattern)
        )
        return sorted(name for name in names if SOCKETS.fullmatch(name))[:MOST]

    async def welcome(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(5):
                key, _, wanted = (await reader.readline()).decode().strip().partition(" ")
            if not hmac.compare_digest(key.encode(), self.key.encode()):
                return
            if wanted == STOP:
                self.stopped.set()
            elif wanted == WATCH:
                await self._tell(writer)
            elif SOCKETS.fullmatch(wanted):
                there = await asyncio.open_unix_connection(str(self.folder / wanted))
                await join((reader, writer), there)
        except (OSError, ValueError):  # a TimeoutError is an OSError
            pass
        finally:
            writer.close()

    async def _tell(self, writer: asyncio.StreamWriter) -> None:
        """Say which sockets there are, now and after each change."""
        told: list[str] | None = None
        while not writer.is_closing():
            if (names := await asyncio.to_thread(self.sockets)) != told:
                told = names
                writer.write(json.dumps(names).encode() + b"\n")
                await writer.drain()
            await asyncio.sleep(0.2)


class Outside:
    def __init__(self, folder: Path, key: str, port: int = PORT) -> None:
        self.folder = folder
        self.key = key
        self.port = port
        self.open: dict[str, asyncio.Server] = {}
        self._joined: set[asyncio.Task[None]] = set()

    async def _ask(self, wanted: str) -> Side:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(f"{self.key} {wanted}\n".encode())
        await writer.drain()
        return reader, writer

    async def run(self) -> None:
        """Offer the sockets for as long as the virtual machine does."""
        while True:
            with contextlib.suppress(OSError, ValueError):
                reader, writer = await self._ask(WATCH)
                try:
                    while line := await reader.readline():
                        await self._offer(json.loads(line))
                finally:
                    writer.close()
            await self._offer([])
            await asyncio.sleep(0.3)  # it is still starting, or has just stopped

    async def _offer(self, names: object) -> None:
        wanted = {
            name
            for name in (names if isinstance(names, list) else [])[:MOST]
            if isinstance(name, str) and SOCKETS.fullmatch(name)
        }
        for name in self.open.keys() - wanted:
            self.open.pop(name).close()
            (self.folder / name).unlink(missing_ok=True)
        for name in sorted(wanted - self.open.keys()):
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.unlink(missing_ok=True)
            self.open[name] = await asyncio.start_unix_server(self._welcome(name), str(path))
            path.chmod(0o660)  # for the group of the server, which is that of the folder

    def _welcome(
        self, name: str
    ) -> Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]:
        async def welcome(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                there = await self._ask(name)
            except OSError:
                writer.close()
                return
            with contextlib.suppress(OSError):
                await join((reader, writer), there)

        return welcome

    async def stop(self) -> None:
        """Ask the virtual machine to shut down."""
        with contextlib.suppress(OSError):
            _, writer = await self._ask(STOP)
            writer.close()


async def main() -> None:
    """In the virtual machine. Ends when it is asked to stop."""
    inside = Inside(Path("/run/flow/control"), KEY_FILE.read_text().strip())
    server = await asyncio.start_server(inside.welcome, ADDRESS, PORT)
    async with server:
        await inside.stopped.wait()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    asyncio.run(main())
