"""Speak instead of typing. whisper.cpp understands it on this computer; no sound leaves it.

It is switched on by fetching a model, which happens once. The process that uses the model starts
with the first sound and ends when nobody has spoken for a while.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import logging
import platform
import re
import sys
from pathlib import Path
from typing import Any

import httpx2 as httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .config import Settings
from .personal import body_of
from .problems import Problem

log = logging.getLogger("flow.voice")

# The models that the authors of whisper.cpp publish, in the state of this day.
SOURCE = (
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/"
)
MODELS: tuple[dict[str, Any], ...] = (
    {
        "id": "base", "name": "Quick", "file": "ggml-base.bin", "size": 147_951_465,
        "memory": 390_000_000, "about": "For older computers. It gets more words wrong",
        "hash": "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe",
    },
    {
        "id": "small", "name": "Balanced", "file": "ggml-small.bin", "size": 487_601_967,
        "memory": 850_000_000, "about": "Right for most computers",
        "hash": "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b",
    },
    {
        "id": "turbo", "name": "Careful", "file": "ggml-large-v3-turbo-q5_0.bin",
        "size": 574_041_195, "memory": 900_000_000,
        "about": "Understands the most, and takes four times as long",
        "hash": "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
    },
)  # fmt: skip
DEFAULT = "small"
IDLE_S = 300  # after this, the memory is given back
PATIENCE_S = 300
LARGEST = 40_000_000  # of a recording, in bytes
OFF = "Flow cannot listen yet. Switch that on under Settings → Models."


class Voice:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.folder = settings.data_dir / "voice"
        self.models = MODELS
        self.command = [sys.executable, "-m", "flow.server.ears"]
        self.state: dict[str, Any] = {"running": False}  # of the download
        self._fetching: asyncio.Task[None] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._loaded = ""  # the model that it was started with
        self._idle: asyncio.TimerHandle | None = None
        self._turn = asyncio.Lock()
        self._ending: set[asyncio.Task[None]] = set()

    # -- which model ----------------------------------------------------------------------

    def _model(self, id: str) -> dict[str, Any]:
        model = next((model for model in self.models if model["id"] == id), None)
        if model is None:
            raise Problem("There is no such model.")
        return model

    def _path(self, model: dict[str, Any]) -> Path:
        return self.folder / model["file"]

    def _has(self, model: dict[str, Any]) -> bool:
        path = self._path(model)
        return path.is_file() and path.stat().st_size == model["size"]

    @property
    def model(self) -> dict[str, Any] | None:
        """The one in use, if there is one."""
        chosen = self.settings.voice.get("model", DEFAULT)
        there = [model for model in self.models if self._has(model)]
        return next(
            (model for model in there if model["id"] == chosen), there[0] if there else None
        )

    @property
    def problem(self) -> str:
        """Why it cannot work here at all."""
        if importlib.util.find_spec("pywhispercpp") is None:
            return "This installation of Flow comes without speech recognition."
        with contextlib.suppress(OSError):
            about = Path("/proc/cpuinfo").read_text()
            if platform.machine() == "x86_64" and not re.search(r"\bavx2\b", about):
                return "The processor of this computer is too old for it. It needs AVX2."
        return ""

    def public(self) -> dict[str, Any]:
        used = self.model
        return {
            "ready": bool(used) and not self.problem, "problem": self.problem,
            "model": used["id"] if used else "", "suggested": DEFAULT,
            "language": self.settings.voice.get("language", ""), "download": self.state,
            "models": [
                {**{key: model[key] for key in ("id", "name", "size", "memory", "about")},
                 "here": self._has(model)}
                for model in self.models
            ],
        }  # fmt: skip

    def _change(self, **values: Any) -> None:
        self.settings.voice = {**self.settings.voice, **values}
        self.settings.save()

    # -- fetching one ---------------------------------------------------------------------

    def fetch(self, id: str) -> None:
        model = self._model(id)
        if self.problem:
            raise Problem(self.problem)
        if self._fetching and not self._fetching.done():
            raise Problem("One download at a time.")
        self.state = {
            "running": True, "model": id, "done": 0, "total": model["size"], "trouble": "",
        }  # fmt: skip
        self._fetching = asyncio.create_task(self._fetch(model))

    async def stop_fetching(self) -> None:
        """What has arrived is kept. The next attempt goes on from there."""
        if self._fetching and not self._fetching.done():
            self._fetching.cancel()
            await asyncio.wait([self._fetching])

    async def _fetch(self, model: dict[str, Any]) -> None:
        state, path = self.state, self._path(model)
        partial = path.with_suffix(".part")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            here = partial.stat().st_size if partial.exists() else 0
            state["done"] = here
            if here < model["size"]:
                await self._continue(model, partial, here)
            if await asyncio.to_thread(_hash, partial) != model["hash"]:
                partial.unlink()
                raise Problem("What arrived is damaged. Try it again.")
            partial.replace(path)
            self._change(model=model["id"])
        except asyncio.CancelledError:
            state["trouble"] = "Stopped. The next download goes on from here."
        except httpx.TransportError as error:
            log.warning("a download broke off: %s: %s", type(error).__name__, error)
            state["trouble"] = (
                "There is no connection to huggingface.co, or it broke off. "
                "What has arrived is kept: try again to go on from there."
            )
        except (Problem, OSError, httpx.HTTPError) as error:
            state["trouble"] = str(error) or f"It broke off ({type(error).__name__})."
        except Exception as error:
            log.exception("a download failed")
            state["trouble"] = f"{type(error).__name__}: {error}"
        finally:
            state["running"] = False

    async def _continue(self, model: dict[str, Any], partial: Path, here: int) -> None:
        headers = {"Range": f"bytes={here}-"} if here else {}
        async with (
            httpx.AsyncClient(
                transport=self.transport, timeout=httpx.Timeout(30, read=60), follow_redirects=True
            ) as client,
            client.stream("GET", SOURCE + model["file"], headers=headers) as response,
        ):
            if response.status_code not in (200, 206):
                raise Problem(f"The server answered {response.status_code}.")
            here = here if response.status_code == 206 else 0
            with partial.open("ab" if here else "wb") as file:
                async for piece in response.aiter_bytes():
                    here += len(piece)
                    if here > model["size"]:
                        break  # the check that follows finds it
                    file.write(piece)
                    self.state["done"] = here

    # -- listening ------------------------------------------------------------------------

    async def hear(self, sound: bytes) -> str:
        """The words in a recording. Empty if there are none."""
        model = self.model
        if model is None or self.problem:
            raise Problem(self.problem or OFF)
        async with self._turn:
            if self._idle:
                self._idle.cancel()
            try:
                async with asyncio.timeout(PATIENCE_S):
                    process = await self._start(model)
                    assert process.stdin is not None
                    language = self.settings.voice.get("language", "")
                    request = {"size": len(sound), "language": language}
                    process.stdin.write(json.dumps(request).encode() + b"\n" + sound)
                    await process.stdin.drain()
                    answer = await self._answer(process)
            except TimeoutError:
                await self._end()
                raise Problem("It took too long. Try a shorter one.") from None
            except (OSError, asyncio.CancelledError):
                await self._end()  # half a request would spoil the next one
                raise
            loop = asyncio.get_running_loop()
            self._idle = loop.call_later(IDLE_S, self._end_soon)
        if "error" in answer:
            log.warning("a recording could not be read: %s", answer["error"])
            raise Problem("Flow could not make sense of this recording.")
        return str(answer["text"])

    async def _start(self, model: dict[str, Any]) -> asyncio.subprocess.Process:
        if self._process and self._process.returncode is None and self._loaded == model["id"]:
            return self._process
        await self._end()
        pipe, nothing = asyncio.subprocess.PIPE, asyncio.subprocess.DEVNULL
        self._process = await asyncio.create_subprocess_exec(
            *self.command, str(self._path(model)), stdin=pipe, stdout=pipe, stderr=nothing,
            limit=1 << 20,
        )  # fmt: skip
        self._loaded = model["id"]
        await self._answer(self._process)
        return self._process

    async def _answer(self, process: asyncio.subprocess.Process) -> dict[str, Any]:
        assert process.stdout is not None
        line = await process.stdout.readline()
        if not line:
            code = await process.wait()
            log.warning("the process that listens has ended with %s", code)
            raise Problem(
                "There is not enough memory for this model. Try a smaller one."
                if code == -9 else f"What understands speech has ended unexpectedly ({code})."
            )  # fmt: skip
        return dict(json.loads(line))

    def _end_soon(self) -> None:
        ending = asyncio.create_task(self._end_if_idle())
        self._ending.add(ending)
        ending.add_done_callback(self._ending.discard)

    async def _end_if_idle(self) -> None:
        if not self._turn.locked():
            async with self._turn:
                await self._end()

    async def _end(self) -> None:
        process, self._process = self._process, None
        if process and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()

    async def close(self) -> None:
        await self.stop_fetching()
        if self._idle:
            self._idle.cancel()
        await self._end()

    # -- for the interface ----------------------------------------------------------------

    def routes(self) -> list[Route]:
        return [
            Route("/api/voice", self.show),
            Route("/api/voice", self.put, methods=["PUT"]),
            Route("/api/voice/download", self.download, methods=["POST"]),
            Route("/api/voice/download", self.stop_download, methods=["DELETE"]),
            Route("/api/voice/models/{id}", self.remove, methods=["DELETE"]),
            Route("/api/voice/text", self.text, methods=["POST"]),
        ]

    async def show(self, _: Request) -> JSONResponse:
        return JSONResponse(self.public())

    async def put(self, request: Request) -> JSONResponse:
        data = await body_of(request)
        if "model" in data:
            if not self._has(self._model(str(data["model"]))):
                raise Problem("This model is not here yet.")
            self._change(model=data["model"])
        if "language" in data:
            language = str(data["language"] or "")
            if language and not re.fullmatch(r"[a-z]{2,3}", language):
                raise Problem("Choose a language from the list.")
            self._change(language=language)
        return JSONResponse(self.public())

    async def download(self, request: Request) -> JSONResponse:
        self.fetch(str((await body_of(request)).get("model") or DEFAULT))
        return JSONResponse(self.public())

    async def stop_download(self, _: Request) -> JSONResponse:
        await self.stop_fetching()
        return JSONResponse(self.public())

    async def remove(self, request: Request) -> Response:
        model = self._model(request.path_params["id"])
        async with self._turn:
            if self._loaded == model["id"]:
                await self._end()
            self._path(model).unlink(missing_ok=True)
        return JSONResponse(self.public())

    async def text(self, request: Request) -> JSONResponse:
        sound = bytearray()
        async for piece in request.stream():
            sound += piece
            if len(sound) > LARGEST:
                raise Problem("This recording is too long.")
        if not sound:
            raise Problem("There is nothing in this recording.")
        return JSONResponse({"text": await self.hear(bytes(sound))})


def _hash(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
