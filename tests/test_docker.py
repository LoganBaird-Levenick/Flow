"""Checks of a running Flow from the inside. Start it with ./flow up, then:

FLOW_TEST_DOCKER=1 uv run pytest tests/test_docker.py

After ./flow up --vm, it is FLOW_TEST_DOCKER=vm.
"""

from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx2 as httpx
import pytest
from websockets.sync.client import connect

ROOT = Path(__file__).parent.parent
pytestmark = pytest.mark.skipif(
    not os.environ.get("FLOW_TEST_DOCKER"), reason="needs a running Flow and FLOW_TEST_DOCKER=1"
)


MACHINE = os.environ.get("FLOW_TEST_DOCKER") == "vm"
looks_into_the_container = pytest.mark.skipif(
    MACHINE, reason="there is no way into the virtual machine to look around in it"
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
    yield from in_a_session(api, logins=True)


@pytest.fixture(scope="module")
def other(api, repl):
    """The same in another browser, that of a task without logins."""
    yield from in_a_session(api, logins=False)


HELPERS = """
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
"""


def in_a_session(api, logins, **options):
    session = api.post("sessions", json={"logins": logins, **options}).json()["id"]

    def run(code: str) -> object:
        result = api.post(f"sessions/{session}/run", json={"code": code}).json()
        assert result.get("status") == "ok", result.get("output") or result
        lines = result["output"].strip().splitlines()
        return json.loads(lines[-1]) if lines else None

    def prepare() -> None:
        run("import json, os, socket, subprocess, urllib.request")
        run(HELPERS)

    prepare()
    run.prepare = prepare
    run.session = session
    yield run
    api.delete(f"sessions/{session}")


CONNECT_TO_DISPLAY = """
def display(number):
    import struct
    with socket.socket(socket.AF_UNIX) as x:
        x.connect(f'/tmp/.X11-unix/X{number}')
        x.send(struct.pack('<BxHHHHxx', 0x6c, 11, 0, 0, 0))
        return x.recv(1)[0]  # 1: come in, 0: no
"""


def test_browsers_are_out_of_reach_for_each_other(repl, other):
    """An agent that a page has turned must not get at the logins in another browser."""
    for run in (repl, other):
        run(CONNECT_TO_DISPLAY)
    homes = [run("print(json.dumps(os.environ['HOME']))") for run in (repl, other)]
    ports = [run("print(os.environ['FLOW_CDP_URL'].split(':')[-1])") for run in (repl, other)]
    assert homes[0] != homes[1] and ports[0] != ports[1]
    for run, home, port, theirs, there in (
        (repl, homes[0], ports[0], homes[1], ports[1]),
        (other, homes[1], ports[1], homes[0], ports[0]),
    ):
        assert run(f"print(json.dumps(blocked('127.0.0.1', {port})))") is False
        assert run(f"print(json.dumps(blocked('127.0.0.1', {there})))") == "ConnectionRefusedError"
        assert run(f"print(json.dumps(denied(lambda: os.listdir({home!r}))))") is False
        assert run(f"print(json.dumps(denied(lambda: os.listdir({theirs!r}))))") == 13
        assert run(f"print(display({port} - 9221))") == run(f"print(display({there} - 9221))") == 0


def test_logins_are_copied_only_if_the_task_may_have_them(api, repl, other):
    cookie = "{'name': 'login', 'value': 'me', 'url': 'https://example.com/'}"
    read = "print(json.dumps([c['value'] for c in context.cookies('https://example.com/')]))"
    repl(f"context.add_cookies([{cookie}])")
    assert repl(read) == ["me"] and other(read) == []
    busy = threading.Thread(target=repl, args=("import time; time.sleep(6)",))
    busy.start()
    while not api.get("status").json()["main_browser"]["session"]:  # until it has the browser
        time.sleep(0.1)
    try:
        for run in in_a_session(api, logins=True):
            assert run(read) == ["me"]
            assert run("print(json.dumps(os.environ['HOME']))") != "/data/browsers/main/home"
            run(f"context.clear_cookies(); print(json.dumps({cookie}))")
    finally:
        busy.join()
    assert repl(read) == ["me"]
    repl("context.clear_cookies(name='login')")


@looks_into_the_container
def test_nothing_is_left_of_a_closed_browser(api, repl):
    users = "ps -eo uid= | sort -u; ls /data/browsers /run/flow/control/vnc; find /tmp -uid +1100"
    before = compose("exec", "-T", "sandbox", "sh", "-c", users)
    for run in in_a_session(api, logins=False):
        run("_ = subprocess.Popen(['sleep', '600'], start_new_session=True), open('/tmp/x', 'w')")
        assert compose("exec", "-T", "sandbox", "sh", "-c", users) != before
    assert compose("exec", "-T", "sandbox", "sh", "-c", users) == before


def test_the_settings_of_the_user_reach_every_browser(api):
    before = api.get("browser/settings").json()
    wanted = {
        "languages": ["pt-BR", "de"], "timezone": "Asia/Tokyo", "zoom": 150, "theme": "dark",
        "block_third_party_cookies": True,
    }  # fmt: skip
    look = """
goto('about:blank')
print(json.dumps(page.evaluate('''() => [
  navigator.languages, matchMedia("(prefers-color-scheme: dark)").matches,
  Intl.DateTimeFormat().resolvedOptions().timeZone]''')))"""
    try:
        assert api.put("browser/settings", json=wanted).status_code == 200
        for logins in (True, False):
            for run in in_a_session(api, logins=logins):
                languages, dark, zone = run(look)
                assert languages[:2] == ["pt-BR", "de"]  # Chrome adds English as the last resort
                assert dark and zone == "Asia/Tokyo"
    finally:
        restored = api.put("browser/settings", json={name: before[name] for name in wanted})
    assert restored.status_code == 200
    assert api.put("browser/settings", json={"timezone": "Mars/Base"}).status_code == 400


def test_what_the_extension_sends(url, api):
    """Its key opens one door only, and a login that it brings works in the browser."""
    parts = urlsplit(url)
    key = api.get("connections").json()["import_token"]
    headers = {"Authorization": f"Bearer {key}", "Origin": "chrome-extension://abc"}
    cookie = {
        "name": "sid", "value": "brought-over", "domain": ".example.com", "path": "/",
        "secure": True, "httpOnly": True, "sameSite": "lax", "session": True, "hostOnly": False,
    }  # fmt: skip
    read = "print(json.dumps([c['value'] for c in context.cookies('https://www.example.com/')]))"
    with httpx.Client(base_url=f"http://127.0.0.1:{parts.port}/api/", headers=headers) as extension:
        for path in ("status", "sessions", "connections", "logins", "browser/sites"):
            assert extension.get(path).status_code in (401, 403), path
        answer = extension.post("import", json={"cookies": [cookie]}, timeout=60).json()
        assert answer["cookies"] == {"added": 1, "refused": 0, "sites": 1}
        wrong = {"Authorization": f"Bearer {key[:-1]}x"}
        assert extension.post("import", json={}, headers=wrong).status_code in (401, 403)
    try:
        assert "example.com" in [site["site"] for site in api.get("browser/sites").json()]
        for logins in (True, False):
            for run in in_a_session(api, logins=logins):
                assert run(read) == (["brought-over"] if logins else [])
    finally:
        api.delete("browser/sites/example.com")
    assert "example.com" not in [site["site"] for site in api.get("browser/sites").json()]


def test_a_task_opens_only_its_sites(api):
    for run in in_a_session(api, logins=False, sites=["pypi.org"]):
        run("""
def opens(url):
    try:
        page.goto(url, timeout=20000)
    except Exception as error:
        return str(error).split()[1]
    return True
""")
        assert run("print(json.dumps(opens('https://pypi.org/')))") is True
        for address in ("https://example.com/", "http://example.com/", "file:///etc/passwd"):
            assert "ERR_BLOCKED" in run(f"print(json.dumps(opens({address!r})))"), address


def test_saved_logins_stay_in_the_server(api, repl):
    entry = {"site": "example.org", "username": "ada", "password": "correct-horse-battery"}
    id = api.post("logins", json=entry).json()["id"]
    try:
        assert entry["password"] not in api.get("logins").text
        command = ("sh", "-c", "grep -rl correct-horse-battery /data 2>/dev/null | wc -l")
        assert compose("exec", "-T", "server", *command) == "0"  # only encrypted
        assert compose("exec", "-T", "sandbox", *command) == "0"
        modes = compose("exec", "-T", "server", "sh", "-c", "stat -c %a /data/logins* /data/*key*")
        assert set(modes.split()) == {"600"}
    finally:
        api.delete(f"logins/{id}")


def test_passkeys_are_gone_before_the_agent_comes(api, repl):
    api.delete("passkeys")
    assert api.put("passkeys").json() == {"on": True, "new": [], "saved": 0}
    assert api.get("passkeys").json()["on"] is True
    repl.prepare()  # nothing that was running in this browser is left either
    assert api.get("passkeys").json()["on"] is False


def test_bitwardens_tool_is_there(api):
    where = compose("exec", "-T", "server", "sh", "-c", 'echo "$FLOW_AAC"; uname -m')
    tool, machine = where.split()
    assert api.get("manager").json() == {"can_ask": machine == "x86_64"}
    if machine == "x86_64":
        assert compose("exec", "-T", "server", tool, "--version").startswith("aac ")
        assert "Apache" in compose("exec", "-T", "server", "cat", "/opt/bitwarden/LICENSE")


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


@pytest.mark.skipif(not MACHINE, reason="needs ./flow up --vm")
def test_a_virtual_machine_of_its_own(api, repl):
    assert api.get("status").json()["sandbox"]["machine"] is True
    outside = compose("exec", "-T", "sandbox", "uname", "-r")
    inside = repl("print(json.dumps(os.uname().release))")
    assert "cloud" in inside and inside != outside
    # The way in is for the server, and the disk has everybody's logins.
    for host in ("10.0.2.15", "10.0.2.2", "127.0.0.1"):
        assert repl(f"print(json.dumps(blocked({host!r}, 7861)))")
    key = "/sys/firmware/qemu_fw_cfg/by_name/opt/flow/key/raw"
    for path in (key, "/dev/vdb", "/run/disk/all/profile", "/proc/kcore"):
        assert repl(f"print(json.dumps(denied(lambda: open({path!r}, 'rb').read(1))))") == 13, path
    # Whoever breaks out of it is in a program without any rights.
    look = "for p in /proc/[0-9]*; do grep -q ^qemu $p/comm && cat $p/status; done"
    status = dict(
        line.split(":\t", 1)
        for line in compose("exec", "-T", "sandbox", "bash", "-c", look, check=False).splitlines()
        if ":\t" in line
    )
    assert status["Uid"].split() == ["10002"] * 4 and status["NoNewPrivs"] == "1"
    assert all(int(status[f"Cap{of}"], 16) == 0 for of in ("Eff", "Prm", "Bnd", "Inh", "Amb"))


@looks_into_the_container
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


def test_ads_are_left_out(repl):
    answer = "body='x', content_type='text/html', headers={'access-control-allow-origin': '*'}"
    repl(f"page.route('**/*', lambda route: route.fulfill({answer}))\ngoto('https://news.test/')")
    try:
        for address, expected in (
            ("https://www.google-analytics.com/analytics.js", False),
            ("https://pictures.test/", True),
        ):
            script = f"fetch('{address}').then(() => true, () => false)"
            assert repl(f"print(json.dumps(page.evaluate({script!r})))") is expected, address
    finally:
        repl("page.unroute('**/*')")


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


def test_tasks_without_logins_have_files_of_their_own(api, repl, other):
    api.put("files/mine.txt", content=b"secret")
    api.put("files/without-logins/given.txt", content=b"for you")
    try:
        assert repl("print(json.dumps(os.getcwd()))") == "/private/workspace"
        assert other("print(json.dumps(os.getcwd()))") == "/without-logins"
        for path in ("/workspace", "/private", "/private/workspace/mine.txt"):
            assert other(f"print(json.dumps(denied(lambda: open({path!r}).read())))") == 13, path
        assert other("print(json.dumps(open('given.txt').read()))") == "for you"
        other("open('found.txt', 'w').write('from a page'); open('downloads/x', 'w').write('y')")
        paths = {entry["path"] for entry in api.get("files").json()}
        assert {"mine.txt", "without-logins/found.txt", "without-logins/downloads/x"} <= paths
        assert repl("print(json.dumps(open('/without-logins/found.txt').read()))") == "from a page"
        write = "lambda: open('/without-logins/found.txt', 'w')"
        assert repl(f"print(json.dumps(denied({write})))") == 13
    finally:
        for path in ("mine.txt", *("without-logins/" + n for n in ("given.txt", "found.txt"))):
            api.delete(f"files/{path}")
        api.delete("files/without-logins/downloads/x")


def test_reading_everywhere_and_sending_from_one_site(api):
    """A page of another site cannot even send a form to itself. The REPL has no network."""
    script = "fetch('/', {method: 'POST', body: 'x'}).then((r) => r.status, () => 'stopped')"
    for run in in_a_session(api, logins=False, use_sites=["localhost"]):
        run("""
import http.server, threading
class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.rfile.read(int(self.headers.get('Content-Length') or 0))
        self.send_response(200); self.send_header('Content-Type', 'text/html'); self.end_headers()
        self.wfile.write(b'<title>Read me</title>')
    do_POST = do_GET
    def log_message(self, *_): pass
server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Pages)
threading.Thread(target=server.serve_forever, daemon=True).start()
""")
        for host, status in (("127.0.0.1", "stopped"), ("localhost", 200)):
            run(f"goto(f'http://{host}:{{server.server_address[1]}}/')")
            assert run("print(json.dumps(page.title()))") == "Read me"
            assert run(f"print(json.dumps(page.evaluate({script!r})))") == status
        assert run("print(json.dumps(blocked('1.1.1.1', 443)))") == "ConnectionRefusedError"


def test_only_some_logins_come_along(api, repl):
    cookie = "[{'name': 'login', 'value': s, 'url': f'https://{s}/'}"
    repl(f"context.add_cookies({cookie} for s in ('example.com', 'example.org')])")
    read = "print(json.dumps(sorted(c['value'] for c in context.cookies())))"
    try:
        for run in in_a_session(api, logins=True, login_sites=["example.org"]):
            assert run(read) == ["example.org"]
    finally:
        repl("context.clear_cookies(name='login')")


def test_packages_can_be_installed(repl):
    repl("!pip install --quiet --force-reinstall cowsay")
    where = repl("import cowsay; print(json.dumps(cowsay.__file__))")
    assert where.startswith("/data/browsers/main/home/")


def test_live_view(url):
    parts = urlsplit(url)
    headers = {"Authorization": f"Bearer {parts.query.removeprefix('token=')}"}
    address = f"ws://127.0.0.1:{parts.port}/api/browsers/main/vnc"
    with connect(address, additional_headers=headers, subprotocols=["binary"]) as socket_:
        assert socket_.recv(timeout=10) == b"RFB 003.008\n"


def test_the_port_is_not_published_to_the_network(url):
    port = urlsplit(url).port
    addresses = {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None)}
    for address in addresses:
        if not address.startswith("127.") and ":" not in address:
            with pytest.raises(OSError):
                socket.create_connection((address, port), timeout=3)


