"""Start, supervise and stop browsers: each one is a display, a window manager and a Chrome.

The main browser is always there and keeps its profile. Others are made for a task and thrown
away after it. Every browser has two Unix users of its own, one for Chrome and one for the
REPLs that drive it, so that an agent in one browser cannot get at the logins in another.

A task without logins also has a folder of its own for files. What it brings home from unknown
sites does not lie next to what other tasks have fetched from the user's accounts.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import grp
import json
import logging
import os
import pwd
import secrets
import shutil
import signal
import subprocess
import time
import urllib.request
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import settings as browser_settings
from .chrome import Chrome
from .devtools import FAILURES, devtools
from .fence import Fence
from .guard import Guard, Rules, visit
from .kernels import KernelConfig
from .manners import Manners, Pace
from .memory import available, shortage
from .pages import host_of
from .passes import Passes, known
from .passkeys import Keyring, Passkey
from .settings import DEFAULTS, belongs, site_of
from .signin import Login, enter_code, sign_in

log = logging.getLogger("flow.desktop")

# Browser number n listens on CDP_PORT + n and shows on display :1 + n. The image has users,
# and the firewall has rules, for this many.
CDP_PORT = 9222
MAX_BROWSERS = 16
MAX_PEOPLE = 8  # the main browsers of those after the first have the numbers from 16 on
MAIN = "main"
MEMORY_PER_BROWSER = 600 * 2**20  # with its REPL, on ordinary pages
MEMORY_RESERVED = 1024 * 2**20
RENEW_S = 30
SLOW_S = 1.5  # Chrome usually answers within milliseconds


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


def as_visitor(identity: Identity) -> Identity:
    """The same user, but for the files of tasks without logins instead of all others."""
    if identity.uid is None:
        return identity
    own, other = (grp.getgrnam(name).gr_gid for name in ("workspace", "visitors"))
    return replace(identity, groups=tuple(other if g == own else g for g in identity.groups))


def member_groups(person: int) -> tuple[int, int, int]:
    """Of somebody who came after the first person: for their folder, for the files in it, and
    for the files of their tasks without logins. They have no names."""
    base = 2000 + 10 * person
    return base, base + 1, base + 2


def member(identity: Identity, person: int, visitor: bool = False) -> Identity:
    """The same user, but for the files of another person."""
    if identity.uid is None or not person:
        return identity
    own, files, visitors = member_groups(person)
    return replace(identity, groups=(identity.gid or 0, own, visitors if visitor else files))


@dataclass(frozen=True)
class DesktopConfig:
    screen: str
    profile_dir: Path  # of the main browser
    workspace: Path
    control_dir: Path
    policy_dir: Path | None
    browsers_dir: Path = Path("/data/browsers")  # homes, and profiles of the other browsers
    visitors_dir: Path | None = None  # files of tasks without logins. None: with all others
    max_browsers: int = 0  # 0: as many as the memory allows
    chrome: str = "chromium"
    regular: Chrome | None = None  # gets another one, which is used instead once it is there
    extensions_dir: Path | None = None  # what Chrome installs by itself, see docker/Dockerfile
    chrome_sandbox: str = "auto"  # auto | require | off
    allowed_domains: tuple[str, ...] = ()
    blocked_domains: tuple[str, ...] = ()
    proxy: str = ""
    lan: bool = False

    @property
    def program(self) -> str:
        return self.regular.path if self.regular else self.chrome


def chrome_command(
    config: DesktopConfig, sandboxed: bool, profile: Path, port: int = CDP_PORT,
    theme: str = "",
) -> list[str]:  # fmt: skip
    width, height = config.screen.split("x")
    command = [
        config.program,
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
        "--noerrdialogs",  # nobody may be there to close them, and Chrome would wait
        "--disable-backgrounding-occluded-windows",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        # A page that somebody left would keep what was typed into it, such as a password.
        "--disable-back-forward-cache",
        "--force-device-scale-factor=1",
        f"--window-size={width},{height}",
        "--window-position=0,0",
        "--start-maximized",
        "--disable-search-engine-choice-screen",  # there is a setting for it
        # There is no graphics card. Without this, pages find a browser that cannot do 3D at all,
        # which is rare among people, and maps and many charts stay empty.
        "--enable-unsafe-swiftshader",
    ]
    if config.proxy:
        command.append(f"--proxy-server={config.proxy}")
    if theme == "dark":
        command.append("--force-dark-mode")  # for Chrome itself. Pages follow the policy.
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
        env: Callable[[], dict[str, str]],
        folder: Path | None = None,
        before: Callable[[], None] | None = None,
    ) -> None:
        self.name = name
        self.command = command
        self.identity = identity
        self.env = env
        self.folder = folder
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
                    env=self.env(),
                    cwd=self.folder,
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


@contextlib.contextmanager
def responding() -> Iterator[None]:
    """Around everything that Chrome is asked for: it may hang, or be gone."""
    try:
        yield
    except FAILURES as error:
        raise BrowserError(f"The browser does not respond: {error}") from None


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

    def __init__(
        self, config: DesktopConfig, number: int, sandboxed: bool,
        settings: dict[str, Any] | None = None, sites: Sequence[str] = (),
        use_sites: Sequence[str] = (), logins: bool = True, person: int = 0,
        pace: Pace | None = None,
    ) -> None:  # fmt: skip
        self.config = config
        self.number = number
        self.sandboxed = sandboxed
        self.settings = settings or dict(DEFAULTS)
        self.sites = tuple(sites)  # the only ones it may open. Empty: all
        self.use_sites = tuple(use_sites)  # the only ones it may send something from. Empty: all
        self.main = number == main_number(person)
        self.id = MAIN if self.main else secrets.token_hex(6)
        suffix = str(number or "")
        self.identity = identity_of(f"browser{suffix}")
        # The firewall keeps users called "offline" away from the network, so that code in the
        # REPL cannot reach what the browser may not open or send.
        limited = bool(sites or use_sites)
        self.agent = identity_of(f"{'offline' if limited else 'agent'}{suffix}")
        self.workspace = config.workspace
        if not logins and config.visitors_dir is not None:
            self.workspace = config.visitors_dir
            self.identity, self.agent = as_visitor(self.identity), as_visitor(self.agent)
        visitor = self.workspace != config.workspace
        self.identity = member(self.identity, person, visitor)
        self.agent = member(self.agent, person, visitor)
        self.folder = config.browsers_dir / (MAIN if self.main else str(number))
        self.profile = config.profile_dir if self.main else self.folder / "profile"
        self.port = CDP_PORT + number
        self.display = f":{number + 1}"
        self.xauthority = self.folder / "xauthority"
        self.vnc_socket = config.control_dir / "vnc" / self.id / "vnc.sock"
        # Chrome looks for policy in its working directory. See docker/Dockerfile.
        self.policy = config.policy_dir / str(number) if config.policy_dir else None
        self.program = ""  # that it was started with
        self.kernel_config = KernelConfig(
            workspace=self.workspace,
            home=self.folder / "home",
            cdp_url=f"http://127.0.0.1:{self.port}",
            uid=self.agent.uid,
            gid=self.agent.gid,
            groups=self.agent.groups,
        )
        self.services: list[Service] = []
        self.new_bookmarks: dict[str, Any] = {}
        self.bookmarks_added = 0
        self.guard: Guard | None = None
        self.fence: Fence | None = None
        self.keyring: Keyring | None = None  # while the user works with passkeys
        self.logins = logins
        self.pace = pace or Pace()
        self.manners: Manners | None = None
        self.cells = 0  # that run in this browser at the moment
        self.walled: set[str] = set()  # sites whose check has not been passed yet
        self._watching: asyncio.Task[None] | None = None
        self._fencing: asyncio.Task[None] | None = None
        self.fenced = asyncio.Event()  # nothing is sent from pages that are only to be read
        if not self.use_sites:
            self.fenced.set()
        self.free = asyncio.Event()  # cells may run
        self.free.set()

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id, "number": self.number, "main": self.main, "sites": list(self.sites),
            "use_sites": list(self.use_sites),
        }  # fmt: skip

    # -- life -----------------------------------------------------------------------------

    async def start(self) -> None:
        self._prepare_folders()
        self.write_policy()

        def env() -> dict[str, str]:
            return {
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "HOME": str(self.profile),
                "XDG_RUNTIME_DIR": str(self.profile),
                "LANG": "C.UTF-8",
                "TZ": self.settings["timezone"] or os.environ.get("TZ", "UTC"),
                "DISPLAY": self.display,
                "XAUTHORITY": str(self.xauthority),
            }

        def service(
            name: str,
            command: Callable[[], Sequence[str]],
            before: Callable[[], None] | None = None,
        ) -> None:
            label = f"{name} of browser {self.number}"
            new = Service(
                label, command, identity=self.identity, env=env, folder=self.policy, before=before
            )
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

        await self._chrome_is_up()
        minded = asyncio.Event()
        self._watching = asyncio.create_task(self._keep_minded(minded), name=f"pace-{self.number}")
        with contextlib.suppress(TimeoutError):  # cells can do without
            async with asyncio.timeout(10):
                await minded.wait()
        if self.use_sites:
            self._fencing = asyncio.create_task(self._keep_fenced(), name=f"fence-{self.number}")
            async with asyncio.timeout(20):
                await self.fenced.wait()

    async def _keep_minded(self, minded: asyncio.Event) -> None:
        """Mind the manners, again after each restart of Chrome."""
        while True:
            manners = None
            with contextlib.suppress(*FAILURES):
                manners = Manners(
                    await self.address(), self.pace, lambda: self.cells > 0,
                    speed=lambda: self.settings["pace"],
                )  # fmt: skip
                await manners.open()
                self.manners = manners
                minded.set()
                await manners.closed()
            self.manners = None
            if manners:
                await manners.close()
            await asyncio.sleep(0.5)

    async def walls(self) -> list[dict[str, Any]]:
        """What stands in the way in the tabs, the active one first."""
        if self.manners is None:
            return []
        self.walled |= self.manners.checked
        self.manners.checked.clear()
        found = await self.manners.walls()
        with contextlib.suppress(*FAILURES):
            tabs = await self.pages()
            for tab in tabs:
                if (wall := found.get(tab["id"])) and wall["kind"] in ("check", "captcha"):
                    self.walled |= {site_of(host_of(tab["url"]))} if wall["whole"] else set()
            return [
                {**found[tab["id"]], "url": tab["url"], "active": tab is tabs[0]}
                for tab in tabs if tab["id"] in found
            ]  # fmt: skip
        return []

    async def passed(self, walls: list[dict[str, Any]]) -> set[str]:
        """Sites that have let this browser in after a check. Each is named once."""
        if not self.walled:
            return set()
        closed = {site_of(host_of(wall["url"])) for wall in walls if wall["whole"]}
        with contextlib.suppress(*FAILURES):
            here = {site_of(host_of(tab["url"])) for tab in await self.pages()}
            through = (self.walled & here) - closed
            self.walled -= through
            return through
        return set()

    def _is_checked(self, host: str) -> bool:
        """Whether a site is taking a look at the browser at the moment."""
        return bool(self.manners) and site_of(host) in self.manners.checked | self.walled

    async def _keep_fenced(self) -> None:
        """Put the fence up again whenever Chrome has been restarted."""
        while True:
            with contextlib.suppress(*FAILURES):
                self.fence = Fence(await self.address(), self.use_sites, self._is_checked)
                await self.fence.open()
                self.fenced.set()
                await self.fence.closed()
            self.fenced.clear()
            await asyncio.sleep(0.2)

    async def ready(self) -> None:
        """Until cells may run."""
        await self.free.wait()
        await self.fenced.wait()

    async def _chrome_is_up(self) -> None:
        async def answers() -> bool:
            return await self.version() is not None

        if not await until(answers, 40):
            raise BrowserError("Chrome did not come up.")

    async def unused(self) -> bool:
        """Whether nothing is open that somebody could be looking at."""
        empty = ("about:blank", "chrome://newtab/", "chrome://new-tab-page/")
        targets = await self._get("/json/list", 5)
        return all(one["url"] in empty for one in targets if one["type"] == "page")

    async def restart_chrome(self) -> None:
        """For settings that Chrome reads when it starts."""
        chrome = next(s for s in self.services if s.name.startswith("Chrome"))
        await chrome.stop()
        chrome.start()
        await asyncio.sleep(0.3)  # until the old one has let go of its port
        await self._chrome_is_up()

    async def stop(self) -> None:
        for task in (self._fencing, self._watching):
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        for watcher in (self.guard, self.fence, self.keyring, self.manners):
            if watcher:
                await watcher.close()
        for service in reversed(self.services):
            await service.stop(5 if self.main else 1)  # Chrome needs time to save a profile
        self.services.clear()
        if not self.main:
            await asyncio.to_thread(self.erase)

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

    def erase(self) -> None:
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
        if self.policy:
            shutil.rmtree(self.policy, ignore_errors=True)

    def write_policy(self) -> None:
        """Chrome notices a change within seconds."""
        if self.policy is None or self.config.policy_dir is None:
            return
        self.policy.mkdir(exist_ok=True)
        self.policy.chmod(0o755)
        for extra in self.config.policy_dir.glob("*.json"):  # from whoever runs the container
            shutil.copyfile(extra, self.policy / extra.name)
        partial = self.policy / "flow.new"
        rules = browser_settings.policy(
            self.config, self.settings, self.sites, self.workspace / "downloads"
        )
        partial.write_text(json.dumps(rules, indent=2))
        partial.chmod(0o644)
        partial.replace(self.policy / "flow.json")

    def _chrome_command(self) -> list[str]:
        self.program = self.config.program
        command = chrome_command(
            self.config, self.sandboxed, self.profile, self.port, self.settings["theme"]
        )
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
        change = browser_settings.preferences
        self._change("Preferences", lambda current: change(current, self.settings))
        if self.new_bookmarks:
            new, self.new_bookmarks = self.new_bookmarks, {}

            def add(current: dict[str, Any]) -> dict[str, Any]:
                current, self.bookmarks_added = browser_settings.add_bookmarks(current, new)
                return current

            self._change("Bookmarks", add)

    def _in_profile(self, name: str, script: str, text: str | None = None) -> str:
        """Run a script on a file in the profile, as the user it belongs to.

        That user could put a link in its place. Root must not follow it.
        """
        return self._as_user(script, str(self.profile / "Default" / name), text=text)

    def _as_user(self, script: str, *arguments: str, text: str | None = None) -> str:
        return subprocess.run(
            ["sh", "-c", script, "sh", *arguments],
            input=text, capture_output=True, text=True, timeout=10,
            **self.identity.popen_args(),
        ).stdout  # fmt: skip

    def _read(self, name: str) -> dict[str, Any]:
        return browser_settings.read_json(self._in_profile(name, 'cat -- "$1"'))

    def _change(self, name: str, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Change a JSON file in the profile."""
        write = 'umask 077; mkdir -p "${1%/*}"; cat > "$1.new" && mv -f -- "$1.new" "$1"'
        self._in_profile(name, write, json.dumps(change(self._read(name))))

    def bookmarks(self) -> dict[str, Any]:
        return browser_settings.export_bookmarks(self._read("Bookmarks"))

    # -- DevTools -------------------------------------------------------------------------

    async def _get(self, path: str, patience: float = 30) -> Any:
        """A slow computer may stand still for some seconds. That Chrome is gone shows at once."""
        began = time.monotonic()

        def get() -> Any:
            # An agent could wait for Chrome to stop and then answer on its port.
            if self.identity.uid is not None and _listener(self.port) != self.identity.uid:
                raise OSError("the port does not belong to this browser")
            address = f"http://127.0.0.1:{self.port}{path}"
            with urllib.request.urlopen(address, timeout=patience) as reply:
                return json.load(reply)

        try:
            return await asyncio.to_thread(get)
        finally:
            took = time.monotonic() - began
            if took > SLOW_S:
                log.warning("Chrome needed %.1f s for an answer. %s", took, shortage())

    async def version(self) -> str | None:
        try:
            return (await self._get("/json/version", patience=2))["Browser"]
        except (OSError, ValueError):
            return None

    async def screenshot(self) -> bytes:
        """The active tab as a JPEG image."""
        try:
            shot = await devtools(
                (await self.pages())[0]["webSocketDebuggerUrl"],
                "Page.captureScreenshot",
                {"format": "jpeg", "quality": 60, "optimizeForSpeed": True},
            )
            return base64.b64decode(shot["data"])
        except FAILURES as error:
            raise BrowserError(f"There is no picture of this browser: {error}") from None

    async def pages(self) -> list[dict[str, Any]]:
        """The tabs, the active one first."""
        return [t for t in await self._get("/json/list") if t["type"] == "page"]

    async def address(self) -> str:
        """Where DevTools takes commands for the whole browser."""
        return (await self._get("/json/version"))["webSocketDebuggerUrl"]

    # -- cookies --------------------------------------------------------------------------

    async def cookies(self) -> list[dict[str, Any]]:
        return (await devtools(await self.address(), "Storage.getCookies"))["cookies"]

    async def add_cookies(self, cookies: Iterable[dict[str, Any]]) -> int:
        """Returns how many of them Chrome accepted."""
        prepared = [cookie_for_import(cookie) for cookie in cookies]
        if not prepared:
            return 0
        address = await self.address()
        try:
            await devtools(address, "Storage.setCookies", {"cookies": prepared})
            return len(prepared)
        except ValueError:  # one that Chrome does not like spoils the whole batch
            done = 0
            for cookie in prepared:
                with contextlib.suppress(ValueError):
                    await devtools(address, "Storage.setCookies", {"cookies": [cookie]})
                    done += 1
            return done

    async def copy_logins(self, source: Browser, only: Sequence[str] = ()) -> None:
        """Take over the cookies of another browser, as far as this one may use them.

        `only` are the sites that the task is to be signed in to. Empty: all.
        """
        limits = [sites for sites in (self.sites, only) if sites]
        await self.add_cookies(
            cookie for cookie in await source.cookies()
            if all(any(belongs(cookie["domain"], site) for site in sites) for sites in limits)
        )  # fmt: skip

    async def known_sites(self) -> list[dict[str, Any]]:
        """Where this browser has cookies. A login is most likely among those marked `login`."""
        sites: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for cookie in await self.cookies():
            sites[site_of(cookie["domain"])].append(cookie)
        return [
            {
                "site": site, "cookies": len(cookies),
                # A site keeps the proof of a login where its own scripts cannot read it.
                "login": any(c["httpOnly"] and len(c["value"]) >= 16 for c in cookies),
                "expires": max((c.get("expires", -1) for c in cookies), default=-1),
            }
            for site, cookies in sorted(sites.items())
        ]  # fmt: skip

    async def forget(self, site: str) -> int:
        """Delete the cookies and other data of a site. That signs the user out here."""
        everything = await self.cookies()
        kept = [c for c in everything if site_of(c["domain"]) != site_of(site)]
        gone = [c for c in everything if site_of(c["domain"]) == site_of(site)]
        page = (await self.pages())[0]["webSocketDebuggerUrl"]
        for cookie in gone:
            where = {name: cookie[name] for name in ("name", "domain", "path")}
            if key := cookie.get("partitionKey"):
                where["partitionKey"] = key
            await devtools(page, "Network.deleteCookies", where)
        for host in {c["domain"].lstrip(".") for c in gone} | {site}:
            await devtools(
                page, "Storage.clearDataForOrigin",
                {"origin": f"https://{host}", "storageTypes": "local_storage,indexeddb,websql,"
                 "service_workers,cache_storage"},
            )  # fmt: skip
        return len(everything) - len(kept)

    # -- the agent ------------------------------------------------------------------------

    async def sign_in(self, login: Login) -> dict[str, Any]:
        """Sign in while no code of the agent can watch. Its REPLs have been closed before."""
        if self.agent.uid is not None:
            await asyncio.to_thread(_kill_all, {self.agent.uid})
        with responding():
            return await sign_in(await self.address(), await self.pages(), login)

    async def enter_code(self, site: str, code: str) -> dict[str, Any]:
        """The rest of signing in, after a code has come."""
        with responding():
            return await enter_code(await self.address(), await self.pages(), site, code)

    async def use_passkeys(self, passkeys: list[Passkey]) -> None:
        """Give the user's window a security key. It is gone before an agent gets in."""
        await self.put_passkeys_away()
        with responding():
            self.keyring = Keyring(await self.address(), passkeys)
            await self.keyring.open()

    async def put_passkeys_away(self) -> list[Passkey]:
        """Returns those that nobody has asked about yet."""
        keyring, self.keyring = self.keyring, None
        if keyring is None:
            return []
        await keyring.close()
        return keyring.take_changed()

    async def watch(
        self, on_held: Callable[[dict[str, Any]], None], rules: Rules | None = None
    ) -> Guard:
        """Begin to hold back what has to be decided."""
        if self.guard:
            await self.guard.close()
        with responding():
            self.guard = Guard(await self.address(), on_held, rules)
            await self.guard.arm()
        return self.guard

    async def sensitive_tabs(self, rules: Rules) -> list[dict[str, Any]]:
        """Tabs that an agent would see, although the user has to agree to that first."""
        found: dict[str, dict[str, Any]] = {}
        with responding():
            for tab in await self.pages():
                host = host_of(tab["url"])
                if (kind := rules.sensitive(host)) and host not in found:
                    known = [c for c in await self.cookies() if belongs(host, c["domain"])]
                    if rules.signs_in(host, known):
                        found[host] = visit(host, tab["url"], kind, f"open-{host}")
        return list(found.values())

    async def leave(self, host: str) -> None:
        """Take tabs away from a site that the agent is not to see."""
        with contextlib.suppress(*FAILURES):
            for tab in await self.pages():
                if host_of(tab["url"]) == host:
                    await devtools(
                        tab["webSocketDebuggerUrl"], "Page.navigate", {"url": "about:blank"}
                    )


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


