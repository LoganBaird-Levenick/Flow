"""Tasks that come from Telegram, with a small copy of its service."""

import asyncio
import json
import time

import httpx2 as httpx
import pytest

from flow.server import telegram
from flow.server import walls as walls_module
from flow.server.chat_text import LONGEST, messages

from .test_agent import Script, ask, browsers, code, flow, sandbox, say  # noqa: F401

TOKEN = "123456:" + "A" * 35
ANNA, BOB = 111, 222
SEND = {"id": "h2", "label": "Send message", "url": "https://shop.test/chat"}
BUY = {
    "id": "h1", "label": "Buy now", "url": "https://shop.test/cart", "money": "yes",
    "prices": [[["Total", "€49.90"]]],
}  # fmt: skip


class Service:
    """What api.telegram.org does, for one bot."""

    def __init__(self) -> None:
        self.updates: list[dict] = []
        self.sent: dict[int, dict] = {}  # messages of the bot that are still there, by number
        self.calls: list[tuple[str, dict]] = []
        self.files: dict[str, bytes] = {}
        self.documents: list[bytes] = []
        self.number, self.down, self.trouble = 100, 0, None
        self.news = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            self.down -= 1
            raise httpx.ConnectError("no network")
        path = request.url.path
        if path.startswith(f"/file/bot{TOKEN}/"):
            return httpx.Response(200, content=self.files[path.rsplit("/", 1)[1]])
        if not path.startswith(f"/bot{TOKEN}/"):
            return self.no(401, "Unauthorized")
        method = path.rsplit("/", 1)[1]
        form = request.headers["content-type"].startswith("multipart")
        body = {"chat_id": ANNA} if form else json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if self.trouble:
            return self.no(*self.trouble)
        return await getattr(self, method, self.fine)(body, request)

    def no(self, code: int, text: str) -> httpx.Response:
        body = {"ok": False, "error_code": code, "description": text}
        return httpx.Response(code, json=body)

    def yes(self, result) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": result})

    async def fine(self, body, _) -> httpx.Response:
        return self.yes(True)

    async def getMe(self, body, _) -> httpx.Response:
        return self.yes({"id": 5, "is_bot": True, "username": "my_flow_bot"})

    async def getUpdates(self, body, _) -> httpx.Response:
        self.updates = [u for u in self.updates if u["update_id"] >= body["offset"]]
        if not self.updates and body["timeout"]:
            self.news.clear()
            await self.news.wait()
        return self.yes(self.updates)

    async def sendMessage(self, body, _) -> httpx.Response:
        if "<broken" in body["text"] and body["parse_mode"]:
            return self.no(400, "Bad Request: can't parse entities")
        self.number += 1
        self.sent[self.number] = body
        return self.yes({"message_id": self.number})

    async def editMessageText(self, body, _) -> httpx.Response:
        self.sent[body["message_id"]] |= body
        return self.yes(True)

    editMessageReplyMarkup = editMessageText

    async def deleteMessage(self, body, _) -> httpx.Response:
        del self.sent[body["message_id"]]
        return self.yes(True)

    async def getFile(self, body, _) -> httpx.Response:
        return self.yes({"file_id": body["file_id"], "file_path": f"documents/{body['file_id']}"})

    async def sendDocument(self, body, request) -> httpx.Response:
        self.number += 1
        self.documents.append(request.content)
        return self.yes({"message_id": self.number})

    # -- the user ---

    def arrive(self, **update) -> None:
        self.number += 1
        self.updates.append({"update_id": self.number, **update})
        self.news.set()

    def write(self, text="", who=ANNA, answer=0, kind="private", age=0, **more) -> int:
        self.number += 1
        letter = {
            "message_id": self.number, "date": time.time() - age,
            "from": {"id": who, "first_name": "Anna"}, "chat": {"id": who, "type": kind}, **more,
        }  # fmt: skip
        if text:
            letter["caption" if more else "text"] = text
        if answer:
            letter["reply_to_message"] = {"message_id": answer}
        self.arrive(message=letter)
        return letter["message_id"]

    def press(self, message: int, label: str, who=ANNA) -> None:
        rows = self.sent[message]["reply_markup"]["inline_keyboard"]
        [data] = [b["callback_data"] for row in rows for b in row if b["text"] == label]
        letter = {"message_id": message, **self.sent[message].get("about", {})}
        query = {"id": "q", "from": {"id": who}, "message": letter, "data": data}
        self.arrive(callback_query=query)

    async def says(self, *words: str) -> int:
        """Wait for a message with these words in it. Returns its number."""
        for _ in range(500):
            for number, message in reversed(self.sent.items()):
                if all(word in message["text"] for word in words):
                    return number
            await asyncio.sleep(0.01)
        raise AssertionError(f"{words} was not said, but {[m['text'] for m in self.sent.values()]}")


