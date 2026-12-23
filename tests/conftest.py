from __future__ import annotations

import functools
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

# http.server asks for the name of the address it listens on. That can take half a minute on a Mac.
socket.getfqdn = lambda name="": name or "localhost"

CHROME_CANDIDATES = (
    os.environ.get("FLOW_TEST_CHROME", ""),
    "chromium",
    "google-chrome",
    "/opt/pw-browsers/chromium",
)


# In a process of its own, because Playwright refuses to do this next to a running event loop.
PLAYWRIGHTS_OWN = """
from playwright.sync_api import sync_playwright
with sync_playwright() as playwright:
    print(playwright.chromium.executable_path)
"""


@functools.cache
def find_chrome() -> str | None:
    asked = subprocess.run([sys.executable, "-c", PLAYWRIGHTS_OWN], capture_output=True, text=True)
    candidates = (CHROME_CANDIDATES[0], asked.stdout.strip(), *CHROME_CANDIDATES[1:])
    return next((path for c in candidates if c and (path := shutil.which(c))), None)


@pytest.fixture(scope="session")
def chrome(tmp_path_factory: pytest.TempPathFactory) -> str:
    """A headless Chrome; yields its DevTools URL."""
    binary = find_chrome()
    if binary is None:
        pytest.skip("Chrome is not installed")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen(
        [
            binary,
            "--headless=new",
            "--no-sandbox",
            "--no-first-run",
            "--disable-background-networking",
            "--disable-back-forward-cache",  # as in Flow's own browsers
            "--window-size=1280,900",
            f"--user-data-dir={tmp_path_factory.mktemp('chrome')}",
            f"--remote-debugging-port={port}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    for _ in range(300):
        try:
            urllib.request.urlopen(f"{url}/json/version", timeout=1).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        process.kill()
        pytest.fail("Chrome did not start")
    yield url
    process.terminate()
    process.wait(10)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "workspace"
    (path / ".home").mkdir(parents=True)
    return path
