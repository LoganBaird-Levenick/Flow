"""Regular Chrome, as people have it.

Sites know Chromium and trust it less, and it cannot play every video. Google does not allow
others to hand out Chrome, so it is not in Flow's image: it comes from Google at the first start,
and Flow looks for a newer one every day. Until it is there, or if that is not wanted, Chromium
does the work.

It lies in a folder of its own where only root can write. A new one is used from the next start of
a browser on.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import platform
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import httpx2 as httpx

log = logging.getLogger("flow.sandbox")

SOURCE = "https://dl.google.com/linux/direct/google-chrome-stable_current_{}.deb"
KINDS = {"x86_64": "amd64", "aarch64": "arm64"}
FIRST_WAIT_S = 45  # before the first start goes on with Chromium
AGAIN_S = 24 * 3600
SOON_S = 1800  # after something went wrong
PROGRAM = "opt/google/chrome/chrome"


class Chrome:
    def __init__(self, folder: Path | None, spare: str, proxy: str = "", user: Any = None) -> None:
        self.folder = folder  # None: only the spare one
        self.spare = spare
        self.proxy = proxy
        self.user = user  # who it is for, and who may try it out
        self.done: float | None = None  # how much of it has come, while it comes
        self.trouble = ""
        self.source = SOURCE.format(KINDS.get(platform.machine(), ""))
        self._tried = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    @property
    def path(self) -> str:
        """The program to start."""
        if self.folder and (program := self.folder / "current" / PROGRAM).exists():
            return str(program.resolve())
        return self.spare

    def public(self) -> dict[str, Any]:
        return {
            "wanted": self.folder is not None, "done": self.done, "trouble": self.trouble,
        }  # fmt: skip

    async def start(self) -> None:
        """Returns when there is something to work with."""
        if self.folder is None:
            return
        self._clean_up()
        first = self.path == self.spare
        self.task = asyncio.create_task(self._keep_fresh(), name="chrome")
        if first:
            log.info("getting Chrome from Google")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._tried.wait(), FIRST_WAIT_S)

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def _clean_up(self) -> None:
        """Nobody uses the older ones any more, as no browser runs yet."""
        assert self.folder is not None
        current = (self.folder / "current").resolve()
        for path in self.folder.iterdir():
            if path.is_dir() and not path.is_symlink() and path != current:
                shutil.rmtree(path, ignore_errors=True)

    async def _keep_fresh(self) -> None:
        while True:
            try:
                await self.refresh()
                self.trouble = ""
            except (httpx.HTTPError, OSError, ChromeError) as error:
                self.trouble = str(error) or type(error).__name__
                log.warning("could not get Chrome from Google: %s", self.trouble)
            finally:
                self.done = None
                self._tried.set()
            await asyncio.sleep(SOON_S if self.trouble else AGAIN_S)

    async def refresh(self) -> bool:
        """Get Chrome if there is another one than here. Returns whether there was."""
        assert self.folder is not None
        if platform.machine() not in KINDS:
            raise ChromeError(f"There is no Chrome for {platform.machine()}.")
        note = self.folder / "current" / "etag"
        known = note.read_text() if note.exists() else ""
        # Certificates are checked, so this is what Google hands out to everybody.
        client = httpx.AsyncClient(timeout=60, proxy=self.proxy or None, follow_redirects=True)
        async with client, client.stream("GET", self.source) as response:
            if response.status_code != 200:
                raise ChromeError(f"dl.google.com answered with HTTP {response.status_code}.")
            tag = response.headers.get("etag") or response.headers.get("last-modified", "")
            if known and tag == known:
                return False
            place = Path(tempfile.mkdtemp(prefix="chrome-", dir=self.folder))
            try:
                await self._save(response, place / "chrome.deb")
                await self._unpack(place)
                (place / "etag").write_text(tag)
                self._use(place)
            except BaseException:
                shutil.rmtree(place, ignore_errors=True)
                raise
        return True

    async def _save(self, response: httpx.Response, file: Path) -> None:
        size, whole = 0, int(response.headers.get("content-length") or 0)
        with file.open("wb") as out:
            async for chunk in response.aiter_bytes(1 << 20):
                size += len(chunk)
                await asyncio.to_thread(out.write, chunk)
                self.done = size / whole if whole else 0.0
        if whole and size != whole:
            raise ChromeError("The download was cut off.")

    async def _unpack(self, place: Path) -> None:
        """Only takes the files out: nothing that comes with the package runs as root."""
        await _run("dpkg-deb", "-x", str(place / "chrome.deb"), str(place))
        (place / "chrome.deb").unlink()
        helper = place / Path(PROGRAM).with_name("chrome-sandbox")
        if helper.exists():
            helper.chmod(0o755)  # it wants to be root, and is not needed
        place.chmod(0o755)
        with tempfile.TemporaryDirectory() as home:
            Path(home).chmod(0o777)
            who = self.user.popen_args() if self.user else {}
            told = await _run(str(place / PROGRAM), "--version", env={"HOME": home}, **who)
        if not (version := re.search(r"Google Chrome ([\d.]+)", told)):
            raise ChromeError("What came is not Chrome.")
        log.info("Chrome %s is there", version[1])

    def _use(self, place: Path) -> None:
        assert self.folder is not None
        link = self.folder / "next"
        link.unlink(missing_ok=True)
        link.symlink_to(place.name)
        link.replace(self.folder / "current")


class ChromeError(Exception):
    pass


async def _run(*command: str, **options: Any) -> str:
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, **options,
    )  # fmt: skip
    try:
        told, _ = await asyncio.wait_for(process.communicate(), 180)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise ChromeError(f"{Path(command[0]).name} takes too long.") from None
    text = told.decode(errors="replace").strip()
    if process.returncode:
        raise ChromeError(f"{Path(command[0]).name} failed: {text[-300:]}")
    return text
