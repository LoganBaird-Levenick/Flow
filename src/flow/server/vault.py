"""Saved logins. Passwords and passkeys go in, and out to a sign-in form, but never to the UI or
a model."""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import struct
import time
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet, InvalidToken

from .cipher import Cipher
from .problems import Problem

MAX_ENTRIES = 5_000


class VaultError(Problem):
    pass


@dataclass(frozen=True)
class Entry:
    id: str
    site: str  # a host name. The login is good for it and its subdomains.
    username: str
    url: str = ""  # of the page with the form
    secret: str = ""  # encrypted: the password, and the key for two-factor codes
    has_code: bool = False
    has_password: bool = True
    passkeys: int = 0
    created: float = 0
    used: float = 0

    def public(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if k != "secret"}


def host_of(value: str) -> str:
    """The host name in an address or in something like it."""
    value = value.strip().lower()
    try:
        parts = urlsplit(value if "://" in value else f"https://{value}")
        host = (parts.hostname or "").strip(".")
        host = host.encode("idna").decode() if not host.isascii() else host
    except (UnicodeError, ValueError):
        return ""
    return host.removeprefix("www.")


def under(host: str, site: str) -> bool:
    """Whether a host is a site or a subdomain of it."""
    return bool(site) and (host == site or host.endswith(f".{site}"))


def one_time_code(secret: str, at: float | None = None) -> str:
    """The current code of an authenticator app (RFC 6238)."""
    digits, period, digest = 6, 30, "sha1"
    if secret.startswith("otpauth://"):
        query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(secret).query).items()}
        secret = query.get("secret", "")
        digits = int(query.get("digits", digits))
        period = int(query.get("period", period))
        digest = query.get("algorithm", digest).lower()
    clean = secret.replace(" ", "").replace("-", "").upper().rstrip("=")
    try:
        key = base64.b32decode(clean + "=" * (-len(clean) % 8))
    except (binascii.Error, ValueError):
        raise VaultError("This is not a key for two-factor codes.") from None
    if not key or digest not in ("sha1", "sha256", "sha512") or not 4 <= digits <= 10:
        raise VaultError("This is not a key for two-factor codes.")
    counter = int((time.time() if at is None else at) // max(period, 1))
    mac = hmac.new(key, struct.pack(">Q", counter), digest).digest()
    offset = mac[-1] & 15
    number = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**digits).zfill(digits)


