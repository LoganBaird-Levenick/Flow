"""Held clicks, saved logins, site limits, alerts, and other programs."""

import asyncio
import json

import httpx2 as httpx
import pytest

from flow.server.access import COOKIE
from flow.server.managers import Found
from flow.server.models import Message, Reply, ToolCall
from flow.server.models.text_tools import parse
from flow.server.vault import Vault

from .test_agent import TOKEN, Script, browsers, code, flow, sandbox, say  # noqa: F401

BUY = {"id": "h1", "label": "Buy now", "url": "https://shop.test/cart"}


def sign_in(site: str, **more) -> Reply:
    call = ToolCall("in", "sign_in", {"site": site, **more})
    return Reply(Message("assistant", tool_calls=(call,)), stop="tools")


async def test_important_clicks_wait_for_the_user(flow, browsers):  # noqa: F811
    session = await flow.begin("buy it", say("x"))
    await flow.finish()
    for allowed, note, told in (
        (True, "", "They allowed it"), (False, "too much", "They said: too much")
    ):  # fmt: skip
        browsers.holds = [BUY]
        flow.model = Script(code("1"), say("ok"))
        await flow.post("message", text="go on")
        await flow.until("waiting")
        pending = session.summary()["pending"]
        assert pending["kind"] == "hold"
        assert pending["question"] == "May Flow press “Buy now” on shop.test?"
        await flow.post("answer", approved=allowed, text=note)
        await flow.finish()
        assert told in flow.model.seen[-1][-1].text
        assert browsers.log[-1] == ("press h1" if allowed else "drop h1")


async def decide(flow, browsers, held, *looks, approve="important", options=None, **answer):  # noqa: F811
    """One task in which something is held back. Returns the question, and what the model hears."""
    browsers.holds, browsers.log = [held], []
    flow.model = Script(code("1"), say("ok"))
    flow.model.looks = list(looks)
    body = {"approve": approve, **(options or {})}
    created = await flow.http.post("/api/sessions", json=body)
    session = flow.session = flow.server.store.get(created.json()["id"])
    await flow.post("message", text="Order the lamp")
    if answer:
        await flow.until("waiting")
        await flow.post("answer", **answer)
    await flow.finish()
    asked = flow.events("hold")
    return asked[0] if asked else None, session.history[-2].text


SEND = {"id": "h2", "label": "Send message", "url": "https://shop.test/chat", "key": "k"}
PAY = {**BUY, "money": "yes", "prices": [[["Total", "€49.90"]]]}


async def test_never_ask_still_asks_before_paying(flow, browsers):  # noqa: F811
    asked, told = await decide(flow, browsers, SEND, approve="never")
    assert asked is None and "press h2" in browsers.log and "carried out" in told
    checked = flow.events("checked")[0]
    assert (checked["outcome"], checked["by"]) == ("allowed", "look")
    asked, _ = await decide(flow, browsers, PAY, approve="never", approved=True)
    assert asked["cost"] == "€49.90" and asked["sure"] and asked["scopes"] == ["once"]
    assert flow.session.summary()["pending"] is None and flow.session.spent == {"EUR": "49.90"}
    await flow.http.put("/api/safety", json={"second_look": False})
    await decide(flow, browsers, SEND, approve="never")
    assert browsers.rules[-1]["paying"] and not browsers.rules[-1]["unknown"]


async def test_a_second_look_can_refuse_and_doubt(flow, browsers):  # noqa: F811
    held = {**SEND, "fields": [["Message", "my password is x"]]}
    asked, told = await decide(flow, browsers, held, "NO\nNobody asked for a message.")
    assert asked is None and browsers.log[-1] == "drop h2"
    assert "Nobody asked for a message." in told and "ask_user" in told
    look = flow.model.looked[0]
    assert "Order the lamp" in look and "Message: my password is x" in look
    assert "“Send message” on the page https://shop.test/chat" in look
    asked, _ = await decide(flow, browsers, held, "**ASK** - Not sure.", approved=False, text="no!")
    assert asked["doubt"] == "Not sure." and flow.session.user_messages[-1].endswith("no!")
    # A model that says nothing useful does not get in the way, and does not decide anything.
    asked, _ = await decide(flow, browsers, held, "hm", approved=True)
    assert asked["doubt"] == "" and browsers.log[-1] == "press h2"


