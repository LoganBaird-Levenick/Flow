"""Passkeys that Flow keeps, as Chrome sees them: on a security key that only exists in software.

A passkey is a private key for one site. Flow stores it encrypted, next to the passwords, and hands
it over only while it signs in, or while the user has the window. Chrome makes sure that a page can
ask for the keys of its own site and no others.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Sequence
from typing import Any

from .devtools import FAILURES
from .pages import Pages

log = logging.getLogger("flow.passkeys")

DEVICE = {
    "protocol": "ctap2", "ctap2Version": "ctap2_1", "transport": "internal",
    "hasResidentKey": True, "hasUserVerification": True, "isUserVerified": True,
    "automaticPresenceSimulation": True,
    "defaultBackupEligibility": True, "defaultBackupState": True,  # it is in Flow's backups
}  # fmt: skip
# What is kept of a passkey, by Chrome's names.
FIELDS = ("credentialId", "rpId", "privateKey", "userHandle", "signCount", "userName",
          "userDisplayName")  # fmt: skip

Passkey = dict[str, Any]


def clean(credential: Passkey) -> Passkey:
    return {name: credential[name] for name in FIELDS if credential.get(name) not in (None, "")}


async def plug_in(send: Any, passkeys: Sequence[Passkey]) -> str:
    """Give a page the security key. `send(method, **params)` talks to it."""
    await send("WebAuthn.enable", enableUI=False)
    reply = await send("WebAuthn.addVirtualAuthenticator", options=DEVICE)
    device = str(reply["authenticatorId"])
    for passkey in passkeys:
        try:
            await send(
                "WebAuthn.addCredential", authenticatorId=device,
                credential={"signCount": 0, **clean(passkey), "isResidentCredential": True},
            )  # fmt: skip
        except ValueError as error:
            log.warning("a passkey for %s cannot be used: %s", passkey.get("rpId"), error)
    return device


class Keyring(Pages):
    """The security key for a whole window, while the user has it. Notices what is new on it."""

    def __init__(self, url: str, passkeys: Sequence[Passkey]) -> None:
        super().__init__(url)
        self.passkeys = {passkey["credentialId"]: clean(passkey) for passkey in passkeys}
        self._devices: dict[str, str] = {}  # session -> its security key
        self._changed: dict[str, Passkey] = {}

    async def enter(self, session: str, kind: str) -> None:
        if kind == "page":

            async def send(method: str, **params: Any) -> dict[str, Any]:
                return await self.send(session, method, **params)

            self._devices[session] = await plug_in(send, list(self.passkeys.values()))

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        super().on_event(session, method, params)
        if method in ("WebAuthn.credentialAdded", "WebAuthn.credentialAsserted"):
            passkey = clean(params["credential"])
            new = passkey["credentialId"] not in self.passkeys
            self.passkeys[passkey["credentialId"]] = passkey
            self._changed[passkey["credentialId"]] = passkey
            if new:
                self.start(self._share(session, passkey))

    async def _share(self, origin: str, passkey: Passkey) -> None:
        """A key made in one tab is good in the others, too."""
        for session, device in list(self._devices.items()):
            if session != origin:
                with contextlib.suppress(*FAILURES):
                    await self.send(
                        session, "WebAuthn.addCredential", authenticatorId=device,
                        credential={"signCount": 0, **passkey, "isResidentCredential": True},
                    )  # fmt: skip

    def take_changed(self) -> list[Passkey]:
        """New passkeys, and those that have been used, since the last time."""
        changed, self._changed = self._changed, {}
        return list(changed.values())
