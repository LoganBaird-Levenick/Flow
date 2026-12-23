"""Any server that speaks the OpenAI chat-completions protocol.

That covers llama.cpp, LM Studio, vLLM, SGLang, Jan, LocalAI and Docker Model Runner on your
own machine, and OpenAI, OpenRouter, Gemini, Mistral, Groq, DeepSeek and others in the cloud.
Their dialects differ in the details, so this adapter sends only the common core and keeps
whatever extra fields a server returns in order to send them back.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any
from urllib.parse import urlsplit

import httpx2 as httpx

from .base import (
    Capabilities,
    CodeStream,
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

DEFAULT_BASE_URL = "https://api.openai.com/v1"
# Names under which servers stream reasoning. It is sent back under the same name.
REASONING_FIELDS = ("reasoning_content", "reasoning")
CONTEXT_FIELDS = (
    "loaded_context_length", "context_length", "context_window", "max_model_len",
    "max_context_length", "max_context_window",
)  # fmt: skip
TIMEOUT = httpx.Timeout(20, read=900)  # a local model may think for minutes before a token


class OpenAICompatible:
    def __init__(
        self, config: ModelConfig, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.config = config
        self.base_url = (config.base_url or DEFAULT_BASE_URL).rstrip("/")
        if not urlsplit(self.base_url).path:  # http://localhost:8000: a common slip
            self.base_url += "/v1"
        headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
        self.http = httpx.AsyncClient(headers=headers, timeout=TIMEOUT, transport=transport)
        self._capabilities: Capabilities | None = None
        self._price: tuple[float, float, float] | None = None

    async def close(self) -> None:
        await self.http.aclose()

    # -- discovery ------------------------------------------------------------------------

    async def list_models(self) -> list[str]:
        try:
            response = await self.http.get(f"{self.base_url}/models", timeout=15)
        except httpx.HTTPError as error:
            raise self._unreachable(error) from None
        if response.status_code != 200:
            raise http_error(
                response.status_code, error_detail(response.content), self.config, response.headers
            )
        entries = response.json().get("data") or []
        return sorted(str(entry["id"]).removeprefix("models/") for entry in entries)

    async def capabilities(self) -> Capabilities:
        if self._capabilities is None:
            config = self.config
            context, vision = config.context_window, config.vision
            if context is None or vision is None:
                found_context, found_vision = await self._probe()
                context = context or found_context
                vision = found_vision if vision is None else vision
            hosted = self.base_url.startswith("https://")
            self._capabilities = Capabilities(
                context_window=context or (128_000 if hosted else 16_384),
                vision=bool(vision),
                tools=config.tools != "text",
                price=self._price,
            )
        return self._capabilities

    async def _probe(self) -> tuple[int | None, bool | None]:
        """Servers describe their models in different places. Look in all of them."""
        root = self.base_url.removesuffix("/v1")
        context: int | None = None
        vision: bool | None = None
        for url in (f"{root}/api/v0/models", f"{self.base_url}/models"):  # LM Studio, others
            data = await self._get_json(url)
            entries = data.get("data") if isinstance(data, dict) else None
            for entry in entries if isinstance(entries, list) else []:
                if str(entry.get("id", "")).removeprefix("models/") != self.config.model:
                    continue
                for name in CONTEXT_FIELDS:
                    if context is None and isinstance(entry.get(name), int):
                        context = entry[name]
                if vision is None and entry.get("type") in ("vlm", "llm"):
                    vision = entry["type"] == "vlm"
                self._price = self._price or _price(entry.get("pricing"))
                modalities = (entry.get("architecture") or {}).get("input_modalities")
                if vision is None and modalities:
                    vision = "image" in modalities
        if context is None or vision is None:  # llama.cpp
            data = await self._get_json(f"{root}/props")
            if isinstance(data, dict):
                size = (data.get("default_generation_settings") or {}).get("n_ctx")
                context = context or (size if isinstance(size, int) and size > 0 else None)
                if vision is None and isinstance(data.get("modalities"), dict):
                    vision = bool(data["modalities"].get("vision"))
        if vision is None and self.base_url == DEFAULT_BASE_URL:
            vision = True
        return context, vision

    async def _get_json(self, url: str) -> Any:
        try:
            response = await self.http.get(url, timeout=5)
            return response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None

    # -- generation -----------------------------------------------------------------------

    def _wire_messages(self, system: str, messages: Sequence[Message]) -> list[dict[str, Any]]:
        wire: list[dict[str, Any]] = [{"role": "system", "content": system}]
        images: list[dict[str, Any]] = []

        def flush_images() -> None:
            # Few servers accept images in tool results, so they follow in a user message.
            if images:
                text = {"type": "text", "text": "Images produced by the code above:"}
                wire.append({"role": "user", "content": [text, *images]})
                images.clear()

        for message in messages:
            if message.role != "tool":
                flush_images()
            blocks = [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{image.mime};base64,{image.base64}"},
                }
                for image in message.images
            ]
            if message.role == "tool":
                wire.append(
                    {
                        "role": "tool",
                        "tool_call_id": message.tool_call_id,
                        "content": message.text or "(no output)",
                    }
                )
                images += blocks
            elif message.role == "assistant":
                if message.native and message.native_model == self.config.model:
                    wire.append(message.native)
                    continue
                entry: dict[str, Any] = {"role": "assistant", "content": message.text}
                if message.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(call.arguments),
                            },
                        }
                        for call in message.tool_calls
                    ]
                wire.append(entry)
            elif blocks:
                text = {"type": "text", "text": message.text}
                wire.append({"role": "user", "content": [text, *blocks]})
            else:
                wire.append({"role": "user", "content": message.text})
        flush_images()
        return merge_user_turns(wire)

    async def stream(
        self, system: str, messages: Sequence[Message], tools: Sequence[Tool]
    ) -> AsyncIterator[Delta | Reply]:
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": self._wire_messages(system, messages),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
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
        if self.config.temperature is not None:
            body["temperature"] = self.config.temperature
        if self.config.effort:
            body["reasoning_effort"] = self.config.effort

        text = ""
        reasoning: dict[str, Any] = {}
        details: list[Any] = []
        calls: dict[int, dict[str, Any]] = {}
        code: dict[int, CodeStream] = {}
        finish = ""
        usage = Usage()
        async for chunk in self._events(body):
            if "error" in chunk:
                raise http_error(int(_code(chunk)), error_detail(json.dumps(chunk)), self.config)
            if counts := chunk.get("usage"):
                details_in = counts.get("prompt_tokens_details") or {}
                cost = counts.get("cost")  # OpenRouter says what it charges
                usage = Usage(
                    counts.get("prompt_tokens") or 0,
                    counts.get("completion_tokens") or 0,
                    details_in.get("cached_tokens") or 0,
                    cost=float(cost) if isinstance(cost, int | float) else None,
                )
            for choice in (chunk.get("choices") or [])[:1]:
                finish = choice.get("finish_reason") or finish
                delta = choice.get("delta") or choice.get("message") or {}
                if piece := delta.get("content"):
                    text += piece
                    yield Delta("text", piece)
                for name in REASONING_FIELDS:
                    if isinstance(piece := delta.get(name), str) and piece:
                        first = not any(n in reasoning for n in REASONING_FIELDS if n != name)
                        reasoning[name] = reasoning.get(name, "") + piece
                        if first:  # some servers send the same text under both names
                            yield Delta("thinking", piece)
                details += delta.get("reasoning_details") or []
                for position, part in enumerate(delta.get("tool_calls") or []):
                    index = part.get("index")
                    index = position if index is None else index
                    # Servers that omit the index send each call whole, with its own id.
                    if part.get("id") and index in calls and calls[index]["id"] not in (
                        "", part["id"],
                    ):  # fmt: skip
                        index = max(calls) + 1
                    call = calls.setdefault(
                        index,
                        {
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        },
                    )
                    call["id"] = call["id"] or part.get("id") or ""
                    function = part.get("function") or {}
                    call["function"]["name"] = call["function"]["name"] or function.get("name", "")
                    piece = function.get("arguments") or ""
                    if isinstance(piece, dict):
                        piece = json.dumps(piece)
                    call["function"]["arguments"] += piece
                    # E.g. Gemini's thought signature, which it requires back.
                    for name, value in part.items():
                        if name not in ("id", "index", "type", "function") and value:
                            call[name] = value
                    if shown := code.setdefault(index, CodeStream()).feed(piece):
                        yield shown

        wire_calls = [calls[index] for index in sorted(calls) if calls[index]["function"]["name"]]
        parsed = []
        for call in wire_calls:
            call["id"] = call["id"] or f"call_{uuid.uuid4().hex[:12]}"
            arguments, problem = parse_arguments(call["function"]["arguments"])
            if problem or not call["function"]["arguments"].strip():
                # Servers re-parse the history; invalid JSON in it would fail every request.
                call["function"]["arguments"] = json.dumps(arguments)
            parsed.append(ToolCall(call["id"], call["function"]["name"], arguments, problem))
        native: dict[str, Any] = {"role": "assistant", "content": text}
        if wire_calls:
            native |= {"tool_calls": wire_calls, **reasoning}
            if details:
                native["reasoning_details"] = details
        yield Reply(
            message=Message(
                "assistant",
                text=text,
                tool_calls=tuple(parsed),
                native=native,
                native_model=self.config.model,
            ),
            usage=usage,
            thinking=next((reasoning[n] for n in REASONING_FIELDS if n in reasoning), ""),
            stop="length"
            if finish == "length"
            else "refusal"
            if finish == "content_filter"
            else "tools"
            if parsed
            else "end",
        )

    async def _events(self, body: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        try:
            async with self.http.stream(
                "POST", f"{self.base_url}/chat/completions", json=body
            ) as response:
                if response.status_code != 200:
                    detail = error_detail(await response.aread())
                    raise http_error(response.status_code, detail, self.config, response.headers)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    if data:
                        yield json.loads(data)
        except httpx.HTTPError as error:
            raise self._unreachable(error) from None

    def _unreachable(self, error: Exception) -> ModelError:
        reason = str(error) or type(error).__name__
        return ModelError(
            f"Cannot reach {self.config.label} at {self.base_url}: {reason}", retryable=True
        )


def _price(pricing: Any) -> tuple[float, float, float] | None:
    """OpenRouter lists dollars for one token. We count in millions."""
    try:
        fresh = float(pricing["prompt"])
        cached = float(pricing.get("input_cache_read") or fresh)
        prices = (fresh, float(pricing["completion"]), cached)
    except (KeyError, TypeError, ValueError):
        return None
    millions = tuple(round(price * 1_000_000, 6) for price in prices)
    return millions if min(millions) >= 0 else None  # type: ignore[return-value]


def _code(chunk: dict[str, Any]) -> int:
    code = chunk["error"].get("code") if isinstance(chunk["error"], dict) else None
    return code if isinstance(code, int) and code >= 400 else 500
