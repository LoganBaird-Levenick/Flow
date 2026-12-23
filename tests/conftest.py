from __future__ import annotations

import contextlib
import functools
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

logging.getLogger("flow").setLevel(logging.INFO)  # for the reports about tests that fail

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
def find_chrome(chromium: bool = False) -> str | None:
    """`chromium`: not Google Chrome, which takes no extensions from the command line."""
    asked = subprocess.run([sys.executable, "-c", PLAYWRIGHTS_OWN], capture_output=True, text=True)
    candidates = (CHROME_CANDIDATES[0], asked.stdout.strip(), *CHROME_CANDIDATES[1:])
    candidates = tuple(c for c in candidates if not (chromium and "google" in c))
    return next((path for c in candidates if c and (path := shutil.which(c))), None)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    """When a test with Chrome fails, tell what its processes are doing at that moment."""
    report = yield
    if report.when == "call" and report.failed and "chrome" in getattr(item, "fixturenames", ()):
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            report.sections.append(("Chrome's processes", processes()))
    return report


HUNG: list[str] = []


class TabsThatHang(logging.Handler):
    """On GitHub's Macs, a tab hangs now and then. Flow goes on with another one and the test
    passes, so look at once what the processes are doing, and tell it at the end."""

    def emit(self, record: logging.LogRecord) -> None:
        if "does not answer" in record.msg and len(HUNG) < 3:
            threading.Thread(target=lambda: HUNG.append(processes())).start()


logging.getLogger("flow.signin").addHandler(TabsThatHang())


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    for text in HUNG:
        terminalreporter.section("Chrome's processes when a tab did not answer")
        terminalreporter.write_line(text)


def processes() -> str:
    table = subprocess.run(
        ["ps", "-A", "-o", "pid=,stat=,%cpu=,etime=,command="],
        capture_output=True, text=True, timeout=10,
    ).stdout  # fmt: skip
    lines, pages = [f"load {os.getloadavg()}"], []
    for line in table.splitlines():
        if kind := re.search(r"--type=(\w[\w-]*)", line):
            pid, state, busy, age = line.split()[:4]
            lines.append(f"{pid} {kind[1]}: {state}, {busy} % busy, {age} old")
            if kind[1] == "renderer":
                pages.append(pid)
    if sys.platform == "darwin":  # where in the program they are
        for pid in pages[-4:]:
            sample = ["sudo", "-n", "sample", pid, "1", "-mayDie"]
            text = subprocess.run(sample, capture_output=True, text=True, timeout=30).stdout
            lines += [f"-- {pid}", *text.partition("Call graph:")[2].splitlines()[:45]]
    return "\n".join(lines)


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
            "--host-resolver-rules=MAP *.test 127.0.0.1",  # see gate.py
            "--no-proxy-server",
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