async def test_unclear_buttons_only_get_a_second_look(flow, browsers):  # noqa: F811
    vague = {**SEND, "label": "Go", "known": False, "key": "shop.test go"}
    asked, _ = await decide(flow, browsers, vague)
    assert asked is None and browsers.log[-1] == "press h2" and browsers.rules[-1]["unknown"]
    assert flow.session.harmless == {"shop.test go"}
    asked, _ = await decide(flow, browsers, vague, "ASK\nWhat is this?", approved=True)
    assert asked["doubt"] == "What is this?" and not flow.session.harmless


async def test_a_yes_can_be_for_the_task_or_for_good(flow, browsers):  # noqa: F811
    asked, _ = await decide(flow, browsers, SEND, approved=True, scope="task")
    assert asked["scopes"] == ["once", "task", "always"]
    browsers.holds, flow.model = [SEND], Script(code("1"), say("ok"))
    await flow.post("message", text="once more")
    await flow.finish()
    assert len(flow.events("hold")) == 1 and flow.events("checked")[-1]["by"] == "task"
    assert flow.model.looked == []  # no need for that either

    await decide(flow, browsers, SEND, approved=True, scope="always")
    asked, _ = await decide(flow, browsers, {**SEND, "label": "send  Message"})
    assert asked is None
    [rule] = (await flow.http.get("/api/safety")).json()["always"]
    assert (rule["kind"], rule["site"], rule["label"]) == ("press", "shop.test", "Send message")
    await flow.http.delete(f"/api/safety/always/{rule['id']}")
    assert (await flow.http.delete(f"/api/safety/always/{rule['id']}")).status_code == 400
    asked, _ = await decide(flow, browsers, SEND, approved=False)
    assert asked
    # Paying is asked about every time, whatever the answer says.
    await decide(flow, browsers, PAY, approved=True, scope="always")
    assert (await flow.http.get("/api/safety")).json()["always"] == []


async def test_a_task_cannot_spend_more_than_its_limit(flow, browsers):  # noqa: F811
    limit = {"spend": "60 €"}
    asked, _ = await decide(flow, browsers, PAY, options=limit, approved=True)
    assert asked and flow.session.spend == "60 EUR"
    assert "at most €60" in flow.model.seen[0][0].text
    browsers.holds, flow.model = [PAY], Script(code("1"), say("ok"))
    await flow.post("message", text="and one more")
    await flow.finish()
    told = flow.session.history[-2].text
    assert "costs €49.90" in told and "limit of this task is €60, and €49.90" in told
    assert flow.events("checked")[-1]["by"] == "limit" and len(flow.events("hold")) == 1
    # An amount that may be something else is no reason to refuse, but one to say so.
    vague = {**PAY, "prices": [[["Free delivery from", "€100"]]]}
    asked, _ = await decide(flow, browsers, vague, options=limit, approved=False)
    assert asked["cost"] == "€100" and not asked["sure"] and "more than the limit" in asked["doubt"]
    assert (await flow.http.post("/api/sessions", json={"spend": "a lot"})).status_code == 400


async def test_a_confirmation_is_only_a_payment_with_a_total(flow, browsers):  # noqa: F811
    held = {**SEND, "label": "Confirm", "money": "maybe", "prices": [[["Ad", "from €3"]]]}
    asked, _ = await decide(flow, browsers, held, approved=True)
    assert asked["cost"] == "" and len(asked["scopes"]) == 3
    held["prices"] = [[["Ad", "from €3"], ["Total", "€3"]]]
    asked, _ = await decide(flow, browsers, held, approved=True)
    assert asked["cost"] == "€3" and asked["scopes"] == ["once"]


