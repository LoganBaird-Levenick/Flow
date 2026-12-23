"""Tasks by Telegram: the user writes to a bot of their own, and answers Flow's questions there.

Flow asks Telegram for new messages and leaves the connection open until there are some, so nobody
has to be able to reach this computer. The bot listens to one person: whoever has opened the link
that Flow showed. Everything else that is sent to it is ignored.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2 as httpx
import segno
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .chat_text import messages
from .languages import say
from .problems import Problem
from .sandbox import SandboxError
from .sessions import Session

if TYPE_CHECKING:
    from .app import Server

log = logging.getLogger("flow.telegram")

API = "https://api.telegram.org"
WAIT_S = 50  # how long Telegram holds a request for news
PAIR_WITHIN_S = 600
STEP_EVERY_S = 5  # how often the message about what it is doing changes
RETRY_AFTER_S = (2, 10, 60, 300, 900)
TOO_OLD_S = 3600  # what was written while Flow was off
KNOWN = 1000  # messages that can be answered to go on with their task
MAX_FILES, MAX_SENT, MAX_FETCHED = 5, 49_000_000, 20_000_000  # the last two are Telegram's limits
TOKEN = re.compile(r"\d{5,}:[\w-]{30,}")
HANDLED = ["message", "callback_query"]
COMMANDS = {
    "new": "Start a new task, even if a question is open",
    "tasks": "What Flow is doing, and what it did last",
    "stop": "Stop what it is doing",
    "help": "How this works",
}
SETTLED = "This was settled already"
HELP = """\
Write what Flow should do, and it starts. You can attach photos and files.

To go on with a task, <b>reply</b> to one of its messages. A new message is a new task.