class Vault:
    """A file with encrypted entries."""

    def __init__(self, folder: Path) -> None:
        self.file = folder / "logins.json"
        self.cipher = Cipher(folder)
        self.entries: dict[str, Entry] = {}
        if self.file.exists():
            for item in json.loads(self.file.read_text()):
                self.entries[item["id"]] = Entry(**item)

    def _save(self) -> None:
        partial = self.file.with_suffix(".part")
        partial.touch(mode=0o600)
        partial.write_text(json.dumps([asdict(entry) for entry in self.entries.values()]))
        partial.replace(self.file)

    def _read(self, entry: Entry) -> dict[str, str]:
        try:
            return json.loads(self.cipher.unlock(entry.secret))
        except (InvalidToken, ValueError):
            raise VaultError(
                "This password cannot be read, because FLOW_SECRET_KEY has changed. Enter it again."
            ) from None

    def public(self) -> list[dict[str, Any]]:
        entries = sorted(self.entries.values(), key=lambda e: (e.site, e.username.lower()))
        return [entry.public() for entry in entries]

    def put(self, data: dict[str, Any]) -> Entry:
        """Add a login or change one. Without a password, the stored one is kept."""
        if not data.get("id"):  # the same account again is a change
            site = host_of(str(data.get("site") or data.get("url") or ""))
            same = self._entry_of(site, str(data.get("username") or "").strip())
            data = {**data, "id": same.id if same else ""}
        entry = self._prepare(data)
        self.entries[entry.id] = entry
        self._save()
        return entry

    def _entry_of(self, site: str, username: str) -> Entry | None:
        name = username.lower()
        found = (e for e in self.entries.values() if (e.site, e.username.lower()) == (site, name))
        return next(found, None)

    def _prepare(self, data: dict[str, Any], cipher: Fernet | None = None) -> Entry:
        current = self.entries.get(str(data.get("id") or ""))
        site = host_of(str(data.get("site") or data.get("url") or ""))
        if "." not in site and site != "localhost":
            raise VaultError("Enter the address of the site, such as example.com.")
        username = str(data.get("username") or "").strip()
        url = str(data.get("url") or "").strip()
        if url and "://" not in url:
            url = f"https://{url}"
        if url and not under(host_of(url), site):
            raise VaultError("The sign-in page is not part of this site.")
        kept: dict[str, Any] = {}
        if current and not (data.get("password") and "code" in data and "passkeys" in data):
            kept = self._read(current)
        password = str(data.get("password") or kept.get("password") or "")
        passkeys = data.get("passkeys")
        passkeys = kept.get("passkeys", []) if passkeys is None else list(passkeys)
        if data.get("no_password"):
            password = ""
        elif not password and not passkeys:
            raise VaultError("Enter the password.")
        if not password and not passkeys and not username:
            raise VaultError("Enter the user name or email address.")
        code = data.get("code")
        if code is None:
            code = kept.get("code", "")
        code = str(code or "").strip()
        if code:
            one_time_code(code)
        if not current and len(self.entries) >= MAX_ENTRIES:
            raise VaultError(f"No more than {MAX_ENTRIES} logins can be saved.")
        secret = (cipher or self.cipher.fernet()).encrypt(
            json.dumps({"password": password, "code": code, "passkeys": passkeys}).encode()
        )
        return Entry(
            id=current.id if current else uuid.uuid4().hex[:12],
            site=site, username=username, url=url, secret=secret.decode(),
            has_code=bool(code), has_password=bool(password), passkeys=len(passkeys),
            created=current.created if current else time.time(),
            used=current.used if current else 0,
        )  # fmt: skip

    def add_many(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        """For an import. The same user name on the same site is replaced."""
        known = {(e.site, e.username): e.id for e in self.entries.values()}
        cipher = self.cipher.fernet()
        count = {"added": 0, "updated": 0, "skipped": 0}
        for row in rows:
            site = host_of(str(row.get("site") or row.get("url") or ""))
            id = known.get((site, str(row.get("username") or "").strip()))
            try:
                entry = self._prepare({**row, "id": id, "site": site}, cipher)
            except VaultError:
                count["skipped"] += 1
                continue
            self.entries[entry.id] = entry
            known[entry.site, entry.username] = entry.id
            count["updated" if id else "added"] += 1
        self._save()
        return count

    def keep_passkey(self, passkey: dict[str, Any]) -> Entry:
        """Save a passkey that was made or used, with the login that it belongs to."""
        site, username = host_of(passkey["rpId"]), str(passkey.get("userName") or "")
        holder = next(
            (e for e in self.entries.values() if e.passkeys and any(
                p["credentialId"] == passkey["credentialId"] for p in self._read(e)["passkeys"]
            )),
            None,
        ) or self._entry_of(site, username)  # fmt: skip
        now = self._read(holder).get("passkeys", []) if holder else []
        passkeys = [p for p in now if p["credentialId"] != passkey["credentialId"]]
        return self.put({
            "id": holder.id if holder else "", "site": holder.site if holder else site,
            "username": holder.username if holder else username, "passkeys": [*passkeys, passkey],
            "url": holder.url if holder else "",
            "no_password": bool(holder and not holder.has_password),
        })  # fmt: skip

    def passkeys(self) -> list[dict[str, Any]]:
        """All of them, for the user's own window."""
        return [p for e in self.entries.values() if e.passkeys for p in self._read(e)["passkeys"]]

    def remove(self, id: str) -> None:
        if self.entries.pop(id, None):
            self._save()

    def clear(self) -> None:
        self.entries.clear()
        self._save()

    def find(self, site: str) -> list[Entry]:
        """The logins that fit what a model calls a site: the closest ones first."""
        host = host_of(site)
        found = [e for e in self.entries.values() if under(host, e.site)]
        if not found and "." in host:
            found = [e for e in self.entries.values() if under(e.site, host)]
        if not found:
            return []
        best = max(len(e.site) for e in found) if under(host, found[0].site) else 0
        return [e for e in found if not best or len(e.site) == best]

    def export(self) -> list[dict[str, Any]]:
        """Every login in plain text, as add_many() takes it. For a backup, which is locked."""
        rows = []
        for entry in self.entries.values():
            secret = self._read(entry)
            rows.append({
                "site": entry.site, "url": entry.url, "username": entry.username,
                "password": secret["password"], "code": secret.get("code", ""),
                "passkeys": secret.get("passkeys", []), "no_password": not secret["password"],
            })  # fmt: skip
        return rows

    def reveal(self, entry: Entry) -> dict[str, Any]:
        """Everything a sign-in form asks for. For the sandbox only."""
        secret = self._read(entry)
        self.entries[entry.id] = replace(entry, used=time.time())
        self._save()
        return {
            "site": entry.site, "url": entry.url, "username": entry.username,
            "password": secret["password"],
            "code": one_time_code(secret["code"]) if secret.get("code") else "",
            "passkeys": secret.get("passkeys", []),
        }  # fmt: skip
