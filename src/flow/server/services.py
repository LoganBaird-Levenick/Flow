"""Other programs whose tools Flow may use: a calendar, a mailbox, Home Assistant.

They are reached by the Model Context Protocol. The user connects them once and then chooses them
for a task. What only reads runs by itself. For all else the user is asked, unless they have said
for a tool that they need not be.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from cryptography.fernet import InvalidToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import oauth
from .cipher import Cipher
from .devices import address_of
from .mcp_client import McpClient, NotSignedIn, ServiceError
from .models import HOST, Tool
from .personal import body_of
from .problems import Problem

if TYPE_CHECKING:
    from .sessions import Session

log = logging.getLogger("flow.services")

RULES = ("ask", "free", "off")  # ask the user each time, never, or do not show it to the agent
MAX_SERVICES = 20
ABOUT = 700  # characters of a tool's description: some have whole manuals
CALLBACK = "/connected"  # where the page that signs the user in sends them back to
WAITING_S = 900  # for the user to agree on another page
FRESH_S = 12 * 3600
PATIENCE_S = 15  # of a task that is about to start
BACK = """<!doctype html><meta charset="utf-8"><title>Flow</title>
<meta http-equiv="refresh" content="0;url=/#/settings/services">
<link rel="stylesheet" href="/static/style.css"><body class="door"><main>
<p><a href="/#/settings/services">Go on in Flow</a></p></main>"""


@dataclass(frozen=True)
class OtherTool:
    """A tool as the agent sees it, and where it belongs."""

    spec: Tool
    service: dict[str, Any]
    tool: dict[str, Any]

    @property
    def title(self) -> str:
        return self.tool["title"]

    @property
    def permission(self) -> str:
        return f"use\n{self.service['id']}\n{self.tool['name']}"


@dataclass(frozen=True)
class Answer:
    text: str
    images: tuple[tuple[str, str], ...] = ()  # what kind, and the data in base64
    failed: bool = False


class Services:
    def __init__(self, folder: Path) -> None:
        self.file = folder / "services.json"
        self.cipher = Cipher(folder)
        self.all: list[dict[str, Any]] = []
        self.unreadable = False
        self.clients: dict[str, McpClient] = {}
        self.renewing = asyncio.Lock()  # a key for renewal is often good for one time only
        self.waiting: dict[str, dict[str, Any]] = {}  # sign-ins that the user is about to agree to
        if self.file.exists():
            try:
                locked = json.loads(self.file.read_text())["locked"]
                self.all = json.loads(self.cipher.unlock(locked))
            except (InvalidToken, ValueError, KeyError):  # FLOW_SECRET_KEY has changed
                self.unreadable = True

    def _save(self) -> None:
        partial = self.file.with_suffix(".part")
        partial.touch(mode=0o600)
        partial.write_text(json.dumps({"locked": self.cipher.lock(json.dumps(self.all))}))
        partial.replace(self.file)
        self.unreadable = False

    def find(self, id: str) -> dict[str, Any]:
        for service in self.all:
            if service["id"] == id:
                return service
        raise Problem("This service is not connected any more.")

    # -- connecting -----------------------------------------------------------------------

    def put(self, data: dict[str, Any]) -> dict[str, Any]:
        """Add a service or change one. What is left out stays as it is."""
        id = str(data.get("id") or "")
        old = self.find(id) if id else None
        name = " ".join(str(data.get("name") or "").split())[:40]
        url = str(data.get("url") or (old or {}).get("url") or "").strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise Problem(
                "Enter the address of the MCP server. It begins with https:// or http://."
            )
        name = name or (old or {}).get("name") or parts.hostname
        if any(one["name"].lower() == name.lower() and one["id"] != id for one in self.all):
            raise Problem(f"There is already a service called “{name}”.")
        if old is None and len(self.all) >= MAX_SERVICES:
            raise Problem(f"No more than {MAX_SERVICES} services can be connected.")
        service = {
            "id": id or uuid.uuid4().hex[:12], "key": "", "header": "", "client": None,
            "sign_in": None, "tools": [], "rules": {}, "trouble": "", "wants": "",
            **(old or {}), "name": name, "url": url,
        }  # fmt: skip
        if old and old["url"] != url:  # keys for one place are not sent to another
            service |= {"key": "", "client": None, "sign_in": None}
        if key := str(data.get("key") or "").strip():
            service |= {"key": key, "sign_in": None}
        if "header" in data:
            service["header"] = str(data.get("header") or "").strip()[:100]
        if client := str(data.get("client_id") or "").strip():
            secret = str(data.get("client_secret") or "").strip()
            service["client"] = {"id": client, "secret": secret}
        if service["key"] and not oauth.is_safe(_here(url)):
            raise Problem("Your key would travel unencrypted. Use an address with https://.")
        self.all = [one for one in self.all if one["id"] != service["id"]] + [service]
        self.all.sort(key=lambda one: one["name"].lower())
        self._save()
        return service

    def restore(self, services: list[dict[str, Any]]) -> int:
        """From a backup. They keep their ids, because routines know them by those."""
        ids = {one["id"] for one in services}
        self.all = [one for one in self.all if one["id"] not in ids] + services
        self.all.sort(key=lambda one: one["name"].lower())
        self._save()
        return len(services)

    async def remove(self, id: str) -> None:
        self.find(id)
        self.all = [one for one in self.all if one["id"] != id]
        self._save()
        await self._hang_up(id)

    async def close(self) -> None:
        for id in list(self.clients):
            await self._hang_up(id)

    async def _hang_up(self, id: str) -> None:
        if client := self.clients.pop(id, None):
            await client.close()

    def _client(self, service: dict[str, Any]) -> McpClient:
        id = service["id"]
        if id not in self.clients:
            self.clients[id] = McpClient(_here(service["url"]), lambda: self._headers(id))
        return self.clients[id]

    async def _headers(self, id: str) -> dict[str, str]:
        service = self.find(id)
        if service["sign_in"]:
            async with self.renewing:
                service = self.find(id)
                if oauth.is_over(service["sign_in"]):
                    await self._renew(service)
            return {"Authorization": f"Bearer {service['sign_in']['access']}"}
        if not service["key"]:
            return {}
        if service["header"] and service["header"].lower() != "authorization":
            return {service["header"]: service["key"]}
        known = service["key"].lower().startswith(("bearer ", "basic "))
        return {"Authorization": service["key"] if known else f"Bearer {service['key']}"}

    async def _renew(self, service: dict[str, Any]) -> None:
        try:
            service["sign_in"] = await oauth.renew(service["sign_in"])
        except ServiceError as error:
            log.info("signing in to %s again is needed: %s", service["name"], error)
            raise NotSignedIn from None
        self._save()

    async def _ask(self, service: dict[str, Any], what: Any) -> Any:
        """Talk to a service, and renew the key once if it is not good any more."""
        try:
            return await what()
        except NotSignedIn as error:
            if service["sign_in"]:
                with contextlib.suppress(NotSignedIn):
                    async with self.renewing:
                        await self._renew(service)
                    return await what()
            service["wants"] = "key" if service["key"] else "sign_in"
            service["challenge"] = error.challenge
            self._save()
            raise

    async def freshen(self, session: Session) -> None:
        """Before a task: a service may have got new tools since the last time."""
        old = [s for s in self.all if s["id"] in session.services
               and time.time() - s.get("seen", 0) > FRESH_S]  # fmt: skip
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(PATIENCE_S):
                await asyncio.gather(*(self.refresh(service["id"]) for service in old))

    async def refresh(self, id: str) -> dict[str, Any]:
        """Look what a service can do now. What went wrong is kept with it, for the user."""
        service = self.find(id)
        await self._hang_up(id)
        try:
            tools = await self._ask(service, lambda: self._client(service).tools())
        except NotSignedIn:
            wrong = "It does not accept the key." if service["key"] else ""
            service["trouble"] = wrong
        except ServiceError as error:
            service["trouble"] = str(error)
        else:
            service |= {"trouble": "", "wants": "", "seen": time.time()}
            service["tools"] = [_tidy(tool) for tool in tools]
            if not tools:
                service["trouble"] = "It has no tools."
        self._save()
        return service

    def set_rules(self, id: str, rules: Any) -> None:
        service = self.find(id)
        names = {tool["name"] for tool in service["tools"]}
        for name, rule in rules.items() if isinstance(rules, dict) else ():
            if name in names and rule in RULES:
                service["rules"][name] = rule
        self._save()

    # -- signing in -----------------------------------------------------------------------

    async def start_sign_in(self, id: str, back: str) -> str:
        """Returns the page where the user agrees."""
        service = self.find(id)
        page, waiting = await oauth.begin(
            _here(service["url"]), service.get("challenge", ""), back, service["client"]
        )
        old = time.time() - WAITING_S
        self.waiting = {s: one for s, one in self.waiting.items() if one["since"] > old}
        self.waiting[waiting["state"]] = {**waiting, "service": id, "since": time.time()}
        return page

    async def end_sign_in(self, query: dict[str, str]) -> None:
        """The other page has sent the user back."""
        waiting = self.waiting.pop(query.get("state", ""), None)
        if waiting is None or time.time() - waiting["since"] > WAITING_S:
            raise Problem("This sign-in is over. Start it again.")
        service = self.find(waiting["service"])
        try:
            if not query.get("code"):
                why = query.get("error_description") or query.get("error") or "it was cancelled"
                raise ServiceError(f"You were not signed in: {why[:300]}")
            sign_in = await oauth.finish(waiting, query["code"], query.get("iss", ""))
        except ServiceError as error:
            service["trouble"] = str(error)
            self._save()
            return
        service |= {"sign_in": sign_in, "client": waiting["client"], "key": ""}
        self._save()
        await self.refresh(service["id"])

    # -- for a task -----------------------------------------------------------------------

    def rule(self, service: dict[str, Any], tool: dict[str, Any]) -> str:
        return service["rules"].get(tool["name"]) or ("free" if tool["reads"] else "ask")

    def for_task(self, session: Session) -> dict[str, OtherTool]:
        """The tools of the services that were chosen for a task, by the names the agent uses."""
        found: dict[str, OtherTool] = {}
        for service in self.all:
            if service["id"] not in session.services:
                continue
            start = re.sub(r"[^a-z0-9]+", "_", service["name"].lower()).strip("_")[:20] or "tool"
            for tool in service["tools"]:
                if self.rule(service, tool) == "off":
                    continue
                name = f"{start}__{re.sub(r'[^A-Za-z0-9_-]', '_', tool['name'])}"[:64]
                while name in found:
                    name = f"{name[:62]}_2" if not name.endswith("_2") else f"{name[:-1]}3"
                about = f"{service['name']}: {tool['title']}. {tool['about']}".strip()
                found[name] = OtherTool(Tool(name, about, tool["schema"]), service, tool)
        return found

    async def use(self, other: OtherTool, arguments: dict[str, Any]) -> Answer:
        service, tool = other.service, other.tool
        try:
            result = await self._ask(
                service,
                lambda: self._client(service).call(tool["name"], arguments, tool["marked"]),
            )
        except NotSignedIn:
            return Answer(
                f"{service['name']} does not let Flow in any more. The user has to sign in again, "
                "in Flow under Settings, Services.", failed=True,
            )  # fmt: skip
        except ServiceError as error:
            return Answer(f"{service['name']}: {error}", failed=True)
        text, images = _content(result)
        return Answer(
            text or "(It has answered with nothing.)", images, bool(result.get("isError"))
        )

    # -- for the interface ----------------------------------------------------------------

    def public(self) -> list[dict[str, Any]]:
        return [self._shown(service) for service in self.all]

    def _shown(self, service: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": service["id"], "name": service["name"], "url": service["url"],
            "header": service["header"], "has_key": bool(service["key"]),
            "signed_in": bool(service["sign_in"]), "client_id": (service["client"] or {}).get("id"),
            "wants": service["wants"], "trouble": service["trouble"],
            "tools": [
                {**{k: tool[k] for k in ("name", "title", "about", "reads")},
                 "rule": self.rule(service, tool)}
                for tool in service["tools"]
            ],
        }  # fmt: skip

    def routes(self) -> list[Route]:
        path = "/api/services"
        return [
            Route(path, self.list_all, methods=["GET"]),
            Route(path, self.save, methods=["POST"]),
            Route(path + "/{id}", self.change_rules, methods=["PATCH"]),
            Route(path + "/{id}", self.delete, methods=["DELETE"]),
            Route(path + "/{id}/refresh", self.look_again, methods=["POST"]),
            Route(path + "/{id}/sign-in", self.sign_in, methods=["POST"]),
            Route(CALLBACK, self.come_back, methods=["GET"]),
            Route(oauth.ABOUT_PATH, self.about, methods=["GET"]),
        ]

    async def list_all(self, _: Request) -> JSONResponse:
        return JSONResponse({"services": self.public(), "unreadable": self.unreadable})

    async def save(self, request: Request) -> JSONResponse:
        service = self.put(await body_of(request))
        return JSONResponse(self._shown(await self.refresh(service["id"])))

    async def change_rules(self, request: Request) -> JSONResponse:
        id = request.path_params["id"]
        self.set_rules(id, (await body_of(request)).get("rules"))
        return JSONResponse(self._shown(self.find(id)))

    async def delete(self, request: Request) -> Response:
        await self.remove(request.path_params["id"])
        return Response(status_code=204)

    async def look_again(self, request: Request) -> JSONResponse:
        return JSONResponse(self._shown(await self.refresh(request.path_params["id"])))

    async def sign_in(self, request: Request) -> JSONResponse:
        back = address_of(request) + CALLBACK
        try:
            page = await self.start_sign_in(request.path_params["id"], back)
        except oauth.NeedsClient as error:
            return JSONResponse({"needs_client": str(error), "back": back})
        return JSONResponse({"page": page})

    async def about(self, request: Request) -> JSONResponse:
        """Who Flow is, for services that take an address as the id of a program."""
        here = address_of(request)
        return JSONResponse({
            "client_id": here + oauth.ABOUT_PATH, "client_uri": here,
            **oauth.about_flow(here + CALLBACK),
        })  # fmt: skip

    async def come_back(self, request: Request) -> Response:
        """Another site has sent the browser here, so it does not show its key. The state that
        only this browser and that site know has to do."""
        await self.end_sign_in(dict(request.query_params))
        return HTMLResponse(BACK, headers={"Cache-Control": "no-store"})


def _here(url: str) -> str:
    """Inside of a container, this computer has another name."""
    parts = urlsplit(url)
    if parts.hostname in ("localhost", "127.0.0.1") and os.path.exists("/.dockerenv"):
        port = f":{parts.port}" if parts.port else ""
        return urlunsplit(parts._replace(netloc=f"{HOST}{port}"))
    return url


def _tidy(tool: dict[str, Any]) -> dict[str, Any]:
    """What is worth keeping of how a service describes a tool."""
    notes = tool.get("annotations") if isinstance(tool.get("annotations"), dict) else {}
    title = str(tool.get("title") or notes.get("title") or tool["name"])
    about = str(tool.get("description") or "").strip()
    schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
    plain = _without_marks(schema)
    plain.pop("$schema", None)
    if plain.get("type") != "object":
        plain = {"type": "object", "properties": {}}
    plain.setdefault("properties", {})
    return {
        "name": tool["name"], "title": " ".join(title.split())[:80],
        "about": about if len(about) <= ABOUT else about[: ABOUT - 1] + "…",
        "schema": plain, "marked": schema if "x-mcp-header" in json.dumps(schema) else {},
        "reads": notes.get("readOnlyHint") is True,
    }  # fmt: skip


def _without_marks(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_marks(v) for k, v in value.items() if k != "x-mcp-header"}
    if isinstance(value, list):
        return [_without_marks(one) for one in value]
    return value


def _content(result: dict[str, Any]) -> tuple[str, tuple[tuple[str, str], ...]]:
    texts, images = [], []
    for part in result.get("content") or []:
        if not isinstance(part, dict):
            continue
        match part.get("type"):
            case "text":
                texts.append(str(part.get("text") or ""))
            case "image" if part.get("data"):
                images.append((str(part.get("mimeType") or "image/png"), str(part["data"])))
            case "resource_link":
                texts.append(
                    f"{part.get('title') or part.get('name') or 'File'}: {part.get('uri')}"
                )
            case "resource" if isinstance(part.get("resource"), dict):
                texts.append(str(part["resource"].get("text") or part["resource"].get("uri") or ""))
            case kind:
                texts.append(f"({kind} is left out)")
    if not any(texts) and "structuredContent" in result:
        texts = [json.dumps(result["structuredContent"], ensure_ascii=False)]
    return "\n".join(texts), tuple(images[:4])
