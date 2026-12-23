"""The user's password manager: asked for one login at a time, and nothing of it is kept.

Two ways lead to Bitwarden:

- `ask`: Agent Access, Bitwarden's own way for agents. Flow is paired once. After that, each
  login has to be allowed on the user's computer. It is an early preview, and needs `aac` there.
- `vault`: `bw serve`, for Bitwarden and Vaultwarden. The user runs it with the vault unlocked,
  and Flow can look up any login while it runs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2 as httpx

from .config import Settings
from .problems import Problem
from .vault import host_of, under

log = logging.getLogger("flow.managers")

TOOL = os.environ.get("FLOW_AAC") or shutil.which("aac") or "aac"
APPROVAL_S = 120  # for the user to allow it
LOCAL = "http://host.docker.internal:8087"
NOT_FOUND = 4  # exit code of aac


class ManagerError(Problem):
    pass


@dataclass(frozen=True)
class Found:
    """A login from outside. It is used once."""

    site: str
    username: str
    password: str = field(repr=False)
    code: str = field(default="", repr=False)


class Manager:
    def __init__(self, settings: Settings, transport: Any = None) -> None:
        self.settings = settings
        self.transport = transport
        self.home = settings.data_dir / "bitwarden"  # the key that Flow is paired with

    @property
    def on(self) -> bool:
        return bool(self.settings.manager)

    @property
    def asks(self) -> bool:
        """Whether the user has to allow each login."""
        return self.settings.manager.get("kind") == "ask"

    def public(self) -> dict[str, Any]:
        now = self.settings.manager
        return {**{k: now[k] for k in ("kind", "address") if k in now}, "can_ask": bool(_tool())}

    async def put(self, data: dict[str, Any]) -> None:
        match data.get("kind"):
            case "ask":
                await self._pair(str(data.get("token") or "").strip())
                self.settings.manager = {"kind": "ask"}
            case "vault":
                address = str(data.get("address") or LOCAL).strip().rstrip("/")
                if not address.startswith(("http://", "https://")):
                    raise ManagerError("The address must start with http:// or https://.")
                await self._status(address)
                self.settings.manager = {"kind": "vault", "address": address}
            case _:
                raise ManagerError("Choose how Flow reaches your password manager.")
        self.settings.save()

    async def remove(self) -> None:
        self.settings.manager = {}
        self.settings.save()
        await asyncio.to_thread(shutil.rmtree, self.home, True)

    async def find(self, site: str) -> list[Found]:
        """Logins for a site. With `ask`, this waits for the user."""
        host = host_of(site)
        if not host or not self.on:
            return []
        return await (self._ask(host) if self.asks else self._look_up(host))

    # -- Agent Access ---------------------------------------------------------------------

    async def _run(self, *arguments: str) -> tuple[int, str, str]:
        self.home.mkdir(mode=0o700, exist_ok=True)
        environment = {**os.environ, "HOME": str(self.home)}
        process = await asyncio.create_subprocess_exec(
            _tool(), "connect", *arguments, "--output", "json", env=environment,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        try:
            async with asyncio.timeout(APPROVAL_S + 20):
                out, err = await process.communicate()
        except BaseException:
            process.kill()
            raise
        return process.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")

    async def _pair(self, token: str) -> None:
        if not _tool():
            raise ManagerError(
                "Bitwarden offers its tool for this only for computers with an Intel or AMD "
                "processor so far. Use the other way, with bw serve."
            )
        if not token:
            raise ManagerError("Enter the code that “aac listen” shows on your computer.")
        try:
            status, _, trouble = await self._run("--token", token)
        except (OSError, TimeoutError) as error:
            raise ManagerError(f"Pairing did not work: {error or 'it took too long'}") from None
        if status:
            raise ManagerError(f"Pairing did not work: {_last_line(trouble)}")

    async def _ask(self, host: str) -> list[Found]:
        try:
            status, out, trouble = await self._run("--domain", host, "--timeout", str(APPROVAL_S))
        except (OSError, TimeoutError) as error:
            raise ManagerError(f"Bitwarden did not answer: {error or 'it took too long'}") from None
        if status == NOT_FOUND:
            return []
        try:
            answer = json.loads(out)
            login = answer["credential"] if answer.get("success") else None
        except (ValueError, KeyError, TypeError):
            login = None
        if status or not login:
            raise ManagerError(f"Bitwarden did not hand over a login: {_last_line(trouble)}")
        uri = login.get("uri") or answer.get("domain") or host
        return _fitting(host, [([uri], login.get("username"), login.get("password"),
                                login.get("totp"))])  # fmt: skip

    # -- bw serve -------------------------------------------------------------------------

    async def _get(self, address: str, path: str, **query: str) -> Any:
        try:
            async with httpx.AsyncClient(timeout=30, transport=self.transport) as client:
                response = await client.get(f"{address}{path}", params=query)
            answer = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise ManagerError(f"“bw serve” does not answer at {address}: {error}") from None
        if not answer.get("success"):
            raise ManagerError(f"Bitwarden says: {answer.get('message') or response.status_code}")
        return answer.get("data")

    async def _status(self, address: str) -> None:
        data = await self._get(address, "/status")
        status = (data.get("template") or data).get("status")
        if status != "unlocked":
            raise ManagerError("Your vault is locked. Unlock it, then start “bw serve” again.")

    async def _look_up(self, host: str) -> list[Found]:
        address = self.settings.manager["address"]
        data = await self._get(address, "/list/object/items", url=f"https://{host}")
        rows, ids = [], []
        for item in data.get("data", []):
            if login := item.get("login"):
                uris = [uri.get("uri") or "" for uri in login.get("uris") or []]
                rows.append((uris, login.get("username"), login.get("password"), ""))
                ids.append((item["id"], bool(login.get("totp"))))
        found = _fitting(host, rows)
        if len(found) == 1:  # a code is only good for half a minute, so not for a list
            [(id, has_code)] = [i for i, r in zip(ids, rows, strict=True) if _fitting(host, [r])]
            if has_code:
                code = await self._get(address, f"/object/totp/{id}")
                return [Found(host, found[0].username, found[0].password, str(code["data"]))]
        return found


def _fitting(host: str, rows: list[tuple[Any, ...]]) -> list[Found]:
    """Those that were saved for this site. A manager may be more generous than we are."""
    found = []
    for uris, username, password, code in rows:
        sites = [site for uri in uris if (site := host_of(str(uri)))]
        if password and any(under(host, site) or under(site, host) for site in sites):
            found.append(Found(host, str(username or ""), str(password), str(code or "")))
    return found


def _tool() -> str | None:
    return shutil.which(TOOL) or (TOOL if Path(TOOL).is_file() else None)


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else "there was no answer"
