"""Checks of a running Flow from the inside. Start it with ./flow up, then:

FLOW_TEST_DOCKER=1 uv run pytest tests/test_docker.py
"""

from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import threading
from pathlib import Path
from urllib.parse import urlsplit

import httpx2 as httpx
import pytest
from websockets.sync.client import connect

ROOT = Path(__file__).parent.parent
pytestmark = pytest.mark.skipif(
    not os.environ.get("FLOW_TEST_DOCKER"), reason="needs a running Flow and FLOW_TEST_DOCKER=1"
)


def compose(*arguments: str, check: bool = True) -> str:
    command = ["docker", "compose", *arguments]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 or not check, result.stderr
    return result.stdout.strip()


@pytest.fixture(scope="module")
def url() -> str:
    return compose("exec", "-T", "server", "flow", "url")


@pytest.fixture(scope="module")
def api(url):
    parts = urlsplit(url)
    token = parts.query.removeprefix("token=")
    headers = {"Authorization": f"Bearer {token}"}
    base = f"http://127.0.0.1:{parts.port}/api/"
    with httpx.Client(base_url=base, headers=headers, timeout=120) as client:
        yield client


@pytest.fixture(scope="module")
def repl(api):
    """Runs code the way the agent's code runs. Returns the last value, passed as JSON."""
    session = api.post("sessions", json={}).json()["id"]

    def run(code: str) -> object:
        result = api.post(f"sessions/{session}/run", json={"code": code}).json()
        assert result.get("status") == "ok", result
        lines = result["output"].strip().splitlines()
        return json.loads(lines[-1]) if lines else None

    run("import json, os, socket, subprocess, urllib.request")
    run("""
def blocked(host, port):
    try:
        socket.create_connection((host, port), timeout=5).close()
    except OSError as error:
        return type(error).__name__
    return False

def denied(action):
    try:
        action()
    except OSError as error:
        return error.errno
    return False
""")
    yield run
    api.delete(f"sessions/{session}")


def test_everything_is_up(api):
    status = api.get("status").json()
    assert status["live_view"] is True
    assert "Chrom" in status["sandbox"]["chrome"]
    assert status["sandbox"]["firewall"] == "on"


def test_the_ui_needs_the_token(url, api):
    parts = urlsplit(url)
    base = f"http://127.0.0.1:{parts.port}"
    assert httpx.get(f"{base}/api/status").status_code == 401
    assert httpx.get(f"{base}/login?token=wrong").status_code == 401
    assert "/static/app.js" in httpx.get(url, follow_redirects=True).text


def test_the_repl_has_no_privileges(repl):
    lines = repl("print(json.dumps(open('/proc/self/status').read().splitlines()))")
    status = dict(line.split(":\t", 1) for line in lines if ":\t" in line)
    assert status["Uid"].split() == ["1002"] * 4
    assert int(status["CapEff"], 16) == int(status["CapPrm"], 16) == 0
    assert int(status["CapInh"], 16) == int(status["CapAmb"], 16) == 0
    assert status["NoNewPrivs"] == "1"
    assert status["Seccomp"] == "2"
    assert repl("print(subprocess.run(['unshare', '--user', 'true']).returncode)") != 0


def test_nobody_can_change_the_firewall():
    status = compose("exec", "-T", "sandbox", "sh", "-c", "cat /proc/$(pgrep -of daemon)/status")
    fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
    net_admin = 1 << 12
    assert not int(fields["CapBnd"], 16) & net_admin
    assert not int(fields["CapEff"], 16) & net_admin


@pytest.mark.parametrize(
    "action",
    [
        "open('/etc/passwd', 'a')",
        "open('/usr/local/bin/x', 'w')",
        "os.listdir('/data/profile')",
        "os.listdir('/run/flow/control')",
        "socket.socket(socket.AF_UNIX).connect('/run/flow/control/sandbox.sock')",
        "open('/proc/1/environ').read()",
    ],
)
def test_out_of_reach_for_the_repl(repl, action):
    assert repl(f"print(json.dumps(denied(lambda: {action})))")


def test_no_secrets_in_the_sandbox(repl):
    names = repl("print(json.dumps(list(os.environ)))")
    assert not [name for name in names if "KEY" in name or "TOKEN" in name]