def built(chrome: str) -> int | None:
    """When this Chrome was made, in seconds since 1970. An old one has known holes.

    A package keeps the time of its release on its files. `chromium` itself is a script that
    starts the program next to it.
    """
    found = shutil.which(chrome)
    if found is None:
        return None
    path = Path(found).resolve()
    for program in (Path("/usr/lib") / path.name / path.name, path):
        with contextlib.suppress(OSError):
            return int(program.stat().st_mtime)
    return None


def browsers_that_fit() -> int:
    """How many browsers the memory is good for."""
    return max(1, min(MAX_BROWSERS, (available() - MEMORY_RESERVED) // MEMORY_PER_BROWSER))


def main_number(person: int) -> int:
    return MAX_BROWSERS - 1 + person if person else 0


class Browsers:
    """All browsers of one person. `numbers` are those in use, by anybody."""

    def __init__(
        self, config: DesktopConfig, person: int = 0, numbers: set[int] | None = None,
        pace: Pace | None = None,
    ) -> None:  # fmt: skip
        self.config = config
        self.person = person
        self.main_number = main_number(person)
        self.numbers: set[int] = set() if numbers is None else numbers
        self.sandboxed = False
        self.maximum = min(config.max_browsers or browsers_that_fit(), MAX_BROWSERS)
        self.browsers: dict[str, Browser] = {}
        self.settings = dict(DEFAULTS)
        self.pace = pace or Pace()  # shared by everybody who comes from this address
        self.passes = Passes(config.browsers_dir / MAIN / "passes.json")
        self._changing = asyncio.Lock()
        self._renewing: asyncio.Task[None] | None = None

    @property
    def built(self) -> int | None:
        return built(self.program)

    @property
    def program(self) -> str:
        """What the user's browser runs with. After an update, it is another one for a while."""
        main = self.browsers.get(MAIN)
        return main.program if main and main.program else self.config.program

    async def _renew(self) -> None:
        """A newer Chrome takes over as soon as this disturbs nobody."""
        main = self.browsers[MAIN]
        while True:
            await asyncio.sleep(RENEW_S)
            if main.program == self.config.program or main.cells:
                continue
            with contextlib.suppress(*FAILURES):
                if await main.unused():
                    async with self._changing:
                        log.info("starting the user's browser again, with a newer Chrome")
                        await main.restart_chrome()

    async def start(self) -> None:
        config = self.config
        if not self.person:
            self.sandboxed = await self._choose_sandbox()
        if config.policy_dir is not None:
            config.policy_dir.mkdir(parents=True, exist_ok=True)
        # What is left of the other browsers when the container was stopped.
        for root in (config.browsers_dir, config.control_dir / "vnc"):
            root.mkdir(parents=True, exist_ok=True)
            for path in root.iterdir():
                if path.name != MAIN:
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
        with contextlib.suppress(OSError):
            self.settings |= browser_settings.read_json(self._settings_file.read_text())
        main = Browser(
            config, self.main_number, self.sandboxed, self.settings, person=self.person,
            pace=self.pace,
        )  # fmt: skip
        self.browsers[MAIN] = main
        self.numbers.add(self.main_number)
        try:
            await main.start()
        except BrowserError as error:
            log.error("%s", error)  # its services keep trying
        if config.regular:
            self._renewing = asyncio.create_task(self._renew(), name="renew")

    async def stop(self) -> None:
        if self._renewing:
            self._renewing.cancel()
        await asyncio.gather(*(browser.stop() for browser in self.browsers.values()))

    async def erase(self) -> None:
        """Somebody leaves for good."""
        if self._renewing:
            self._renewing.cancel()
        browsers = list(self.browsers.values())
        self.browsers.clear()
        await asyncio.gather(*(browser.stop() for browser in browsers))
        for browser in browsers:
            await asyncio.to_thread(browser.erase)
            self.numbers.discard(browser.number)

    def get(self, id: str) -> Browser:
        if id not in self.browsers:
            raise BrowserError("This browser is closed.")
        return self.browsers[id]

    # -- settings -------------------------------------------------------------------------

    @property
    def _settings_file(self) -> Path:
        return self.config.browsers_dir / MAIN / "settings.json"  # only root writes there

    @property
    def untouched(self) -> bool:
        """Whether nobody has chosen any settings yet."""
        return not self._settings_file.exists()

    async def change_settings(
        self, values: dict[str, Any], bookmarks: dict[str, Any] | None = None
    ) -> int:
        """Use new settings in all browsers. Returns the number of new bookmarks."""
        changed = browser_settings.clean(values)
        async with self._changing:
            main = self.browsers[MAIN]
            restart = bool(bookmarks) or any(
                changed.get(name, self.settings[name]) != self.settings[name]
                for name in browser_settings.NEED_RESTART
            )
            self.settings.update(changed)  # the browsers share this dictionary
            partial = self._settings_file.with_suffix(".new")
            partial.write_text(json.dumps(self.settings))
            partial.replace(self._settings_file)
            for browser in self.browsers.values():
                await asyncio.to_thread(browser.write_policy)
            if not restart:
                return 0
            main.new_bookmarks, main.bookmarks_added = bookmarks or {}, 0
            await main.restart_chrome()
            return main.bookmarks_added

    def _allowed(self, sites: Iterable[str]) -> tuple[str, ...]:
        """The sites of a task, within what is allowed for all of them."""
        everywhere, never = self.config.allowed_domains, self.config.blocked_domains
        chosen = tuple(
            site for site in dict.fromkeys(sites)
            if (not everywhere or any(belongs(site, other) for other in everywhere))
            and not any(belongs(site, other) for other in never)
        )  # fmt: skip
        if sites and not chosen:
            raise BrowserError("The settings of this installation do not allow any of the sites.")
        return chosen

    # -- life -----------------------------------------------------------------------------

    async def create(
        self, logins: bool = False, sites: Sequence[str] = (), login_sites: Sequence[str] = (),
        use_sites: Sequence[str] = (),
    ) -> Browser:  # fmt: skip
        sites = self._allowed(sites)
        free = [n for n in range(1, MAX_BROWSERS) if n not in self.numbers]
        if not free or len(self.numbers) >= self.maximum:
            raise BrowserError(f"No more than {self.maximum} browsers fit into the sandbox.")
        number = free[0]
        self.numbers.add(number)
        browser = Browser(
            self.config, number, self.sandboxed, self.settings, sites, use_sites, logins,
            self.person, self.pace,
        )  # fmt: skip
        try:
            await browser.start()
            with contextlib.suppress(*FAILURES):
                await browser.add_cookies(
                    cookie for cookie in self.passes.cookies(all=not logins)
                    if not sites or any(belongs(cookie["domain"], site) for site in sites)
                )  # fmt: skip
            if logins:
                try:
                    await browser.copy_logins(self.browsers[MAIN], login_sites)
                except FAILURES as error:
                    log.warning("could not copy the logins: %s", error)
        except BaseException:
            await browser.stop()
            self.numbers.discard(number)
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
            self.numbers.discard(browser.number)

    async def look(self, browser: Browser) -> list[dict[str, Any]]:
        """What stands in the way in a browser. If a site has let it in, the others get in too."""
        walls = await browser.walls()
        for site in await browser.passed(walls):
            with contextlib.suppress(*FAILURES):
                kept = self.passes.keep(site, await browser.cookies(), all=not browser.logins)
                for other in list(self.browsers.values()):
                    if other is not browser:
                        wanted = known(kept) if other.logins else kept
                        await other.add_cookies(wanted)
        return walls

    async def _choose_sandbox(self) -> bool:
        """Chrome's own sandbox needs user namespaces, which some hosts forbid."""
        if self.config.chrome_sandbox == "off":
            log.warning("Chrome's sandbox is switched off by configuration")
            return False
        with contextlib.suppress(FileNotFoundError):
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
