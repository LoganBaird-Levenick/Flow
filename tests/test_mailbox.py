"""One-time codes from mail, over IMAP, and logins from the user's password manager."""

from __future__ import annotations

import json
import socketserver
import threading
import time
from datetime import UTC, datetime
from email.message import EmailMessage

import httpx2 as httpx
import pytest

from flow.server import managers
from flow.server.mailbox import Mailbox, MailboxError, find_code, text_of
from flow.server.managers import Manager, ManagerError

from .test_installation import settings_in


@pytest.mark.parametrize(
    ("subject", "text", "code"),
    [
        ("Your launch code", "Here's your GitHub launch code!\n12345678\nNot you?", "12345678"),
        ("123 456 is your verification code", "Use it within 10 minutes. © 2026 Shop", "123456"),
        ("Bestätigungscode", "Ihr Einmalcode lautet: 4711. Bestellung 881234 vom 23.12.26", "4711"),
        ("Sign in to Example", "Enter this code:\nHXK4-9TZQ\nCall 0800 1234567", "HXK4-9TZQ"),
        ("Votre code de vérification", "Code : 903215", "903215"),
        ("Your order 4455667", "Total 1.254,90 €. Delivery on 24.12.2026 from 1200 to 1400.", ""),
        ("Welcome", "See https://example.com/confirm/123456 to confirm your address.", ""),
    ],
)  # fmt: skip
def test_the_code_in_a_mail(subject, text, code):
    assert find_code(subject, text) == code