@pytest.fixture
async def service(flow, monkeypatch):  # noqa: F811
    """A bot that is set up and paired."""
    monkeypatch.setattr(telegram, "RETRY_AFTER_S", (0.01,) * 4)
    service, bot = Service(), flow.server.telegram
    bot.transport = httpx.MockTransport(service)
    assert (await flow.http.put("/api/telegram", json={"token": TOKEN})).status_code == 200
    link = (await flow.http.post("/api/telegram/pair")).json()["link"]
    assert link.startswith("https://t.me/my_flow_bot?start=")
    service.write(f"/start {link.split('=')[1]}")
    await service.says("Hello Anna", "listens to you now")
    yield service
    await bot.close()


async def test_a_task_and_what_comes_after(flow, service, browsers):  # noqa: F811
    flow.model = Script(say("**42** is it."), say("Because it is."))
    asked = service.write("What is the answer?")
    told = await service.says("<b>42</b> is it.")
    assert service.sent[told]["reply_parameters"]["message_id"] == asked
    assert service.sent[told]["link_preview_options"] == {"is_disabled": True}
    assert not [m for m in service.sent.values() if m["text"] == "On it."]  # it has gone
    [task] = flow.server.store.sessions.values()
    assert task.title == "What is the answer?" and task.logins and not task.origin
    service.write("Why?", answer=told)  # a reply goes on with the task
    await service.says("Because it is.")
    assert len(flow.server.store.sessions) == 1
    flow.model = Script(say("Hello."))
    service.write("/new Say hello")
    await service.says("Hello.")
    assert len(flow.server.store.sessions) == 2
    service.write("/tasks")
    await service.says("✓ Say hello", "✓ What is the answer?")
    service.write("/dance")
    await service.says("I do not know /dance")


async def test_a_question_while_the_answer_is_on_its_way(flow, service, monkeypatch):  # noqa: F811
    listed, go_on = asyncio.Event(), asyncio.Event()

    async def list_files():
        listed.set()
        await go_on.wait()
        return []

    monkeypatch.setattr(flow.server.sandbox, "list_files", list_files)
    flow.model = Script(say("It is 42."), say("Because it is."))
    service.write("What is the answer?")
    told = await service.says("It is 42.")
    await listed.wait()
    service.write("Why?", answer=told)
    [task] = flow.server.store.sessions.values()
    while task.conclusion != "Because it is.":
        await asyncio.sleep(0.01)
    go_on.set()
    await service.says("Because it is.")


async def test_only_its_owner_is_heard(flow, service):  # noqa: F811
    count = len(service.sent)
    service.write("Do something", who=BOB)
    service.write("/start wrong", who=BOB)
    service.write("Do something", kind="group")
    service.write("/help")
    while len(service.sent) == count:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert not flow.server.store.sessions and len(service.sent) == count + 1
    # The code is good once, and for ten minutes.
    link = (await flow.http.post("/api/telegram/pair")).json()["link"]
    flow.server.telegram.pairing.until = time.time() - 1
    service.write(f"/start {link.split('=')[1]}", who=BOB)
    link = (await flow.http.post("/api/telegram/pair")).json()["link"]
    service.write(f"/start {link.split('=')[1]}", who=BOB)
    while flow.server.telegram.chat != BOB:
        await asyncio.sleep(0.01)
    assert flow.server.telegram.pairing is None


async def test_a_question_is_answered_there(flow, service):  # noqa: F811
    flow.model = Script(ask("Which colour?"), say("Ordered in blue."))
    service.write("Order a pen")
    question = await service.says("Which colour?")
    assert service.sent[question]["reply_markup"]["force_reply"]
    service.write("Blue")  # it need not be a reply
    await service.says("Ordered in blue.")
    assert "Blue" in str(flow.model.seen[-1]) and len(flow.server.store.sessions) == 1


async def test_a_captcha_comes_with_a_link(flow, service, browsers, monkeypatch):  # noqa: F811
    monkeypatch.setattr(walls_module, "LOOK_EVERY_S", 0.05)
    flow.server.settings.address = "https://flow.home"
    wall = {"kind": "captcha", "url": "https://strict.test/a", "by": "", "until": 0}
    wall |= {"whole": True, "active": True}
    put = f"open('walls.json', 'w').write({json.dumps([wall])!r})"
    flow.model = Script(code(put), say("Here it is."))
    browsers.walls = [[wall]] * 20
    service.write("Get the price")
    question = await service.says("strict.test wants to see that you are a person.")
    [session] = flow.server.store.sessions.values()
    assert f"https://flow.home/#/task/{session.id}" in service.sent[question]["text"]
    await service.says("Here it is.")