def test_this_machine_is_out_of_reach(repl):
    """Something that listens on the host: the server may use it, the sandbox may not."""
    listener = http.server.ThreadingHTTPServer(("0.0.0.0", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=listener.serve_forever, daemon=True).start()
    port = listener.server_address[1]
    networks = json.loads(
        subprocess.check_output(["docker", "network", "inspect", "flow_internet"], text=True)
    )
    gateway = networks[0]["IPAM"]["Config"][0]["Gateway"]
    try:
        check = f"import socket; socket.create_connection(('host.docker.internal', {port}), 5)"
        compose("exec", "-T", "server", "python", "-c", check)
        assert repl(f"print(json.dumps(blocked({gateway!r}, {port})))") == "ConnectionRefusedError"
        repl(f"""
try: goto('http://{gateway}:{port}/')
except Exception as error: print(json.dumps(str(error)))
""") or pytest.fail("Chrome opened the page")
    finally:
        listener.shutdown()


@pytest.mark.parametrize("host", ["169.254.169.254", "192.168.1.1", "10.0.0.1", "172.17.0.1"])
def test_private_addresses_are_blocked(repl, host):
    assert repl(f"print(json.dumps(blocked({host!r}, 80)))") == "ConnectionRefusedError"


def test_the_internet_is_reachable(repl):
    get = "urllib.request.urlopen('https://pypi.org/simple/six/', timeout=20).status"
    assert repl(f"print({get})") == 200


def test_chrome_uses_its_own_sandbox(api, repl):
    if not api.get("status").json()["sandbox"]["chrome_sandbox"]:
        pytest.skip("this host does not allow user namespaces")
    text = repl("goto('chrome://sandbox'); print(json.dumps(page.inner_text('body')))")
    assert "Namespace" in text
    assert "You are adequately sandboxed" in text


def test_files_travel_between_browser_repl_and_user(api, repl):
    """A site inside the sandbox offers a download, takes an upload, and the UI sees both."""
    repl("""
import functools, http.server, pathlib, threading
site = pathlib.Path('site'); site.mkdir(exist_ok=True)
(site / 'data.csv').write_text('a,b')
(site / 'index.html').write_text(
    '<title>Site</title><a href=data.csv download>Get it</a><input type=file aria-label=Pick>')
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_): pass
handler = functools.partial(Quiet, directory='site')
server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
goto(f'http://127.0.0.1:{server.server_address[1]}/')
pathlib.Path('downloads/data.csv').unlink(missing_ok=True)
page.get_by_text('Get it').click()
import time
for _ in range(50):
    if pathlib.Path('downloads/data.csv').exists(): break
    time.sleep(.1)
""")
    assert repl("print(json.dumps(open('downloads/data.csv').read()))") == "a,b"
    assert api.put("files/from-user.txt", content=b"hello").status_code == 200
    assert repl("print(json.dumps(open('from-user.txt').read()))") == "hello"
    code = (
        "page.set_input_files('input', 'from-user.txt')\n"
        "print(json.dumps(page.evaluate('document.querySelector(`input`).files[0].text()')))"
    )
    assert repl(code) == "hello"
    paths = {entry["path"] for entry in api.get("files").json()}
    assert {"downloads/data.csv", "from-user.txt"} <= paths
    assert api.get("files/downloads/data.csv").text == "a,b"
    for path in ("downloads/data.csv", "from-user.txt", "site"):
        assert api.delete(f"files/{path}").status_code == 204


def test_packages_can_be_installed(repl):
    repl("!pip install --quiet --force-reinstall cowsay")
    where = repl("import cowsay; print(json.dumps(cowsay.__file__))")
    assert where.startswith("/workspace/.home/")


def test_live_view(url):
    parts = urlsplit(url)
    headers = {"Authorization": f"Bearer {parts.query.removeprefix('token=')}"}
    address = f"ws://127.0.0.1:{parts.port}/api/vnc"
    with connect(address, additional_headers=headers, subprotocols=["binary"]) as socket_:
        assert socket_.recv(timeout=10) == b"RFB 003.008\n"


def test_the_port_is_not_published_to_the_network(url):
    port = urlsplit(url).port
    addresses = {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None)}
    for address in addresses:
        if not address.startswith("127.") and ":" not in address:
            with pytest.raises(OSError):
                socket.create_connection((address, port), timeout=3)