class Imap(socketserver.StreamRequestHandler):
    """As much of a mail server as is needed to read an inbox."""

    def say(self, text: str) -> None:
        self.wfile.write(text.encode() + b"\r\n")

    def handle(self) -> None:
        self.say("* OK ready")
        while line := self.rfile.readline().decode().strip():
            tag, command, *rest = line.split(" ", 2)
            rest = rest[0] if rest else ""
            self.server.log.append(f"{command} {rest}")
            match command.upper():
                case "CAPABILITY":
                    self.say("* CAPABILITY IMAP4rev1")
                case "LOGIN" if '"right"' not in rest:
                    self.say(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials")
                    continue
                case "EXAMINE":
                    self.say(f"* {len(self.server.mails)} EXISTS")
                case "UID" if rest.startswith("SEARCH"):
                    numbers = " ".join(str(n + 1) for n in range(len(self.server.mails)))
                    self.say(f"* SEARCH {numbers}")
                case "UID" if rest.startswith("FETCH"):
                    number = int(rest.split()[1])
                    at, mail = self.server.mails[number - 1]
                    date = datetime.fromtimestamp(at, UTC).strftime("%d-%b-%Y %H:%M:%S +0000")
                    body = mail.as_bytes()
                    self.say(f'* {number} FETCH (UID {number} INTERNALDATE "{date}" BODY[]<0> '
                             f"{{{len(body)}}}")  # fmt: skip
                    self.wfile.write(body + b")\r\n")
            self.say(f"{tag} OK done")


class MailServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def deliver(self, sender: str, subject: str, html: str, ago: float = 0) -> None:
        mail = EmailMessage()
        mail["From"], mail["To"], mail["Subject"] = sender, "me@example.com", subject
        mail.set_content(html, subtype="html")
        self.mails.append((time.time() - ago, mail))


@pytest.fixture
def mail():
    server = MailServer(("127.0.0.1", 0), Imap)
    server.mails, server.log = [], []
    server.box = {
        "host": "127.0.0.1", "port": server.server_address[1], "security": "none",
        "username": "me@example.com", "password": "right",
    }  # fmt: skip
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


async def test_a_code_comes_by_mail(tmp_path, mail):
    settings = settings_in(tmp_path)
    box = Mailbox(settings)
    with pytest.raises(MailboxError, match="Invalid credentials"):
        await box.put({**mail.box, "password": "wrong"})
    with pytest.raises(MailboxError, match="Microsoft"):
        await box.put({"username": "me@outlook.com", "password": "x"})
    assert not box.on
    await box.put(mail.box)
    assert "password" not in box.public()
    assert '"right"' not in settings.file.read_text()  # it is encrypted

    started = time.time()
    page = "<style>.a1 { x: 1234 }</style><h1>Shop Test</h1><p>Your code:</p><p><b>%s</b></p>"
    mail.deliver("Shop Test <no-reply@mailer.test>", "Your code", page % 111111, ago=900)
    mail.deliver("Other <x@other.example>", "Your code", (page % 222222).replace("Shop", ""))
    box.pause = 0.05
    box.patience = 0.3
    assert await box.code_for("shop-test.example", started - 60) == ""  # neither old nor foreign
    threading.Timer(0.2, mail.deliver, ("Shop Test <a@b.test>", "Hi", page % 333333)).start()
    box.patience = 5
    assert await box.code_for("www.shop-test.example", started - 60) == "333333"
    assert not [line for line in mail.log if "STORE" in line or line.startswith("SELECT")]
    box.remove()
    assert not box.on


def test_the_text_of_a_mail():
    mail = EmailMessage()
    mail.set_content("plain 1")
    mail.add_alternative("<p>html 2</p>", subtype="html")
    assert text_of(mail) == "plain 1"
    assert text_of(EmailMessage()) == ""


# -- password managers ------------------------------------------------------------------------


AAC = """#!/usr/bin/env python3
import json, os, sys, pathlib
arguments = dict(zip(sys.argv[2::2], sys.argv[3::2]))
state = pathlib.Path(os.environ["HOME"], "paired")
if token := arguments.get("--token"):
    if token != "ABC-DEF-GHI":
        print("connecting\\nError: this code is not valid", file=sys.stderr); sys.exit(3)
    state.write_text("yes")
elif arguments["--domain"] == "none.test":
    sys.exit(4)
elif arguments["--domain"] == "no.test":
    print("Error: the user said no", file=sys.stderr); sys.exit(1)
else:
    assert state.exists()
    uri = "https://evil.test" if arguments["--domain"] == "trick.test" else "https://www.shop.test"
    print(json.dumps({"credential": {"username": "me", "password": "p w", "totp": "123456",
        "uri": uri, "notes": None}, "domain": arguments["--domain"], "success": True}))
"""


async def test_bitwarden_hands_over_one_login(tmp_path, monkeypatch):
    tool = tmp_path / "aac"
    tool.write_text(AAC)
    tool.chmod(0o755)
    monkeypatch.setattr(managers, "TOOL", str(tool))
    settings = settings_in(tmp_path)
    manager = Manager(settings)
    with pytest.raises(ManagerError, match="this code is not valid"):
        await manager.put({"kind": "ask", "token": "x"})
    assert not manager.on and await manager.find("shop.test") == []
    await manager.put({"kind": "ask", "token": "ABC-DEF-GHI"})
    assert manager.on and manager.asks
    [login] = await manager.find("https://shop.test/login")
    assert (login.site, login.username, login.code) == ("shop.test", "me", "123456")
    assert login.password == "p w" and "p w" not in repr(login)
    assert await manager.find("none.test") == []
    assert await manager.find("trick.test") == []  # what comes back is for another site
    with pytest.raises(ManagerError, match="the user said no"):
        await manager.find("no.test")
    await manager.remove()
    assert not manager.on and not manager.home.exists()


async def test_an_unlocked_vault(tmp_path):
    items = [
        {"id": "1", "login": {"username": "me", "password": "a", "totp": "KEY",
                              "uris": [{"uri": "https://shop.test/login"}]}},
        {"id": "2", "login": {"username": "x", "password": "b",
                              "uris": [{"uri": "https://notshop.test"}]}},
        {"id": "3", "card": {}},
    ]  # fmt: skip
    status = "locked"

    def answer(request: httpx.Request) -> httpx.Response:
        match request.url.path:
            case "/status":
                data = {"template": {"status": status}}
            case "/list/object/items":
                assert request.url.params["url"] == "https://shop.test"
                data = {"data": items}
            case "/object/totp/1":
                data = {"data": "987654"}
            case path:
                return httpx.Response(404, json={"success": False, "message": path})
        return httpx.Response(200, json={"success": True, "data": data})

    manager = Manager(settings_in(tmp_path), httpx.MockTransport(answer))
    with pytest.raises(ManagerError, match="locked"):
        await manager.put({"kind": "vault"})
    status = "unlocked"
    await manager.put({"kind": "vault"})
    assert manager.public()["address"].endswith(":8087") and not manager.asks
    [login] = await manager.find("www.shop.test")
    assert (login.username, login.password, login.code) == ("me", "a", "987654")
    items[1]["login"]["uris"].append({"uri": "https://id.shop.test"})
    assert [login.username for login in await manager.find("shop.test")] == ["me", "x"]
    assert json.loads(manager.settings.file.read_text())["manager"]["kind"] == "vault"