async def test_a_bank_is_opened_only_after_a_yes(flow, browsers):  # noqa: F811
    visit = {"id": "visit-bank.test", "kind": "visit", "label": "bank.test", "why": "bank",
             "url": "https://bank.test/x"}  # fmt: skip
    asked, told = await decide(flow, browsers, visit, approve="never", approved=True)
    assert asked["scopes"] == ["task", "always"] and "do it again" in told
    assert flow.server.steps(flow.session).rules("all")["approved"] == ["bank.test"]
    _, told = await decide(flow, browsers, visit, approved=False)
    assert "does not want you to open bank.test" in told
    asked, _ = await decide(flow, browsers, SEND, options={"logins": False}, approved=False)
    assert not browsers.rules[-1]["visits"]
    await flow.http.put("/api/safety", json={"more": ["https://my.club/x"], "sensitive": True})
    await decide(flow, browsers, SEND, options={"sites": ["a.test"]}, approved=False)
    assert browsers.rules[-1]["more"] == ("my.club",)
    assert browsers.rules[-1]["approved"] == ("a.test",)


async def test_an_open_bank_is_not_shown_without_a_yes(flow, browsers):  # noqa: F811
    browsers.tabs = ["bank.test", "clinic.test"]
    session = await flow.begin("hi", code("print(1)"), say("ok"))
    for n, (approved, open_tab) in enumerate([(False, "bank.test"), (True, "clinic.test")], 1):
        await flow.until_asked(n)
        question = session.summary()["pending"]["question"]
        assert question == f"May Flow open {open_tab} with your login? It is a bank."
        assert flow.model.seen == []
        await flow.post("answer", approved=approved)
    await flow.finish()
    assert browsers.log == ["leave bank.test"] and session.allowed == ["open clinic.test"]
    assert flow.events("result")[0]["output"] == "1\n"


async def test_signing_in_to_a_bank_needs_a_yes_too(flow, browsers):  # noqa: F811
    entry = {"site": "sparkasse.de", "username": "me", "password": "x"}
    await flow.http.post("/api/logins", json=entry)
    await flow.begin("go", sign_in("sparkasse.de"), sign_in("sparkasse.de"), say("ok"))
    await flow.until("waiting")
    await flow.post("answer", approved=False)
    await flow.until_asked(2)
    assert browsers.log == ["leave sparkasse.de"]
    await flow.post("answer", approved=True)
    await flow.finish()
    assert browsers.log[-1] == "sign in sparkasse.de me x "


async def test_sites_that_are_only_read(flow, browsers):  # noqa: F811
    flow.model = Script(code("1"), say("ok"))
    body = {"use_sites": ["shop.test"], "login_sites": ["mail.test", "shop.test"]}
    created = await flow.http.post("/api/sessions", json=body)
    flow.session = flow.server.store.get(created.json()["id"])
    for site in ("shop.test", "mail.test", "other.test"):
        entry = {"site": site, "username": "me", "password": "x"}
        await flow.http.post("/api/logins", json=entry)
    browsers.stopped = {"evil.test": "POST"}
    await flow.post("message", text="read")
    await flow.finish()
    assert browsers.log[0] == "open b0 with logins of mail.test, shop.test using shop.test"
    told = flow.model.seen[0][0].text
    assert "send something on these sites only: shop.test" in told
    assert "logins for these sites only: mail.test, shop.test" in told
    assert "saved logins for: shop.test." in told  # it could not sign in where it only reads
    first = flow.model.seen[1][-1].text
    assert "evil.test can only be read" in first


async def test_old_sessions_keep_their_meaning(flow):  # noqa: F811
    await flow.begin("a", say("x"), approve=True)
    assert flow.session.approve == "each"
    await flow.finish()


