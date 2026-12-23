"""Tell the user when something happens while they are not looking."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import smtplib
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx2 as httpx

from .config import Settings
from .languages import say
from .problems import Problem
from .push import Push
from .sessions import Session

if TYPE_CHECKING:
    from .telegram import Telegram

log = logging.getLogger("flow.alerts")

PATIENCE_S = 20  # for somebody who is there to answer
WORDS = (  # what sw.js says
    "Allow", "Refuse", "This has been answered already", "Flow could not be reached",
    "Your answer did not get through. Open Flow to try again.",
)  # fmt: skip
LONG_TASK_S = 60  # a shorter one was hardly worth leaving
SAFE_TOPIC = 16  # letters. A shorter one can be guessed, and with it a yes be given.
SECRET = ("password", "token")
FIELDS = {
    "ntfy": ("server", "topic", "token"),
    "email": ("host", "port", "security", "username", "password", "sender", "to"),
    "webhook": ("url",),
}


class AlertError(Problem):
    pass


def clean(data: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    """Check a channel that comes from the UI. Secrets that are left out stay as they were."""
    kind = data.get("kind")
    if kind not in FIELDS:
        raise AlertError("Choose how you want to be told.")
    channel: dict[str, Any] = {"kind": kind, "on": bool(data.get("on", True))}
    for name in FIELDS[kind]:
        value = str(data.get(name) or "").strip()
        if not value and name in SECRET and current:
            value = current.get(name, "")
        channel[name] = value
    match kind:
        case "ntfy":
            channel["server"] = (channel["server"] or "https://ntfy.sh").rstrip("/")
            channel["topic"] = channel["topic"] or f"flow-{secrets.token_urlsafe(12)}"
            _check_url(channel["server"])
            channel["answers"] = bool(data.get("answers"))
            if channel["answers"] and not channel["token"] and len(channel["topic"]) < SAFE_TOPIC:
                raise AlertError(
                    "This topic is easy to guess, and whoever knows it could press the buttons. "
                    "Leave it empty to get a safe one, or switch the buttons off."
                )
        case "webhook":
            _check_url(channel["url"])
        case "email":
            if not channel["host"] or "@" not in channel["to"]:
                raise AlertError("Enter the mail server and your address.")
            channel["port"] = channel["port"] or "465"
            if not channel["port"].isdigit():
                raise AlertError("The port is a number.")
            if channel["security"] not in ("ssl", "starttls", "none"):
                channel["security"] = "starttls" if channel["port"] == "587" else "ssl"
            channel["sender"] = channel["sender"] or channel["username"] or channel["to"]
    return channel


def _check_url(url: str) -> None:
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
        raise AlertError("The address must start with http:// or https://.")


@dataclass
class Question:
    """One that was sent out, and can be answered from there."""

    session: Session
    id: str
    code: str  # good for one answer to this question, and nothing else


class Alerts:
    def __init__(
        self,
        settings: Settings,
        push: Push | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.push = push
        self.transport = transport
        self.telegram: Telegram | None = None
        self.mark: Callable[[], str] = str  # see people.py
        self.failure = ""  # of the last attempt, for the UI
        self.questions: dict[str, Question] = {}  # by code
        self._waiting: dict[str, asyncio.Task[None]] = {}
        self._sending: set[asyncio.Task[None]] = set()
        self._listening: asyncio.Task[None] | None = None

    @property
    def channels(self) -> list[dict[str, Any]]:
        return self.settings.alerts.setdefault("channels", [])

    def wanted(self, event: str) -> bool:
        return bool(self.settings.alerts.get("events", {}).get(event, True))

    def public(self) -> dict[str, Any]:
        """For the UI, without secrets."""
        channels = [
            {
                **{k: v for k, v in channel.items() if k not in SECRET},
                **{f"has_{name}": bool(channel[name]) for name in SECRET if name in channel},
            }
            for channel in self.channels
        ]
        events = {name: self.wanted(name) for name in ("question", "finished")}
        return {"channels": channels, "events": events, "failure": self.failure}

    def put(self, data: dict[str, Any]) -> None:
        """Save one channel per kind, or the choice of events."""
        if "kind" in data:
            current = next((c for c in self.channels if c["kind"] == data["kind"]), None)
            channel = clean(data, current)
            if current:
                self.channels[self.channels.index(current)] = channel
            else:
                self.channels.append(channel)
        if isinstance(events := data.get("events"), dict):
            known = self.settings.alerts.setdefault("events", {})
            known |= {k: bool(v) for k, v in events.items() if k in ("question", "finished")}
        self.settings.save()

    def remove(self, kind: str) -> None:
        self.channels[:] = [c for c in self.channels if c["kind"] != kind]
        self.settings.save()

    # -- when -----------------------------------------------------------------------------

    def watch(self, session: Session) -> None:
        """Called whenever a session's status changes."""
        waiting = self._waiting.pop(session.id, None)
        if waiting:
            waiting.cancel()
        self.questions = {c: q for c, q in self.questions.items() if q.session is not session}
        if not self.questions and self._listening:
            self._listening.cancel()
            self._listening = None
        if session.origin == "check" or (self.telegram and self.telegram.looks_after(session)):
            return
        if session.status == "waiting" and session.pending and self.wanted("question"):
            self._waiting[session.id] = asyncio.create_task(self._ask(session))
        elif (
            session.status == "idle"
            and session.outcome in ("done", "failed")
            and not session.parent
            and not session.origin  # routines have rules of their own
            and session.finished - session.started > LONG_TASK_S
            and self.wanted("finished")
        ):
            done = session.outcome == "done"
            self.send(
                f"{'Done' if done else 'Did not finish'}: {session.title}",
                session.conclusion if done else session.trouble,
                session,
            )

    async def _ask(self, session: Session) -> None:
        await asyncio.sleep(PATIENCE_S)
        self._waiting.pop(session.id, None)
        if session.pending is None:
            return
        task = session.lead or session
        pending = task.summary()["pending"] or {}
        text = pending.get("question") or "It wants to run some code."
        question = None
        if session.pending.kind in ("approve", "hold", "plan"):  # yes or no
            question = Question(session, session.pending.id, secrets.token_urlsafe(12))
            self.questions[question.code] = question
        self.send(f"Needs you: {task.title}", text, session, urgent=True, question=question)

    def answer(self, code: str, yes: bool) -> bool:
        """An answer that came back from an alert."""
        question = self.questions.pop(code, None)
        if question is None:
            return False
        return question.session.answer({"approved": yes, "id": question.id})

    # -- how ------------------------------------------------------------------------------

    def send(
        self, title: str, text: str, session: Session | None, urgent: bool = False,
        question: Question | None = None, page: str = "",
    ) -> None:  # fmt: skip
        """`page` is what the alert leads to, if it is not the page of the task."""
        task = asyncio.create_task(self.deliver(title, text, session, urgent, question, page))
        self._sending.add(task)
        task.add_done_callback(self._sending.discard)

    def path(self, session: Session | None, page: str = "") -> str:
        """Where an alert leads to: a page of its own, or the one of the task."""
        if session is None and not page:
            return "/"
        if session and not page:
            lead = session.lead or session
            page = f"task/{lead.id}" + (f"/{session.id}" if session.lead else "")
        return f"/{self.mark()}#/{page}"

    def link(self, session: Session | None) -> str:
        base = self.settings.address or f"http://localhost:{self.settings.public_port}"
        return base + (self.path(session) if session else "")

    async def deliver(
        self, title: str, text: str, session: Session | None, urgent: bool = False,
        question: Question | None = None, page: str = "",
    ) -> None:  # fmt: skip
        where = self.path(session, page)
        link = self.link(None) + (where if session or page else "")
        text = say(text.strip(), self.settings.language)
        title = say(title, self.settings.language)[:200]
        text = text if len(text) <= 1500 else text[:1499] + "…"
        failures = []
        for channel in [c for c in self.channels if c["on"]]:
            try:
                await self._send_to(channel, title, text, link, urgent, question)
            except (AlertError, OSError, httpx.HTTPError, smtplib.SMTPException) as error:
                failures.append(f"{channel['kind']}: {error}")
                log.warning("could not send an alert by %s: %s", channel["kind"], error)
        if self.push:
            answer = {"session": question.session.id, "id": question.id} if question else None
            if answer and self.settings.language not in ("", "en"):
                answer["words"] = {one: say(one, self.settings.language) for one in WORDS}
            failures.append(await self.push.send(title, text, where, urgent, answer))
        if self.telegram:
            failures.append(await self.telegram.alert(title, text, link, session))
        self.failure = " ".join(filter(None, failures))

    async def test(self, kind: str) -> None:
        channel = next((c for c in self.channels if c["kind"] == kind), None)
        if channel is None:
            raise AlertError("This is not set up yet.")
        try:
            await self._send_to(
                channel, say("Flow can reach you", self.settings.language),
                say("This is a test.", self.settings.language), self.link(None), False,
            )  # fmt: skip
        except (OSError, httpx.HTTPError, smtplib.SMTPException) as error:
            raise AlertError(f"That did not work: {error}") from None

    async def _send_to(
        self, channel: dict[str, Any], title: str, text: str, link: str, urgent: bool,
        question: Question | None = None,
    ) -> None:  # fmt: skip
        if channel["kind"] == "email":
            await asyncio.to_thread(_send_mail, channel, title, f"{text}\n\n{link}\n")
            return
        headers = {}
        if channel["kind"] == "ntfy":
            url = channel["server"]
            body = {
                "topic": channel["topic"], "title": title, "message": text or title,
                "click": link, "priority": 4 if urgent else 3,
            }  # fmt: skip
            headers = _ntfy_headers(channel)
            if question and channel.get("answers"):
                yes, no, look = (
                    say(word, self.settings.language) for word in ("Allow", "Refuse", "Open")
                )
                body["actions"] = [
                    _ntfy_button(channel, yes, f"{question.code} yes"),
                    _ntfy_button(channel, no, f"{question.code} no"),
                    {"action": "view", "label": look, "url": link},
                ]
                self._listen(channel)
        else:
            url = channel["url"]
            both = f"{title}\n{text}\n{link}"
            # `text` is what Slack and Mattermost show, `content` is for Discord.
            body = {
                "title": title, "message": text, "link": link, "urgent": urgent,
                "text": both, "content": both,
            }  # fmt: skip
        async with httpx.AsyncClient(transport=self.transport, timeout=20) as client:
            response = await client.post(url, content=json.dumps(body), headers={
                "Content-Type": "application/json", **headers
            })  # fmt: skip
        if response.status_code >= 300:
            raise AlertError(f"the server answered {response.status_code}")

    # -- answers --------------------------------------------------------------------------

    def _listen(self, channel: dict[str, Any]) -> None:
        if self._listening is None or self._listening.done():
            self._listening = asyncio.create_task(self._hear(channel))

    async def _hear(self, channel: dict[str, Any]) -> None:
        """Wait for what the buttons send, for as long as a question is open.

        We ask the ntfy server for it, so nobody has to be able to reach this computer.
        """
        url = f"{channel['server']}/{_answers_topic(channel)}/json"
        since = str(int(time.time()) - 5)
        timeout = httpx.Timeout(20, read=90)  # it says something every 45 seconds
        while self.questions:
            try:
                async with (
                    httpx.AsyncClient(transport=self.transport, timeout=timeout) as client,
                    client.stream(
                        "GET", url, params={"since": since}, headers=_ntfy_headers(channel)
                    ) as response,
                ):
                    if response.status_code >= 300:
                        raise AlertError(f"the server answered {response.status_code}")
                    async for line in response.aiter_lines():
                        event = json.loads(line) if line.strip() else {}
                        if event.get("event") == "message":
                            since = str(event.get("id") or since)
                            code, _, word = str(event.get("message") or "").partition(" ")
                            self.answer(code, word == "yes")
            except (AlertError, httpx.HTTPError, ValueError) as error:
                self.failure = f"ntfy, waiting for an answer: {error}"
            await asyncio.sleep(5)


def _answers_topic(channel: dict[str, Any]) -> str:
    return f"{channel['topic']}-answers"


def _ntfy_headers(channel: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {channel['token']}"} if channel["token"] else {}


def _ntfy_button(channel: dict[str, Any], label: str, answer: str) -> dict[str, Any]:
    return {
        "action": "http", "label": label, "method": "POST", "clear": True,
        "url": f"{channel['server']}/{_answers_topic(channel)}", "body": answer,
        "headers": _ntfy_headers(channel),
    }  # fmt: skip


def _send_mail(channel: dict[str, Any], title: str, text: str) -> None:
    message = EmailMessage()
    message["Subject"], message["From"] = " ".join(title.split()), channel["sender"]
    message["To"] = channel["to"]
    message.set_content(text)
    host, port, context = channel["host"], int(channel["port"]), ssl.create_default_context()
    if channel["security"] == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=20, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
    with server:
        if channel["security"] == "starttls":
            server.starttls(context=context)
        if channel["username"]:
            server.login(channel["username"], channel["password"])
        server.send_message(message)
