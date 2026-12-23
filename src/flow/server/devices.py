"""Who may use Flow: every browser that was let in has a key of its own, which can be withdrawn."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import segno
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .config import Settings
from .problems import Problem

log = logging.getLogger("flow.devices")

LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # without those that look alike
CODE_LENGTH = 8
CODE_S = 600  # how long a code is good
TRIES = 5  # wrong codes, before the right one is void too
FIRST_VISIT_S = 900
FIRST = "first"  # the person who has set up Flow, see people.py
SEEN_S = 3600  # how exactly the disk knows when a device was here
SYSTEMS = (
    ("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
    ("CrOS", "Chromebook"), ("Macintosh", "Mac"), ("Linux", "Linux"),
)  # fmt: skip
BROWSERS = (
    ("Edg", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("FxiOS/", "Firefox"),
    ("CriOS/", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari"),
)  # fmt: skip


def name_for(agent: str) -> str:
    """What a browser says about itself, in words."""
    system = next((name for word, name in SYSTEMS if word in agent), "")
    browser = next((name for word, name in BROWSERS if word in agent), "")
    return " on ".join(filter(None, (browser, system))) or "Some device"


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


@dataclass
class Device:
    id: str
    name: str
    key: str  # its hash. Only the device has the key itself.
    added: float = field(default_factory=time.time)
    seen: float = field(default_factory=time.time)
    push: dict[str, str] = field(default_factory=dict)  # where its alerts go, see push.py
    person: str = FIRST  # whose it is
    at: str = ""  # where it is now, if that is a second place of this person


@dataclass
class Invitation:
    code: str
    until: float
    tries: int = TRIES
    person: str = FIRST


class Devices:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.started = time.time()
        self.invitations: dict[str, Invitation] = {}  # by person
        self.known: dict[str, Device] = {}
        if self.file.exists():
            for entry in json.loads(self.file.read_text()):
                self.known[entry["key"]] = Device(**entry)
            self._written = {device.id: device.seen for device in self.known.values()}
        else:
            self._written = {}

    @property
    def file(self) -> Path:
        return self.settings.data_dir / "devices.json"

    def save(self) -> None:
        partial = self.file.with_suffix(".part")
        partial.touch(mode=0o600)
        partial.write_text(json.dumps([asdict(device) for device in self.known.values()]))
        partial.replace(self.file)
        self._written = {device.id: device.seen for device in self.known.values()}

    # -- being let in ---------------------------------------------------------------------

    def find(self, key: str) -> Device | None:
        """The device that has this key."""
        device = self.known.get(digest(key)) if key else None
        if device:
            device.seen = time.time()
            if device.seen - self._written.get(device.id, 0) > SEEN_S:
                self.save()
        return device

    def add(self, name: str, person: str = FIRST) -> str:
        """Let a device in. Returns its key, which is not kept here."""
        key = secrets.token_urlsafe(32)
        device = Device(secrets.token_hex(6), name, digest(key), person=person)
        self.known[device.key] = device
        self.save()
        log.info("a new device: %s", name)
        return key

    def remove(self, id: str) -> None:
        self.known = {key: device for key, device in self.known.items() if device.id != id}
        self.save()

    def remove_all(self, person: str) -> None:
        self.known = {key: one for key, one in self.known.items() if one.person != person}
        self.invitations.pop(person, None)
        for device in self.known.values():
            device.at = "" if device.at == person else device.at
        self.save()

    def move(self, device: Device, place: str) -> None:
        device.at = "" if place == device.person else place
        self.save()

    def invite(self, person: str = FIRST) -> Invitation:
        """A code that lets in one device. A new one makes the last one void."""
        code = "".join(secrets.choice(LETTERS) for _ in range(CODE_LENGTH))
        self.invitations[person] = Invitation(code, time.time() + CODE_S, person=person)
        return self.invitations[person]

    def redeem(self, code: str) -> str:
        """Returns whose device it is from now on, or an empty string if the code is wrong."""
        now = time.time()
        self.invitations = {p: i for p, i in self.invitations.items() if now <= i.until}
        given = "".join(letter for letter in code.upper() if letter.isalnum()).encode()
        for person, invitation in list(self.invitations.items()):
            if secrets.compare_digest(given, invitation.code.encode()):
                del self.invitations[person]
                return person
            invitation.tries -= 1
            if invitation.tries <= 0:
                del self.invitations[person]
        return ""

    @property
    def first_visit(self) -> bool:
        """Home servers have no terminal that could show the key. If they ask for it, whoever
        comes first, soon after the start, is the owner."""
        return (
            os.environ.get("FLOW_FIRST_VISITOR") == "owner"
            and not self.file.exists()
            and time.time() - self.started < FIRST_VISIT_S
        )

    # -- API ------------------------------------------------------------------------------

    def routes(self) -> list[Route]:
        one = "/api/devices/{id}"
        return [
            Route("/api/devices", self.list),
            Route("/api/devices/address", self.put_address, methods=["PUT"]),
            Route("/api/devices/invitation", self.make_invitation, methods=["POST"]),
            Route(one, self.rename, methods=["PATCH"]),
            Route(one, self.delete, methods=["DELETE"]),
        ]

    async def list(self, request: Request) -> JSONResponse:
        mine = getattr(request.state, "device", None)
        own = [device for device in self.known.values() if device.person == request.state.home]
        devices = sorted(own, key=lambda device: device.seen, reverse=True)
        return JSONResponse(
            {
                "devices": [
                    {
                        "id": device.id, "name": device.name, "added": device.added,
                        "seen": device.seen, "alerts": bool(device.push),
                        "this": bool(mine and mine.id == device.id),
                    }
                    for device in devices
                ],
                "address": self.settings.address,
                "port": self.settings.public_port,
            }
        )  # fmt: skip

    async def put_address(self, request: Request) -> Response:
        self.settings.set_address(str((await request.json()).get("address") or ""))
        return Response(status_code=204)

    async def make_invitation(self, request: Request) -> JSONResponse:
        return await self.invitation_for(request, request.state.home)

    async def invitation_for(self, request: Request, person: str) -> JSONResponse:
        data = await request.json()
        if address := str(data.get("address") or "").strip():
            self.settings.set_address(address)
        here = f"http://localhost:{self.settings.public_port}"
        base = self.settings.address or (
            here if request.url.hostname in ("localhost", "127.0.0.1") else address_of(request)
        )
        invitation = self.invite(person)
        code = f"{invitation.code[:4]}-{invitation.code[4:]}"
        link = f"{base}/login?code={code}"
        image = segno.make(link, error="m")
        return JSONResponse(
            {
                "code": code, "link": link, "address": base,
                "until": invitation.until,
                "image": image.svg_data_uri(scale=8, border=2),
                "rows": ["".join("1" if dark else "0" for dark in row) for row in image.matrix],
            }
        )  # fmt: skip

    def _one(self, request: Request) -> Device:
        id = request.path_params["id"]
        device = next((device for device in self.known.values() if device.id == id), None)
        if device is None or device.person != request.state.home:
            raise Problem("This device is not there any more.")
        return device

    async def rename(self, request: Request) -> Response:
        device = self._one(request)
        if name := " ".join(str((await request.json()).get("name") or "").split()):
            device.name = name[:60]
            self.save()
        return Response(status_code=204)

    async def delete(self, request: Request) -> Response:
        self.remove(self._one(request).id)
        return Response(status_code=204)


def is_secure(request: Request) -> bool:
    """Whether the browser talks to us over https, which ends at a proxy such as Tailscale."""
    return "https" in (request.url.scheme, request.headers.get("x-forwarded-proto", ""))


def address_of(request: Request) -> str:
    """The address that this request was sent to."""
    return f"{'https' if is_secure(request) else 'http'}://{request.headers.get('host', '')}"


def is_at_home(host: str) -> bool:
    """An address, or a name that only means something in the network at home."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".home", ".home.arpa"))
    return True
