"""Speech: how a model gets here, the process that uses it, and voice messages in Telegram."""

import asyncio
import hashlib
import io
import json
import math
import struct
import sys
import wave

import httpx2 as httpx
import pytest

from flow.server import voice as module
from flow.server.problems import Problem
from flow.server.voice import Voice

from .test_agent import Script, ask, browsers, code, flow, sandbox, say  # noqa: F401
from .test_telegram import ANNA, service  # noqa: F401

WEIGHTS = b"weights " * 1000
SMALL = {
    "id": "small", "name": "Balanced", "file": "small.bin", "size": len(WEIGHTS),
    "memory": 1, "about": "", "hash": hashlib.sha256(WEIGHTS).hexdigest(),
}  # fmt: skip
OTHER = {**SMALL, "id": "base", "name": "Quick", "file": "base.bin"}
# Says how it was started and what it gets, or does what it is told to.
ENGINE = """
import json, os, sys
print(json.dumps({"ready": True}), flush=True)
count = 0
while line := sys.stdin.buffer.readline():
    request = json.loads(line)
    data = sys.stdin.buffer.read(request["size"])
    count += 1
    if data == b"crash": os._exit(3)
    if data == b"noise": answer = {"error": "ValueError: unknown format"}
    elif data == b"silence": answer = {"text": ""}
    else: answer = {"text": f"{data.decode()} {count} {request['language']}".strip()}
    print(json.dumps(answer), flush=True)
"""


@pytest.fixture
def listening(monkeypatch):
    """Make a Voice work without the real thing."""

    def prepare(voice: Voice, here: bool = True) -> Voice:
        monkeypatch.setattr(Voice, "problem", "")
        voice.models, voice.command = (SMALL, OTHER), [sys.executable, "-c", ENGINE]
        if here:
            voice.folder.mkdir()
            (voice.folder / "small.bin").write_bytes(WEIGHTS)
        return voice

    return prepare


class Shelf:
    """Where the models are. It can break off."""

    def __init__(self, content: bytes = WEIGHTS) -> None:
        self.content, self.asked, self.cut = content, [], 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.headers.get("range", ""))
        if not request.url.path.endswith("small.bin"):
            return httpx.Response(404)
        first = int(self.asked[-1][6:-1]) if self.asked[-1] else 0

        async def body():
            yield self.content[first : first + 3000]
            if self.cut:
                self.cut -= 1
                raise httpx.ReadError("gone")
            yield self.content[first + 3000 :]

        return httpx.Response(206 if first else 200, content=body())


async def fetched(flow, voice: Voice) -> dict:  # noqa: F811
    while voice.state["running"]:
        await asyncio.sleep(0.01)
    return (await flow.http.get("/api/voice")).json()


async def test_a_model_is_fetched(flow, listening):  # noqa: F811
    voice, shelf = listening(flow.server.voice, here=False), Shelf()
    voice.transport = httpx.MockTransport(shelf)
    told = await flow.http.post("/api/voice/text", content=b"hello")
    assert told.status_code == 400 and "Settings → Models" in told.json()["error"]
    shelf.cut = 1
    assert (await flow.http.post("/api/voice/download", json={})).json()["download"]["running"]
    now = await fetched(flow, voice)
    assert not now["ready"] and "try again to go on" in now["download"]["trouble"]
    await flow.http.post("/api/voice/download", json={"model": "small"})
    now = await fetched(flow, voice)
    assert now["ready"] and now["model"] == "small" and shelf.asked == ["", "bytes=3000-"]
    assert now["models"][0]["here"] and not now["models"][1]["here"]
    assert (await flow.http.put("/api/voice", json={"model": "base"})).status_code == 400
    now = (await flow.http.delete("/api/voice/models/small")).json()
    assert not now["ready"] and not list(voice.folder.iterdir())


async def test_a_damaged_model_is_not_used(flow, listening):  # noqa: F811
    voice = listening(flow.server.voice, here=False)
    voice.transport = httpx.MockTransport(Shelf(WEIGHTS[:-1] + b"!"))
    await flow.http.post("/api/voice/download", json={"model": "small"})
    now = await fetched(flow, voice)
    assert "damaged" in now["download"]["trouble"] and not list(voice.folder.iterdir())
    await flow.http.post("/api/voice/download", json={"model": "base"})
    assert "answered 404" in (await fetched(flow, voice))["download"]["trouble"]
    assert (await flow.http.post("/api/voice/download", json={"model": "x"})).status_code == 400


