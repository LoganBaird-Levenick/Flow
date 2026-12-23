"""Shows files to the user, and prints results as PDF, with programs that can reach nothing else."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
from pathlib import Path
from typing import Any

from .desktop import BrowserError, Identity, identity_of

LOOK_S = 40
PRINT_S = 60
AT_ONCE = 2


class Viewer:
    def __init__(self, chrome: str = "chromium", sandboxed: bool = False) -> None:
        self.chrome = chrome
        self.sandboxed = sandboxed
        self.room = asyncio.Semaphore(AT_ONCE)  # a large PDF takes some memory

    @staticmethod
    def identity() -> Identity:
        try:
            return identity_of("viewer")
        except KeyError:  # root, but not in the sandbox: development
            return Identity()

    async def look(self, path: Path, first: int = 0) -> dict[str, Any]:
        """What is in a file, as pictures, tables or text. See preview.py."""
        with path.open("rb") as file:
            command = ["-P", "-m", "flow.sandbox.preview", path.name, str(first)]
            answer = await self._run([sys.executable, *command], LOOK_S, stdin=file)
        try:
            return json.loads(answer)
        except ValueError:
            return {"kind": "none", "trouble": "The file is too large or damaged."}

    async def table(self, name: str, data: bytes, head: str = "") -> dict[str, Any]:
        """The rows of a file, to do something for each. See preview.py."""
        module = [sys.executable, "-P", "-m", "flow.sandbox.preview"]
        what = f"rows:{head if head in ('yes', 'no') else ''}"
        answer = await self._run([*module, Path(name).name, what], LOOK_S, data=data)
        try:
            return json.loads(answer)
        except ValueError:
            return {"kind": "none", "trouble": "The file is too large or damaged."}

    async def pdf(self, html: bytes) -> bytes:
        """Print a page. It is one of ours, but what is in it was written by a model."""
        identity = self.identity()
        with tempfile.TemporaryDirectory(prefix="flow-print-") as name:
            folder = Path(name)
            page, out = folder / "page.html", folder / "page.pdf"
            page.write_bytes(html)
            if identity.uid is not None:
                for path in (folder, page):
                    os.chown(path, identity.uid, identity.gid or -1)
            await self._run([
                self.chrome, "--headless=new", "--disable-gpu", "--no-first-run",
                "--disable-background-networking", "--disable-component-update",
                *([] if self.sandboxed else ["--no-sandbox"]),
                f"--user-data-dir={folder / 'profile'}", "--no-pdf-header-footer",
                f"--print-to-pdf={out}", page.as_uri(),
            ], PRINT_S, home=folder)  # fmt: skip
            try:
                return out.read_bytes()
            except OSError:
                raise BrowserError("The page could not be printed.") from None

    async def _run(
        self, command: list[str], timeout: float, stdin: Any = None, home: Path | None = None,
        data: bytes | None = None,
    ) -> bytes:  # fmt: skip
        async with self.room:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=stdin or asyncio.subprocess.DEVNULL if data is None else -1,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=home or "/",
                env={
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8",
                    "HOME": str(home or "/nonexistent"), "PYTHONDONTWRITEBYTECODE": "1",
                },
                start_new_session=True,
                **self.identity().popen_args(),
            )  # fmt: skip
            try:
                async with asyncio.timeout(timeout):
                    output, _ = await process.communicate(data)
                return output
            except TimeoutError:
                raise BrowserError("That took too long.") from None
            finally:
                # Chrome leaves helpers behind when it is stopped.
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