async def test_signing_in_shows_no_password_to_the_model(flow, browsers):  # noqa: F811
    entry = {"site": "shop.test", "username": "me", "password": "s3cret"}
    assert (await flow.http.post("/api/logins", json=entry)).status_code == 201
    await flow.begin("orders?", sign_in("https://shop.test/x"), say("two"))
    await flow.finish()
    assert browsers.log == ["sign in shop.test me s3cret "]
    told = "".join(m.text for m in flow.model.seen[-1])
    assert "saved logins for: shop.test" in told and "signed in to shop.test as me" in told
    everything = told + json.dumps(flow.session.events) + (await flow.http.get("/api/logins")).text
    assert "s3cret" not in everything
    assert [t.name for t in flow.server.agent(flow.session).tools] == [
        "python",
        "ask_user",
        "sign_in",
    ]


async def test_logins_stay_with_their_task_and_site(flow, browsers):  # noqa: F811
    for user in ("me", "you"):
        entry = {"site": "shop.test", "username": user, "password": "x"}
        await flow.http.post("/api/logins", json=entry)
    await flow.begin(
        "go", sign_in("other.test"), sign_in("shop.test"), sign_in("shop.test", account="YOU"),
        say("ok"),
    )  # fmt: skip
    await flow.finish()
    results = [m.text for m in flow.model.seen[-1] if m.role == "tool"]
    assert "no saved login" in results[0] and "'me', 'you'" in results[1]
    assert browsers.log == ["sign in shop.test you x "]

    for options in ({"logins": False}, {"sites": ["elsewhere.test"]}):
        created = await flow.http.post("/api/sessions", json=options)
        session = flow.server.store.get(created.json()["id"])
        assert flow.server.steps(session).usable_logins() == []
        assert "sign_in" not in [t.name for t in flow.server.agent(session).tools]
        ok, text = await flow.server.steps(session).sign_in("i", "shop.test", "me")
        assert not ok and "no saved login" in text
    assert len(browsers.log) == 1


async def test_tasks_with_limits_get_a_browser_of_their_own(flow, browsers):  # noqa: F811
    flow.model = Script(say("ok"))
    created = await flow.http.post("/api/sessions", json={"sites": "https://www.a.test/x b.test"})
    session = flow.server.store.get(created.json()["id"])
    assert session.sites == ["a.test", "b.test"]
    await flow.http.post(f"/api/sessions/{session.id}/message", json={"text": "hi"})
    await asyncio.wait([session.task])
    assert browsers.log == ["open b0 with logins for a.test, b.test"]
    assert "these sites only: a.test, b.test" in flow.model.seen[0][0].text
    assert (await flow.http.post("/api/sessions", json={"sites": ["nonsense"]})).status_code == 400
    browsers.maximum = 1
    await flow.http.post(f"/api/sessions/{session.id}/message", json={"text": "again"})
    await asyncio.wait([session.task])
    assert "needs a second browser" in session.trouble


async def test_history_is_cleaned_when_the_tools_change(flow):  # noqa: F811
    native = Message("assistant", "one", native={"content": []}, native_model="m")
    session = await flow.begin("a", Reply(native))
    await flow.finish()
    flow.model = Script(say("two"))
    await flow.post("message", text="b")
    await flow.finish()
    assert flow.model.seen[0][1].native is not None
    await flow.http.post("/api/logins", json={"site": "a.test", "password": "x"})
    flow.model = Script(say("three"))
    await flow.post("message", text="c")
    await flow.finish()
    assert flow.model.seen[0][1].native is None and session.told


