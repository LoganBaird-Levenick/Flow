"""Encryption for everything secret that is saved: passwords, API keys, tokens."""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger("flow.cipher")

MARK = "locked:"  # in front of an encrypted value in a JSON file
SECRET = ("api_key", "password", "token", "secret")  # the names of values that are encrypted


class Cipher:
    """The key is FLOW_SECRET_KEY, or a file among the data.

    The first keeps secrets safe if somebody gets a copy of the data; the second only if they get
    a single other file.
    """

    def __init__(self, folder: Path) -> None:
        self.file = folder / "logins.key"

    def fernet(self) -> Fernet:
        if secret := os.environ.get("FLOW_SECRET_KEY"):
            return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))
        if not self.file.exists():
            self.file.touch(mode=0o600)
            self.file.write_bytes(Fernet.generate_key())
        return Fernet(self.file.read_bytes())

    def lock(self, text: str) -> str:
        return self.fernet().encrypt(text.encode()).decode()

    def unlock(self, text: str) -> str:
        """Raises InvalidToken if the key has changed."""
        return self.fernet().decrypt(text.encode()).decode()

    # -- secrets inside of settings -------------------------------------------------------

    def exposed(self, value: Any, name: str = "") -> bool:
        """Whether a secret is in there in plain text, as older versions saved it."""
        if isinstance(value, dict):
            return any(self.exposed(item, key) for key, item in value.items())
        if isinstance(value, list):
            return any(self.exposed(item, name) for item in value)
        return bool(value) and name in SECRET and not str(value).startswith(MARK)

    def seal(self, value: Any, name: str = "") -> Any:
        """A copy of some settings with the secrets in it encrypted."""
        if isinstance(value, dict):
            return {key: self.seal(item, key) for key, item in value.items()}
        if isinstance(value, list):
            return [self.seal(item, name) for item in value]
        if isinstance(value, str) and value and name in SECRET:
            return MARK + self.lock(value)
        return value

    def unseal(self, value: Any) -> Any:
        """The opposite. A secret that cannot be read any more is left out."""
        if isinstance(value, dict):
            return {key: self.unseal(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.unseal(item) for item in value]
        if isinstance(value, str) and value.startswith(MARK):
            try:
                return self.unlock(value.removeprefix(MARK))
            except InvalidToken:
                log.warning("a saved key cannot be read, because FLOW_SECRET_KEY has changed")
                return ""
        return value
