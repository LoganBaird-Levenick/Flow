"""One-time codes from a mailbox that the user has chosen, read over IMAP and never changed.

Many sites send a code to confirm a sign-in. While Flow signs in, it looks for new mail that
belongs to that site, takes the code out and has it typed into the page. The model does not see
the mail.
"""

from __future__ import annotations

import asyncio
import contextlib
import email
import email.policy
import imaplib
import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import Any

from ..sandbox.settings import site_of
from .config import Settings
from .problems import Problem
from .vault import host_of

log = logging.getLogger("flow.mailbox")

PATIENCE_S = 75  # for a mail to arrive
PAUSE_S = 3
LATEST = 12  # how many mails are looked at
SIZE = 200_000  # bytes of one mail
SECURITY = ("ssl", "starttls", "none")

# Where the mail of well-known addresses is.
SERVERS = {
    "gmail.com": "imap.gmail.com", "googlemail.com": "imap.gmail.com",
    "icloud.com": "imap.mail.me.com", "me.com": "imap.mail.me.com", "mac.com": "imap.mail.me.com",
    "yahoo.com": "imap.mail.yahoo.com", "yahoo.de": "imap.mail.yahoo.com",
    "aol.com": "imap.aol.com", "fastmail.com": "imap.fastmail.com",
    "gmx.de": "imap.gmx.net", "gmx.net": "imap.gmx.net", "gmx.at": "imap.gmx.net",
    "gmx.com": "imap.gmx.com", "web.de": "imap.web.de", "t-online.de": "secureimap.t-online.de",
    "posteo.de": "posteo.de", "mailbox.org": "imap.mailbox.org", "zoho.com": "imap.zoho.com",
    "orange.fr": "imap.orange.fr", "free.fr": "imap.free.fr", "laposte.net": "imap.laposte.net",
    "libero.it": "imapmail.libero.it", "yandex.com": "imap.yandex.com",
}  # fmt: skip
MICROSOFT = ("outlook.", "hotmail.", "live.", "msn.")

WORDS = re.compile(
    r"\bcodes?\b|\bkode\b|\bkod\b|código|codice|\bpin\b|\btan\b|passcode|verif|einmal|bestätig"
    r"|one.?time|otp|confirm|kennwort|コード|코드|验证码|驗證碼",
    re.I,
)
NUMBER = re.compile(
    r"(?<![\w.,/#:€$£&=+-])(\d{4,8}|\d{3}[ \u00a0-]\d{3,4})(?![\w/€$£%]|[.,:]\d|-\d)"
)
MIXED = re.compile(
    r"(?<![\w/=.-])(?=[A-Z0-9-]*\d)(?=[A-Z0-9-]*[A-Z])([A-Z0-9]{4,8}|[A-Z0-9]{3,5}-[A-Z0-9]{3,5})(?![\w/=-])"
)
YEAR = re.compile(r"(19|20)\d\d")


class MailboxError(Problem):
    pass


class _Text(HTMLParser):
    """What a mail in HTML shows, one line for each block."""

    HIDDEN = ("style", "script", "title", "head")
    INLINE = ("a", "b", "strong", "i", "em", "span", "font", "u")

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self.hidden += tag in self.HIDDEN
        if tag not in self.INLINE:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        self.hidden -= tag in self.HIDDEN and self.hidden > 0
        if tag not in self.INLINE:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def text_of(message: EmailMessage) -> str:
    part = message.get_body(("plain", "html"))
    if part is None:
        return ""
    try:
        content = str(part.get_content())
    except (LookupError, ValueError, AttributeError):  # an empty or a broken mail
        return ""
    if part.get_content_subtype() == "html":
        reader = _Text()
        reader.feed(content)
        content = "".join(reader.parts)
    lines = (" ".join(line.split()) for line in content.splitlines())
    return "\n".join(line for line in lines if line)


def concerns(message: EmailMessage, text: str, site: str) -> bool:
    """Whether a mail has to do with a site: its name is in the sender, the subject or the text."""
    name = re.sub(r"\W", "", site_of(host_of(site)).split(".")[0]).lower()
    said = f"{message.get('From', '')} {message.get('Subject', '')} {text}"
    return bool(name) and name in re.sub(r"[^\w.@]", "", said).lower()


def find_code(subject: str, text: str) -> str:
    """The code in a mail: the number that stands where a code would, or nothing."""
    best, found = 0, ""
    lines = [subject, *text.splitlines()]
    for number, line in enumerate(lines):
        around = " ".join(lines[max(0, number - 2) : number + 1])
        for pattern, worth in ((NUMBER, 2), (MIXED, 1)):
            for match in pattern.finditer(line):
                code = match[1]
                near = WORDS.search(line[max(0, match.start() - 60) : match.end() + 40])
                score = worth + 4 * bool(near) + 3 * (line.strip() == code)
                score += 2 * bool(WORDS.search(around)) + (number == 0)
                if YEAR.fullmatch(code) and not near:
                    continue
                if score > best and (near or WORDS.search(around)):
                    best, found = score, code
    return re.sub(r"[ \u00a0]", "", found) if NUMBER.fullmatch(found) else found


