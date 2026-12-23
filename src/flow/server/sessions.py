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
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .choices import approval, choices_of
from .models.base import Image, Message, Usage
from .sources import in_words, spot, used

ID = re.compile(r"^[0-9a-f]{16}$")
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png"}

# What is kept of a session, and what of that everybody may see.
PUBLIC = (
    "created", "updated", "approve", "browsers", "logins", "login_sites", "sites", "use_sites",
    "spend", "spent", "budget", "services", "cost", "tokens", "origin", "routine", "model",
    "parent",
    "outcome", "started", "finished", "plan", "rows", "rows_done", "row",
)  # fmt: skip
SAVED = (
    "title", *PUBLIC, "user_messages", "told", "variables", "notes", "allowed", "sources", "chat",
)  # fmt: skip


@dataclass
class Pending:
    """Something the agent waits for the user to answer."""

    kind: str  # "ask" | "approve" | "hold" | "plan"
    id: str
    future: asyncio.Future[dict[str, Any]]


@dataclass
class Session:
    """A conversation with one agent. A task is a session, and so is each of its helpers."""

    folder: Path
    id: str
    title: str = ""
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    approve: str = "important"  # when the user is asked, see choices.py
    browsers: int = 1  # how many it may use at the same time
    logins: bool = True  # whether they know the user's logins
    login_sites: list[str] = field(default_factory=list)  # only the logins for these. None: all
    sites: list[str] = field(default_factory=list)  # the only ones they may open. None: all
    use_sites: list[str] = field(default_factory=list)  # others may only be read. None: all
    spend: str = ""  # the most it may spend, such as "50 EUR"
    spent: dict[str, str] = field(default_factory=dict)  # amounts by currency
    budget: float = 0  # the most that models may cost for it, in dollars. 0: the usual limit
    services: list[str] = field(default_factory=list)  # other programs whose tools it may use
    cost: float = 0  # what they have cost, helpers included
    tokens: dict[str, int] = field(default_factory=dict)  # input, output; see costs.py
    allowed: list[str] = field(default_factory=list)  # what needs no question, see safety.py
    origin: str = ""  # who started it: "" for the user, or routine | mcp | check
    routine: str = ""  # the routine it is a run of, or that it was the model for
    model: str = ""  # the id of a model, if not the one in use
    plan: bool = False  # the user wants to see a plan before it starts
    parent: str = ""  # for a helper: the task it belongs to
    rows: int = 0  # how many a table has, if the task is done for each of them. See rows.py
    rows_done: int = 0
    row: int = 0  # for a helper: the row that it does
    chat: int = 0  # the message in Telegram that it was started with
    outcome: str = ""  # of the last run: done | failed | stopped
    started: float = 0  # the last run
    finished: float = 0
    user_messages: list[str] = field(default_factory=list)
    history: list[Message] = field(default_factory=list)
    told: str = ""  # which system prompt and tools the history was made with
    variables: list[str] = field(default_factory=list)  # what the REPL holds
    notes: list[str] = field(default_factory=list)  # for the model, with the next message
    sources: list[dict[str, Any]] = field(default_factory=list)  # what was cited, see sources.py
    events: list[dict[str, Any]] = field(default_factory=list)

    # Not saved.
    status: str = "idle"  # idle | queued | running | waiting | paused
    browser: str = ""  # where it works, or worked last
    step: str = ""  # what it is doing, in a few words
    trouble: str = ""  # why the last run failed
    lead: Session | None = None
    helpers: list[Session] = field(default_factory=list)
    windows: list[dict[str, str]] = field(default_factory=list)  # the browsers it holds
    task: asyncio.Task[None] | None = None
    pending: Pending | None = None
    inbox: list[str] = field(default_factory=list)  # messages sent while the agent works
    harmless: set[str] = field(default_factory=set)  # buttons that a second look found nothing in
    looks: str = ""  # of its latest picture, to tell whether the next one shows anything new
    told_about: set[str] = field(default_factory=set)  # sites whose notes the model has seen
    unpaused: asyncio.Event = field(default_factory=asyncio.Event)
    subscribers: set[asyncio.Queue[dict[str, Any]]] = field(default_factory=set)
    listener: Callable[[Session], None] | None = None  # is told when the status changes

    def __post_init__(self) -> None:
        self.approve = approval(self.approve)
        self.unpaused.set()

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    # -- events ---------------------------------------------------------------------------

    def emit(self, type: str, **data: Any) -> dict[str, Any]:
        """Record an event and send it to everyone who is watching."""
        event = {"seq": len(self.events) + 1, "time": time.time(), "type": type, **data}
        self.events.append(event)
        if type == "code":
            self.step = headline(data["code"])
        elif type == "tool":
            self.step = f"# {data['title']}, {data['service']}"
        with (self.folder / "events.jsonl").open("a") as log:
            log.write(json.dumps(event) + "\n")
        self._publish(event)
        if type in ("code", "ask", "approval", "hold", "sign_in", "plan", "tool"):
            self.publish_team()
        return event

    def stream(self, kind: str, text: str) -> None:
        """Send a piece of text that is still being generated. Not recorded."""
        self._publish({"type": "delta", "kind": kind, "text": text})

    def tell(self, event: dict[str, Any]) -> None:
        """Send something to everyone who is watching, without recording it."""
        self._publish(event)

    def set_status(self, status: str) -> None:
        self.status = status
        self._publish({"type": "status", "status": status})
        self.publish_team()
        if self.listener:
            self.listener(self)

    def begin(self) -> None:
        self.outcome = self.trouble = self.step = ""
        self.started, self.finished = time.time(), 0
        self.set_status("running")

    def end(self, outcome: str, trouble: str = "") -> None:
        self.outcome, self.trouble = outcome, trouble
        self.finished = time.time()
        self.save()
        self.set_status("idle")

    def events_of(self, type: str) -> list[dict[str, Any]]:
        return [event for event in self.events if event["type"] == type]

    @property
    def conclusion(self) -> str:
        """The last final answer."""
        final = (e["text"] for e in reversed(self.events) if e["type"] == "reply" and e["final"])
        return next(final, "")

    @property
    def conclusion_with_sources(self) -> str:
        """The same for places that show only text."""
        return in_words(self.conclusion, self.sources)

    # -- the team -------------------------------------------------------------------------

    def team(self) -> dict[str, Any]:
        """The state of all browsers and helpers, for those who watch the task."""
        return {
            "type": "team",
            "task": self.summary(),
            "windows": self.windows,
            "helpers": [helper.summary() for helper in self.helpers],
        }

    def publish_team(self) -> None:
        task = self.lead or self
        if task.subscribers:
            task._publish(task.team())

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
            yield self.team()
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), 20)
                except TimeoutError:
                    yield None
        finally:
            self.subscribers.discard(queue)

    def count(self, what: str, usage: Usage) -> None:
        """Note what a model has read and written for this task, besides its replies."""
        if usage.input_tokens or usage.output_tokens:
            self.emit(
                "usage", what=what, input=usage.input_tokens, output=usage.output_tokens,
                cost=usage.cost,
            )  # fmt: skip

    def add_source(self, source: dict[str, Any], image: str = "") -> dict[str, Any]:
        """Keep where a fact comes from. The picture is one of the session's images."""
        source = {**source, "n": len(self.sources) + 1, "image": image, "link": spot(source)}
        self.sources.append(source)
        self.emit("source", **source)
        return source

    def adopt_sources(self, helper: Session, text: str) -> dict[int, int]:
        """Take over the sources of a helper's report. Returns their new numbers."""
        numbers = {}
        for source in used(text, helper.sources):
            image = source["image"]
            if image:
                target = self.folder / "images" / image
                target.parent.mkdir(exist_ok=True)
                with contextlib.suppress(OSError):
                    shutil.copyfile(helper.folder / "images" / image, target)
            numbers[source["n"]] = self.add_source(source, image)["n"]
        return numbers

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
        if reply.get("id", self.pending.id) != self.pending.id:
            return False  # meant for an earlier question, from an old message on a phone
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

    def keep_picture(self, jpeg: bytes) -> str:
        """One of the pictures for the film of the task. Returns its name."""
        name = f"{uuid.uuid4().hex[:12]}.jpg"
        path = self.folder / "images" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(jpeg)
        return name

    def image(self, name: str) -> bytes | None:
        with contextlib.suppress(OSError):
            return (self.folder / "images" / name).read_bytes()
        return None

    def save_photo(self, jpeg: bytes) -> None:
        """What its browser looked like at the end."""
        (self.folder / "photo.jpg").write_bytes(jpeg)

    def photo(self) -> bytes | None:
        with contextlib.suppress(FileNotFoundError):
            return (self.folder / "photo.jpg").read_bytes()
        return None

    def photos(self) -> list[str]:
        """The sessions whose pictures stand for this task in a list."""
        shown = [window["session"] for window in self.windows]
        shown = shown or [h.id for h in self.helpers if (h.folder / "photo.jpg").exists()]
        return (shown or [self.id])[:4]

    def summary(self) -> dict[str, Any]:
        answer = self.conclusion
        return {
            **{name: getattr(self, name) for name in PUBLIC},
            "id": self.id,
            "title": self.title or "New task",
            "status": self.status,
            "trouble": self.trouble,
            "step": self.step,
            "browser": self.browser,
            "pending": _pending(self),
            "answer": answer if len(answer) <= 280 else answer[:279] + "…",
        }

    def save(self) -> None:
        self.updated = time.time()
        _write(
            self.folder / "session.json",
            {
                **{name: getattr(self, name) for name in SAVED},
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


def headline(code: str) -> str:
    """The first line of a cell that says something."""
    lines = [line.strip() for line in code.splitlines() if line.strip()]
    telling = [line for line in lines if not line.startswith(("import ", "from "))]
    return (telling or lines or [""])[0].lstrip("# ")[:160]


DOUBTS = "A second look is not sure about it:"
SENSITIVE = {
    "bank": "a bank", "money": "a payment or investment service", "health": "a health service",
    "state": "a government service", "added": "one of the sites that you want to be asked about",
}  # fmt: skip


def held_question(event: dict[str, Any]) -> str:
    """What the user is asked about a click or a visit that is held back."""
    host = urlsplit(event["url"]).hostname or "this page"
    if event.get("kind") == "visit":
        what = SENSITIVE.get(event.get("why", ""), "a sensitive site")
        return f"May Flow open {host} with your login? It is {what}."
    if event.get("kind") == "details":
        names = [name.replace("_", " ") for _, name in event["fields"]]
        listed = " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
        return f"May Flow fill in your {listed} on {host}?"
    if event.get("kind") == "tool":
        given = "; ".join(f"{name}: {value}" for name, value in event["fields"])
        given = given if len(given) <= 300 else given[:299] + "…"
        question = f"May Flow use “{event['label']}” of {event['service']}?"
        question += f" With {given}." if given else ""
        return question + (f" {DOUBTS} {event['doubt']}" if event.get("doubt") else "")
    button = f"“{event['label']}”" if event["label"] else "a button without words"
    question = f"May Flow press {button} on {host}?"
    if event.get("cost"):
        about = "It costs" if event.get("sure") else "It could cost"
        question += f" {about} {event['cost']}."
    if event.get("doubt"):
        question += f" {DOUBTS} {event['doubt']}"
    return question


def planned_question(event: dict[str, Any]) -> str:
    steps = [f"{n}. {step}" for n, step in enumerate(event["steps"], 1)]
    return "\n".join(["Is this plan right?", *steps, event["question"]]).strip()


def _pending(session: Session) -> dict[str, Any] | None:
    """What the user has to answer, wherever in the task it comes up."""
    for one in (session, *session.helpers):
        if one.pending:
            last = {e["type"]: e for e in one.events[-20:]}
            kind, question, code = one.pending.kind, "", ""
            if kind == "ask" and "ask" in last:
                question = last["ask"]["question"]
            elif kind == "hold" and "hold" in last:
                question = held_question(last["hold"])
            elif kind == "plan" and "plan" in last:
                question = planned_question(last["plan"])
            elif "code" in last:
                code = last["code"]["code"]
            return {
                "kind": kind, "id": one.pending.id, "session": one.id, "question": question,
                "code": code,
            }  # fmt: skip
    return None


def _write(path: Path, data: Any) -> None:
    partial = path.with_suffix(".part")
    partial.write_text(json.dumps(data))
    partial.replace(path)


class SessionStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.sessions: dict[str, Session] = {}
        self.listener: Callable[[Session], None] | None = None
        root.mkdir(parents=True, exist_ok=True)
        for folder in root.iterdir():
            if ID.match(folder.name):
                with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                    session = self.sessions[folder.name] = Session.load(folder)
                    session.listener = self._changed
        for session in [s for s in self.sessions.values() if s.origin == "check"]:
            self.delete(session.id)  # interrupted by a restart
        for session in sorted(self.sessions.values(), key=lambda s: s.created):
            if session.parent and (lead := self.sessions.get(session.parent)):
                session.lead = lead
                lead.helpers.append(session)

    def create(self, **options: Any) -> Session:
        id = uuid.uuid4().hex[:16]
        folder = self.root / id
        folder.mkdir()
        session = self.sessions[id] = Session(folder=folder, id=id, **options)
        session.listener = self._changed
        session.save()
        return session

    def _changed(self, session: Session) -> None:
        if self.listener:
            self.listener(session)

    def create_helper(self, lead: Session, title: str) -> Session:
        choices = {**choices_of(lead), "browsers": 1}
        helper = self.create(
            title=title, parent=lead.id, origin=lead.origin, routine=lead.routine, **choices
        )
        helper.lead = lead
        lead.helpers.append(helper)
        return helper

    def get(self, id: str) -> Session | None:
        return self.sessions.get(id)

    def delete(self, id: str) -> None:
        session = self.sessions.pop(id)
        for helper in session.helpers:
            self.delete(helper.id)
        shutil.rmtree(session.folder, ignore_errors=True)

    def list(self, routine: str = "") -> list[dict[str, Any]]:
        """All tasks, latest first, or the runs of a routine.

        Runs that routines did by themselves are left out of the first, unless there is
        something to see or to decide.
        """
        tasks = [
            s for s in self.sessions.values()
            if not s.parent
            and s.origin != "check"
            and (s.routine == routine if routine else s.origin != "routine" or s.busy)
        ]  # fmt: skip
        tasks.sort(key=lambda s: s.updated, reverse=True)
        return [
            {
                **s.summary(),
                "parts": len(s.helpers),
                "parts_done": sum(helper.outcome != "" for helper in s.helpers),
                "photos": s.photos(),
            }
            for s in tasks
        ]
