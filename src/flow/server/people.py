"""Several people share one Flow. Each has logins, tasks, files and alerts of their own.

Everybody has a server object of their own with a folder of its own, and a place of their own in the
sandbox. What belongs to the computer is shared: the models and what they may cost, the address, and
the model that understands speech. The first person sets that up, and lets the others in.

A device belongs to one person. Somebody can also have a second place of their own, such as one for
work, and their devices can go there and back.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import shutil
import time
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp

from .config import MemberSettings
from .devices import FIRST
from .personal import body_of
from .problems import Problem
from .sandbox import SandboxError

if TYPE_CHECKING:
    from .app import Server

log = logging.getLogger("flow.people")

MOST = 8
NAME_LENGTH = 40


@dataclass
class Person:
    id: str
    name: str = ""
    place: int = 0  # in the sandbox. The first person's is 0.
    of: str = ""  # whose devices may go there too, if it is a second place of somebody
    added: float = field(default_factory=time.time)


class People:
    def __init__(self, first: Server) -> None:
        self.first = first
        self.file = first.settings.data_dir / "people.json"
        self.known: dict[str, Person] = {FIRST: Person(FIRST)}
        if self.file.exists():
            found = [Person(**entry) for entry in json.loads(self.file.read_text())]
            self.known = {person.id: person for person in found}
        self.servers: dict[str, Server] = {FIRST: first}
        self.apps: dict[str, ASGIApp] = {}
        self._at_work: dict[str, AbstractAsyncContextManager[None]] = {}
        self._changing = asyncio.Lock()

    def save(self) -> None:
        partial = self.file.with_suffix(".part")
        partial.write_text(json.dumps([asdict(person) for person in self.known.values()]))
        partial.replace(self.file)

    # -- who may go where -----------------------------------------------------------------

    def may(self, home: str, wanted: str) -> bool:
        """Whether the devices of one person can go to a place."""
        return wanted in self.known and (wanted == home or self.known[wanted].of == home)

    def find(self, wanted: str) -> str:
        """The place with this id or name, or an empty string."""
        if wanted in self.known:
            return wanted
        same = [p.id for p in self.known.values() if p.name.casefold() == wanted.casefold()]
        return same[0] if wanted and same else ""

    def with_routine(self, id: str) -> str:
        """Whose routine a program outside starts."""
        for person, server in self.servers.items():
            if id in server.routines.store.routines:
                return person
        return FIRST

    def with_sign_in(self, state: str) -> str:
        """Who is just connecting a service."""
        for person, server in self.servers.items():
            if state in server.services.waiting:
                return person
        return FIRST

    def mark(self, person: str) -> str:
        """Goes into links, so that they lead to the right place on a device that knows two."""
        return f"?in={person}" if len(self.known) > 1 else ""

    # -- starting and stopping ------------------------------------------------------------

    def _make(self, person: Person) -> Server:
        from .app import Server

        first = self.first
        folder = first.settings.data_dir / "people" / person.id
        settings = MemberSettings.open(first.settings, folder)
        server = Server(
            settings, first.sandbox.of(person.place), first.connect, first=first, person=person.id
        )
        self.servers[person.id] = server
        self.apps[person.id] = server.app()
        return server

    async def _start(self, person: Person) -> None:
        server = self.servers.get(person.id) or self._make(person)
        self._at_work[person.id] = server.at_work()
        await self._at_work[person.id].__aenter__()

    async def start(self) -> None:
        for person in self.known.values():
            if person.id != FIRST:
                await self._start(person)

    async def stop(self) -> None:
        for person in list(self._at_work):
            await self._stop(person)

    async def _stop(self, id: str) -> None:
        if work := self._at_work.pop(id, None):
            await work.__aexit__(None, None, None)

    # -- coming and going -----------------------------------------------------------------

    def _name(self, text: Any, but: str = "") -> str:
        name = " ".join(str(text or "").split())[:NAME_LENGTH]
        if not name:
            raise Problem("Enter a name.")
        if (same := self.find(name)) and same != but:
            raise Problem(f"There is a {self.known[same].name or name} already.")
        return name

    async def add(self, name: str, own: str = "") -> Person:
        """`own` is whose second place it is, if it is not for somebody else."""
        async with self._changing:
            name = self._name(name)
            free = set(range(1, MOST)) - {person.place for person in self.known.values()}
            if not free:
                raise Problem(f"No more than {MOST} people can share one Flow.")
            person = Person(secrets.token_hex(4), name, min(free), own)
            sandbox = self.first.sandbox.of(person.place)
            try:
                await sandbox.leave()  # nobody finds what somebody else has left there
                await sandbox.settle()
            finally:
                await sandbox.close()
            self.known[person.id] = person
            self.save()
            await self._start(person)
            log.info("there is a place for one more person now")
            return person

    async def remove(self, id: str) -> None:
        """Delete everything that somebody has here."""
        async with self._changing:
            person = self.known.get(id)
            if person is None or id == FIRST:
                raise Problem("This person is not here any more.")
            server = self.servers[id]
            if await self.first.sandbox.health() is None:
                raise SandboxError("The sandbox is not reachable. See ./flow logs.")
            await self._stop(id)
            self.first.devices.remove_all(id)
            del self.known[id], self.servers[id], self.apps[id]
            self.save()
            server.fleet.part()
            await asyncio.to_thread(shutil.rmtree, server.settings.data_dir, ignore_errors=True)
            sandbox = self.first.sandbox.of(person.place)
            try:
                await sandbox.leave()
            except SandboxError as error:  # the next one to come there has it erased as well
                log.warning("could not erase the place of somebody: %s", error)
            finally:
                await sandbox.close()

    # -- API ------------------------------------------------------------------------------

    def routes(self) -> list[Route]:
        one = "/api/people/{id}"
        return [
            Route("/api/people", self.list),
            Route("/api/people", self.create, methods=["POST"]),
            Route(one, self.rename, methods=["PATCH"]),
            Route(one, self.delete, methods=["DELETE"]),
            Route(f"{one}/enter", self.enter, methods=["POST"]),
            Route(f"{one}/invitation", self.invite, methods=["POST"]),
            Route(f"{one}/devices", self.sign_out, methods=["DELETE"]),
        ]

    def about(self, person: Person, home: str) -> dict[str, Any]:
        return {
            "id": person.id, "name": person.name, "first": person.id == FIRST,
            "yours": self.may(home, person.id), "second": bool(person.of),
        }  # fmt: skip

    def summary(self, request: Request) -> dict[str, Any]:
        """For the frame of the interface."""
        home, here = request.state.home, request.state.person
        return {
            "person": self.about(self.known[here], home),
            "places": [self.about(p, home) for p in self.known.values() if self.may(home, p.id)],
            "people": len(self.known),
        }

    async def list(self, request: Request) -> JSONResponse:
        home = request.state.home
        devices = self.first.devices.known.values()
        shown = [p for p in self.known.values() if home == FIRST or self.may(home, p.id)]
        return JSONResponse({
            **self.summary(request), "most": MOST, "may_change": home == FIRST,
            "all": [
                {
                    **self.about(p, home), "here": p.id == request.state.person, "added": p.added,
                    "devices": sum(device.person == p.id for device in devices),
                    "seen": max((d.seen for d in devices if d.person == p.id), default=0),
                }
                for p in shown
            ],
        })  # fmt: skip

    @staticmethod
    def _only_first(request: Request) -> None:
        if request.state.home != FIRST:
            raise Problem("Only the person who has set up Flow can do this.")

    async def create(self, request: Request) -> JSONResponse:
        self._only_first(request)
        body = await body_of(request)
        if body.get("me"):  # the first one gets a name as soon as there is somebody else
            self.known[FIRST].name = self._name(body["me"], FIRST)
        person = await self.add(str(body.get("name") or ""), FIRST if body.get("mine") else "")
        return JSONResponse(self.about(person, FIRST), 201)

    def _one(self, request: Request) -> Person:
        person = self.known.get(request.path_params["id"])
        if person is None:
            raise Problem("This person is not here any more.")
        return person

    async def rename(self, request: Request) -> Response:
        person, home = self._one(request), request.state.home
        if not (home == FIRST or self.may(home, person.id)):
            raise Problem("This is the name of somebody else.")
        person.name = self._name((await body_of(request)).get("name"), person.id)
        self.save()
        return Response(status_code=204)

    async def delete(self, request: Request) -> Response:
        self._only_first(request)
        await self.remove(self._one(request).id)
        return Response(status_code=204)

    async def enter(self, request: Request) -> Response:
        """Take this device to another place of the same person."""
        person, device = self._one(request), getattr(request.state, "device", None)
        if device is None:
            raise Problem("Reload the page first.")  # which gives this browser a key of its own
        if not self.may(device.person, person.id):
            raise Problem("Only their own devices can go there.")
        self.first.devices.move(device, person.id)
        return Response(status_code=204)

    async def invite(self, request: Request) -> JSONResponse:
        """The first device of somebody. From then on they add their own."""
        self._only_first(request)
        person = self._one(request)
        if person.id == FIRST or person.of:
            raise Problem("Your own devices can go there already.")
        if any(device.person == person.id for device in self.first.devices.known.values()):
            raise Problem(
                f"{person.name} has a device here, and can add others with it. If it is lost, "
                "sign out all of their devices first."
            )
        return await self.first.devices.invitation_for(request, person.id)

    async def sign_out(self, request: Request) -> Response:
        """If somebody has lost all their devices. Those who are signed out will notice."""
        self._only_first(request)
        person = self._one(request)
        if person.id == FIRST:
            raise Problem("Sign out your own devices one by one.")
        self.first.devices.remove_all(person.id)
        return Response(status_code=204)
