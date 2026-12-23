"""Ollama's native API.

Ollama also has an OpenAI-compatible endpoint, but that one cannot set the context size, and
Ollama silently drops the start of prompts that do not fit. The native API can set it, and it
reports what a model is capable of.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx2 as httpx

from .base import (
    Capabilities,
    Delta,
    Message,
    ModelConfig,
    ModelError,
    Reply,
    Tool,
    ToolCall,
    Usage,
    error_detail,
    http_error,
    merge_user_turns,
    parse_arguments,
)

DEFAULT_BASE_URL = "http://host.docker.internal:11434"
DEFAULT_CONTEXT = 16_384  # the KV cache has to fit in memory next to the model
KEEP_ALIVE = "30m"
MODEL_MEMORY = 1.3  # what a model takes, as a multiple of its file: it also needs its context
MEMORY_SHARE = 0.6  # of the machine's memory. The browsers and everything else need the rest
TIMEOUT = httpx.Timeout(20, read=900)


def fits(size: float, memory: int) -> bool:
    """Whether a model runs next to the browsers.

    The memory is that of the machine. A graphics card may hold less or more; Ollama does not tell.
    """
    return MODEL_MEMORY * size <= MEMORY_SHARE * memory


def suggest(installed: list[dict[str, Any]], memory: int) -> str:
    """The largest model with tool calling that fits, or nothing. Larger is better at browsing."""
    fitting = [
        (entry.get("size") or 0, entry["name"])
        for entry in installed
        if "tools" in (entry.get("capabilities") or []) and fits(entry.get("size") or 0, memory)
    ]
    return max(fitting)[1] if fitting else ""


class Ollama:
    def __init__(
        self, config: ModelConfig, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.config = config
        self.base_url = (config.base_url or DEFAULT_BASE_URL).rstrip("/").removesuffix("/v1")
        headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
        self.http = httpx.AsyncClient(headers=headers, timeout=TIMEOUT, transport=transport)
        self._capabilities: Capabilities | None = None
        self._thinks = False

    async def close(self) -> None:
        await self.http.aclose()

    async def list_models(self) -> list[str]:
        return sorted(entry["name"] for entry in await self.installed())

    async def installed(self) -> list[dict[str, Any]]:
        try:
            response = await self.http.get(f"{self.base_url}/api/tags", timeout=10)
        except httpx.HTTPError as error:
            raise self._unreachable(error) from None
        if response.status_code != 200:
            raise http_error(
                response.status_code, error_detail(response.content), self.config, response.headers
            )
        return response.json().get("models") or []

    async def capabilities(self) -> Capabilities:
        if self._capabilities is None:
            try:
                response = await self.http.post(
                    f"{self.base_url}/api/show", json={"model": self.config.model}, timeout=20
                )
            except httpx.HTTPError as error:
                raise self._unreachable(error) from None
            if response.status_code != 200:
                raise http_error(
                    response.status_code,
                    error_detail(response.content),
                    self.config,
                    response.headers,
                )
            data = response.json()
            features = data.get("capabilities") or []
            self._thinks = "thinking" in features
            longest = next(
                (
                    value
                    for key, value in (data.get("model_info") or {}).items()
                    if key.endswith(".context_length") and isinstance(value, int)
                ),
                DEFAULT_CONTEXT,
            )
            config = self.config
            self._capabilities = Capabilities(
                context_window=min(config.context_window or DEFAULT_CONTEXT, longest),
                vision="vision" in features if config.vision is None else config.vision,
                tools=config.tools == "native" or (config.tools == "auto" and "tools" in features),
            )
        return self._capabilities

    def _wire_messages(self, system: str, messages: Sequence[Message]) -> list[dict[str, Any]]:
        wire: list[dict[str, Any]] = [{"role": "system", "content": system}]
        images: list[str] = []

        def flush_images() -> None:
            if images:
                text = "Images produced by the code above:"
                wire.append({"role": "user", "content": text, "images": list(images)})
                images.clear()

        for message in messages:
            if message.role != "tool":
                flush_images()
            if message.role == "tool":
                text = message.text or "(no output)"
                wire.append({"role": "tool", "tool_name": message.tool_name, "content": text})
                images += [image.base64 for image in message.images]
                continue
            if message.native and message.native_model == self.config.model:
                wire.append(message.native)
                continue
            entry: dict[str, Any] = {"role": message.role, "content": message.text}
            if message.images:
                entry["images"] = [image.base64 for image in message.images]
            if message.tool_calls:
                entry["tool_calls"] = [
                    {"function": {"name": call.name, "arguments": call.arguments}}
                    for call in message.tool_calls
                ]
            wire.append(entry)
        flush_images()
        return merge_user_turns(wire)

    async def stream(
        self, system: str, messages: Sequence[Message], tools: Sequence[Tool]
    ) -> AsyncIterator[Delta | Reply]:
        capabilities = await self.capabilities()
        options: dict[str, Any] = {"num_ctx": capabilities.context_window}
        if self.config.temperature is not None:
            options["temperature"] = self.config.temperature
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": self._wire_messages(system, messages),
            "stream": True,
            "options": options,
            "keep_alive": KEEP_ALIVE,
        }
        if self._thinks:
            effort = self.config.effort
            # Most models take a boolean here; gpt-oss style models also take a level.
            body["think"] = False if effort == "none" else effort or True
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in tools
            ]

        text = thinking = finish = ""
        calls: list[ToolCall] = []
        wire_calls: list[dict[str, Any]] = []
        usage = Usage()
        async for chunk in self._events("/api/chat", body):
            if "error" in chunk:
                raise http_error(500, str(chunk["error"]), self.config)
            message = chunk.get("message") or {}
            if piece := message.get("thinking"):
                thinking += piece
                yield Delta("thinking", piece)
            if piece := message.get("content"):
                text += piece
                yield Delta("text", piece)
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                arguments, problem = parse_arguments(function.get("arguments"))
                name = function.get("name", "")
                calls.append(ToolCall(f"call_{uuid.uuid4().hex[:12]}", name, arguments, problem))
                wire_calls.append({"function": {"name": name, "arguments": arguments}})
                if isinstance(arguments.get("code"), str):
                    yield Delta("code", arguments["code"])
            if chunk.get("done"):
                finish = chunk.get("done_reason") or "stop"
                usage = Usage(chunk.get("prompt_eval_count") or 0, chunk.get("eval_count") or 0)

        native: dict[str, Any] = {"role": "assistant", "content": text}
        if wire_calls:
            native["tool_calls"] = wire_calls
            if thinking:
                native["thinking"] = thinking
        yield Reply(
            message=Message(
                "assistant",
                text=text,
                tool_calls=tuple(calls),
                native=native,
                native_model=self.config.model,
            ),
            usage=usage,
            thinking=thinking,
            stop="length" if finish == "length" else "tools" if calls else "end",
        )

    async def pull(self, model: str) -> AsyncIterator[tuple[str, int, int]]:
        """Fetch a model. Yields what is going on, and how many bytes of how many are there."""
        parts: dict[str, tuple[int, int]] = {}
        async for event in self._events("/api/pull", {"model": model, "stream": True}):
            if "error" in event:
                raise ModelError(f"Ollama could not fetch {model}: {event['error']}")
            if digest := event.get("digest"):
                parts[digest] = (event.get("completed") or 0, event.get("total") or 0)
            step = "Downloading" if digest else str(event.get("status") or "").capitalize()
            yield step, sum(p[0] for p in parts.values()), sum(p[1] for p in parts.values())

    async def _events(self, path: str, body: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        try:
            async with self.http.stream("POST", f"{self.base_url}{path}", json=body) as response:
                if response.status_code != 200:
                    detail = error_detail(await response.aread())
                    raise http_error(response.status_code, detail, self.config, response.headers)
                async for line in response.aiter_lines():
                    if line.strip():
                        yield json.loads(line)
        except httpx.HTTPError as error:
            raise self._unreachable(error) from None

    def _unreachable(self, error: Exception) -> ModelError:
        reason = str(error) or type(error).__name__
        return ModelError(f"Cannot reach Ollama at {self.base_url}: {reason}", retryable=True)