# -- several people --------------------------------------------------------------------------

IN_THE_SANDBOX = ("exec", "-T", "sandbox", "sh", "-c")


@pytest.fixture(scope="module")
def anna(api, url):
    """Somebody else, who looks at Flow with a device of their own, and their id."""
    made = api.post("people", json={"name": "Test Anna", "me": "Tester"})
    assert made.status_code == 201, made.text
    id = made.json()["id"]
    parts = urlsplit(url)
    base = f"http://127.0.0.1:{parts.port}/api/"
    try:
        code = api.post(f"people/{id}/invitation", json={}).json()["code"]
        headers = {"Accept": "text/html"}  # a browser, with cookies instead of the token
        with httpx.Client(base_url=base, headers=headers, timeout=120) as client:
            assert client.post(f"{base[:-5]}/login", data={"code": code}).status_code == 303
            client.id = id
            yield client
    finally:
        assert api.delete(f"people/{id}").status_code == 204
        if not MACHINE:
            left = compose(*IN_THE_SANDBOX, "ls /people /run/flow/control/people")
            assert left.split() == ["/people:", "/run/flow/control/people:"]


def test_other_people_cannot_be_reached(api, anna, repl, other):
    status = anna.get("status").json()
    assert status["person"]["name"] == "Test Anna"
    assert [b["number"] for b in status["sandbox"]["browsers"]] == [16]
    anna.put("files/hers.txt", content=b"hers")
    api.put("files/mine.txt", content=b"mine")
    place = "/people/1/workspace"
    hers = next(runs := in_a_session(anna, logins=True))
    apart = next(guests := in_a_session(anna, logins=False))
    try:
        assert hers("print(json.dumps([os.getcwd(), os.getuid()]))") == [place, 1316]
        assert hers("print(json.dumps(open('hers.txt').read()))") == "hers"
        assert [file["path"] for file in anna.get("files").json()][:1] == ["hers.txt"]
        for run in (hers, apart, repl, other):
            run(CONNECT_TO_DISPLAY)
        paths = {
            hers: ("/private", "/private/workspace/mine.txt", "/data/browsers/main/home"),
            apart: ("/private/workspace/mine.txt", f"{place}/hers.txt", "/data/browsers/main/home"),
            repl: ("/people/1", f"{place}/hers.txt", "/people/1/browsers/main", "/people"),
            other: ("/people/1", f"{place}/hers.txt", "/people/1/without-logins"),
        }
        for run, closed in paths.items():
            for path in closed:
                assert run(f"print(json.dumps(denied(lambda: open({path!r}).read())))") == 13, path
        for run, number in ((hers, 0), (apart, 0), (apart, 16), (repl, 16), (other, 16)):
            assert run(f"print(json.dumps(blocked('127.0.0.1', {9222 + number})))"), number
            assert run(f"print(display({number + 1}))") == 0, number
        assert hers("print(display(17))") == 0  # no code of an agent reaches a screen
        # The network is closed for these users as well.
        for run in (hers, apart):
            assert run("print(json.dumps(blocked('172.17.0.1', 22)))"), "the host"
            assert run("print(json.dumps(blocked('10.0.0.1', 80)))")
            assert (
                run("print(urllib.request.urlopen('https://pypi.org/simple/six/').status)") == 200
            )
    finally:
        for generator in (runs, guests):
            next(generator, None)
        api.delete("files/mine.txt")