async def test_the_process_that_listens(flow, listening, monkeypatch):  # noqa: F811
    voice = listening(flow.server.voice)

    async def hear(sound: bytes) -> str:
        reply = await flow.http.post("/api/voice/text", content=sound)
        return reply.json().get("text", reply.json().get("error"))

    assert await hear(b"one") == "one 1"
    await flow.http.put("/api/voice", json={"language": "de"})
    assert sorted(await asyncio.gather(hear(b"two"), hear(b"three"))) == ["three 3 de", "two 2 de"]
    assert await hear(b"silence") == ""
    assert "could not make sense" in await hear(b"noise")
    assert "ended unexpectedly (3)" in await hear(b"crash")
    assert await hear(b"four") == "four 1 de"  # it was started again
    assert "nothing in this" in await hear(b"")
    monkeypatch.setattr(module, "LARGEST", 5)
    assert "too long" in await hear(b"123456")
    # After a while without a word it ends, and the memory is free again.
    monkeypatch.setattr(module, "IDLE_S", 0.05)
    await hear(b"five")
    process = voice._process
    await asyncio.wait_for(process.wait(), 5)
    assert voice._process is None and await hear(b"six") == "six 1 de"
    await voice.close()
    bad = await flow.http.put("/api/voice", json={"language": "../x"})
    assert bad.status_code == 400


async def test_a_processor_that_is_too_old(flow, monkeypatch):  # noqa: F811
    read = module.Path.read_text
    monkeypatch.setattr(module.importlib.util, "find_spec", lambda _: object())
    monkeypatch.setattr(module.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        module.Path, "read_text",
        lambda path, *a: "flags : sse4_2 avx" if str(path) == "/proc/cpuinfo" else read(path, *a),
    )  # fmt: skip
    now = (await flow.http.get("/api/voice")).json()
    assert "too old" in now["problem"] and not now["ready"]
    with pytest.raises(Problem, match="AVX2"):
        flow.server.voice.fetch("small")


async def test_a_voice_message_is_a_task(flow, service, listening):  # noqa: F811
    voice = listening(flow.server.voice, here=False)
    service.files = {"v": b"Look up the weather", "s": b"silence"}
    service.write(voice={"file_id": "v", "duration": 3})
    await service.says("cannot listen yet")
    voice.folder.mkdir()
    (voice.folder / "small.bin").write_bytes(WEIGHTS)
    flow.model = Script(say("It rains."))
    said = service.write(voice={"file_id": "v", "duration": 3})
    heard = await service.says("“Look up the weather 1”")
    assert service.sent[heard]["reply_parameters"]["message_id"] == said
    await service.says("It rains.")
    [task] = flow.server.store.sessions.values()
    assert task.title.startswith("Look up the weather")
    service.write(voice={"file_id": "s", "duration": 3})
    await service.says("could not hear any words")
    assert len(flow.server.store.sessions) == 1
    await voice.close()


# -- the real thing, as far as it goes without a model ----------------------------------------


def tone(rate: int, hertz: float, seconds: float = 1, loud: float = 0.5) -> bytes:
    file = io.BytesIO()
    with wave.open(file, "wb") as sound:
        sound.setnchannels(2)
        sound.setsampwidth(2)
        sound.setframerate(rate)
        for n in range(int(rate * seconds)):
            value = int(loud * 32767 * math.sin(2 * math.pi * hertz * n / rate))
            sound.writeframesraw(struct.pack("<hh", value, value))
    return file.getvalue()


def test_sounds_are_brought_to_one_rate():
    np = pytest.importorskip("numpy")
    soundfile = pytest.importorskip("soundfile")
    from flow.server.ears import RATE, decode, is_silent, tidy

    for rate in (8000, 16_000, 44_100, 48_000):
        voice = decode(tone(rate, 440))
        assert abs(len(voice) - RATE) <= 2 and voice.dtype == np.float32
        spectrum = np.abs(np.fft.rfft(voice))
        assert abs(int(spectrum.argmax()) * RATE / len(voice) - 440) < 3
        assert not is_silent(voice)
    # A tone too high for the lower rate is gone, instead of coming back as another one.
    assert float(np.abs(decode(tone(48_000, 11_000))[200:-200]).max()) < 0.02
    assert is_silent(decode(tone(16_000, 440, loud=0.001))) and is_silent(np.zeros(0, "float32"))
    opus = io.BytesIO()  # what Telegram sends
    data, rate = soundfile.read(io.BytesIO(tone(48_000, 440)))
    soundfile.write(opus, data, rate, format="OGG", subtype="OPUS")
    assert abs(len(decode(opus.getvalue())) - RATE) < 800
    assert tidy(" [MUSIC] Hello  there (coughs) ♪") == "Hello there"


def test_nothing_is_left_over_from_the_recording_before():
    from flow.server.ears import BLOCK, FULL, RATE, window

    for seconds in (0.2, 2.2, 5, 11, 19.9, 21, 29, 60):
        size = window(range(int(seconds * RATE)))
        assert size == FULL or size % BLOCK == 0
        assert size == FULL or size >= seconds * 50 + 200  # all of it, and some silence


async def test_what_the_process_says_without_a_model(tmp_path, monkeypatch):
    pytest.importorskip("pywhispercpp")
    from .test_installation import settings_in

    voice = Voice(settings_in(tmp_path))
    voice.models = (SMALL,)
    monkeypatch.setattr(Voice, "problem", "")
    voice.folder.mkdir()
    (voice.folder / "small.bin").write_bytes(WEIGHTS)  # not a model at all
    with pytest.raises(Problem, match="ended unexpectedly"):
        await voice.hear(tone(16_000, 440))
    assert json.dumps(voice.public()) and ANNA
