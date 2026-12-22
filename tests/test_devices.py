"""Other devices: their keys, the codes that let them in, alerts on them, and answers from there."""

import asyncio
import base64
import json
import re
import time

import httpx2 as httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from flow.server import alerts as alerts_module
from flow.server.access import COOKIE
from flow.server.devices import is_at_home, name_for
from flow.server.push import CURVE, POINT, decode, encode, encrypt

from .test_agent import TOKEN, browsers, code, flow, sandbox, say  # noqa: F401

PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) Version/26.1 Safari/604.1"
PAGE = {"Accept": "text/html", "User-Agent": PHONE}


@pytest.fixture
async def phone(flow):  # noqa: F811
    """A browser that is not signed in."""
    transport = httpx.ASGITransport(app=flow.server.app())
    async with httpx.AsyncClient(
        transport=transport, base_url="https://pc.tail1.ts.net", headers=PAGE
    ) as client:
        yield client


async def sign_in(flow, phone):  # noqa: F811
    code = (await flow.http.post("/api/devices/invitation", json={})).json()["code"]
    response = await phone.post("/login", data={"code": code})
    assert response.status_code == 303 and response.headers["location"] == "/#/settings/devices"
    return response


async def test_a_phone_gets_a_key_of_its_own(flow, phone):  # noqa: F811
    locked = await phone.get("/")
    assert locked.status_code == 401 and "Sign in to Flow" in locked.text
    assert (await phone.get("/static/style.css")).status_code == 200  # the page needs it
    made = await flow.http.post("/api/devices/invitation", json={"address": "pc.tail1.ts.net/x"})
    made = made.json()
    assert made["link"] == f"https://pc.tail1.ts.net/login?code={made['code']}"
    assert made["image"].startswith("data:image/svg+xml") and len(made["rows"]) > 20

    # A preview of the link does not use the code up.
    page = await phone.get(made["link"])
    assert page.status_code == 200 and f'value="{made["code"]}"' in page.text
    response = await phone.post("/login", data={"code": f" {made['code'].lower()} "})
    cookie = response.headers["set-cookie"].lower()
    assert response.status_code == 303 and "secure" in cookie and "samesite=strict" in cookie
    assert (await phone.get("/api/status")).status_code == 200
    assert (await phone.post("/login", data={"code": made["code"]})).status_code == 401  # once

    [device] = (await phone.get("/api/devices")).json()["devices"]
    assert device["name"] == "Safari on iPhone" and device["this"]
    stored = flow.server.devices.file
    assert phone.cookies[COOKIE] not in stored.read_text() and stored.stat().st_mode & 0o77 == 0
    await flow.http.patch(f"/api/devices/{device['id']}", json={"name": "My phone"})
    assert (await phone.get("/api/devices")).json()["devices"][0]["name"] == "My phone"
    await flow.http.delete(f"/api/devices/{device['id']}")
    assert (await phone.get("/api/status")).status_code == 401


async def test_codes_cannot_be_guessed(flow, phone, monkeypatch):  # noqa: F811
    made = (await flow.http.post("/api/devices/invitation", json={})).json()
    for _ in range(5):
        wrong = await phone.post("/login", data={"code": "AAAA-AAAA"})
        assert wrong.status_code == 401 and "wrong or too old" in wrong.text
    assert (await phone.post("/login", data={"code": made["code"]})).status_code == 401
    made = (await flow.http.post("/api/devices/invitation", json={})).json()
    later = time.time() + 601
    monkeypatch.setattr(time, "time", lambda: later)
    assert (await phone.post("/login", data={"code": made["code"]})).status_code == 401
    assert (await phone.post("/login", data={"first": "yes"})).status_code == 403
    evil = {"Origin": "https://evil.test"}
    assert (await phone.post("/login", data={"code": TOKEN}, headers=evil)).status_code == 403
    assert (await phone.post("/login", data={"code": TOKEN})).status_code == 303  # the key itself
    page = await phone.get('/login?code="><script>')
    assert "<script>" not in page.text.replace('<script src="/static/theme.js">', "")


async def test_browsers_from_before_get_a_key_as_well(flow):  # noqa: F811
    assert flow.http.cookies[COOKIE] == TOKEN
    response = await flow.http.get("/", headers=PAGE)
    assert response.status_code == 303 and TOKEN not in response.headers["set-cookie"]
    assert len(flow.server.devices.known) == 1


