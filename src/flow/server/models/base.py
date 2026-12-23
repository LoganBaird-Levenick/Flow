"""The one interface every model provider is adapted to.

The agent only knows the types in this file. An adapter turns them into a provider's wire
format and back; adding a provider means writing one class with two methods.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

Role = Literal["user", "assistant", "tool"]


@dataclass(frozen=True)
class Image:
    """An image on disk, so that histories stay small and are cheap to save."""

    path: str
    mime: str = "image/jpeg"

    @property
    def base64(self) -> str:
        return base64.b64encode(Path(self.path).read_bytes()).decode()


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    error: str | None = None  # set when the model's arguments could not be parsed


@dataclass(frozen=True)
class Message:
    role: Role
    text: str = ""
    images: tuple[Image, ...] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str = ""
    tool_name: str = ""
    is_error: bool = False
    # The provider's own version of an assistant message, replayed as is to the same model.
    # Reasoning models need this: signatures and thinking blocks must come back unchanged.
    native: dict[str, Any] | None = None
    native_model: str = ""

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"role": self.role, "text": self.text}
        if self.images:
            data["images"] = [{"path": i.path, "mime": i.mime} for i in self.images]
        if self.tool_calls:
            data["tool_calls"] = [vars(call) for call in self.tool_calls]
        for name in ("tool_call_id", "tool_name", "is_error", "native", "native_model"):
            if value := getattr(self, name):
                data[name] = value
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Message:
        data = dict(data)
        data["images"] = tuple(Image(**image) for image in data.get("images", ()))
        data["tool_calls"] = tuple(ToolCall(**call) for call in data.get("tool_calls", ()))
        return cls(**data)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0  # all of them, those from the cache as well
    output_tokens: int = 0
    cached: int = 0  # of the input: read from the provider's cache, which costs less
    written: int = 0  # of the input: written to the cache, which costs more
    cost: float | None = None  # in dollars, if it is known


@dataclass(frozen=True)
class Capabilities:
    context_window: int
    vision: bool
    tools: bool
    price: tuple[float, float, float] | None = None  # for a million tokens, see costs.py


@dataclass(frozen=True)
class Delta:
    """A piece of a reply while it is being generated, for display only."""

    kind: Literal["text", "thinking", "code"]
    text: str


@dataclass(frozen=True)
class Reply:
    """The complete reply. Every stream ends with exactly one."""

    message: Message
    usage: Usage = field(default_factory=Usage)
    thinking: str = ""
    stop: Literal["end", "tools", "length", "refusal"] = "end"


class ModelError(Exception):
    """A failed request, in words the user can act on."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        context_overflow: bool = False,
        tools_unsupported: bool = False,
        busy: bool = False,
        after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.context_overflow = context_overflow
        self.tools_unsupported = tools_unsupported
        self.busy = busy or after is not None  # there were too many requests
        self.after = after  # seconds until the next one is welcome, if the provider says so


@dataclass(frozen=True)
class ModelConfig:
    """What a user configures. Everything but `provider` and `model` is optional."""

    id: str
    provider: str  # "ollama" | "openai" | "anthropic"
    model: str
    name: str = ""
    base_url: str = ""
    api_key: str = ""
    context_window: int | None = None  # None: ask the provider
    vision: bool | None = None  # None: ask the provider
    tools: Literal["auto", "native", "text", "clicks"] = "auto"
    effort: str = ""
    temperature: float | None = None
    # Dollars for a million tokens. None: look it up.
    price_input: float | None = None
    price_output: float | None = None
    price_cached: float | None = None

    @property
    def label(self) -> str:
        return self.name or self.model


class ChatModel(Protocol):
    config: ModelConfig

    async def capabilities(self) -> Capabilities: ...

    def stream(
        self, system: str, messages: Sequence[Message], tools: Sequence[Tool]
    ) -> AsyncIterator[Delta | Reply]: ...

    async def close(self) -> None: ...


# -- helpers shared by the adapters -------------------------------------------------------

CONTEXT_OVERFLOW = re.compile(
    r"context[ _]?(length|window|size)|maximum context|too many tokens|prompt is too long"
    r"|exceeds? the (available|model'?s)|reduce the length|input is too long",
    re.IGNORECASE,
)

