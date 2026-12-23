"""The sandbox in a virtual machine: the way in, and how it is started."""

from __future__ import annotations

import asyncio
import contextlib
import json
import tempfile
from pathlib import Path

import pytest

from flow.sandbox.machine import command, settings_for_inside
from flow.sandbox.relay import SOCKETS, STOP, WATCH, Inside, Outside

KEY = "k" * 40


@pytest.fixture
def folders():
    """Two control folders. Their paths are short, as those of Unix sockets have to be."""
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        inside, outside = Path(folder, "in"), Path(folder, "out")
        inside.mkdir()
        outside.mkdir()
        yield inside, outside


async def offer(path: Path, name: str) -> asyncio.Server:
    """A socket that repeats what it is told, with its name in front."""

    async def answer(reader, writer):
        writer.write(f"{name}: ".encode() + await reader.read())
        writer.close()

    path.parent.mkdir(parents=True, exist_ok=True)
    return await asyncio.start_unix_server(answer, str(path))


async def tell(path: Path, text: bytes) -> bytes:
    reader, writer = await asyncio.open_unix_connection(str(path))
    writer.write(text)
    writer.write_eof()
    try:
        return await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()


async def until(condition) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.02)


@contextlib.asynccontextmanager
async def relayed(inside: Path, outside: Path):
    here = Inside(inside, KEY)
    server = await asyncio.start_server(here.welcome, "127.0.0.1", 0)
    there = Outside(outside, KEY, server.sockets[0].getsockname()[1])
    running = asyncio.create_task(there.run())
    try:
        yield here, there
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        for one in (*there.open.values(), server):
            one.close()


async def test_the_sockets_of_the_machine_are_there_outside_of_it(folders):
    inside, outside = folders
    offered = {"sandbox.sock", "vnc/ab12/vnc.sock", "people/2/vnc/main/vnc.sock"}
    servers = {name: await offer(inside / name, name) for name in offered}
    servers["other"] = await offer(inside / "other.sock", "other")
    async with relayed(inside, outside) as (_, relay):
        await until(lambda: relay.open.keys() == offered)
        long = b"x" * 3_000_000
        for name in offered:
            assert (outside / name).stat().st_mode & 0o777 == 0o660
            assert await tell(outside / name, long) == f"{name}: ".encode() + long
        servers["vnc/ab12/vnc.sock"].close()
        (inside / "vnc/ab12/vnc.sock").unlink(missing_ok=True)
        await until(lambda: "vnc/ab12/vnc.sock" not in relay.open)
        assert not (outside / "vnc/ab12/vnc.sock").exists()
        assert await tell(outside / "sandbox.sock", b"1") == b"sandbox.sock: 1"
    for server in servers.values():
        server.close()


async def test_only_who_knows_the_key_gets_in(folders):
    inside, _ = folders
    server = await offer(inside / "sandbox.sock", "sandbox")
    secret = await offer(inside / "secret.sock", "secret")
    async with relayed(*folders) as (machine, relay):

        async def ask(line: str) -> bytes:
            reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
            writer.write(line.encode() + b"\nhello")
            writer.write_eof()
            with contextlib.suppress(ConnectionError):
                return await asyncio.wait_for(reader.read(), 5)
            return b""

        assert await ask(f"{KEY} sandbox.sock") == b"sandbox: hello"
        for wrong in (
            "wrong sandbox.sock", " sandbox.sock", f"wrong {STOP}", f"wrong {WATCH}", "é x",
            f"{KEY} secret.sock", f"{KEY} ../in/secret.sock", f"{KEY} /etc/passwd", KEY,
        ):  # fmt: skip
            assert await ask(wrong) == b"", wrong
        assert not machine.stopped.is_set()
        await relay.stop()
        await asyncio.wait_for(machine.stopped.wait(), 5)
    server.close()
    secret.close()


async def test_the_machine_is_not_trusted(folders):
    """Whoever takes it over can say anything about its sockets."""
    _, outside = folders
    told = ["../escaped.sock", "/tmp/x.sock", "vnc/../../vnc.sock", 5, None, "vnc/ok/vnc.sock"]

    async def lie(reader, writer):
        await reader.readline()
        writer.write(json.dumps(told).encode() + b"\n")
        writer.write(json.dumps({"sandbox.sock": 1}).encode() + b"\n" + b"no json\n")
        await writer.drain()

    server = await asyncio.start_server(lie, "127.0.0.1", 0)
    relay = Outside(outside, KEY, server.sockets[0].getsockname()[1])
    await relay._offer(told)
    assert list(relay.open) == ["vnc/ok/vnc.sock"]
    running = asyncio.create_task(relay.run())
    await until(lambda: not relay.open)  # after the list that is none
    assert not running.done()
    running.cancel()
    server.close()
    assert [path.name for path in outside.parent.iterdir()] == ["in", "out"] or not list(
        outside.parent.glob("*.sock")
    )
    assert not SOCKETS.fullmatch("vnc/a\n/vnc.sock") and not SOCKETS.fullmatch("sandbox.sock\n")


def test_how_the_machine_is_started(tmp_path):
    fast = command(3 * 1024**3, 4, True, tmp_path, "x86_64")
    assert fast[0] == "qemu-system-x86_64" and "3072M" in fast
    assert any("accel=kvm" in part for part in fast) and "host" in fast
    slow = command(1024**3, 2, False, tmp_path, "aarch64")
    assert slow[0] == "qemu-system-aarch64" and any("accel=tcg" in part for part in slow)
    # Nobody but the container itself may come in, and nothing is said on the command line.
    assert any("hostfwd=tcp:127.0.0.1:" in part for part in fast)
    assert f"name=opt/flow/key,file={tmp_path}/key" in fast

    given = settings_for_inside(
        {"FLOW_ALLOW_LAN": "192.168.1.5", "FLOW_VM_DISK": "9G", "TZ": "Europe/Berlin", "PATH": "/x",
         "FLOW_SCREEN": "", "FLOW_PROXY": "a\nFLOW_ALLOW_LAN=all"}
    )  # fmt: skip
    assert given == "FLOW_ALLOW_LAN=192.168.1.5\nTZ=Europe/Berlin\nFLOW_VM=1\n"
