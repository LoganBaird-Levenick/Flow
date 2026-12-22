"""Tell the user when something happens while they are not looking."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlsplit

import httpx2 as httpx

from .config import Settings
from .problems import Problem
from .sessions import Session

log = logging.getLogger("flow.alerts")

PATIENCE_S = 20  # for somebody who is there to answer
LONG_TASK_S = 60  # a shorter one was hardly worth leaving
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


class Alerts:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.failure = ""  # of the last attempt, for the UI
        self._waiting: dict[str, asyncio.Task[None]] = {}
        self._sending: set[asyncio.Task[None]] = set()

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
        return {
            "channels": channels, "events": events, "failure": self.failure,
            "address": self.settings.alerts.get("address", ""),
        }  # fmt: skip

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
        if "address" in data:
            address = str(data["address"] or "").strip().rstrip("/")
            if address:
                _check_url(address)
            self.settings.alerts["address"] = address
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
        if session.origin == "check":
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
        task = session.lead or session
        pending = task.summary()["pending"] or {}
        question = pending.get("question") or "It wants to run some code."
        self.send(f"Needs you: {task.title}", question, session, urgent=True)

    # -- how ------------------------------------------------------------------------------

    def send(self, title: str, text: str, session: Session | None, urgent: bool = False) -> None:
        task = asyncio.create_task(self.deliver(title, text, session, urgent))
        self._sending.add(task)
        task.add_done_callback(self._sending.discard)

    def link(self, session: Session | None) -> str:
        base = (
            self.settings.alerts.get("address") or f"http://localhost:{self.settings.public_port}"
        )
        if session is None:
            return base
        lead = session.lead or session
        return f"{base}/#/task/{lead.id}" + (f"/{session.id}" if session.lead else "")

    async def deliver(
        self, title: str, text: str, session: Session | None, urgent: bool = False
    ) -> None:
        text = text.strip()
        text = text if len(text) <= 1500 else text[:1499] + "…"
        for channel in [c for c in self.channels if c["on"]]:
            try:
                await self._send_to(channel, title[:200], text, self.link(session), urgent)
                self.failure = ""
            except (AlertError, OSError, httpx.HTTPError, smtplib.SMTPException) as error:
                self.failure = f"{channel['kind']}: {error}"
                log.warning("could not send an alert by %s: %s", channel["kind"], error)

    async def test(self, kind: str) -> None:
        channel = next((c for c in self.channels if c["kind"] == kind), None)
        if channel is None:
            raise AlertError("This is not set up yet.")
        try:
            await self._send_to(
                channel, "Flow can reach you", "This is a test.", self.link(None), False
            )
        except (OSError, httpx.HTTPError, smtplib.SMTPException) as error:
            raise AlertError(f"That did not work: {error}") from None

    async def _send_to(
        self, channel: dict[str, Any], title: str, text: str, link: str, urgent: bool
    ) -> None:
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
            if channel["token"]:
                headers["Authorization"] = f"Bearer {channel['token']}"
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
