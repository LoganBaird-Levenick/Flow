"""Supervise the display server, the window manager and Chrome."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import urllib.request
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("flow.desktop")

CDP_PORT = 9222
DISPLAY = ":1"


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


@dataclass(frozen=True)
class DesktopConfig:
    screen: str
    profile_dir: Path
    workspace: Path
    control_dir: Path
    policy_dir: Path | None
    chrome: str = "chromium"
    chrome_sandbox: str = "auto"  # auto | require | off
    allowed_domains: tuple[str, ...] = ()
    blocked_domains: tuple[str, ...] = ()
    proxy: str = ""
    lan: bool = False
    identity: Identity = field(default_factory=Identity)

    @property
    def vnc_socket(self) -> Path:
        return self.control_dir / "vnc" / "vnc.sock"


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


def chrome_command(config: DesktopConfig, sandboxed: bool) -> list[str]:
    width, height = config.screen.split("x")
    command = [
        config.chrome,
        f"--user-data-dir={config.profile_dir}",
        # DevTools listens on loopback only. Chrome refuses WebSocket connections from web
        # pages (they send an Origin header), so sites cannot reach it.
        f"--remote-debugging-port={CDP_PORT}",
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

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        if self.process and self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.send_signal(signal.SIGTERM)  # lets Chrome save its profile
            try:
                await asyncio.wait_for(self.process.wait(), 5)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)


async def until(check: Callable[[], Awaitable[bool]], timeout: float) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if await check():
            return True
        await asyncio.sleep(0.1)
    return False


def _get_version() -> dict[str, Any] | None:
    try:
        url = f"http://127.0.0.1:{CDP_PORT}/json/version"
        with urllib.request.urlopen(url, timeout=2) as reply:
            return json.load(reply)
    except (OSError, ValueError):
        return None


class Desktop:
    def __init__(self, config: DesktopConfig) -> None:
        self.config = config
        self.services: list[Service] = []
        self.sandboxed = False

    async def start(self) -> None:
        config = self.config
        self.sandboxed = await self._choose_sandbox()
        if config.policy_dir is not None:
            config.policy_dir.mkdir(parents=True, exist_ok=True)
            (config.policy_dir / "flow.json").write_text(
                json.dumps(chrome_policy(config), indent=2)
            )

        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(config.profile_dir),
            "XDG_RUNTIME_DIR": str(config.profile_dir),
            "LANG": "C.UTF-8",
            "TZ": os.environ.get("TZ", "UTC"),
            "DISPLAY": DISPLAY,
        }

        def service(
            name: str,
            command: Callable[[], Sequence[str]],
            before: Callable[[], None] | None = None,
        ) -> Service:
            new = Service(name, command, identity=config.identity, env=env, before=before)
            self.services.append(new)
            new.start()
            return new

        x_socket = Path(f"/tmp/.X11-unix/X{DISPLAY[1:]}")  # noqa: S108
        service("display", self._display_command, self._clean_display)

        async def display_is_up() -> bool:
            return x_socket.exists()

        if not await until(display_is_up, 15):
            log.error("the display server did not come up")
        if shutil.which("openbox"):
            service("window-manager", lambda: ["openbox", "--config-file", OPENBOX_CONFIG])
        service("chrome", lambda: chrome_command(config, self.sandboxed), self._prepare_profile)

        async def chrome_is_up() -> bool:
            return await self.version() is not None

        if not await until(chrome_is_up, 40):
            log.error("Chrome did not come up")

    async def stop(self) -> None:
        for service in reversed(self.services):
            await service.stop()

    async def version(self) -> str | None:
        data = await asyncio.to_thread(_get_version)
        return data["Browser"] if data else None

    def _display_command(self) -> list[str]:
        socket = self.config.vnc_socket
        return [
            "Xvnc", DISPLAY,
            "-geometry", self.config.screen,
            "-depth", "24",
            # Only a Unix socket that the control plane can open. No TCP, so no password.
            "-rfbport", "-1",
            "-rfbunixpath", str(socket),
            "-rfbunixmode", "0660",
            "-SecurityTypes", "None",
            "-AlwaysShared",
            "-nolisten", "tcp",
            "-desktop", "Flow",
        ]  # fmt: skip

    def _clean_display(self) -> None:
        number = DISPLAY[1:]
        for path in (Path(f"/tmp/.X{number}-lock"), Path(f"/tmp/.X11-unix/X{number}")):  # noqa: S108
            path.unlink(missing_ok=True)
        self.config.vnc_socket.unlink(missing_ok=True)

    def _prepare_profile(self) -> None:
        # Left behind when a container is killed; they name a host that no longer exists.
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            (self.config.profile_dir / name).unlink(missing_ok=True)
        folder = self.config.profile_dir / "Default"
        with contextlib.suppress(FileExistsError):
            folder.mkdir(mode=0o700)  # succeeds only for a new profile
            # No window buttons: without a task bar, a minimized window would be gone.
            preferences = folder / "Preferences"
            preferences.write_text(json.dumps({"browser": {"custom_chrome_frame": False}}))
            if self.config.identity.uid is not None:
                for path in (folder, preferences):
                    os.chown(path, self.config.identity.uid, self.config.identity.gid or -1)

    async def _choose_sandbox(self) -> bool:
        """Chrome's own sandbox needs user namespaces, which some hosts forbid."""
        if self.config.chrome_sandbox == "off":
            log.warning("Chrome's sandbox is switched off by configuration")
            return False
        probe = await asyncio.create_subprocess_exec(
            "unshare", "--user", "--pid", "--net", "--fork", "true",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            **self.config.identity.popen_args(),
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