@pytest.mark.parametrize(("label", "done"), [
    ("Allow", "press h2"), ("Allow for this whole task", "press h2"), ("Refuse", "drop h2"),
])  # fmt: skip
async def test_a_click_is_decided_there(flow, service, browsers, label, done):  # noqa: F811
    flow.server.safety.change({"second_look": False})
    browsers.holds = [{**SEND, "fields": [["Message", "Hello <you>"]]}]
    flow.model = Script(code("1"), say("All right."))
    service.write("Say hello")
    question = await service.says("press “Send message” on shop.test?", "Message: Hello &lt;you")
    service.press(question, label, who=BOB)  # somebody else
    service.press(question, label)
    await service.says("All right.")
    assert done in browsers.log
    [[left]] = service.sent[question]["reply_markup"]["inline_keyboard"]
    assert left["text"] == ("Refused" if label == "Refuse" else "Allowed")
    [task] = flow.server.store.sessions.values()
    assert bool(task.allowed) == (label == "Allow for this whole task")


async def test_a_payment_and_a_no_with_a_reason(flow, service, browsers):  # noqa: F811
    flow.server.safety.change({"second_look": False})
    browsers.holds = [BUY]
    flow.model = Script(code("1"), say("I looked for another one."))
    service.write("Buy a pen")
    question = await service.says("press “Buy now”", "€49.90")
    rows = service.sent[question]["reply_markup"]["inline_keyboard"]
    assert [b["text"] for row in rows for b in row] == ["Allow", "Refuse"]
    service.write("Too expensive", answer=question)
    await service.says("I looked for another one.")
    assert "drop h1" in browsers.log and "Too expensive" in str(flow.model.seen[-1])


async def test_stop(flow, service):  # noqa: F811
    async def forever():
        await asyncio.sleep(60)

    flow.model = Script(forever)
    service.write("Take your time")
    service.press(await service.says("On it."), "Stop")
    await service.says("Stopped.")
    service.write("/stop")
    await service.says("Nothing that you started here is running.")


async def test_photos_and_files(flow, service):  # noqa: F811
    kept = {"note.txt": b"old"}

    async def listed():
        return [{"path": path, "size": len(d), "mtime": time.time()} for path, d in kept.items()]

    async def put(path, content):
        kept[path] = content
        return {"path": path}

    async def opened(path):
        async def body():
            yield kept[path]

        return {}, body()

    box = flow.server.sandbox
    box.list_files, box.put_file, box.open_file = listed, put, opened
    service.files = {"a": b"A", "b": b"B", "c": b"C"}
    flow.model = Script(say("I read them."))
    photo = [{"file_id": "small", "width": 90}, {"file_id": "a", "width": 900, "file_size": 1}]
    service.write("Compare these", photo=photo, media_group_id="g")
    service.write(photo=[{"file_id": "b"}], media_group_id="g")
    await service.says("I read them.")
    asked = str(flow.model.seen[-1])
    assert "Compare these" in asked and asked.count(".jpg") >= 2
    assert {b"A", b"B"} <= set(kept.values()) and len(flow.server.store.sessions) == 1
    # A file without a word. What to do with it comes next.
    service.write(document={"file_id": "c", "file_name": "../note.txt"})
    await service.says("What shall I do with it?")
    kept["result.csv"] = b"1;2"
    flow.model = Script(say("The table is in result.csv."))
    service.write("Make a table")
    await service.says("The table is in")
    assert kept["note 2.txt"] == b"C" and "note 2.txt" in str(flow.model.seen[-1])
    while not service.documents:
        await asyncio.sleep(0.01)
    assert b"1;2" in service.documents[0] and b'filename="result.csv"' in service.documents[0]
    service.write("See", document={"file_id": "d", "file_name": "film.mov", "file_size": 3e7})
    await service.says("“film.mov” is too large")


async def test_what_was_written_while_flow_was_off(flow, service):  # noqa: F811
    flow.model = Script(say("Done late."))
    service.write("Order lunch", age=8000)
    late = await service.says("Flow was off when you wrote this.")
    assert not flow.server.store.sessions
    letter = {"message_id": 1, "date": 1, "text": "Order lunch", "from": {"id": ANNA}}
    service.sent[late]["about"] = {"reply_to_message": letter}
    service.press(late, "Do it now")
    await service.says("Done late.")


