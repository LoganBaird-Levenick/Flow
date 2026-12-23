"""Several people: each has a main browser, settings, files and Unix users of their own.

The first person's things lie where they have always been. Those of the others are in one folder
each, which only the programs of this person can enter. All share the room for browsers.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
from dataclasses import dataclass, replace
from pathlib import Path

from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from .daemon import Api
from .desktop import (
    MAX_PEOPLE,
    BrowserError,
    Browsers,
    DesktopConfig,
    identity_of,
    member,
    member_groups,
)
from .kernels import KernelConfig, KernelPool

log = logging.getLogger("flow.people")


@dataclass
class Place:
    """What belongs to one person."""

    api: Api
    app: ASGIApp

    @property
    def browsers(self) -> Browsers:
        assert self.api.browsers is not None
        return self.api.browsers


def config_of(config: DesktopConfig, root: Path, person: int) -> DesktopConfig:
    own = root / str(person)
    return replace(
        config, profile_dir=own / "profile", workspace=own / "workspace",
        visitors_dir=own / "without-logins", browsers_dir=own / "browsers",
        control_dir=config.control_dir / "people" / str(person),
    )  # fmt: skip


def folder(path: Path, mode: int, group: int | None = None) -> None:
    """Runs as root where programs can write, so a path may have become a link to elsewhere."""
    if path.is_symlink():
        path.unlink()
    path.mkdir(parents=True, exist_ok=True)
    if group is not None and os.geteuid() == 0:
        os.chown(path, 0, group)
    path.chmod(mode)


class People:
    def __init__(self, first: Api, root: Path | None) -> None:
        assert first.browsers is not None
        self.first = first
        self.first_app = first.app()
        self.config = first.browsers.config
        self.numbers = first.browsers.numbers
        self.maximum = first.browsers.maximum
        self.root = root  # None: there is no place for others
        self.places: dict[int, Place] = {}
        self._changing = asyncio.Lock()

    # -- coming and going -----------------------------------------------------------------

    async def start(self) -> None:
        """Those who were here before. Goes after the start of the first person's browser."""
        if self.root is None:
            return
        with contextlib.suppress(OSError):
            shutil.rmtree(self.config.control_dir / "people")
        there = [int(path.name) for path in self.root.glob("[1-9]") if path.is_dir()]
        await asyncio.gather(*(self.add(person) for person in sorted(there)))

    async def add(self, person: int) -> None:
        if self.root is None:
            raise BrowserError("This sandbox has no place for other people.")
        if not 0 < person < MAX_PEOPLE:
            raise BrowserError(f"No more than {MAX_PEOPLE} people can share this Flow.")
        if person in self.places:
            return
        config = config_of(self.config, self.root, person)
        self._prepare(config, person)
        first = self.first.browsers
        browsers = Browsers(config, person, self.numbers, first.pace if first else None)
        browsers.sandboxed = first.sandboxed if first else False
        agent = member(identity_of(f"agent{browsers.main_number}"), person)
        pool = KernelPool(
            KernelConfig(
                workspace=config.workspace, uid=agent.uid, gid=agent.gid, groups=agent.groups
            )
        )
        api = Api(pool, config.workspace, browsers, config.visitors_dir)
        self.places[person] = Place(api, api.app())
        await browsers.start()

    def _prepare(self, config: DesktopConfig, person: int) -> None:
        own, files, visitors = member_groups(person)
        root = config.profile_dir.parent
        folder(root, 0o750, own)  # keeps everybody else out, whoever may read what is in it
        assert config.visitors_dir is not None
        for path, group in ((config.workspace, files), (config.visitors_dir, visitors)):
            mode = 0o2770 if group == files else 0o2775
            folder(path, mode, group)
            folder(path / "downloads", mode, group)
        folder(config.browsers_dir, 0o711)
        group = self.config.control_dir.stat().st_gid
        for path in (config.control_dir.parent, config.control_dir, config.control_dir / "vnc"):
            folder(path, 0o711, group)

    async def remove(self, person: int) -> None:
        """Erase everything that somebody had here."""
        place = self.places.pop(person, None)
        if place:
            await place.api.pool.close()
            await place.browsers.erase()
        if self.root is not None and 0 < person < MAX_PEOPLE:
            for path in (self.root, self.config.control_dir / "people"):
                await asyncio.to_thread(shutil.rmtree, path / str(person), ignore_errors=True)

    async def stop(self) -> None:
        for place in self.places.values():
            await place.api.pool.close()
        await asyncio.gather(*(place.browsers.stop() for place in self.places.values()))

    # -- the API --------------------------------------------------------------------------

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """/people/3/files are the files of the third one that came after the first."""
        path = scope.get("path", "")
        found = re.fullmatch(r"/people/(\d)(/.*)?", path)
        if found is None:
            await self.first_app(scope, receive, send)
            return
        person, rest = int(found[1]), found[2]
        if rest and rest != "/":
            app: ASGIApp = JSONResponse({"error": "This person is not here."}, 404)
            if person in self.places:
                app = self.places[person].app
            raw = scope.get("raw_path", b"")
            scope = {**scope, "path": rest, "raw_path": raw[len(f"/people/{person}") :]}
            await app(scope, receive, send)
            return
        response: Response = Response(status_code=204)
        try:
            async with self._changing:
                match scope["method"]:
                    case "PUT":
                        if person not in self.places and len(self.numbers) >= self.maximum:
                            raise BrowserError(
                                "The sandbox has no memory left for the browser of one more "
                                "person. See FLOW_SANDBOX_MEMORY in .env.example."
                            )
                        await self.add(person)
                    case "DELETE":
                        await self.remove(person)
                    case _:
                        response = JSONResponse({"error": "Not allowed."}, 405)
        except BrowserError as error:
            response = JSONResponse({"error": str(error)}, 409)
        await response(scope, receive, send)