# -- the connection ---------------------------------------------------------------------------


def _open(box: dict[str, Any]) -> imaplib.IMAP4:
    """Connect, sign in and open the inbox for reading only."""
    host, port, security = box["host"], int(box["port"]), box["security"]
    if security == "ssl":
        server: imaplib.IMAP4 = imaplib.IMAP4_SSL(host, port, timeout=20)
    else:
        server = imaplib.IMAP4(host, port, timeout=20)
        if security == "starttls":
            server.starttls()
    try:
        server.login(box["username"], box["password"])
        status, _ = server.select("INBOX", readonly=True)
        if status != "OK":
            raise MailboxError("The mailbox has no inbox.")
    except BaseException:
        with contextlib.suppress(OSError, imaplib.IMAP4.error):
            server.shutdown()
        raise
    return server


def _recent(server: imaplib.IMAP4, since: float) -> list[EmailMessage]:
    """Mail that came after a moment, the newest first."""
    day = (datetime.fromtimestamp(since, UTC) - timedelta(days=1)).strftime("%d-%b-%Y")
    server.noop()
    _, found = server.uid("SEARCH", f"(SINCE {day})")
    numbers = (found[0] or b"").split()[-LATEST:]
    mails = []
    for number in reversed(numbers):
        _, data = server.uid("FETCH", number.decode(), f"(INTERNALDATE BODY.PEEK[]<0.{SIZE}>)")
        for item in data:
            if isinstance(item, tuple):
                arrived = imaplib.Internaldate2tuple(item[0])
                if arrived and time.mktime(arrived) >= since:
                    message = email.message_from_bytes(item[1], policy=email.policy.default)
                    mails.append(message)
    return mails


class Mailbox:
    def __init__(
        self, settings: Settings, connect: Callable[[dict[str, Any]], Any] = _open
    ) -> None:
        self.settings = settings
        self.connect = connect
        self.patience, self.pause = PATIENCE_S, PAUSE_S

    @property
    def on(self) -> bool:
        return bool(self.settings.mailbox)

    def public(self) -> dict[str, Any]:
        """For the UI, without the password."""
        return {k: v for k, v in self.settings.mailbox.items() if k != "password"}

    async def put(self, data: dict[str, Any]) -> None:
        """Save a mailbox, if it can be opened."""
        box = self._clean(data)
        try:
            server = await asyncio.to_thread(self.connect, box)
            await asyncio.to_thread(_close, server)
        except imaplib.IMAP4.error as error:
            raise MailboxError(_refusal(box, str(error))) from None
        except (OSError, ValueError) as error:
            raise MailboxError(f"{box['host']} could not be reached: {error}") from None
        self.settings.mailbox = box
        self.settings.save()

    def _clean(self, data: dict[str, Any]) -> dict[str, Any]:
        now = self.settings.mailbox
        username = str(data.get("username") or "").strip()
        domain = username.rpartition("@")[2].lower()
        host = str(data.get("host") or "").strip() or SERVERS.get(domain, "")
        if not username:
            raise MailboxError("Enter your mail address.")
        if not host and domain.startswith(MICROSOFT):
            raise MailboxError(
                "Microsoft does not let programs read a mailbox with a password. Forward the "
                "codes to another mailbox, or enter them yourself."
            )
        if not host:
            raise MailboxError("Enter the address of the mail server (IMAP).")
        same = (host, username) == (now.get("host"), now.get("username"))
        password = str(data.get("password") or "") or (now.get("password", "") if same else "")
        if not password:
            raise MailboxError("Enter the password.")
        security = data.get("security") if data.get("security") in SECURITY else "ssl"
        port = str(data.get("port") or (993 if security == "ssl" else 143))
        if not port.isdigit():
            raise MailboxError("The port is a number.")
        return {
            "host": host, "port": port, "security": security, "username": username,
            "password": password,
        }  # fmt: skip

    def remove(self) -> None:
        self.settings.mailbox = {}
        self.settings.save()

    async def code_for(self, site: str, since: float) -> str:
        """Wait for a mail with a code for this site. Returns nothing if none comes."""
        deadline = time.monotonic() + self.patience
        server = None
        try:
            while time.monotonic() < deadline:
                if server is None:
                    server = await asyncio.to_thread(self.connect, self.settings.mailbox)
                for message in await asyncio.to_thread(_recent, server, since):
                    text = text_of(message)
                    code = find_code(str(message.get("Subject") or ""), text)
                    if code and concerns(message, text, site):
                        return code
                await asyncio.sleep(self.pause)
        except (imaplib.IMAP4.error, OSError, ValueError, MailboxError) as error:
            log.warning("could not read the mailbox: %s", error)
        finally:
            if server is not None:
                await asyncio.to_thread(_close, server)
        return ""


def _close(server: Any) -> None:
    with contextlib.suppress(OSError, imaplib.IMAP4.error):
        server.logout()


def _refusal(box: dict[str, Any], error: str) -> str:
    text = f"The mail server did not accept this: {error.strip(chr(34))}"
    if box["host"] in SERVERS.values():
        text += " Many providers want an app password here, which you create in their settings."
    return text