If Flow has a question, it asks here. Your next message is the answer."""


class TelegramError(Problem):
    def __init__(self, text: str, code: int = 0, wait: float = 0) -> None:
        super().__init__(text)
        self.code, self.wait = code, wait


@dataclass
class Pairing:
    code: str
    until: float


@dataclass
class State:
    """What has to survive a restart, besides the settings."""

    next: int = 0  # the number of the first update that was not handled yet
    of: dict[str, str] = field(default_factory=dict)  # message -> the session that it is about
    working: dict[str, int] = field(default_factory=dict)  # session -> the message on its progress


class Telegram:
    def __init__(self, server: Server, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.server = server
        self.settings = server.settings
        self.transport = transport
        self.failure = ""  # for the UI
        self.pairing: Pairing | None = None
        self.file = self.settings.data_dir / "telegram.json"
        self.state = State()
        with contextlib.suppress(OSError, ValueError, TypeError):
            self.state = State(**json.loads(self.file.read_text()))
        self.asked: dict[int, tuple[str, str]] = {}  # message -> session, question
        self.brought: list[str] = []  # files that came without a word on what to do with them
        self._http: httpx.AsyncClient | None = None
        self._listening: asyncio.Task[None] | None = None
        self._jobs: set[asyncio.Task[Any]] = set()
        self._following: dict[str, asyncio.Task[None]] = {}
        self._asking: dict[str, str] = {}  # session -> the question that was sent last

    @property
    def set_up(self) -> dict[str, Any]:
        """token, bot, chat {id, name}, alerts, logins"""
        return self.settings.telegram

    @property
    def chat(self) -> int:
        """The person that it listens to. 0: nobody yet."""
        return int((self.set_up.get("chat") or {}).get("id") or 0)

    def say(self, text: str) -> str:
        return say(text, self.settings.language)

    def _save(self) -> None:
        for old in list(self.state.of)[:-KNOWN]:
            del self.state.of[old]
        partial = self.file.with_suffix(".part")
        partial.write_text(json.dumps(self.state.__dict__))
        partial.replace(self.file)

    # -- Telegram's side ------------------------------------------------------------------

    async def ask(self, method: str, files: Any = None, **values: Any) -> Any:
        """Call a method of the Bot API."""
        if self._http is None:
            timeout = httpx.Timeout(30, read=WAIT_S + 20, write=120)
            self._http = httpx.AsyncClient(transport=self.transport, timeout=timeout)
        url = f"{API}/bot{self.set_up.get('token', '')}/{method}"
        try:
            if files:  # a form, in which everything is text
                form = {k: v if isinstance(v, str) else json.dumps(v) for k, v in values.items()}
                response = await self._http.post(url, data=form, files=files)
            else:
                response = await self._http.post(url, json=values)
            answer = response.json()
        except (httpx.HTTPError, ValueError) as error:  # its text could name the address
            raise TelegramError(f"Telegram cannot be reached ({type(error).__name__}).") from None
        if not isinstance(answer, dict) or not answer.get("ok"):
            answer = answer if isinstance(answer, dict) else {}
            code = int(answer.get("error_code") or response.status_code)
            wait = float((answer.get("parameters") or {}).get("retry_after") or 0)
            raise TelegramError(str(answer.get("description") or f"error {code}"), code, wait)
        return answer.get("result")

    async def send_surely(self, html: str, reply_to: int = 0, **more: Any) -> int:
        """The same for what must not get lost if the connection is gone for a while."""
        for pause in RETRY_AFTER_S:
            try:
                return await self.send(html, reply_to, **more)
            except TelegramError as error:
                if error.code and error.code < 500:
                    raise
                self.failure = str(error)
            await asyncio.sleep(pause)
        return await self.send(html, reply_to, **more)

    async def send(self, html: str, reply_to: int = 0, **more: Any) -> int:
        """A message to the user. Returns its number."""
        values: dict[str, Any] = {
            "chat_id": self.chat, "text": html, "parse_mode": "HTML",
            # Otherwise Telegram opens each link that is in a message.
            "link_preview_options": {"is_disabled": True}, **more,
        }  # fmt: skip
        if reply_to:
            values["reply_parameters"] = {
                "message_id": reply_to, "allow_sending_without_reply": True
            }  # fmt: skip
        try:
            return int((await self.ask("sendMessage", **values))["message_id"])
        except TelegramError as error:
            if error.wait:
                await asyncio.sleep(min(error.wait, 60))
            elif error.code == 400:  # it does not like how we wrote it
                values["text"] = re.sub(r"<[^>]*>", "", html)
                values["parse_mode"] = ""
            else:
                raise
        return int((await self.ask("sendMessage", **values))["message_id"])

    # -- listening ------------------------------------------------------------------------

    def start(self) -> None:
        """Listen, if there is a bot. Called again whenever that changes."""
        if self._listening:
            self._listening.cancel()
        self._listening = None
        if self.set_up.get("token"):
            self._listening = asyncio.create_task(self._listen())

    async def close(self) -> None:
        tasks = [t for t in (self._listening, *self._jobs, *self._following.values()) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._listening = None
        if self._http:
            await self._http.aclose()
            self._http = None

    def _soon(self, work: Any) -> None:
        async def careful() -> None:
            try:
                await work
            except (Problem, SandboxError, OSError) as error:
                self.failure = str(error)
                log.warning("Telegram: %s", error)
            except Exception:
                log.exception("a message from Telegram could not be handled")

        job = asyncio.create_task(careful())
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def _listen(self) -> None:
        self._soon(self._tell_of_restart())
        pause = 0.0
        while True:
            await asyncio.sleep(pause)
            try:
                updates = await self._news(WAIT_S)
                while any(u.get("message", {}).get("media_group_id") for u in updates[-1:]):
                    await asyncio.sleep(1)  # photos of an album come one by one
                    more = await self._news(0)
                    if not more:
                        break
                    updates += more
                self.failure, pause = "", 0
            except TelegramError as error:
                self.failure = {
                    401: "Telegram does not know this bot any more. Enter its new token.",
                    409: "Another program, or another Flow, listens to this bot as well.",
                }.get(error.code, str(error))
                if error.code == 401:
                    return
                pause = error.wait or min(max(pause * 2, 5), 60)
                continue
            for one in _together(updates):
                self._soon(self._handle(one))

    async def _news(self, wait: int) -> list[dict[str, Any]]:
        updates = await self.ask(
            "getUpdates", offset=self.state.next, timeout=wait, allowed_updates=HANDLED
        )
        if updates:  # noted before it is handled: rather lose a task than do it twice
            self.state.next = max(int(update["update_id"]) for update in updates) + 1
            self._save()
        return list(updates or [])

    async def _handle(self, updates: list[dict[str, Any]]) -> None:
        if query := updates[0].get("callback_query"):
            if int(query["from"]["id"]) == self.chat:
                await self._pressed(query)
            return
        letters = [u["message"] for u in updates if isinstance(u.get("message"), dict)]
        if not letters or letters[0].get("chat", {}).get("type") != "private":
            return
        text = next((t for m in letters if (t := m.get("text") or m.get("caption"))), "").strip()
        sender = letters[0]["from"]
        if text.startswith("/start ") and self._is_code(text.split()[1]):
            await self._pair(sender)
        elif self.chat and int(sender["id"]) == self.chat:
            await self._read(letters, text)

    # -- whom it listens to ---------------------------------------------------------------

    def _is_code(self, given: str) -> bool:
        pairing = self.pairing
        return bool(
            pairing and time.time() < pairing.until
            and secrets.compare_digest(given.encode(), pairing.code.encode())
        )  # fmt: skip

    async def _pair(self, sender: dict[str, Any]) -> None:
        self.pairing = None
        names = [str(sender.get(part) or "") for part in ("first_name", "last_name")]
        name = " ".join(filter(None, names))[:60]
        chat = {"id": int(sender["id"]), "name": name, "since": time.time()}
        self._change(chat=chat)
        listed = [
            {"command": name, "description": self.say(about)} for name, about in COMMANDS.items()
        ]
        with contextlib.suppress(TelegramError):
            await self.ask("setMyCommands", commands=listed)
        hello = self.say(f"Hello {escape(chat['name'])}. Flow listens to you now.")
        await self.send(f"{hello}\n\n{self.say(HELP)}")

    def _change(self, **values: Any) -> None:
        self.settings.telegram = {**self.set_up, **values}
        self.settings.save()

    # -- what the user writes -------------------------------------------------------------

    async def _read(self, letters: list[dict[str, Any]], text: str) -> None:
        first = letters[0]
        id = int(first["message_id"])
        name, _, rest = text.partition(" ")
        command = name[1:].split("@")[0].lower() if name.startswith("/") else ""
        if command in ("start", "help"):
            await self.send(self.say(HELP))
            return
        if command == "tasks":
            await self.send(self._overview())
            return
        if command == "stop":
            await self._stop_latest(id)
            return
        if command and command != "new":
            sorry = self.say(f"I do not know /{escape(command)}.")
            await self.send(f"{sorry}\n\n{self.say(HELP)}", id)
            return
        text = rest.strip() if command else text
        if time.time() - float(first.get("date") or 0) > TOO_OLD_S:
            again = {"inline_keyboard": [[_button(self.say("Do it now"), "now")]]}
            late = self.say("Flow was off when you wrote this.")
            await self.send(late, id, reply_markup=again)
            return
        names = await self._fetch(letters)
        if (spoken := first.get("voice")) and not text:
            text = await self._listen_to(spoken, id)
            if not text:
                return
        if not text:
            if names:
                self.brought += names
                await self.send(self.say("Got it. What shall I do with it?"), id)
            return
        await self._do(text, names, id, first, fresh=bool(command))

    async def _do(
        self, text: str, names: list[str], id: int, letter: dict[str, Any], fresh: bool = False
    ) -> None:
        answered = str((letter.get("reply_to_message") or {}).get("message_id") or "")
        names, self.brought = [*self.brought, *names], []
        if names:
            text += f"\n\nAttached files, in the working directory: {', '.join(names)}"
        session = None if fresh else self._meant(answered)
        if session is None:
            session = self.server.new_session({"logins": self.set_up.get("logins", True)})
        elif session.lead and not session.busy:
            session = session.lead
        task = session.lead or session
        task.chat = id
        self.server.hear(session, text)
        self._follow(task)

    def _meant(self, answered: str) -> Session | None:
        """The task that a message is about. None: it is a new one."""
        store = self.server.store
        if answered:
            asked = self.asked.get(int(answered))
            id = asked[0] if asked else self.state.of.get(answered, "")
            return store.get(id)
        # What comes right after a question is the answer to it. A yes or no needs its button.
        for id, question in reversed(self._asking.items()):
            session = store.get(id)
            waits = session.pending if session else None
            if waits and waits.id == question and waits.kind == "ask":
                return session
        return None

    async def _fetch(self, letters: list[dict[str, Any]]) -> list[str]:
        """Put what is attached into the working directory. Returns the names."""
        found = []
        for letter in letters:
            sent = letter.get("document") or letter.get("video") or letter.get("audio")
            if photos := letter.get("photo"):
                sent = photos[-1]  # the largest one
            if sent:
                stem = time.strftime("photo %Y-%m-%d %H.%M.%S", time.localtime())
                found.append((sent, sent.get("file_name") or f"{stem} {letter['message_id']}.jpg"))
        if not found:
            return []
        taken = {str(file["path"]) for file in await self.server.sandbox.list_files()}
        names = []
        for sent, name in found:
            if int(sent.get("file_size") or 0) > MAX_FETCHED:
                raise await self._sorry(f"“{name}” is too large. A bot gets no more than 20 MB.")
            name = _free(Path(str(name)).name.lstrip(".") or "file", taken)
            content = await self.download(str(sent["file_id"]))
            await self.server.sandbox.put_file(name, content)
            taken.add(name)
            names.append(name)
        return names

    async def _listen_to(self, spoken: dict[str, Any], id: int) -> str:
        """What was said in a voice message. The user gets to see what was understood."""
        try:
            text = await self.server.voice.hear(await self.download(str(spoken["file_id"])))
        except Problem as error:
            await self.send(escape(self.say(str(error))), id)
            return ""
        silent = self.say("I could not hear any words.")
        await self.send(f"“{escape(text, quote=False)}”" if text else silent, id)
        return text

    async def _sorry(self, text: str) -> Problem:
        await self.send(escape(self.say(text)))
        return Problem(text)

    async def download(self, file_id: str) -> bytes:
        path = (await self.ask("getFile", file_id=file_id)).get("file_path")
        assert self._http is not None
        try:
            response = await self._http.get(f"{API}/file/bot{self.set_up['token']}/{path}")
        except httpx.HTTPError as error:
            raise TelegramError(f"A file did not arrive ({type(error).__name__}).") from None
        if response.status_code != 200:
            raise TelegramError(f"A file did not arrive ({response.status_code}).")
        return response.content

    # -- buttons --------------------------------------------------------------------------

    async def _pressed(self, query: dict[str, Any]) -> None:
        letter = query.get("message") or {}
        id = int(letter.get("message_id") or 0)
        what, _, about = str(query.get("data") or "").partition(" ")
        said = ""
        if what == "stop":
            session = self.server.store.get(about)
            if session and session.busy:
                await self.server.stop_session(session)
            said = "Stopped"
        elif what == "now":
            written = letter.get("reply_to_message") or {}
            await self._forget_buttons(id)
            if text := str(written.get("text") or written.get("caption") or "").strip():
                names = await self._fetch([written])
                await self._do(text.removeprefix("/new "), names, written["message_id"], written)
        elif what in ("once", "task", "no") and id in self.asked:
            session_id, question = self.asked.pop(id)
            session = self.server.store.get(session_id)
            reply = {
                "id": question,
                "approved": what != "no",
                "scope": "" if what == "no" else what,
            }
            fits = session is not None and session.answer(reply)
            said = ("Refused" if what == "no" else "Allowed") if fits else SETTLED
            await self._forget_buttons(id, said)
        elif what != "done":
            await self._forget_buttons(id, SETTLED)
        said = self.say(said)
        await self.ask("answerCallbackQuery", callback_query_id=query["id"], text=said)

    async def _forget_buttons(self, id: int, said: str = "") -> None:
        """Take the buttons away, and leave what was pressed."""
        left = {"inline_keyboard": [[_button(self.say(said), "done")]] if said else []}
        with contextlib.suppress(TelegramError):
            await self.ask(
                "editMessageReplyMarkup", chat_id=self.chat, message_id=id, reply_markup=left
            )

    # -- what Flow says -------------------------------------------------------------------

    def looks_after(self, session: Session) -> bool:
        """Whether a task came from here, so that nothing else has to tell the user about it."""
        return bool(self.chat and (session.lead or session).chat)

    def _follow(self, task: Session) -> None:
        if task.id not in self._following:
            self._following[task.id] = asyncio.create_task(self._report(task))

    async def _report(self, task: Session) -> None:
        told = None
        try:
            while task.task is not told:  # the user may write while the last answer is on its way
                told = await self._report_run(task)
        finally:
            del self._following[task.id]

    async def _report_run(self, task: Session) -> asyncio.Task[None] | None:
        """Show what a task is doing, ask what it asks, and send its answer."""
        run = task.task
        shown = self.say("On it.")
        stop = {"inline_keyboard": [[_button(self.say("Stop"), f"stop {task.id}")]]}
        try:
            progress = await self.send_surely(shown, task.chat, reply_markup=stop)
            self._note(progress, task)
            self.state.working[task.id] = progress
            self._save()
            changed = time.monotonic()
            while task.busy:
                assert task.task is not None
                await asyncio.wait([task.task], timeout=0.5)
                for one in (task, *task.helpers):
                    await self._ask_user(one)
                now = self.say(_progress(task))
                if now != shown and time.monotonic() - changed > STEP_EVERY_S and task.busy:
                    shown, changed = now, time.monotonic()
                    with contextlib.suppress(TelegramError):
                        await self.ask(
                            "editMessageText", chat_id=self.chat, message_id=progress, text=now,
                            parse_mode="HTML", reply_markup=stop,
                        )  # fmt: skip
            # All at once: with the next message, the task begins again.
            run, parts, conclusion = task.task, self._result(task), task.conclusion
            done = task.outcome == "done"
            with contextlib.suppress(TelegramError):
                await self.ask("deleteMessage", chat_id=self.chat, message_id=progress)
            for part in parts:
                self._note(await self.send_surely(part, task.chat), task)
            if done:
                await self._send_files(task, conclusion)
        except TelegramError as error:
            self.failure = str(error)
        # Not after a cancel, which means that Flow ends. See _tell_of_restart.
        self.state.working.pop(task.id, None)
        for one in (task, *task.helpers):
            self._asking.pop(one.id, None)
        self._save()
        return run

    def _result(self, task: Session) -> list[str]:
        match task.outcome:
            case "done":
                return messages(task.conclusion_with_sources) or [self.say("Done.")]
            case "stopped":
                return [self.say("Stopped.")]
            case _:
                return [escape(self.say(f"That did not work. {task.trouble}"), quote=False)]

    async def _ask_user(self, session: Session, title: str = "") -> bool:
        """Send what a task or one of its helpers wants to know, once."""
        waits = session.pending
        if waits is None or self._asking.get(session.id) == waits.id:
            return False
        self._asking.pop(session.id, None)  # so that the latest is the last one
        self._asking[session.id] = waits.id
        pending = (session.lead or session).summary()["pending"] or {}
        if pending.get("session") != session.id:  # another one of the team asks first
            self._asking.pop(session.id, None)
            return False
        text = [f"<b>{escape(title)}</b>"] if title else []
        question = self.say(pending["question"] or "Flow wants to run this code:")
        text.append(escape(question, quote=False))
        if pending["code"]:
            text.append(f"<pre>{escape(pending['code'][:2500], quote=False)}</pre>")
        asked = next((e for e in reversed(session.events) if e.get("id") == waits.id), {})
        if asked.get("person") and self.settings.address:  # can only be done in the browser
            link = self.server.alerts.link(session)
            text.append(f'<a href="{escape(link)}">{self.say("Open in Flow")}</a>')
        if pending["kind"] == "ask":
            answer = self.say("Your answer")
            markup: dict[str, Any] = {"force_reply": True, "input_field_placeholder": answer}
        else:
            held = asked
            if held.get("kind") == "press" and held.get("fields"):
                form = [f"{name}: {value}" for name, value in held["fields"][:12]]
                text.append(escape("\n".join(form)[:1000], quote=False))
            choices = _choices(pending["kind"], held.get("scopes") or ["once"])
            markup = {
                "inline_keyboard": [
                    [_button(self.say(one["text"]), one["callback_data"]) for one in row]
                    for row in choices
                ]
            }
        id = await self.send_surely("\n\n".join(text), reply_markup=markup)
        self._note(id, session)
        self.asked[id] = (session.id, waits.id)
        for old in list(self.asked)[:-KNOWN]:
            del self.asked[old]
        return True

    async def _send_files(self, task: Session, conclusion: str) -> None:
        """Files that it has made and speaks of."""
        with contextlib.suppress(SandboxError):
            made = [
                file for file in await self.server.sandbox.list_files()
                if file["mtime"] >= task.started and file["size"] <= MAX_SENT
                and Path(file["path"]).name in conclusion
            ]  # fmt: skip
            for file in made[:MAX_FILES]:
                _, body = await self.server.sandbox.open_file(file["path"])
                content = b"".join([piece async for piece in _limited(body)])
                sent = await self.ask(
                    "sendDocument", files={"document": (Path(file["path"]).name, content)},
                    chat_id=self.chat,
                )  # fmt: skip
                self._note(int(sent["message_id"]), task)

    def _note(self, message: int, session: Session) -> None:
        self.state.of[str(message)] = session.id

    async def alert(self, title: str, text: str, link: str, session: Session | None) -> str:
        """What is told by other ways too, about tasks that were started elsewhere.

        Returns what went wrong, if anything."""
        if not self.chat or not self.set_up.get("alerts", True):
            return ""
        try:
            if session and session.pending and await self._ask_user(session, title):
                return ""
            parts = messages(text) if text.strip() else []
            name = self.say("Open in Flow")
            where = f'\n\n<a href="{escape(link)}">{name}</a>' if self.settings.address else ""
            parts[-1:] = [(parts or [""])[-1] + where]
            for index, part in enumerate(parts):
                head = f"<b>{escape(title)}</b>\n" if index == 0 else ""
                id = await self.send(f"{head}{part}".strip())
                if session:
                    self._note(id, session.lead or session)
            self._save()
        except TelegramError as error:
            return f"Telegram: {error}"
        return ""

    def _overview(self) -> str:
        lines = []
        for task in self.server.store.list()[:12]:
            session = self.server.store.get(task["id"])
            if session is None:
                continue
            title = escape(task["title"], quote=False)
            if session.busy:
                lines.insert(0, f"▶ <b>{title}</b>\n{self.say(_progress(session))}")
            elif len(lines) < 6:
                mark = {"done": "✓", "failed": "✗"}.get(session.outcome, "–")
                lines.append(f"{mark} {title}")
        return "\n\n".join(lines) or self.say("Nothing yet. Write what Flow should do.")

    async def _stop_latest(self, id: int) -> None:
        running = [s for s in self.server.store.sessions.values() if s.busy and s.chat]
        if not running:
            await self.send(self.say("Nothing that you started here is running."), id)
            return
        latest = max(running, key=lambda session: session.started)
        await self.server.stop_session(latest)  # its end is told like any other

    async def _tell_of_restart(self) -> None:
        """Tasks end when Flow does. Whoever waits for one should know."""
        for id, message in list(self.state.working.items()):
            session = self.server.store.get(id)
            if session is None or session.busy or not self.chat:
                self.state.working.pop(id, None)
                continue
            text = self.say("Flow was started again while it worked on this. Reply here to go on.")
            with contextlib.suppress(TelegramError):
                await self.ask("deleteMessage", chat_id=self.chat, message_id=message)
            self._note(await self.send(text, session.chat), session)
            self.state.working.pop(id, None)
        self._save()

    # -- for the interface ----------------------------------------------------------------

    def public(self) -> dict[str, Any]:
        now = self.set_up
        return {
            "bot": now.get("bot", ""), "chat": (now.get("chat") or {}).get("name", ""),
            "paired": bool(self.chat), "greeted": (now.get("chat") or {}).get("since", 0),
            "alerts": now.get("alerts", True),
            "logins": now.get("logins", True), "failure": self.failure,
        }  # fmt: skip

    def routes(self) -> list[Route]:
        return [
            Route("/api/telegram", self.show),
            Route("/api/telegram", self.put, methods=["PUT"]),
            Route("/api/telegram", self.remove, methods=["DELETE"]),
            Route("/api/telegram/pair", self.pair, methods=["POST"]),
        ]

    async def show(self, _: Request) -> JSONResponse:
        return JSONResponse(self.public())

    async def put(self, request: Request) -> JSONResponse:
        from .personal import body_of

        data = await body_of(request)
        self._change(**{name: bool(data[name]) for name in ("alerts", "logins") if name in data})
        if "token" in data:
            found = TOKEN.search(str(data["token"]))  # also in the whole message of BotFather
            if found is None:
                raise Problem("This is not the token of a bot. It looks like 123456:ABC-DEF….")
            await self._use(found.group())
        return JSONResponse(self.public())

    async def _use(self, token: str) -> None:
        before = self.settings.telegram
        self.settings.telegram = {**before, "token": token}
        try:
            about = await self.ask("getMe")
            await self.ask("deleteWebhook")  # with one, it would not answer us
        except TelegramError as error:
            self.settings.telegram = before
            wrong = "Telegram does not know this token." if error.code in (401, 404) else str(error)
            raise Problem(wrong) from None
        same = before.get("bot") == about["username"]
        self._change(bot=about["username"], chat=before.get("chat") if same else None)
        if not same:
            self.state = State()
            self._save()
        self.failure = ""
        self.start()

    async def pair(self, _: Request) -> JSONResponse:
        if not self.set_up.get("token"):
            raise Problem("Enter the token of your bot first.")
        self.pairing = Pairing(secrets.token_urlsafe(18), time.time() + PAIR_WITHIN_S)
        link = f"https://t.me/{self.set_up['bot']}?start={self.pairing.code}"
        image = segno.make(link, error="m").svg_data_uri(scale=6, border=2)
        return JSONResponse({"link": link, "image": image, "until": self.pairing.until})

    async def remove(self, _: Request) -> Response:
        self.settings.telegram = {}
        self.settings.save()
        self.failure, self.pairing, self.state = "", None, State()
        self._save()
        self.start()
        return Response(status_code=204)


def _together(updates: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Photos of one album belong to one message."""
    groups: list[list[dict[str, Any]]] = []
    album = ""
    for update in updates:
        id = str((update.get("message") or {}).get("media_group_id") or "")
        if id and id == album:
            groups[-1].append(update)
        else:
            groups.append([update])
        album = id
    return groups


def _button(text: str, data: str) -> dict[str, str]:
    return {"text": text, "callback_data": data}


def _choices(kind: str, scopes: list[str]) -> list[list[dict[str, str]]]:
    if kind == "plan":
        return [[_button("Go ahead", "once"), _button("No", "no")]]
    first = "once" if "once" in scopes else "task"
    rows = [[_button("Allow", first), _button("Refuse", "no")]]
    if first == "once" and "task" in scopes:
        rows.append([_button("Allow for this whole task", "task")])
    return rows


def _progress(task: Session) -> str:
    step = task.step or next((h.step for h in task.helpers if h.busy and h.step), "")
    if task.pending or any(helper.pending for helper in task.helpers):
        return "Waiting for your answer."
    return escape(step[:300].lstrip("# "), quote=False) or "On it."


def _free(name: str, taken: set[str]) -> str:
    """The name, or one with a number if there is such a file already."""
    path, number, free = Path(name), 2, name
    while free in taken:
        free, number = f"{path.stem} {number}{path.suffix}", number + 1
    return free


async def _limited(body: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    size = 0
    async for piece in body:
        size += len(piece)
        if size > MAX_SENT:
            raise SandboxError("The file has grown too large to send.")
        yield piece
