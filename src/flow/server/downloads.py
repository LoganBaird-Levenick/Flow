"""Fetch a model that runs on this computer, with one click.

Ollama does the work. Flow suggests a model that fits into the memory, shows how far the download
is, and starts to use the model when it has arrived.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2 as httpx

from .config import Settings
from .models import ModelConfig, ModelError, discover
from .models.ollama import Ollama, fits
from .problems import Problem

log = logging.getLogger("flow.downloads")

GB = 10**9
# Models that see pictures and call tools, which is what browsing takes. Smallest first.
CATALOG = (
    {"model": "qwen3.5:4b", "size": 3.4 * GB, "about": "Small and quick. For simple tasks"},
    {"model": "qwen3.5:9b", "size": 6.6 * GB, "about": "A good start on most computers"},
    {"model": "qwen3.5:27b", "size": 17 * GB, "about": "Careful, and slow without a GPU"},
    {"model": "qwen3.5:35b", "size": 24 * GB, "about": "The best of these, and quick for its size"},
)


def memory_of_machine() -> int:
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


class Downloads:
    """One download at a time."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        find: Callable[[], Awaitable[list[dict[str, Any]]]] = discover,
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.find = find
        self.state: dict[str, Any] = {"running": False}
        self._task: asyncio.Task[None] | None = None

    async def options(self) -> dict[str, Any]:
        """What can be fetched, where to, and how a download is going."""
        server = await self._server()
        memory = memory_of_machine()
        installed = set(server["models"]) if server else set()
        fitting = [one["model"] for one in CATALOG if fits(one["size"], memory)]
        best = fitting[-1] if fitting else CATALOG[0]["model"]
        return {
            "server": server["base_url"] if server else "",
            "memory": memory,
            "models": [
                {
                    **one, "fits": one["model"] in fitting, "suggested": one["model"] == best,
                    "installed": one["model"] in installed,
                }
                for one in CATALOG
            ],
            "download": self.state,
        }  # fmt: skip

    async def _server(self) -> dict[str, Any] | None:
        return next((s for s in await self.find() if s["provider"] == "ollama"), None)

    async def start(self, model: str) -> None:
        if not model or any(c.isspace() for c in model):
            raise Problem("Enter the name of a model, such as qwen3.5:9b.")
        if self._task and not self._task.done():
            raise Problem(f"{self.state['model']} is being downloaded. One at a time.")
        server = await self._server()
        if server is None:
            raise Problem(
                "Ollama is not running. Start Flow with its own: ./flow up --ollama, or install "
                "Ollama on this computer."
            )
        self.state = {
            "running": True, "model": model, "step": "Starting", "done": 0, "total": 0,
            "trouble": "",
        }  # fmt: skip
        self._task = asyncio.create_task(self._work(model, server["base_url"]))

    async def stop(self) -> None:
        """What has been fetched is kept, so that the next attempt goes on from there."""
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.wait([self._task])

    async def _work(self, model: str, base_url: str) -> None:
        state = self.state
        ollama = Ollama(ModelConfig("", "ollama", model, "", base_url), self.transport)
        try:
            async for step, done, total in ollama.pull(model):
                state |= {"step": step, "done": done, "total": total}
            known = next((m for m in self.settings.models if m.model == model), None)
            config = self.settings.put_model(
                {"id": known.id if known else "", "provider": "ollama", "base_url": base_url,
                 "model": model}
            )  # fmt: skip
            self.settings.active = config.id
            self.settings.save()
        except asyncio.CancelledError:
            state["trouble"] = "Stopped. The next download goes on from here."
        except (ModelError, ValueError) as error:
            state["trouble"] = str(error)
        except Exception as error:
            log.exception("a download failed")
            state["trouble"] = f"{type(error).__name__}: {error}"
        finally:
            state["running"] = False
            await ollama.close()
