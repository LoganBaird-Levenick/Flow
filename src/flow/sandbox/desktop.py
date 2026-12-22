"""Start, supervise and stop browsers: each one is a display, a window manager and a Chrome.

The main browser is always there and keeps its profile. Others are made for a task and thrown
away after it. Every browser has two Unix users of its own, one for Chrome and one for the
REPLs that drive it, so that an agent in one browser cannot get at the logins in another.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import pwd
import secrets
import shutil
import signal
import urllib.request
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect as connect_websocket
from websockets.exceptions import WebSocketException

from .kernels import KernelConfig

log = logging.getLogger("flow.desktop")

# Browser number n listens on CDP_PORT + n and shows on display :1 + n. The image has users,
# and the firewall has rules, for this many.
CDP_PORT = 9222
MAX_BROWSERS = 16
MAIN = "main"
MEMORY_PER_BROWSER = 600 * 2**20  # with its REPL, on ordinary pages
MEMORY_RESERVED = 1024 * 2**20


@dataclass(frozen=True)
class Identity:
    """The Unix user a program runs as. None: whoever runs the daemon (development)."""

    uid: int | None = None
    gid: int | None = None
    groups: tuple[int, ...] = ()

    def popen_args(self) -> dict[str, Any]:
        if self.uid is None:
            return {}
        return {"user": self.uid, "group": self.gid, "extra_groups": self.groups}


def identity_of(user: str) -> Identity:
    """Look a user up; only root can become somebody else."""
    if os.geteuid() != 0:
        return Identity()
    entry = pwd.getpwnam(user)
    return Identity(entry.pw_uid, entry.pw_gid, tuple(os.getgrouplist(user, entry.pw_gid)))


@dataclass(frozen=True)
class DesktopConfig:
    screen: str
    profile_dir: Path  # of the main browser
    workspace: Path
    control_dir: Path
    policy_dir: Path | None
    browsers_dir: Path = Path("/data/browsers")  # homes, and profiles of the other browsers
    max_browsers: int = 0  # 0: as many as the memory allows
    chrome: str = "chromium"
    chrome_sandbox: str = "auto"  # auto | require | off
    allowed_domains: tuple[str, ...] = ()
    blocked_domains: tuple[str, ...] = ()
    proxy: str = ""
    lan: bool = False


def chrome_policy(config: DesktopConfig) -> dict[str, Any]:
    """Enterprise policy: enforced by the browser itself, whoever is driving it."""
    policy: dict[str, Any] = {
        # Save downloads where both the human and the REPL can find them.
        "DownloadDirectory": str(config.workspace / "downloads"),
        "PromptForDownloadLocation": False,
        # Keep the browser quiet, both on screen and on the network.
        "AutofillAddressEnabled": False,
        "AutofillCreditCardEnabled": False,
        "BackgroundModeEnabled": False,
        "BookmarkBarEnabled": False,
        "BrowserSignin": 0,
        "DefaultBrowserSettingEnabled": False,
        "DefaultGeolocationSetting": 2,
        "DefaultNotificationsSetting": 2,
        "MetricsReportingEnabled": False,
        "NewTabPageLocation": "about:blank",
        "PasswordManagerEnabled": False,
        "PromotionsEnabled": False,
        "SearchSuggestEnabled": False,
        "ShowHomeButton": False,
        # Agents do try to click past certificate warnings. Devices at home often have
        # certificates of their own, so it stays possible where those can be reached.
        "SSLErrorOverrideAllowed": config.lan,
        "SyncDisabled": True,
        "TranslateEnabled": False,
        "UrlKeyedAnonymizedDataCollectionEnabled": False,
        "DefaultSearchProviderEnabled": True,
        "DefaultSearchProviderName": "DuckDuckGo",
        "DefaultSearchProviderSearchURL": "https://duckduckgo.com/?q={searchTerms}",
    }
    if config.blocked_domains:
        policy["URLBlocklist"] = list(config.blocked_domains)
    if config.allowed_domains:
        policy["URLBlocklist"] = ["*"]
        policy["URLAllowlist"] = ["about:blank", *config.allowed_domains]
    return policy


def chrome_command(
    config: DesktopConfig, sandboxed: bool, profile: Path, port: int = CDP_PORT
) -> list[str]:
    width, height = config.screen.split("x")
    command = [
        config.chrome,
        f"--user-data-dir={profile}",
        # DevTools listens on loopback only. Chrome refuses WebSocket connections from web
        # pages (they send an Origin header), so sites cannot reach it.
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--no-first-run",
        "--no-default-browser-check",
        "--password-store=basic",
        "--hide-crash-restore-bubble",
        "--disable-session-crashed-bubble",
        "--disable-backgrounding-occluded-windows",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--force-device-scale-factor=1",
        f"--window-size={width},{height}",
        "--window-position=0,0",
        "--start-maximized",
    ]
    if config.proxy:
        command.append(f"--proxy-server={config.proxy}")
    if not sandboxed:
        command += ["--no-sandbox", "--test-type"]  # --test-type hides the warning bar
    return [*command, "about:blank"]


class Service:
    """A program that is restarted whenever it exits."""

    def __init__(
        self,
        name: str,
        command: Callable[[], Sequence[str]],
        *,
        identity: Identity,
        env: dict[str, str],
        before: Callable[[], None] | None = None,
    ) -> None:
        self.name = name
        self.command = command
        self.identity = identity
        self.env = env
        self.before = before
        self.process: asyncio.subprocess.Process | None = None
        self.task: asyncio.Task[None] | None = None
        self.restarts = 0

    def start(self) -> None:
        self.task = asyncio.create_task(self._run(), name=f"service-{self.name}")

    async def _run(self) -> None:
        delay = 0.5
        while True:
            started = asyncio.get_running_loop().time()
            try:
                if self.before:
                    self.before()
                self.process = await asyncio.create_subprocess_exec(
                    *self.command(),
                    env=self.env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                    **self.identity.popen_args(),
                )
                assert self.process.stderr is not None
                tail = b""
                while chunk := await self.process.stderr.read(4096):
                    tail = (tail + chunk)[-2000:]
                code = await self.process.wait()
                detail = tail.decode(errors="replace").strip()
                log.warning("%s exited with status %s: %s", self.name, code, detail[-600:])
            except OSError as error:
                log.error("cannot start %s: %s", self.name, error)
            ran_for = asyncio.get_running_loop().time() - started
            delay = 0.5 if ran_for > 20 else min(delay * 2, 15)
            self.restarts += 1
            await asyncio.sleep(delay)

    async def stop(self, grace: float = 5) -> None:
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        if self.process and self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.send_signal(signal.SIGTERM)  # lets Chrome save its profile
            try:
                await asyncio.wait_for(self.process.wait(), grace)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)
                await self.process.wait()


async def until(check: Callable[[], Awaitable[bool]], timeout: float) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if await check():
            return True
        await asyncio.sleep(0.1)
    return False


class BrowserError(Exception):
    """A browser could not be started, or does not exist."""


class Browser:
    """One Chrome window on a display of its own."""

    def __init__(self, config: DesktopConfig, number: int, sandboxed: bool) -> None:
        self.config = config
        self.number = number
        self.sandboxed = sandboxed
        self.main = number == 0
        self.id = MAIN if self.main else secrets.token_hex(6)
        suffix = "" if self.main else str(number)
        self.identity = identity_of(f"browser{suffix}")
        self.agent = identity_of(f"agent{suffix}")
        self.folder = config.browsers_dir / (MAIN if self.main else str(number))
        self.profile = config.profile_dir if self.main else self.folder / "profile"
        self.port = CDP_PORT + number
        self.display = f":{number + 1}"
        self.xauthority = self.folder / "xauthority"
        self.vnc_socket = config.control_dir / "vnc" / self.id / "vnc.sock"
        self.kernel_config = KernelConfig(
            workspace=config.workspace,
            home=self.folder / "home",
            cdp_url=f"http://127.0.0.1:{self.port}",
            uid=self.agent.uid,
            gid=self.agent.gid,
            groups=self.agent.groups,
        )
        self.services: list[Service] = []

    def describe(self) -> dict[str, Any]:
        return {"id": self.id, "number": self.number, "main": self.main}

    # -- life -----------------------------------------------------------------------------

    async def start(self) -> None:
        self._prepare_folders()
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(self.profile),
            "XDG_RUNTIME_DIR": str(self.profile),
            "LANG": "C.UTF-8",
            "TZ": os.environ.get("TZ", "UTC"),
            "DISPLAY": self.display,
            "XAUTHORITY": str(self.xauthority),
        }

        def service(
            name: str,
            command: Callable[[], Sequence[str]],
            before: Callable[[], None] | None = None,
        ) -> None:
            label = f"{name} of browser {self.number}"
            new = Service(label, command, identity=self.identity, env=env, before=before)
            self.services.append(new)
            new.start()

        x_socket = Path(f"/tmp/.X11-unix/X{self.display[1:]}")  # noqa: S108
        service("display", self._display_command, self._clean_display)

        async def display_is_up() -> bool:
            return x_socket.exists()

        if not await until(display_is_up, 15):
            raise BrowserError("The display server did not come up.")
        if shutil.which("openbox"):
            service("window manager", lambda: ["openbox", "--config-file", OPENBOX_CONFIG])
        service("Chrome", self._chrome_command, self._prepare_profile)

        async def chrome_is_up() -> bool:
            return await self.version() is not None

        if not await until(chrome_is_up, 40):
            raise BrowserError("Chrome did not come up.")

    async def stop(self) -> None:
        for service in reversed(self.services):
            await service.stop(5 if self.main else 1)  # Chrome needs time to save a profile
        self.services.clear()
        if not self.main:
            await asyncio.to_thread(self._erase)

    def _prepare_folders(self) -> None:
        """Runs as root in folders that only root can change, so there are no links to follow."""
        self.folder.mkdir(parents=True, exist_ok=True)
        self.folder.chmod(0o711)
        # Without a secret, every local user may use a display: read the screen and the keys.
        self.xauthority.unlink(missing_ok=True)
        self.xauthority.touch(mode=0o400)
        self.xauthority.write_bytes(xauthority(self.display[1:], secrets.token_bytes(16)))
        if self.identity.uid is not None:
            os.chown(self.xauthority, self.identity.uid, self.identity.gid or -1)
        vnc = self.vnc_socket.parent
        vnc.mkdir(parents=True, exist_ok=True)
        for path, owner in (
            (self.profile, self.identity),
            (self.folder / "home", self.agent),
        ):
            path.mkdir(exist_ok=True)
            path.chmod(0o700)
            if owner.uid is not None:
                os.chown(path, owner.uid, owner.gid or -1)
        if self.identity.uid is not None:
            # The group is the control plane's. The setgid bit hands it on to the socket.
            os.chown(vnc, self.identity.uid, self.config.control_dir.stat().st_gid)
            vnc.chmod(0o2770)

    def _erase(self) -> None:
        """Leave nothing behind for the next browser with this number, and its users."""
        users = {i.uid for i in (self.identity, self.agent) if i.uid is not None}
        if users:
            _kill_all(users)
            for path in Path("/tmp").iterdir():  # noqa: S108
                with contextlib.suppress(OSError):
                    if path.lstat().st_uid in users:
                        shutil.rmtree(path) if path.is_dir() else path.unlink()
        shutil.rmtree(self.vnc_socket.parent, ignore_errors=True)
        shutil.rmtree(self.folder, ignore_errors=True)

    def _chrome_command(self) -> list[str]:
        command = chrome_command(self.config, self.sandboxed, self.profile, self.port)
        if not self.main:
            command.insert(-1, "--disk-cache-size=60000000")
        return command

    def _display_command(self) -> list[str]:
        return [
            "Xvnc", self.display,
            "-auth", str(self.xauthority),
            "-geometry", self.config.screen,
            "-depth", "24",
            # Only a Unix socket that the control plane can open. No TCP, so no password.
            "-rfbport", "-1",
            "-rfbunixpath", str(self.vnc_socket),
            "-rfbunixmode", "0660",
            "-SecurityTypes", "None",
            "-AlwaysShared",
            "-nolisten", "tcp",
            "-desktop", "Flow",
        ]  # fmt: skip

    def _clean_display(self) -> None:
        number = self.display[1:]
        for path in (Path(f"/tmp/.X{number}-lock"), Path(f"/tmp/.X11-unix/X{number}")):  # noqa: S108
            path.unlink(missing_ok=True)
        self.vnc_socket.unlink(missing_ok=True)

    def _prepare_profile(self) -> None:
        # Left behind when a container is killed; they name a host that no longer exists.
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            (self.profile / name).unlink(missing_ok=True)
        folder = self.profile / "Default"
        with contextlib.suppress(FileExistsError):
            folder.mkdir(mode=0o700)  # succeeds only for a new profile
            # No window buttons: without a task bar, a minimized window would be gone.
            preferences = folder / "Preferences"
            preferences.write_text(json.dumps({"browser": {"custom_chrome_frame": False}}))
            if self.identity.uid is not None:
                for path in (folder, preferences):
                    os.chown(path, self.identity.uid, self.identity.gid or -1)

    # -- DevTools -------------------------------------------------------------------------

    async def _get(self, path: str) -> Any:
        def get() -> Any:
            # An agent could wait for Chrome to stop and then answer on its port.
            if self.identity.uid is not None and _listener(self.port) != self.identity.uid:
                raise OSError("the port does not belong to this browser")
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=2) as reply:
                return json.load(reply)

        return await asyncio.to_thread(get)

    async def version(self) -> str | None:
        try:
            return (await self._get("/json/version"))["Browser"]
        except (OSError, ValueError):
            return None

    async def screenshot(self) -> bytes:
        """The active tab as a JPEG image."""
        try:
            pages = [t for t in await self._get("/json/list") if t["type"] == "page"]
            shot = await _devtools(
                pages[0]["webSocketDebuggerUrl"],
                "Page.captureScreenshot",
                {"format": "jpeg", "quality": 60, "optimizeForSpeed": True},
            )
            return base64.b64decode(shot["data"])
        except (OSError, ValueError, KeyError, IndexError, WebSocketException) as error:
            raise BrowserError(f"There is no picture of this browser: {error}") from None

    async def copy_logins(self, source: Browser) -> None:
        """Take over the cookies of another browser."""
        origin = (await source._get("/json/version"))["webSocketDebuggerUrl"]
        cookies = (await _devtools(origin, "Storage.getCookies", {}))["cookies"]
        if not cookies:
            return
        target = (await self._get("/json/version"))["webSocketDebuggerUrl"]
        prepared = [cookie_for_import(cookie) for cookie in cookies]
        try:
            await _devtools(target, "Storage.setCookies", {"cookies": prepared})
        except ValueError:  # one that Chrome does not like spoils the whole batch
            for cookie in prepared:
                with contextlib.suppress(ValueError):
                    await _devtools(target, "Storage.setCookies", {"cookies": [cookie]})


def xauthority(display: str, secret: bytes) -> bytes:
    """The content of an Xauthority file that opens one display on any host name."""
    fields = (b"", display.encode(), b"MIT-MAGIC-COOKIE-1", secret)
    return b"\xff\xff" + b"".join(len(f).to_bytes(2, "big") + f for f in fields)


def cookie_for_import(cookie: dict[str, Any]) -> dict[str, Any]:
    """From what Storage.getCookies returns to what Storage.setCookies takes."""
    names = (
        "name", "value", "path", "secure", "httpOnly", "sameSite", "priority",
        "sourceScheme", "sourcePort", "partitionKey",
    )  # fmt: skip
    result = {name: cookie[name] for name in names if name in cookie}
    if not cookie.get("session") and cookie.get("expires", -1) > 0:
        result["expires"] = cookie["expires"]
    if cookie["domain"].startswith("."):
        result["domain"] = cookie["domain"]
    else:  # for this very host. A domain would extend it to all subdomains.
        scheme = "https" if cookie.get("secure") else "http"
        result["url"] = f"{scheme}://{cookie['domain']}{cookie.get('path', '/')}"
    return result


async def _devtools(url: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    async with asyncio.timeout(10), connect_websocket(url, max_size=None) as socket:
        await socket.send(json.dumps({"id": 1, "method": method, "params": params}))
        async for message in socket:
            reply = json.loads(message)
            if reply.get("id") == 1:
                if "error" in reply:
                    raise ValueError(reply["error"].get("message", "unknown error"))
                return reply["result"]
    raise ValueError("Chrome closed the connection")


def _listener(port: int) -> int | None:
    """The user whose program listens on a local port."""
    wanted = f"0100007F:{port:04X}"
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        if fields[1] == wanted and fields[3] == "0A":
            return int(fields[7])
    return None


def _kill_all(users: set[int]) -> None:
    for _ in range(20):  # again, in case one of them is starting others
        found = False
        for process in Path("/proc").iterdir():
            if not process.name.isdigit():
                continue
            with contextlib.suppress(OSError, KeyError):
                lines = (process / "status").read_text().splitlines()
                status = dict(line.split(":\t", 1) for line in lines if ":\t" in line)
                if int(status["Uid"].split()[0]) in users and status["State"][0] != "Z":
                    found = True
                    os.kill(int(process.name), signal.SIGKILL)
        if not found:
            return


def browsers_that_fit() -> int:
    """How many browsers the container's memory is good for."""
    limit = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    for name in ("memory.max", "memory/memory.limit_in_bytes"):  # cgroups v2 and v1
        with contextlib.suppress(OSError, ValueError):  # "max" means no limit
            limit = min(limit, int((Path("/sys/fs/cgroup") / name).read_text()))
    return max(1, min(MAX_BROWSERS, (limit - MEMORY_RESERVED) // MEMORY_PER_BROWSER))


class Browsers:
    """All browsers of the sandbox."""

    def __init__(self, config: DesktopConfig) -> None:
        self.config = config
        self.sandboxed = False
        self.maximum = min(config.max_browsers or browsers_that_fit(), MAX_BROWSERS)
        self.browsers: dict[str, Browser] = {}
        self._numbers: set[int] = set()

    async def start(self) -> None:
        config = self.config
        self.sandboxed = await self._choose_sandbox()
        if config.policy_dir is not None:
            config.policy_dir.mkdir(parents=True, exist_ok=True)
            (config.policy_dir / "flow.json").write_text(
                json.dumps(chrome_policy(config), indent=2)
            )
        # What is left of the other browsers when the container was stopped.
        for root in (config.browsers_dir, config.control_dir / "vnc"):
            root.mkdir(parents=True, exist_ok=True)
            for path in root.iterdir():
                if path.name != MAIN:
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
        main = Browser(config, 0, self.sandboxed)
        self.browsers[MAIN] = main
        self._numbers.add(0)
        try:
            await main.start()
        except BrowserError as error:
            log.error("%s", error)  # its services keep trying

    async def stop(self) -> None:
        await asyncio.gather(*(browser.stop() for browser in self.browsers.values()))

    def get(self, id: str) -> Browser:
        if id not in self.browsers:
            raise BrowserError("This browser is closed.")
        return self.browsers[id]

    async def create(self, logins: bool = False) -> Browser:
        free = [n for n in range(1, self.maximum) if n not in self._numbers]
        if not free:
            raise BrowserError(f"No more than {self.maximum} browsers fit into the sandbox.")
        number = free[0]
        self._numbers.add(number)
        browser = Browser(self.config, number, self.sandboxed)
        try:
            await browser.start()
            if logins:
                try:
                    await browser.copy_logins(self.browsers[MAIN])
                except (OSError, ValueError, WebSocketException) as error:
                    log.warning("could not copy the logins: %s", error)
        except BaseException:
            await browser.stop()
            self._numbers.discard(number)
            raise
        self.browsers[browser.id] = browser
        return browser

    async def remove(self, id: str) -> None:
        browser = self.get(id)
        if browser.main:
            raise BrowserError("The main browser stays open.")
        del self.browsers[id]
        try:
            await browser.stop()
        finally:
            self._numbers.discard(browser.number)

    async def _choose_sandbox(self) -> bool:
        """Chrome's own sandbox needs user namespaces, which some hosts forbid."""
        if self.config.chrome_sandbox == "off":
            log.warning("Chrome's sandbox is switched off by configuration")
            return False
        probe = await asyncio.create_subprocess_exec(
            "unshare", "--user", "--pid", "--net", "--fork", "true",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            **identity_of("browser").popen_args(),
        )  # fmt: skip
        if await probe.wait() == 0:
            return True
        if self.config.chrome_sandbox == "require":
            raise SystemExit(
                "Chrome's sandbox needs unprivileged user namespaces, which this host does not "
                "allow. See docs/security.md, or set FLOW_CHROME_SANDBOX=off."
            )
        log.warning("user namespaces are not available: Chrome runs without its own sandbox")
        return False


OPENBOX_CONFIG = str(Path(__file__).parent / "openbox.xml")