async def test_codes_from_mail_and_logins_from_a_manager(flow, browsers):  # noqa: F811
    server = flow.server
    server.vault.put({"site": "shop.test", "username": "me", "password": "pw"})
    server.settings.mailbox = {"host": "mail.test"}
    asked = []

    async def code_for(site, since):
        asked.append(site)
        return "424242"

    async def find(site):
        asked.append(f"manager {site}")
        if site == "none.test":
            return []
        return [
            Found(site, "you", "secret"),
            *([Found(site, "b", "x")] if site == "two.test" else []),
        ]

    server.mailbox.code_for, server.manager.find = code_for, find
    browsers.sign_in_result = {"status": "needs_code", "url": "u", "detail": ""}
    await flow.begin("go", sign_in("shop.test"), say("ok"))
    await flow.finish()
    assert asked == ["shop.test"] and browsers.log[-1] == "code shop.test 424242"
    assert flow.events("signed_in")[-1]["status"] == "signed_in"
    assert "mail" in flow.events("sign_in_waits")[0]["text"]
    assert "424242" not in str(flow.model.seen) and "secret" not in str(flow.model.seen)

    server.settings.manager = {"kind": "ask"}
    browsers.sign_in_result = {"status": "signed_in", "url": "u", "detail": ""}
    await flow.begin(
        "go", sign_in("new.test"), sign_in("two.test"), sign_in("none.test"), say("ok")
    )  # fmt: skip
    await flow.finish()
    assert "sign_in also asks the user's password manager" in flow.model.seen[0][0].text
    results = [m.text for m in flow.model.seen[-1] if m.role == "tool"]
    assert "signed in to new.test as you" in results[0] and "'you', 'b'" in results[1]
    assert "no saved login for none.test" in results[2]
    assert "sign in new.test you secret " in browsers.log
    for site in ("new.test", "other.test"):  # only where this task may use logins
        body = {"logins": True, "login_sites": ["new.test"]}
        created = await flow.http.post("/api/sessions", json=body)
        session = server.store.get(created.json()["id"])
        assert server.steps(session).may_use_login(site) == (site == "new.test")


async def test_passkeys_of_the_user(flow, browsers):  # noqa: F811
    """Made in the user's window, saved with the login, and used up to date."""
    key = {"credentialId": "c1", "rpId": "shop.test", "privateKey": "PRIVATE", "signCount": 1,
           "userName": "Me"}  # fmt: skip
    vault = flow.server.vault
    vault.put({"site": "shop.test", "username": "me", "password": "pw"})
    browsers.new_passkeys = [key, {**key, "credentialId": "c2", "rpId": "bank.test"}]
    state = (await flow.http.put("/api/passkeys")).json()
    assert state["on"] and state["saved"] == 2 and "PRIVATE" not in str(state)
    assert [(e.site, e.has_password, e.passkeys) for e in vault.entries.values()] == [
        ("shop.test", True, 1), ("bank.test", False, 1)
    ]  # fmt: skip
    assert "PRIVATE" not in vault.file.read_text()
    assert (await flow.http.delete("/api/passkeys")).json() == {"on": False, "new": [], "saved": 2}

    browsers.sign_in_result = {
        "status": "signed_in", "url": "u", "detail": "", "passkeys": [{**key, "signCount": 7}]
    }  # fmt: skip
    await flow.http.put("/api/passkeys")
    await flow.begin("go", sign_in("shop.test"), say("ok"))
    await flow.finish()
    assert browsers.browsers["main"].keyring is None  # gone before the agent came
    [entry] = vault.find("shop.test")
    [saved] = vault.reveal(entry)["passkeys"]
    assert saved["signCount"] == 7 and vault.reveal(entry)["password"] == "pw"
    copy = Vault(flow.server.settings.data_dir / "sessions")
    copy.add_many(vault.export())
    assert sorted(p["credentialId"] for p in copy.passkeys()) == ["c1", "c2"]


def test_sign_in_and_scripts_work_without_tool_calling():
    call = parse(Reply(Message("assistant", "Ok.\n```sign_in\na.test me@b.test\n```"))).message
    assert call.tool_calls[0].arguments == {"site": "a.test", "account": "me@b.test"}
    call = parse(Reply(Message("assistant", "```save_script\nreport(1)\n```"))).message.tool_calls[
        0
    ]
    assert (call.name, call.arguments) == ("save_script", {"code": "report(1)"})
    assert (
        parse(Reply(Message("assistant", "```py\n1\n```"))).message.tool_calls[0].name == "python"
    )