async def test_the_first_visitor_of_a_home_server_is_the_owner(flow, phone, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FLOW_FIRST_VISITOR", "owner")
    # Not by a name that somebody else could make lead to this computer.
    assert (await phone.post("/login", data={"first": "yes"})).status_code == 403
    phone.base_url = "http://umbrel.local:7860"
    shown = re.search(r"<form[^>]*>\s*<p>This Flow is new", (await phone.get("/")).text)[0]
    assert "hidden" not in shown
    assert (await phone.post("/login", data={"first": "yes"})).status_code == 303
    assert (await phone.get("/api/status")).status_code == 200
    phone.cookies.clear()
    assert (await phone.post("/login", data={"first": "yes"})).status_code == 403


def test_names():
    assert name_for("Mozilla/5.0 (Windows NT 10.0) Chrome/140 Safari/537 Edg/140") == (
        "Edge on Windows"
    )
    assert name_for("curl/8") == "Some device"
    for host in ("192.168.1.4", "umbrel.local", "nas", "::1"):
        assert is_at_home(host)
    assert not is_at_home("nas.example.com")


# -- alerts of the browser ----------------------------------------------------------------


def test_messages_are_encrypted_as_the_standard_says():
    """The example of RFC 8291, appendix A."""

    def private(text):
        return ec.derive_private_key(int.from_bytes(decode(text)), CURVE)

    message = encrypt(
        b"When I grow up, I want to be a watermelon",
        decode(
            "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
        ),
        decode("BTBZMqHH6r4Tts7J_aSIgg"),
        private("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"),
        decode("DGv6ra1nlYgDCS1FRnbzlw"),
    )
    assert encode(message) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmY"
        "WAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexS"
        "gSxsj_Qulcy4a-fN"
    )