def test_logins_of_one_person_are_not_there_for_others(anna, repl):
    cookie = {"name": "login", "value": "hers", "url": "https://example.com/"}
    read = "print(json.dumps([c['value'] for c in context.cookies('https://example.com/')]))"
    for run in in_a_session(anna, logins=True):
        run(f"context.add_cookies([{cookie}])")
        assert run(read) == ["hers"] and repl(read) == []


def test_the_window_of_another_person(url, anna):
    port = urlsplit(url).port
    cookies = "; ".join(f"{key}={value}" for key, value in anna.cookies.items())
    with connect(
        f"ws://127.0.0.1:{port}/api/browsers/main/vnc", subprotocols=["binary"],
        additional_headers={"Cookie": cookies, "Origin": f"http://127.0.0.1:{port}"},
    ) as socket_:  # fmt: skip
        assert socket_.recv(timeout=10) == b"RFB 003.008\n"
    sockets = compose(*IN_THE_SANDBOX, "ls /run/flow/control/people/*/vnc")
    assert "main" in sockets.split()


# -- what works with programs of its own in the image -----------------------------------------


def test_looking_into_files(api):
    api.put("files/look.csv", content=b"name,price\nLamp,20\n")
    try:
        table = api.get("preview/look.csv").json()
        assert "Lamp" in json.dumps(table), table
        rows = api.post("rows/look", params={"name": "look.csv"}, content=b"name\nLamp\nDesk\n")
        assert rows.json()["count"] == 2, rows.text
    finally:
        api.delete("files/look.csv")
    script = (
        "import asyncio, pathlib; from flow.server.sandbox import Sandbox\n"
        "box = Sandbox(pathlib.Path('/run/flow/control'))\n"
        "made = asyncio.run(box.request('POST', '/pdf', content=b'<h1>Hello</h1>', timeout=90))\n"
        "print(made.content[:5].decode(), len(made.content) > 800)"
    )
    assert compose("exec", "-T", "server", "python", "-c", script) == "%PDF- True"