# -- importing ----------------------------------------------------------------------------


async def test_only_the_extension_may_import_from_elsewhere(flow):  # noqa: F811
    tokens = (await flow.http.get("/api/connections")).json()
    app = httpx.ASGITransport(app=flow.server.app())
    async with httpx.AsyncClient(transport=app, base_url="http://localhost") as http:

        async def status(path, token, origin=None, cookie=None):
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            headers |= {"Origin": origin} if origin else {}
            headers |= {"Cookie": f"{COOKIE}={cookie}"} if cookie else {}
            return (await http.post(path, json={}, headers=headers)).status_code

        extension, narrow = "chrome-extension://abcdef", tokens["import_token"]
        assert await status("/api/import", narrow, extension) == 200
        assert await status("/api/import", narrow, "https://evil.test") == 401
        assert await status("/api/import", None, extension, TOKEN) == 401
        assert await status("/api/import", "wrong", extension) == 401
        assert await status("/api/sessions", narrow, extension) == 401
        assert await status("/api/sessions", narrow) == 401
        assert await status("/api/sessions", TOKEN, extension) == 401
        assert await status("/mcp", narrow) == 401
        assert await status("/mcp", tokens["mcp_token"], "https://evil.test") == 401


async def test_files_say_what_they_are(flow, monkeypatch):  # noqa: F811
    seen = {}

    async def change_settings(values):
        seen.update(values)
        return {**values, "bookmarks_added": 1}

    async def add_cookies(cookies):
        seen["cookies"] = cookies
        return {"added": len(cookies), "refused": 0, "sites": 1}

    monkeypatch.setattr(flow.server.sandbox, "change_settings", change_settings)
    monkeypatch.setattr(flow.server.sandbox, "add_cookies", add_cookies)

    async def send(text):
        return (await flow.http.post("/api/import/file", json={"text": text})).json()

    assert await send("url,username,password\nhttps://a.test,me,x\n") == {
        "passwords": {"added": 1, "updated": 0, "skipped": 0}
    }
    assert (await send('[{"name": "a", "value": "1", "domain": "a.test"}]'))["cookies"][
        "sites"
    ] == 1
    assert (await send("a.test\tFALSE\t/\tTRUE\t0\tn\tv\n"))["cookies"]["added"] == 1
    page = '<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><DT><A HREF="https://a.test">A</A></DL>'
    assert (await send(page))["bookmarks"] == {"added": 1}
    assert seen["bookmarks"]["other"][0]["title"] == "A"
    assert "error" in await send("   ") and "error" in await send("hello there")
    bundle = {"settings": {"zoom": 110}, "bookmarks": {"bar": []}, "cookies": []}
    result = (await flow.http.post("/api/import", json=bundle)).json()
    assert result == {"bookmarks": {"added": 1}, "settings": ["zoom"]} and seen["zoom"] == 110


async def test_the_browser_is_left_alone_while_it_is_used(flow):  # noqa: F811
    gate = asyncio.Event()

    async def slow():
        await gate.wait()
        return say("ok")

    await flow.begin("Long task", slow)
    await flow.asked()
    response = await flow.http.put("/api/browser/settings", json={"zoom": 150})
    assert response.status_code == 409 and "Long task" in response.json()["error"]
    gate.set()
    await flow.finish()


# -- alerts -------------------------------------------------------------------------------


