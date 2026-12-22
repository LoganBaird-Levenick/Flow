"""Conversations: their state, their event log, and how they are kept on disk."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import shutil
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models.base import Image, Message

ID = re.compile(r"^[0-9a-f]{16}$")
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png"}


@dataclass
class Pending:
    """Something the agent waits for the user to answer."""

    kind: str  # "ask" | "approve"
    id: str
    future: asyncio.Future[dict[str, Any]]


@dataclass
class Session:
    folder: Path
    id: str
    title: str = ""
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    approve: bool = False  # ask before every cell
    user_messages: list[str] = field(default_factory=list)
    history: list[Message] = field(default_factory=list)
    variables: list[str] = field(default_factory=list)  # what the REPL holds
    notes: list[str] = field(default_factory=list)  # for the model, with the next message
    events: list[dict[str, Any]] = field(default_factory=list)

    # Not saved.
    status: str = "idle"  # idle | running | waiting | paused
    task: asyncio.Task[None] | None = None
    pending: Pending | None = None
    inbox: list[str] = field(default_factory=list)  # messages sent while the agent works
    unpaused: asyncio.Event = field(default_factory=asyncio.Event)
    subscribers: set[asyncio.Queue[dict[str, Any]]] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.unpaused.set()

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    # -- events ---------------------------------------------------------------------------

    def emit(self, type: str, **data: Any) -> dict[str, Any]:
        """Record an event and send it to everyone who is watching."""
        event = {"seq": len(self.events) + 1, "time": time.time(), "type": type, **data}
        self.events.append(event)
        with (self.folder / "events.jsonl").open("a") as log:
            log.write(json.dumps(event) + "\n")
        self._publish(event)
        return event

    def stream(self, kind: str, text: str) -> None:
        """Send a piece of text that is still being generated. Not recorded."""
        self._publish({"type": "delta", "kind": kind, "text": text})

    def set_status(self, status: str) -> None:
        self.status = status
        self._publish({"type": "status", "status": status})

    def _publish(self, event: dict[str, Any]) -> None:
        for queue in self.subscribers:
            queue.put_nowait(event)

    async def follow(self, after: int = 0) -> AsyncIterator[dict[str, Any] | None]:
        """Past events, then live ones. Yields None now and then to keep connections open."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.subscribers.add(queue)
        try:
            for event in self.events[after:]:
                yield event
            yield {"type": "status", "status": self.status}
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), 20)
                except TimeoutError:
                    yield None
        finally:
            self.subscribers.discard(queue)

    # -- waiting for the user -------------------------------------------------------------

    async def wait_for_user(self, kind: str, id: str) -> dict[str, Any]:
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.pending = Pending(kind, id, future)
        self.set_status("waiting")
        try:
            return await future
        finally:
            self.pending = None
            self.set_status("running")

    def answer(self, reply: dict[str, Any]) -> bool:
        if self.pending is None or self.pending.future.done():
            return False
        self.pending.future.set_result(reply)
        return True

    async def wait_while_paused(self) -> None:
        if not self.unpaused.is_set():
            self.set_status("paused")
            await self.unpaused.wait()
            self.set_status("running")

    # -- disk -----------------------------------------------------------------------------

    def save_image(self, mime: str, data: str) -> tuple[Image, str]:
        """Store an image. Returns it for the history, and its name for the UI."""
        name = f"{uuid.uuid4().hex[:12]}.{EXTENSIONS.get(mime, 'bin')}"
        path = self.folder / "images" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(base64.b64decode(data))
        return Image(str(path), mime), name

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title or "New task",
            "created": self.created,
            "updated": self.updated,
            "approve": self.approve,
            "status": self.status,
        }

    def save(self) -> None:
        self.updated = time.time()
        _write(
            self.folder / "session.json",
            {
                "title": self.title,
                "created": self.created,
                "updated": self.updated,
                "approve": self.approve,
                "user_messages": self.user_messages,
                "variables": self.variables,
                "notes": self.notes,
                "history": [message.to_json() for message in self.history],
            },
        )

    @classmethod
    def load(cls, folder: Path) -> Session:
        data = json.loads((folder / "session.json").read_text())
        data["history"] = [Message.from_json(message) for message in data["history"]]
        events = []
        with contextlib.suppress(FileNotFoundError):
            for line in (folder / "events.jsonl").read_text().splitlines():
                with contextlib.suppress(ValueError):  # a line cut short by a crash
                    events.append(json.loads(line))
        return cls(folder=folder, id=folder.name, events=events, **data)


def _write(path: Path, data: Any) -> None:
    partial = path.with_suffix(".part")
    partial.write_text(json.dumps(data))
    partial.replace(path)


class SessionStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.sessions: dict[str, Session] = {}
        root.mkdir(parents=True, exist_ok=True)
        for folder in root.iterdir():
            if ID.match(folder.name):
                with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                    self.sessions[folder.name] = Session.load(folder)

    def create(self, approve: bool = False) -> Session:
        id = uuid.uuid4().hex[:16]
        folder = self.root / id
        folder.mkdir()
        session = self.sessions[id] = Session(folder=folder, id=id, approve=approve)
        session.save()
        return session

    def get(self, id: str) -> Session | None:
        return self.sessions.get(id)

    def delete(self, id: str) -> None:
        session = self.sessions.pop(id)
        shutil.rmtree(session.folder, ignore_errors=True)

    def list(self) -> list[dict[str, Any]]:
        ordered = sorted(self.sessions.values(), key=lambda s: s.updated, reverse=True)
        return [session.summary() for session in ordered]