USER_AT_WORK = """
import http.server, sys, threading, time
from patchright.sync_api import sync_playwright

class Shop(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(
            b"<title>Shop</title><h1>Lamp</h1><p id=p>Price: 20 EUR</p>"
            b"<label>Name <input id=n></label><button type=button>Send</button>"
        )
    def log_message(self, *_): pass

shop = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Shop)
threading.Thread(target=shop.serve_forever, daemon=True).start()
with sync_playwright() as playwright:
    page = playwright.chromium.connect_over_cdp("http://127.0.0.1:9222").contexts[0].pages[0]
    page.goto(f"http://127.0.0.1:{shop.server_port}/")
    page.bring_to_front()
    print("ready", flush=True)
    for line in sys.stdin:
        time.sleep(1)
        if line.strip() == "price":
            box = page.locator("#p").bounding_box()
            page.mouse.move(box["x"] + 30, box["y"] + 6)
            time.sleep(1)
            page.mouse.click(box["x"] + 20, box["y"] + 8)
        else:
            page.locator("#n").click()
            page.keyboard.type("Ada")
            page.locator("button").click()
        time.sleep(1)
        print("done", flush=True)
"""


@looks_into_the_container  # to be the user, it needs a program in there
def test_what_the_user_clicks_is_understood(api):
    """Choosing a part of a page to watch, and noting what the user does."""
    command = ["docker", "compose", "exec", "-T", "sandbox", "python", "-c", USER_AT_WORK]
    user = subprocess.Popen(
        command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )

    def does(what: str) -> None:
        user.stdin.write(f"{what}\n")
        user.stdin.flush()
        assert user.stdout.readline() == "done\n"

    found = {}
    waiting = threading.Thread(
        target=lambda: found.update(api.post("browsers/main/pick").json()), daemon=True
    )
    try:
        assert user.stdout.readline() == "ready\n"
        waiting.start()
        does("price")
        waiting.join(20)
        assert "20 EUR" in json.dumps(found), found
        assert api.post("browsers/main/record").status_code == 200
        does("form")
        steps = json.dumps(api.get("browsers/main/record").json())
        assert "Ada" in steps and "Send" in steps, steps
    finally:
        api.delete("browsers/main/record")
        user.stdin.close()
        user.wait(20)


def test_the_browser_is_regular_chrome(api):
    """It comes from Google at the first start, and there is one for each kind of processor."""
    for _ in range(100):  # it may still be on its way
        sandbox = api.get("status").json()["sandbox"]
        if sandbox["regular"]["done"] is None:
            break
        time.sleep(1)
    assert sandbox["regular"]["trouble"] == "" and sandbox["regular"]["in_use"], sandbox["regular"]


def test_language_and_time_zone_reach_the_pages(api, repl):
    before = api.get("browser/settings").json()
    chosen = {"languages": ["de-DE", "en"], "timezone": "Europe/Berlin"}
    try:
        assert api.put("browser/settings", json=chosen).status_code == 200
        for run in in_a_session(api, logins=False):
            seen = run(
                "goto('about:blank'); print(json.dumps(page.evaluate('[[...navigator.languages], "
                "Intl.DateTimeFormat().resolvedOptions().timeZone]')))"
            )
            assert (seen[0][:2], seen[1]) == (["de-DE", "en"], "Europe/Berlin")
    finally:
        api.put("browser/settings", json={name: before[name] for name in chosen})