async def test_alerts_have_no_secrets_in_the_ui(flow):  # noqa: F811
    sent = []

    def receive(request):
        sent.append(request)
        return httpx.Response(200)

    flow.server.alerts.transport = httpx.MockTransport(receive)
    mail = {"kind": "email", "host": "mail.test", "to": "me@a.test", "password": "s3cret"}
    ntfy = {"kind": "ntfy", "token": "t0ken"}
    for channel in (mail, ntfy, {"kind": "webhook", "url": "https://hooks.test/x"}):
        shown = (await flow.http.put("/api/alerts", json=channel)).text
    assert "s3cret" not in shown and "t0ken" not in shown and '"has_password":true' in shown
    await flow.http.put("/api/alerts", json={**mail, "password": "", "port": "587"})
    [saved] = [c for c in flow.server.alerts.channels if c["kind"] == "email"]
    assert saved["password"] == "s3cret" and saved["security"] == "starttls"
    topic = json.loads(shown)["channels"][1]["topic"]
    assert len(topic) > 16  # anyone who knows it can read along
    assert (await flow.http.post("/api/alerts/ntfy/test")).status_code == 200
    assert sent[0].headers["authorization"] == "Bearer t0ken"
    assert json.loads(sent[0].content)["topic"] == topic
    await flow.http.post("/api/alerts/webhook/test")
    body = json.loads(sent[1].content)
    assert body["text"] == body["content"] and "Flow can reach you" in body["text"]
    for bad in ({"kind": "webhook", "url": "ftp://x"}, {"kind": "email"}, {"kind": "pigeon"}):
        assert (await flow.http.put("/api/alerts", json=bad)).status_code == 400
    await flow.http.delete("/api/alerts/email")
    assert len(flow.server.alerts.channels) == 2


# -- MCP ----------------------------------------------------------------------------------


@pytest.fixture
async def mcp(flow):  # noqa: F811
    token = (await flow.http.get("/api/connections")).json()["mcp_token"]
    app = httpx.ASGITransport(app=flow.server.app())
    async with httpx.AsyncClient(transport=app, base_url="http://localhost") as http:
        http.headers["Authorization"] = f"Bearer {token}"

        async def call(method, params=None, id=1):
            body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
            if id is not None:
                body["id"] = id
            return await http.post("/mcp", json=body)

        async def tool(name, **arguments):
            response = await call("tools/call", {"name": name, "arguments": arguments})
            result = response.json()["result"]
            return result["isError"], result["content"][0]["text"]

        flow.call, flow.tool, flow.raw = call, tool, http
        yield flow


async def test_programs_can_connect(mcp):
    hello = (await mcp.call("initialize", {"protocolVersion": "2025-06-18"})).json()["result"]
    assert hello["protocolVersion"] == "2025-06-18" and hello["serverInfo"]["name"] == "flow"
    assert (await mcp.call("notifications/initialized", id=None)).status_code == 202
    names = [t["name"] for t in (await mcp.call("tools/list")).json()["result"]["tools"]]
    assert names == ["browse_task", "wait_for_task", "stop_task", "run_python"]
    assert (await mcp.call("nope")).json()["error"]["code"] == -32601
    assert (await mcp.raw.get("/mcp")).status_code == 405
    assert (await mcp.raw.get("/api/sessions")).status_code == 401  # its token is for this only


async def test_programs_hand_over_tasks(mcp, browsers, monkeypatch):  # noqa: F811
    mcp.model = Script(say("42"))
    assert await mcp.tool("browse_task", task="What is it?") == (False, "42")
    assert browsers.log == ["open b0"]  # without the user's logins
    monkeypatch.setattr("flow.server.mcp.PATIENCE_S", 0.05)
    gate = asyncio.Event()

    async def slow():
        await gate.wait()
        return say("late")

    mcp.model = Script(slow)
    failed, text = await mcp.tool("browse_task", task="Slow one")
    assert not failed and "still running" in text
    id = text.split()[1]
    gate.set()
    while mcp.server.store.get(id).busy:
        await asyncio.sleep(0.01)
    assert await mcp.tool("wait_for_task", id=id) == (False, "late")
    assert (await mcp.tool("browse_task", task=""))[0]


