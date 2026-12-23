"""Getting regular Chrome, with a small stand-in for the package and for Google."""

import asyncio
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flow.sandbox import chrome as chrome_module
from flow.sandbox.chrome import PROGRAM, Chrome

pytestmark = pytest.mark.skipif(not shutil.which("dpkg-deb"), reason="needs dpkg-deb")


def package(folder, version: str, says: str = "Google Chrome") -> bytes:
    root = folder / f"made-{version}"
    (root / "DEBIAN").mkdir(parents=True)
    (root / "DEBIAN" / "control").write_text(
        f"Package: chrome\nVersion: {version}\nArchitecture: all\nMaintainer: x\nDescription: x\n"
    )
    script = root / "DEBIAN" / "postinst"
    script.write_text("#!/bin/sh\ntouch /tmp/flow-must-not-happen\n")
    script.chmod(0o755)
    program = root / PROGRAM
    program.parent.mkdir(parents=True)
    program.write_text(f"#!/bin/sh\necho '{says} {version}'\n")
    program.chmod(0o755)
    program.with_name("chrome-sandbox").write_text("")
    program.with_name("chrome-sandbox").chmod(0o4755)
    subprocess.run(["dpkg-deb", "-b", root, folder / "x.deb"], check=True, capture_output=True)
    return (folder / "x.deb").read_bytes()


@pytest.fixture
def google():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.asked += 1
            body = self.server.body
            self.send_response(200 if body else 503)
            self.send_header("ETag", str(hash(body)))
            self.send_header("Content-Length", str(len(body) + self.server.missing))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.body, server.asked, server.missing = b"", 0, 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture
def chrome(tmp_path, google):
    (tmp_path / "chrome").mkdir()
    chrome = Chrome(tmp_path / "chrome", "chromium")
    chrome.source = f"http://127.0.0.1:{google.server_port}/chrome.deb"
    return chrome


async def test_chrome_comes_and_is_renewed(chrome, google, tmp_path):
    google.body = package(tmp_path, "1.0")
    assert chrome.path == "chromium"
    await asyncio.wait_for(chrome.start(), 20)
    first = chrome.path
    assert first.endswith(PROGRAM) and chrome.public()["trouble"] == ""
    helper = chrome.folder / "current" / "opt/google/chrome/chrome-sandbox"
    assert not helper.stat().st_mode & 0o4000  # nothing in there may become root
    assert not await chrome.refresh() and chrome.path == first  # there is nothing new

    google.body = package(tmp_path, "2.0")
    assert await chrome.refresh() and chrome.path != first
    assert shutil.which(first)  # a browser may still run with it
    await chrome.stop()
    again = Chrome(chrome.folder, "chromium")
    again.source = chrome.source
    await again.start()
    assert again.path == chrome.path and not shutil.which(first)
    await again.stop()


@pytest.mark.parametrize("wrong", ["down", "cut off", "something else"])
async def test_it_works_with_chromium_meanwhile(chrome, google, tmp_path, wrong):
    if wrong != "down":
        google.body = package(tmp_path, "1.0", "Google Chrome" if wrong == "cut off" else "Virus")
    google.missing = 10 if wrong == "cut off" else 0
    await asyncio.wait_for(chrome.start(), 20)
    assert chrome.path == "chromium" and chrome.trouble
    assert [path.name for path in chrome.folder.iterdir()] == []
    await chrome.stop()


async def test_a_slow_line_does_not_keep_anybody_waiting(chrome, monkeypatch):
    monkeypatch.setattr(chrome_module, "FIRST_WAIT_S", 0.2)

    async def refresh():
        chrome.done = 0.3
        await asyncio.sleep(60)

    monkeypatch.setattr(chrome, "refresh", refresh)
    await asyncio.wait_for(chrome.start(), 5)
    assert chrome.public() == {"wanted": True, "done": 0.3, "trouble": ""}
    await chrome.stop()


async def test_who_does_not_want_it():
    chrome = Chrome(None, "chromium")
    await chrome.start()
    assert chrome.path == "chromium" and not chrome.public()["wanted"]
    await chrome.stop()