NO_TOOLS = re.compile(
    r"(does not|doesn't|do not|not) support|unsupported|not supported|support tool use"
    r"|--jinja|tool-call-parser",
    re.IGNORECASE,
)


def pause_in(headers: Mapping[str, str]) -> float | None:
    """How long a provider wants to be left alone."""
    for name, unit in (("retry-after-ms", 1000), ("retry-after", 1)):
        with contextlib.suppress(ValueError, KeyError):
            return max(0.0, float(headers[name]) / unit)
    return None


def http_error(
    status: int, detail: str, config: ModelConfig, headers: Mapping[str, str] | None = None
) -> ModelError:
    detail = detail.strip()[:600] or "no details"
    if status in (401, 403):
        return ModelError(f"{config.label}: the API key was not accepted ({detail})")
    if status == 404:
        hint = f" Try: ollama pull {config.model}" if config.provider == "ollama" else ""
        return ModelError(f"{config.label}: model or endpoint not found ({detail}).{hint}")
    if status in (400, 413, 422, 500) and CONTEXT_OVERFLOW.search(detail):
        return ModelError(f"{config.label}: {detail}", context_overflow=True)
    if (
        config.tools == "auto"
        and re.search("tool|function", detail, re.I)
        and NO_TOOLS.search(detail)
    ):
        return ModelError(f"{config.label}: {detail}", tools_unsupported=True)
    retryable = status in (408, 409, 425, 429) or status >= 500
    busy = status in (429, 503, 529)
    return ModelError(
        f"{config.label}: HTTP {status}: {detail}", retryable=retryable, busy=status in (429, 529),
        after=pause_in(headers) if busy and headers else None,
    )  # fmt: skip


def error_detail(body: bytes | str) -> str:
    """Dig the human-readable part out of an error response."""
    text = body.decode(errors="replace") if isinstance(body, bytes) else body
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict):
        error = data.get("error", data)
        if isinstance(error, dict):
            return str(error.get("message") or error)
        return str(error)
    return text


def parse_arguments(raw: str | dict[str, Any] | None) -> tuple[dict[str, Any], str | None]:
    """Parse tool arguments. Returns the arguments and what is wrong with them, if anything."""
    if isinstance(raw, dict):
        return raw, None
    if not raw or not raw.strip():
        return {}, None
    try:
        data = json.loads(raw, strict=False)  # small models leave raw newlines in strings
        if isinstance(data, str):  # and sometimes encode the object twice
            data = json.loads(data, strict=False)
    except ValueError as error:
        return {}, f"The tool arguments were not valid JSON: {error}"
    if not isinstance(data, dict):
        return {}, "The tool arguments must be a JSON object."
    return data, None


def partial_code(raw: str) -> str:
    """The value of "code" in an incomplete JSON object, for showing code as it is written."""
    match = re.search(r'"code"\s*:\s*"((?:[^"\\]|\\.)*)', raw, re.DOTALL)
    if not match:
        return ""
    text = re.sub(r"\\(u[0-9a-fA-F]{0,3})?$", "", match[1])
    try:
        return json.loads(f'"{text}"', strict=False)
    except ValueError:
        return ""


def merge_user_turns(wire: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join consecutive user messages: many chat templates insist on alternating roles."""
    merged: list[dict[str, Any]] = []
    for entry in wire:
        last = merged[-1] if merged else None
        if last is None or entry["role"] != "user" or last["role"] != "user":
            merged.append(dict(entry))
            continue
        a, b = last["content"], entry["content"]
        if isinstance(a, str) and isinstance(b, str):
            last["content"] = f"{a}\n\n{b}"
        else:
            as_blocks = [[{"type": "text", "text": c}] if isinstance(c, str) else c for c in (a, b)]
            last["content"] = as_blocks[0] + as_blocks[1]
        if "images" in entry:
            last["images"] = last.get("images", []) + entry["images"]
    return merged


class CodeStream:
    """Turns growing tool-call JSON into deltas of the code inside it."""

    def __init__(self) -> None:
        self.raw = ""
        self.shown = 0

    def feed(self, piece: str) -> Delta | None:
        self.raw += piece
        code = partial_code(self.raw)
        if len(code) <= self.shown:
            return None
        delta = Delta("code", code[self.shown :])
        self.shown = len(code)
        return delta


def without_native(message: Message) -> Message:
    return replace(message, native=None, native_model="")