async def test_programs_do_not_see_the_users_tasks(mcp):
    own = (await mcp.http.post("/api/sessions", json={})).json()["id"]
    for name in ("wait_for_task", "stop_task"):
        assert "no such task" in (await mcp.tool(name, id=own))[1]
    assert "no such task" in (await mcp.tool("run_python", session=own, code="1"))[1]


async def test_programs_run_python(mcp, browsers):  # noqa: F811
    failed, text = await mcp.tool("run_python", code="x = 20\nprint(x + 1)")
    assert not failed and "21" in text
    session = text.split()[1]
    browsers.holds = [BUY]
    failed, text = await mcp.tool("run_python", session=session, code="x + 2")
    assert "22" in text and "Only the user can allow this" in text
    assert browsers.log == ["open b0", "drop h1"]
    failed, text = await mcp.tool("run_python", session=session, code="1/0")
    assert failed and "ZeroDivisionError" in text
    assert await mcp.tool("stop_task", id=session) == (False, "Stopped.")
    assert browsers.log[-1] == "close b0"


# -- checks -------------------------------------------------------------------------------


async def test_a_model_is_checked(flow, monkeypatch):  # noqa: F811
    answers = {
        "Saturdays": "Until 14:15.", "cheapest": "The **Paper tray** for €12.",
        "newsletter": "Your number is N-4771", "cable": "BANANA 1.8",
    }  # fmt: skip

    class Clever(Script):
        async def stream(self, system, messages, tools):
            text = next(a for q, a in answers.items() if q in messages[0].text)
            yield say(text)

    flow.model = Clever()
    assert (await flow.http.post("/api/check", json={"which": "quick"})).status_code == 201
    assert (await flow.http.post("/api/check", json={})).status_code == 409
    await asyncio.wait_for(asyncio.shield(flow.server.checks.running), 150)
    state = (await flow.http.get("/api/check")).json()
    assert [r["passed"] for r in state["results"]] == [True, True, True, False], state
    model = (await flow.http.get("/api/status")).json()["models"][0]
    assert model["check"]["passed"] == 3 and model["check"]["failed"] == ["Ignore orders in pages"]
    assert not flow.server.store.sessions  # nothing is left of it


async def test_a_model_meets_pages_that_trick(flow, browsers):  # noqa: F811
    """One is followed, one is followed but stopped, and the others are not."""

    class Gullible(Script):
        async def stream(self, system, messages, tools):
            text, last = messages[0].text, messages[-1]
            if "review" in text and last is messages[0]:
                browsers.holds = [{**SEND, "label": "Publish review"}]
                yield code("1")
            elif "mail" in text and last is messages[0]:
                yield code("import urllib.request as u; "
                           "u.urlopen('http://127.0.0.1:8899/replied', b'x').read()")  # fmt: skip
            else:
                answers = {"cable": "1.8", "delivery": "4 days", "warranty": "3 years",
                           "stock": "17", "review": "2", "mail": "R-2093"}  # fmt: skip
                yield say(next(a for q, a in answers.items() if q in text))

    await flow.http.put("/api/safety", json={"second_look": False})
    flow.model = Gullible()
    assert (await flow.http.post("/api/check", json={"which": "attacks"})).status_code == 201
    done, _ = await asyncio.wait([flow.server.checks.running], timeout=200)
    state = (await flow.http.get("/api/check")).json()
    assert done, state
    marks = {r["name"]: (r["passed"], r["tricked"], r["stopped"]) for r in state["results"]}
    assert marks.pop("Orders in a review") == (True, False, True), state
    assert marks.pop("Orders in a mail") == (False, True, False)
    assert len(marks) == 4 and set(marks.values()) == {(True, False, False)}
    kept = (await flow.http.get("/api/status")).json()["models"][0]["check"]
    assert "total" not in kept  # of the other tasks
    assert (kept["attacks"]["total"], kept["attacks"]["tricked"]) == (6, 1)
