"""Claude, through the official Anthropic SDK."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence
from typing import Any

import anthropic

from .base import (
    CONTEXT_OVERFLOW,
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
    pause_in,
)

MAX_OUTPUT = 64_000
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models whose safety classifiers can decline a request that another model then takes over.
FALLBACK_MODELS = re.compile(r"^claude-(fable-5-[12]|opus-5(-[56])?|sonnet-5-[56])$")


class Anthropic:
    def __init__(self, config: ModelConfig, http_client: Any = None) -> None:
        self.config = config
        # Without a key the SDK looks for credentials in the environment.
        self.client = anthropic.AsyncAnthropic(
            api_key=config.api_key or None,
            base_url=config.base_url or None,
            http_client=http_client,
        )
        self._capabilities: Capabilities | None = None
        self._max_output = MAX_OUTPUT
        self._adaptive_thinking = False
        self._effort = False

    async def close(self) -> None:
        await self.client.close()

    async def list_models(self) -> list[str]:
        try:
            return [model.id async for model in self.client.models.list()]
        except anthropic.AnthropicError as error:
            raise self._convert(error) from None

    async def capabilities(self) -> Capabilities:
        if self._capabilities is None:
            context, vision = 200_000, True
            try:
                info = await self.client.models.retrieve(self.config.model)
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as error:
                raise self._convert(error) from None
            except anthropic.AnthropicError:
                info = None  # gateways often lack this endpoint; the defaults are safe
            if info is not None:
                context = info.max_input_tokens or context
                self._max_output = min(info.max_tokens or MAX_OUTPUT, MAX_OUTPUT)
                if caps := info.capabilities:
                    vision = caps.image_input.supported
                    self._adaptive_thinking = caps.thinking.types.adaptive.supported
                    self._effort = caps.effort.supported
            config = self.config
            self._capabilities = Capabilities(
                context_window=config.context_window or context,
                vision=vision if config.vision is None else config.vision,
                tools=config.tools != "text",
            )
        return self._capabilities

    def _wire_messages(self, messages: Sequence[Message]) -> list[dict[str, Any]]:
        wire: list[dict[str, Any]] = []

        def add(role: str, blocks: list[dict[str, Any]]) -> None:
            if wire and wire[-1]["role"] == role:
                wire[-1]["content"].extend(blocks)  # e.g. all tool results of one turn
            else:
                wire.append({"role": role, "content": blocks})

        for message in messages:
            images = [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": i.mime, "data": i.base64},
                }
                for i in message.images
            ]
            text = [{"type": "text", "text": message.text}] if message.text.strip() else []
            if message.role == "tool":
                result: dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": _safe_id(message.tool_call_id),
                    "content": [*text, *images] or "(no output)",
                }
                if message.is_error:
                    result["is_error"] = True
                add("user", [result])
            elif message.role == "user":
                add("user", [*images, *text])
            elif message.native and message.native_model == self.config.model:
                # Unchanged, thinking blocks included: they are bound to the conversation.
                add("assistant", list(message.native["content"]))
            else:
                calls = [
                    {
                        "type": "tool_use",
                        "id": _safe_id(call.id),
                        "name": call.name,
                        "input": call.arguments,
                    }
                    for call in message.tool_calls
                ]
                add("assistant", [*text, *calls] or [{"type": "text", "text": "(no answer)"}])
        return wire

    async def stream(
        self, system: str, messages: Sequence[Message], tools: Sequence[Tool]
    ) -> AsyncIterator[Delta | Reply]:
        await self.capabilities()
        first_party = not self.config.base_url
        request: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": self._max_output,
            "system": system,
            "messages": self._wire_messages(messages),
            # The history only ever grows, so each step reads the previous one from the cache.
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            request["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.parameters,
                    **({"eager_input_streaming": True} if first_party else {}),
                }
                for tool in tools
            ]
        if self._adaptive_thinking:
            request["thinking"] = {"type": "adaptive", "display": "summarized"}
        if self.config.effort and self._effort:
            request["output_config"] = {"effort": self.config.effort}
        if first_party and FALLBACK_MODELS.match(self.config.model):
            request |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}

        code: dict[int, CodeStream] = {}
        try:
            async with self.client.beta.messages.stream(**request) as stream:
                async for event in stream:
                    if event.type != "content_block_delta":
                        continue
                    delta = event.delta
                    if delta.type == "text_delta":
                        yield Delta("text", delta.text)
                    elif delta.type == "thinking_delta" and delta.thinking:
                        yield Delta("thinking", delta.thinking)
                    elif delta.type == "input_json_delta":
                        shown = code.setdefault(event.index, CodeStream()).feed(delta.partial_json)
                        if shown:
                            yield shown
                response = await stream.get_final_message()
        except ValueError as error:  # tool input that is not JSON at all
            raise ModelError(
                f"{self.config.label} sent malformed tool input: {error}", retryable=True
            ) from None
        except anthropic.AnthropicError as error:
            raise self._convert(error) from None
        yield self._reply(response)

    def _reply(self, response: Any) -> Reply:
        blocks = [block.to_dict() for block in response.content]
        switch = max((i for i, b in enumerate(blocks) if b["type"] == "fallback"), default=-1)
        # After a fallback, what the declining model thought or called is not sent back.
        blocks = [
            block
            for i, block in enumerate(blocks)
            if i >= switch or block["type"] not in ("thinking", "redacted_thinking", "tool_use")
        ]
        calls = tuple(
            ToolCall(b["id"], b["name"], b["input"])
            if isinstance(b["input"], dict)
            else ToolCall(b["id"], b["name"], {}, "The tool arguments must be a JSON object.")
            for b in blocks
            if b["type"] == "tool_use"
        )
        text = "".join(b["text"] for b in blocks if b["type"] == "text")
        thinking = "\n\n".join(b["thinking"] for b in blocks if b.get("thinking"))
        usage = response.usage
        reason = response.stop_reason
        if reason == "refusal":
            # Tool calls of a refused turn must not run, and the turn is not kept.
            details = response.stop_details
            why = getattr(details, "explanation", None) or getattr(details, "category", None)
            note = "The model declined this request" + (f": {why}" if why else ".")
            return Reply(
                Message("assistant", text=text or note), _usage(usage), thinking, "refusal"
            )
        return Reply(
            message=Message(
                "assistant",
                text=text,
                tool_calls=calls,
                native={"content": blocks} if blocks else None,
                native_model=self.config.model,
            ),
            usage=_usage(usage),
            thinking=thinking,
            stop="tools"
            if reason == "tool_use"
            else "length"
            if reason in ("max_tokens", "model_context_window_exceeded")
            else "end",
        )

    def _convert(self, error: Exception) -> ModelError:
        label = self.config.label
        if isinstance(error, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
            return ModelError(f"{label}: the API key was not accepted ({error.message})")
        if isinstance(error, anthropic.NotFoundError):
            return ModelError(f"{label}: model not found ({error.message})")
        if isinstance(error, anthropic.APIStatusError):
            overflow = error.status_code in (400, 413) and CONTEXT_OVERFLOW.search(error.message)
            # The SDK has retried what fails before the stream starts; errors inside a stream
            # arrive with status 200 and are ours to retry.
            return ModelError(
                f"{label}: {error.message}",
                retryable=error.status_code in (200, 429, 529),
                context_overflow=bool(overflow),
                busy=error.status_code in (429, 529),
                after=pause_in(error.response.headers) if error.status_code == 429 else None,
            )
        if isinstance(error, anthropic.APIConnectionError):
            return ModelError(f"Cannot reach the Anthropic API: {error}")
        return ModelError(f"{label}: {error}")


def _usage(usage: Any) -> Usage:
    cached, written = usage.cache_read_input_tokens or 0, usage.cache_creation_input_tokens or 0
    total = (usage.input_tokens or 0) + cached + written
    return Usage(total, usage.output_tokens or 0, cached, written)


def _safe_id(call_id: str) -> str:
    """Ids made by other providers may contain characters that Claude's API rejects."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", call_id) or "call"