class PushService:
    """The service of a browser maker, and the browser that can read what arrives."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(CURVE)
        self.secret = b"0123456789abcdef"
        self.requests: list[httpx.Request] = []
        self.status = 201

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status)

    @property
    def subscription(self) -> dict:
        point = self.key.public_key().public_bytes(*POINT)
        return {
            "endpoint": "https://push.test/abc",
            "keys": {"p256dh": encode(point), "auth": encode(self.secret)},
        }

    def read(self, index: int = -1) -> dict:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        from flow.server.push import _mac

        body = self.requests[index].content
        salt, theirs, sealed = body[:16], body[21:86], body[86:]
        other = ec.EllipticCurvePublicKey.from_encoded_point(CURVE, theirs)
        own = self.key.public_key().public_bytes(*POINT)
        shared = self.key.exchange(ec.ECDH(), other)
        start = _mac(_mac(self.secret, shared), b"WebPush: info\0" + own + theirs + b"\1")
        seed = _mac(salt, start)
        key = _mac(seed, b"Content-Encoding: aes128gcm\0\1")[:16]
        nonce = _mac(seed, b"Content-Encoding: nonce\0\1")[:12]
        return json.loads(AESGCM(key).decrypt(nonce, sealed, None)[:-1])


async def test_alerts_on_the_phone_itself(flow, phone, monkeypatch):  # noqa: F811
    monkeypatch.setattr(alerts_module, "PATIENCE_S", 0)
    service = PushService()
    flow.server.push.transport = httpx.MockTransport(service)
    assert (await flow.http.put("/api/devices/push", json=service.subscription)).status_code == 400
    await sign_in(flow, phone)
    plain = {**service.subscription, "endpoint": "http://push.test/abc"}
    assert (await phone.put("/api/devices/push", json=plain)).status_code == 400
    assert (await phone.put("/api/devices/push", json=service.subscription)).status_code == 204
    known = (await phone.get("/api/devices/push")).json()
    assert known["on"] and len(decode(known["key"])) == 65
    assert (await phone.post("/api/devices/push/test")).status_code == 204

    request = service.requests[-1]
    assert request.headers["content-encoding"] == "aes128gcm" and int(request.headers["ttl"]) > 0
    token = re.fullmatch(r"vapid t=(\S+), k=(\S+)", request.headers["authorization"])
    claims = json.loads(decode(token[1].split(".")[1]))
    assert claims["aud"] == "https://push.test" and claims["exp"] - time.time() < 86400
    assert token[2] == known["key"]

    session = await flow.begin("buy", code("1"), say("Bought."), approve=True)
    await flow.until("waiting")
    while len(service.requests) < 2:
        await asyncio.sleep(0.02)
    shown = service.read()
    assert shown["web_push"] == 8030 and shown["notification"]["title"] == "Needs you: buy"
    assert shown["notification"]["navigate"] == f"https://pc.tail1.ts.net/#/task/{session.id}"
    # What sw.js sends when the user presses Allow.
    reply = {"approved": True, "id": shown["answer"]["id"]}
    path = f"/api/sessions/{shown['answer']['session']}/answer"
    assert (await phone.post(path, json={**reply, "id": "old"})).status_code == 409
    assert (await phone.post(path, json=reply)).status_code == 200
    await flow.finish()
    assert (await phone.post(path, json=reply)).status_code == 409

    service.status = 410  # the user has taken the permission back
    assert (await phone.post("/api/devices/push/test")).status_code == 400
    assert not (await phone.get("/api/devices/push")).json()["on"]


# -- answers from a message ---------------------------------------------------------------


async def test_answering_from_the_message(flow, monkeypatch):  # noqa: F811
    """The buttons send to ntfy, and Flow asks ntfy. Nobody has to reach this computer."""
    monkeypatch.setattr(alerts_module, "PATIENCE_S", 0)
    sent: asyncio.Queue = asyncio.Queue()
    pressed: asyncio.Queue = asyncio.Queue()
    heard = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"event":"open"}\n'
            while True:
                yield json.dumps(await pressed.get()).encode() + b"\n"

    async def server(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            heard.append(request)
            return httpx.Response(200, stream=Stream())
        sent.put_nowait(json.loads(request.content))
        return httpx.Response(200)

    flow.server.alerts.transport = httpx.MockTransport(server)
    short = {"kind": "ntfy", "topic": "flow", "answers": True}
    refused = await flow.http.put("/api/alerts", json=short)
    assert refused.status_code == 400 and "easy to guess" in refused.text
    await flow.http.put("/api/alerts", json={"kind": "ntfy", "answers": True, "token": "tk"})
    [channel] = flow.server.alerts.channels
    assert len(channel["topic"]) > 16

    await flow.begin("buy", code("1"), code("2", "c2"), say("Bought."), approve=True)
    message = await asyncio.wait_for(sent.get(), 5)
    allow, _, open_page = message["actions"]
    assert allow["label"] == "Allow" and open_page["url"].endswith(f"#/task/{flow.session.id}")
    assert allow["url"] == f"https://ntfy.sh/{channel['topic']}-answers"
    assert allow["headers"]["Authorization"] == "Bearer tk"

    pressed.put_nowait({"event": "message", "id": "m1", "message": "guess yes"})  # does nothing
    pressed.put_nowait({"event": "message", "id": "m2", "message": allow["body"]})
    second = await asyncio.wait_for(sent.get(), 5)  # the agent went on, and asks again
    assert heard and heard[0].url.path == f"/{channel['topic']}-answers/json"
    assert flow.events("decision")[0]["approved"]
    pressed.put_nowait({"event": "message", "id": "m3", "message": allow["body"]})  # too late
    pressed.put_nowait({"event": "message", "id": "m4", "message": second["actions"][1]["body"]})
    await flow.finish()
    assert [event["approved"] for event in flow.events("decision")] == [True, False]
    await asyncio.sleep(0)
    assert not flow.server.alerts.questions and flow.server.alerts._listening is None


async def test_the_address_moved_out_of_the_alerts(tmp_path):
    from .test_installation import settings_in

    settings = settings_in(tmp_path)
    settings.take({"alerts": {"address": "https://pc.test", "channels": []}})
    assert settings.address == "https://pc.test" and "address" not in settings.alerts
    settings.set_address("nas.lan:7860/")
    assert settings.address == "https://nas.lan:7860"
    settings.set_address("")
    assert settings.address == ""
    with pytest.raises(ValueError, match="Enter an address"):
        settings.set_address("ftp://nas")


def test_base64_without_padding():
    assert decode(encode(b"\xff\xfe")) == b"\xff\xfe"
    assert base64.urlsafe_b64encode(b"\xff\xfe").decode() == encode(b"\xff\xfe") + "="