async def test_a_restart_during_a_task(flow, service):  # noqa: F811
    async def forever():
        await asyncio.sleep(60)

    flow.model = Script(forever)
    service.write("Take your time")
    await service.says("On it.")
    bot = flow.server.telegram
    [task] = flow.server.store.sessions.values()
    while not bot.state.working:
        await asyncio.sleep(0.01)
    await bot.close()
    await flow.server.stop_session(task)
    bot.state = telegram.State(**json.loads(bot.file.read_text()))
    bot.start()
    again = await service.says("Flow was started again while it worked on this.")
    flow.model = Script(say("Now it is done."))
    service.write("Go on", answer=again)
    await service.says("Now it is done.")
    assert len(flow.server.store.sessions) == 1


async def test_other_tasks_are_told_there_too(flow, service, monkeypatch):  # noqa: F811
    monkeypatch.setattr("flow.server.alerts.PATIENCE_S", 0.01)
    monkeypatch.setattr("flow.server.alerts.LONG_TASK_S", -1)
    await flow.begin("Order a pen", ask("Which colour?"), say("Ordered in blue."))
    await service.says("Needs you: Order a pen", "Which colour?")
    service.write("Blue")
    await service.says("Ordered in blue.")  # who answers there wants to know how it went
    await flow.begin("Order a cup", say("It is ordered."))
    await service.says("<b>Done: Order a cup</b>", "It is ordered.")
    await flow.http.put("/api/telegram", json={"alerts": False})
    count = len(service.sent)
    await flow.server.alerts.deliver("Quiet", "please", None)
    assert len(service.sent) == count and not flow.server.alerts.failure


async def test_a_connection_that_fails(flow, service, caplog):  # noqa: F811
    flow.model = Script(say("Here it is. <broken"))
    monkey = flow.server.telegram
    task = asyncio.create_task(service.says("Here it is."))
    service.write("Find it")
    await service.says("On it.") if not task.done() else None
    service.down = 2
    await task
    service.trouble = (409, "Conflict: terminated by other getUpdates request")
    service.write("Hello")
    while "Another program" not in monkey.failure:
        await asyncio.sleep(0.01)
    assert "Another program" in (await flow.http.get("/api/telegram")).json()["failure"]
    assert TOKEN not in caplog.text + json.dumps((await flow.http.get("/api/telegram")).json())


async def test_setting_it_up(flow, service):  # noqa: F811
    wrong = await flow.http.put("/api/telegram", json={"token": "hello"})
    assert wrong.status_code == 400 and "not the token of a bot" in wrong.json()["error"]
    other = "654321:" + "B" * 35
    wrong = await flow.http.put("/api/telegram", json={"token": other})
    assert "does not know this token" in wrong.json()["error"]
    text = f"Use this token to access the HTTP API:\n{TOKEN}\nKeep your token secure"
    now = (await flow.http.put("/api/telegram", json={"token": text})).json()
    assert now["paired"] and now["bot"] == "my_flow_bot"  # the same bot, so it knows its user
    settings = flow.server.settings
    assert TOKEN not in settings.file.read_text()
    assert (await flow.http.delete("/api/telegram")).status_code == 204
    assert not flow.server.telegram.chat and flow.server.telegram._listening is None


def test_markdown_in_messages():
    [text] = messages(
        "# Pens\nThe **best** is [this](https://a.test/?a=1&b=2).\n\n- a < b\n- `x`\n  1. one\n"
        "  2. two\n\n| Pen | Price | Ink |\n|--|--|--|\n| Red | €1 | wet |\n| Blue | €2 | |\n\n"
        "```\nif a < b:\n```\n> said\n\n![x](y)"
    )
    assert text.split("\n\n") == [
        "<b>Pens</b>",
        'The <b>best</b> is <a href="https://a.test/?a=1&amp;b=2">this</a>.',
        "• a &lt; b\n• <code>x</code>\n   1. one\n   2. two",
        "<b>Red</b>\nPrice: €1\nInk: wet",
        "<b>Blue</b>\nPrice: €2",
        "<pre>if a &lt; b:</pre>",
        "<blockquote>said</blockquote>",
        '!<a href="y">x</a>',
    ]
    assert messages("| A | B |\n|--|--|\n| x | 1 |\n| y | 2 |") == ["<b>x</b>: 1\n<b>y</b>: 2"]
    long = messages("\n\n".join(["word " * 100] * 20) + "\n\n" + "<" * 9000)
    assert len(long) > 3 and max(map(len, long)) <= LONGEST
    assert messages("") == []
