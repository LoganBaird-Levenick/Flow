"""Model providers."""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from typing import Any

from . import clicks
from .anthropic import Anthropic
from .base import (
    Capabilities,
    ChatModel,
    Delta,
    Image,
    Message,
    ModelConfig,
    ModelError,
    Reply,
    Tool,
    ToolCall,
    Usage,
)
from .ollama import Ollama, suggest
from .openai_compat import OpenAICompatible
from .text_tools import TextTools

__all__ = [
    "PROVIDERS", "Capabilities", "ChatModel", "Delta", "Image", "Message", "ModelConfig",
    "ModelError", "Reply", "Tool", "ToolCall", "Usage", "connect", "discover",
    "for_short_answers", "list_models",
]  # fmt: skip

PROVIDERS: dict[str, Any] = {
    "ollama": Ollama,
    "openai": OpenAICompatible,
    "anthropic": Anthropic,
}

HOST = "host.docker.internal"
# Where local model servers listen by default.
LOCAL_SERVERS = (
    ("Ollama", "ollama", f"http://{HOST}:11434"),
    ("Ollama", "ollama", "http://ollama:11434"),  # the one from docker-compose.yml
    ("Ollama", "ollama", "http://ollama_ollama_1:11434"),  # the one of umbrelOS
    ("LM Studio", "openai", f"http://{HOST}:1234/v1"),
    ("llama.cpp", "openai", f"http://{HOST}:8080/v1"),
    ("vLLM", "openai", f"http://{HOST}:8000/v1"),
    ("Docker Model Runner", "openai", "http://model-runner.docker.internal/engines/v1"),
)


def _adapter(config: ModelConfig) -> Any:
    try:
        return PROVIDERS[config.provider](config)
    except KeyError:
        raise ModelError(f"There is no provider called {config.provider!r}.") from None


def for_short_answers(config: ModelConfig) -> ModelConfig:
    """The same model for a question that takes no long thoughts. A click waits for the answer."""
    effort = {"ollama": "none", "anthropic": "low"}.get(config.provider)
    return replace(config, effort=effort) if effort else config


async def connect(config: ModelConfig) -> ChatModel:
    """An adapter for a configured model, with tool calling emulated where it is missing."""
    model = _adapter(config)
    try:
        capabilities = await model.capabilities()
    except BaseException:
        await model.close()
        raise
    if config.tools == "clicks" or (config.tools == "auto" and clicks.suits(config.model)):
        return clicks.Clicks(model)
    return model if capabilities.tools else TextTools(model)


async def list_models(provider: str, base_url: str = "", api_key: str = "") -> list[str]:
    model = _adapter(ModelConfig("", provider, "", provider, base_url, api_key))
    try:
        return await model.list_models()
    finally:
        await model.close()


async def discover() -> list[dict[str, Any]]:
    """Find model servers running on this machine."""

    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")

    async def probe(name: str, provider: str, base_url: str) -> dict[str, Any] | None:
        server = _adapter(ModelConfig("", provider, "", provider, base_url))
        suggested = ""
        try:
            async with asyncio.timeout(3):
                if isinstance(server, Ollama):
                    installed = await server.installed()
                    models = sorted(entry["name"] for entry in installed)
                    suggested = suggest(installed, memory)
                else:
                    models = await server.list_models()
        except (ModelError, TimeoutError, ValueError, KeyError, TypeError, AttributeError):
            return None
        finally:
            await server.close()
        return {
            "name": name, "provider": provider, "base_url": base_url, "models": models,
            "suggested": suggested,
        }  # fmt: skip

    found = await asyncio.gather(*(probe(*server) for server in LOCAL_SERVERS))
    return [server for server in found if server]
