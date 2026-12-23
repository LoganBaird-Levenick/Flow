"""A page that is stuck does not keep the agent out."""

from __future__ import annotations

import http.server
import json
import threading
import urllib.request

import pytest

from flow.sandbox import frozen
from flow.sandbox.devtools import DevTools
from flow.sandbox.frozen import close_frozen

from .test_browser import pool, site  # noqa: F401
from .test_kernel import run

SCRIPTS = {
    "/waits": "const ask = new XMLHttpRequest(); ask.open('GET', '/never', false); ask.send()",
    "/asks": "alert('Are you still there?')",
}


@pytest.fixture
def stuck():
    """Pages that stop responding shortly after they have loaded, without using the processor."""
    end = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/never":
                end.wait(120)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            script = f"<script>setTimeout(() => {{ {SCRIPTS[self.path]} }}, 200)</script>"
            self.wfile.write(script.encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    end.set()
    server.shutdown()


def socket_of(chrome: str) -> str:
    with urllib.request.urlopen(f"{chrome}/json/version") as reply:
        return json.load(reply)["webSocketDebuggerUrl"]


async def open_tabs(chrome: str, *addresses: str) -> None:
    async with DevTools(socket_of(chrome)) as connection:
        for address in addresses:
            await connection.send("Target.createTarget", {"url": address})


def addresses(chrome: str) -> list[str]:
    with urllib.request.urlopen(f"{chrome}/json/list") as reply:
        return [target["url"] for target in json.load(reply) if target["type"] == "page"]


async def test_the_agent_gets_in_although_pages_are_stuck(chrome, pool, site, stuck):  # noqa: F811
    both = [f"{stuck}{path}" for path in SCRIPTS]
    await open_tabs(chrome, f"{site}/index.html", *both)
    result = await run(pool, "import time; time.sleep(1)\nprint(len(context.pages))")
    assert result["status"] == "ok", result["output"]
    assert not set(both) & set(addresses(chrome))
    assert f"{site}/index.html" in addresses(chrome)  # a page that is fine stays
    for address in both:
        assert f"The page {address} did not respond any more" in json.dumps(result)
    assert (await run(pool, f"goto('{site}/index.html')\nprint(1)"))["status"] == "ok"


async def test_a_slow_computer_is_not_a_frozen_page(chrome, stuck, monkeypatch):
    """If not even a new tab answers, there is nothing to learn about the others."""
    await open_tabs(chrome, f"{stuck}/waits")
    before = sorted(addresses(chrome))
    wait_for = frozen._wait_for

    async def slow(connection, tab):
        await frozen.asyncio.sleep(1)
        await wait_for(connection, tab)

    monkeypatch.setattr(frozen, "_wait_for", slow)
    monkeypatch.setattr(frozen, "SLOWEST_S", 0.5)
    assert await close_frozen(chrome) == []
    assert sorted(addresses(chrome)) == before
    monkeypatch.undo()
    monkeypatch.setattr(frozen, "PATIENCE_S", 2)
    assert await close_frozen(chrome) == [f"{stuck}/waits"]
