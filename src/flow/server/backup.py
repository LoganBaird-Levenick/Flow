"""One file with everything that would be tedious to set up again, locked with a password.

It holds the settings with the model keys, the saved logins, the routines, and what the browser
knows: its settings, bookmarks and cookies. Tasks and files are not in it.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import time
from base64 import urlsafe_b64encode
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from cryptography.fernet import Fernet, InvalidToken

from .. import __version__
from .problems import Problem

if TYPE_CHECKING:
    from .app import Server

MAGIC = b"FLOW-BACKUP-1\n"
SALT = 16
SHORTEST = 8


def _key(password: str, salt: bytes) -> Fernet:
    # As slow as a sign-in may be, and in need of 64 MB, so that guessing is expensive.
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**16, r=8, p=1, maxmem=2**27, dklen=32)
    return Fernet(urlsafe_b64encode(key))


def lock(data: dict[str, Any], password: str) -> bytes:
    if len(password) < SHORTEST:
        raise Problem(f"The password needs at least {SHORTEST} characters.")
    salt = os.urandom(SALT)
    packed = gzip.compress(json.dumps(data).encode())
    return MAGIC + salt + _key(password, salt).encrypt(packed)


def unlock(blob: bytes, password: str) -> dict[str, Any]:
    if not blob.startswith(MAGIC):
        raise Problem("This is not a backup of Flow.")
    salt, locked = blob[len(MAGIC) :][:SALT], blob[len(MAGIC) + SALT :]
    try:
        packed = _key(password, salt).decrypt(locked)
        return json.loads(gzip.decompress(packed))
    except InvalidToken:
        raise Problem("The password is wrong, or the file is damaged.") from None


Save = Callable[[], Awaitable[Any]]
Load = Callable[[Any], Awaitable[dict[str, int]]]  # returns how many of what


class Backup:
    def __init__(self, server: Server) -> None:
        self.server = server
        self.parts: dict[str, tuple[Save, Load]] = {
            "settings": (self._settings, self._restore_settings),
            "logins": (self._logins, self._restore_logins),
            "details": (self._details, self._restore_details),
            "services": (self._services, self._restore_services),
            "routines": (self._routines, self._restore_routines),
            "examples": (self._examples, self._restore_examples),
            "notes": (self._notes, self._restore_notes),
            "browser": (self._browser, self._restore_browser),
        }

    async def make(self, password: str, browser: bool = True) -> bytes:
        data: dict[str, Any] = {"flow": __version__, "made": time.time()}
        for name, (save, _) in self.parts.items():
            if browser or name != "browser":
                data[name] = await save()
        return await asyncio.to_thread(lock, data, password)

    async def restore(self, blob: bytes, password: str) -> dict[str, int]:
        """Add what is in a backup to what is here. The same things are replaced."""
        data = await asyncio.to_thread(unlock, blob, password)
        count: dict[str, int] = {}
        for name, (_, load) in self.parts.items():
            if data.get(name):
                count |= await load(data[name])
        return count

    # -- the parts ------------------------------------------------------------------------

    async def _settings(self) -> dict[str, Any]:
        return self.server.settings.export()

    async def _restore_settings(self, data: dict[str, Any]) -> dict[str, int]:
        settings = self.server.settings
        saved = [m for m in data.get("models", []) if m.get("id") != "environment"]
        there = settings.export().get("models")
        if there is None:  # they are the first person's
            saved = []
        kept = [m for m in there or [] if m["id"] not in {s["id"] for s in saved}]
        settings.take({**data, "models": kept + saved})
        settings.save()
        self.server.telegram.start()
        return {"models": len(saved)}

    async def _logins(self) -> list[dict[str, Any]]:
        return self.server.vault.export()

    async def _restore_logins(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        count = self.server.vault.add_many(rows)
        return {"logins": count["added"] + count["updated"]}

    async def _services(self) -> list[dict[str, Any]]:
        return self.server.services.all

    async def _restore_services(self, services: list[dict[str, Any]]) -> dict[str, int]:
        return {"services": self.server.services.restore(services)}

    async def _details(self) -> list[dict[str, Any]]:
        return self.server.details.sets

    async def _restore_details(self, sets: list[dict[str, Any]]) -> dict[str, int]:
        details = self.server.details
        same = {one["name"]: one["id"] for one in details.sets}
        for one in sets:
            details.put({**one, "id": same.get(one["name"], "")})
        return {"details": len(sets)}

    async def _routines(self) -> list[dict[str, Any]]:
        return self.server.routines.store.export()

    async def _restore_routines(self, routines: list[dict[str, Any]]) -> dict[str, int]:
        return {"routines": self.server.routines.store.restore(routines)}

    async def _examples(self) -> list[dict[str, Any]]:
        return self.server.examples.all

    async def _restore_examples(self, examples: list[dict[str, Any]]) -> dict[str, int]:
        for example in examples:
            self.server.examples.put(example, str(example.get("id") or ""))
        return {"examples": len(examples)}

    async def _notes(self) -> list[dict[str, Any]]:
        return self.server.site_notes.public()["notes"]

    async def _restore_notes(self, notes: list[dict[str, Any]]) -> dict[str, int]:
        for note in notes:
            by = "flow" if note.get("by") == "flow" else "you"
            self.server.site_notes.notes.put(str(note["site"]), str(note["text"]), by)
        return {"notes": len(notes)}

    async def _browser(self) -> dict[str, Any]:
        return await self.server.sandbox.profile()

    async def _restore_browser(self, data: dict[str, Any]) -> dict[str, int]:
        sandbox = self.server.sandbox
        wanted = {**data.get("settings", {}), "bookmarks": data.get("bookmarks", {})}
        changed = await sandbox.change_settings(wanted)
        cookies = await sandbox.add_cookies(data.get("cookies", []))
        return {"bookmarks": changed["bookmarks_added"], "cookies": cookies["added"]}
