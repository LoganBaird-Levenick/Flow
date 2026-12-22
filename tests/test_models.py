"""The model adapters, against recorded wire formats."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx2 as httpx
import pytest

from flow.server.models import (
    Anthropic,
    Delta,
    Image,
    Message,
    ModelConfig,
    ModelError,
    Ollama,
    OpenAICompatible,
    Reply,
    TextTools,
    ToolCall,
)
from flow.server.models.base import parse_arguments, partial_code
from flow.server.models.ollama import suggest
from flow.server.models.text_tools import parse
from flow.server.prompts import TOOLS


class Server:
    """Answers requests by path and remembers them."""

    def __init__(self, routes: dict[str, Callable[[dict], httpx.Response]]) -> None:
        self.routes = routes
        self.requests: list[tuple[str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.url.path, body))
        route = self.routes.get(request.url.path)
        return route(body) if route else httpx.Response(404, json={"error": "no such route"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    @property
    def last(self) -> dict:
        return self.requests[-1][1]


def sse(*chunks: dict, done: bool = True) -> Callable[[dict], httpx.Response]:
    text = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
    return lambda _: httpx.Response(200, text=text + ("data: [DONE]\n\n" if done else ""))


def delta(finish: str | None = None, **fields) -> dict:
    return {"choices": [{"index": 0, "delta": fields, "finish_reason": finish}]}


async def collect(model, messages, tools=TOOLS) -> tuple[list[Delta], Reply]:
    events = [event async for event in model.stream("SYSTEM", messages, tools)]
    assert isinstance(events[-1], Reply)
    return events[:-1], events[-1]


def openai_model(server: Server, **options) -> OpenAICompatible:
    config = ModelConfig("x", "openai", "m", base_url="http://local/v1", **options)
    return OpenAICompatible(config, server.transport)


# -- OpenAI-compatible ----------------------------------------------------------------------


async def test_openai_streams_text_reasoning_and_tool_calls():
    arguments = json.dumps({"code": "print('hé')\nx = 1"})
    call = {"index": 0, "id": "c1", "type": "function", "function": {"name": "python"}}
    server = Server(
        {
            "/v1/chat/completions": sse(
                delta(role="assistant", reasoning_content="Let me "),
                delta(reasoning_content="think"),
                delta(content="Opening it."),
                delta(tool_calls=[{**call, "extra_content": {"google": {"sig": "abc"}}}]),
                *(
                    delta(tool_calls=[{"index": 0, "function": {"arguments": a}}])
                    for a in (arguments[:9], arguments[9:20], arguments[20:])
                ),
                delta("tool_calls"),
                {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 20}},
            )
        }
    )
    model = openai_model(server)
    deltas, reply = await collect(model, [Message("user", "go")])
    assert "".join(d.text for d in deltas if d.kind == "thinking") == "Let me think"
    assert "".join(d.text for d in deltas if d.kind == "code") == "print('hé')\nx = 1"
    assert reply.message.tool_calls == (ToolCall("c1", "python", {"code": "print('hé')\nx = 1"}),)
    assert reply.stop == "tools" and reply.usage.input_tokens == 100
    assert "max_tokens" not in server.last and "temperature" not in server.last

    # The next request returns the assistant turn with everything the server put in it.
    history = [Message("user", "go"), reply.message, Message("tool", "ok", tool_call_id="c1")]
    await collect(model, history)
    assistant = server.last["messages"][2]
    assert assistant["reasoning_content"] == "Let me think"
    assert assistant["tool_calls"][0]["extra_content"] == {"google": {"sig": "abc"}}
    assert server.last["messages"][3] == {"role": "tool", "tool_call_id": "c1", "content": "ok"}


async def test_openai_tolerates_servers_without_ids_or_indexes():
    calls = [{"function": {"name": "python", "arguments": '{"code": "1"}'}}]
    server = Server({"/v1/chat/completions": sse(delta("stop", tool_calls=calls))})
    _, reply = await collect(openai_model(server), [Message("user", "go")])
    assert reply.message.tool_calls[0].id.startswith("call_")
    assert reply.stop == "tools"


async def test_openai_two_whole_calls_with_the_same_index():
    def whole(id, code):
        function = {"name": "python", "arguments": json.dumps({"code": code})}
        return delta(tool_calls=[{"index": 0, "id": id, "function": function}])

    server = Server({"/v1/chat/completions": sse(whole("a", "1"), whole("b", "2"))})
    _, reply = await collect(openai_model(server), [Message("user", "go")])
    assert [(c.id, c.arguments["code"]) for c in reply.message.tool_calls] == [
        ("a", "1"),
        ("b", "2"),
    ]


async def test_openai_invalid_arguments_are_reported_and_not_replayed():
    calls = [{"index": 0, "id": "a", "function": {"name": "python", "arguments": '{"code": '}}]
    server = Server({"/v1/chat/completions": sse(delta("stop", tool_calls=calls))})
    _, reply = await collect(openai_model(server), [Message("user", "go")])
    assert "not valid JSON" in reply.message.tool_calls[0].error
    assert json.loads(reply.message.native["tool_calls"][0]["function"]["arguments"]) == {}


async def test_openai_images_follow_tool_results(tmp_path):
    (tmp_path / "a.jpg").write_bytes(b"jpg")
    server = Server({"/v1/chat/completions": sse(delta("stop", content="ok"))})
    history = [
        Message("user", "go"),
        Message("assistant", tool_calls=(ToolCall("a", "python", {"code": "1"}),)),
        Message("tool", "out", tool_call_id="a", images=(Image(str(tmp_path / "a.jpg")),)),
        Message("user", "and now?"),
    ]
    await collect(openai_model(server), history)
    roles = [m["role"] for m in server.last["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "user"]  # alternating
    content = server.last["messages"][-1]["content"]
    assert content[1]["image_url"]["url"] == "data:image/jpeg;base64,anBn"
    assert content[2]["text"] == "and now?"


async def test_openai_capabilities_from_llama_cpp():
    props = {"default_generation_settings": {"n_ctx": 32768}, "modalities": {"vision": True}}
    server = Server({"/props": lambda _: httpx.Response(200, json=props)})
    capabilities = await openai_model(server).capabilities()
    assert capabilities.context_window == 32768 and capabilities.vision


def test_openai_address_without_a_path():
    for given in ("http://localhost:8000", "http://localhost:8000/", "http://localhost:8000/v1/"):
        model = OpenAICompatible(ModelConfig("x", "openai", "m", base_url=given))
        assert model.base_url == "http://localhost:8000/v1"


async def test_openai_capabilities_from_model_list_and_overrides():
    listing = {"data": [{"id": "other", "context_length": 1}, {"id": "m", "max_model_len": 8192}]}
    server = Server({"/v1/models": lambda _: httpx.Response(200, json=listing)})
    assert (await openai_model(server).capabilities()).context_window == 8192
    limited = await openai_model(server, context_window=4096, vision=True).capabilities()
    assert limited.context_window == 4096 and limited.vision


@pytest.mark.parametrize(
    ("status", "message", "expected"),
    [
        (429, "slow down", {"retryable": True}),
        (503, "loading model", {"retryable": True}),
        (401, "bad key", {"retryable": False}),
        (400, "This model's maximum context length is 8192 tokens", {"context_overflow": True}),
        (400, "m does not support tools", {"tools_unsupported": True}),
        (500, "tools param requires --jinja flag", {"tools_unsupported": True}),
        (400, "temperature must be positive", {"retryable": False, "tools_unsupported": False}),
    ],
)
async def test_errors_are_classified(status, message, expected):
    error = {"error": {"message": message}}
    server = Server({"/v1/chat/completions": lambda _: httpx.Response(status, json=error)})
    with pytest.raises(ModelError, match=message.split()[0]) as caught:
        await collect(openai_model(server), [Message("user", "go")])
    for name, value in expected.items():
        assert getattr(caught.value, name) is value


# -- Ollama ---------------------------------------------------------------------------------


def ollama_server(features: list[str], *chunks: dict) -> Server:
    show = {"capabilities": features, "model_info": {"qwen3.context_length": 40960}}
    lines = "\n".join(json.dumps(chunk) for chunk in chunks)
    return Server(
        {
            "/api/show": lambda _: httpx.Response(200, json=show),
            "/api/chat": lambda _: httpx.Response(200, text=lines),
        }
    )


async def test_ollama_sets_the_context_size_and_round_trips_calls():
    call = {"function": {"name": "python", "arguments": {"code": "1"}}}
    server = ollama_server(
        ["completion", "tools", "thinking"],
        {"message": {"role": "assistant", "thinking": "hm"}},
        {"message": {"role": "assistant", "content": "", "tool_calls": [call]}},
        {
            "message": {},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 9,
            "eval_count": 3,
        },
    )
    model = Ollama(ModelConfig("x", "ollama", "qwen3", base_url="http://o"), server.transport)
    _, reply = await collect(model, [Message("user", "go")])
    assert server.last["options"]["num_ctx"] == 16384 and server.last["think"] is True
    assert reply.message.tool_calls[0].arguments == {"code": "1"} and reply.usage.input_tokens == 9
    result = Message("tool", "ok", tool_call_id="x", tool_name="python")
    await collect(model, [Message("user", "go"), reply.message, result])
    assert server.last["messages"][2]["thinking"] == "hm"
    assert server.last["messages"][3] == {"role": "tool", "tool_name": "python", "content": "ok"}


def test_the_suggested_model_fits_the_machine():
    gb = 10**9
    installed = [
        {"name": "small", "size": 1 * gb, "capabilities": ["completion", "tools"]},
        {"name": "right", "size": 5 * gb, "capabilities": ["completion", "tools", "vision"]},
        {"name": "no-tools", "size": 6 * gb, "capabilities": ["completion"]},
        {"name": "huge", "size": 40 * gb, "capabilities": ["completion", "tools"]},
    ]
    assert suggest(installed, 16 * gb) == "right"
    assert suggest(installed, 8 * gb) == "small"
    assert suggest(installed, 128 * gb) == "huge"
    assert suggest(installed, 1 * gb) == suggest([{"name": "old server"}], 16 * gb) == ""


async def test_ollama_context_never_exceeds_the_model():
    server = ollama_server(["completion"])
    config = ModelConfig("x", "ollama", "m", base_url="http://o", context_window=999_999)
    capabilities = await Ollama(config, server.transport).capabilities()
    assert capabilities.context_window == 40960
    assert not capabilities.tools and not capabilities.vision


# -- Anthropic ------------------------------------------------------------------------------


def anthropic_model(server: Server, **options) -> Anthropic:
    config = ModelConfig("x", "anthropic", "claude-opus-5-6", api_key="k", **options)
    import anthropic

    return Anthropic(config, anthropic.DefaultAsyncHttpxClient(transport=server.transport))


def anthropic_server(content: list[dict], stop: str) -> Server:
    message = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
        "content": [], "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 5, "cache_read_input_tokens": 90, "output_tokens": 1},
    }  # fmt: skip
    events: list[dict] = [{"type": "message_start", "message": message}]
    for index, block in enumerate(content):
        kind = block["type"]
        start = dict(block)
        pieces = []
        if kind == "text":
            start["text"] = ""
            pieces = [{"type": "text_delta", "text": block["text"]}]
        elif kind == "thinking":
            start |= {"thinking": "", "signature": ""}
            pieces = [
                {"type": "thinking_delta", "thinking": block["thinking"]},
                {"type": "signature_delta", "signature": block["signature"]},
            ]
        elif kind == "tool_use":
            start["input"] = {}
            pieces = [{"type": "input_json_delta", "partial_json": json.dumps(block["input"])}]
        events.append({"type": "content_block_start", "index": index, "content_block": start})
        events += [{"type": "content_block_delta", "index": index, "delta": p} for p in pieces]
        events.append({"type": "content_block_stop", "index": index})
    final = {"stop_reason": stop, "stop_sequence": None}
    events.append({"type": "message_delta", "delta": final, "usage": {"output_tokens": 7}})
    events.append({"type": "message_stop"})
    text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    supported = {"supported": True}
    model = {
        "id": "claude-opus-5-6", "type": "model", "display_name": "Claude",
        "created_at": "2026-01-01T00:00:00Z", "max_input_tokens": 1_000_000, "max_tokens": 128_000,
        "capabilities": {
            "image_input": supported,
            "thinking": {**supported, "types": {"adaptive": supported, "enabled": supported}},
            "effort": supported,
        },
    }  # fmt: skip
    headers = {"content-type": "text/event-stream"}
    return Server(
        {
            "/v1/models/claude-opus-5-6": lambda _: httpx.Response(200, json=model),
            "/v1/messages": lambda _: httpx.Response(200, text=text, headers=headers),
        }
    )


async def test_anthropic_replays_its_blocks_unchanged():
    content = [
        {"type": "thinking", "thinking": "hmm", "signature": "sig"},
        {"type": "text", "text": "Looking."},
        {"type": "tool_use", "id": "toolu_1", "name": "python", "input": {"code": "1"}},
    ]
    server = anthropic_server(content, "tool_use")
    model = anthropic_model(server, effort="high")
    deltas, reply = await collect(model, [Message("user", "go")])
    assert [d.kind for d in deltas] == ["thinking", "text", "code"]
    assert reply.stop == "tools" and reply.usage.input_tokens == 95
    assert reply.message.tool_calls == (ToolCall("toolu_1", "python", {"code": "1"}),)
    request = server.last
    assert request["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert request["output_config"] == {"effort": "high"}
    assert request["fallbacks"] == "default" and request["max_tokens"] == 64_000
    assert "temperature" not in request and "tool_choice" not in request

    results = [Message("tool", "ok", tool_call_id="toolu_1"), Message("user", "faster!")]
    await collect(model, [Message("user", "go"), reply.message, *results])
    _, assistant, user = server.last["messages"]
    assert assistant["content"] == content
    assert [block["type"] for block in user["content"]] == ["tool_result", "text"]


async def test_anthropic_accepts_a_history_from_another_provider():
    server = anthropic_server([{"type": "text", "text": "ok"}], "end_turn")
    foreign = Message(
        "assistant",
        tool_calls=(ToolCall("call:1/2", "python", {"code": "1"}),),
        native={"role": "assistant", "content": "x"},
        native_model="qwen3",
    )
    history = [Message("user", "go"), foreign, Message("tool", "", tool_call_id="call:1/2")]
    _, reply = await collect(anthropic_model(server), history)
    assert reply.stop == "end"
    call, result = (m["content"][0] for m in server.last["messages"][1:])
    assert call["id"] == result["tool_use_id"] == "call_1_2"


async def test_anthropic_refusal_runs_no_tools():
    content = [{"type": "tool_use", "id": "t", "name": "python", "input": {"code": "1"}}]
    _, reply = await collect(
        anthropic_model(anthropic_server(content, "refusal")), [Message("user", "x")]
    )
    assert reply.stop == "refusal" and not reply.message.tool_calls
    assert "declined" in reply.message.text


# -- Models without tool calling ------------------------------------------------------------


def text_reply(text: str) -> Reply:
    return parse(Reply(Message("assistant", text)))


def test_text_tools_take_the_first_block_and_drop_imagined_output():
    reply = text_reply("I will look.\n```python\ngoto('x')\n```\nOutput:\n```python\nfake\n```")
    assert reply.message.text == "I will look." and reply.stop == "tools"
    assert reply.message.tool_calls[0].arguments == {"code": "goto('x')"}


def test_text_tools_other_forms():
    assert text_reply("The answer is 4.").message.tool_calls == ()
    assert text_reply("```json\n{}\n```").message.tool_calls == ()
    assert text_reply("```python\nx = 1").message.tool_calls[0].arguments == {"code": "x = 1"}
    ask = text_reply("```ask_user\nWhich one?\n```").message.tool_calls[0]
    assert ask.name == "ask_user" and ask.arguments == {"question": "Which one?"}
    thinking = text_reply("<think>\n```python\nno\n```\n</think>\nDone.")
    assert thinking.message.text == "Done." and not thinking.message.tool_calls
    inner = text_reply("```python\ns = '''\n  code\n'''\nprint(s)\n```").message.tool_calls[0]
    assert inner.arguments["code"].endswith("print(s)")


async def test_text_tools_translate_the_history():
    server = Server({"/v1/chat/completions": sse(delta("stop", content="```python\n2\n```"))})
    history = [
        Message("user", "go"),
        Message("assistant", "Hm.", tool_calls=(ToolCall("a", "python", {"code": "1"}),)),
        Message("tool", "1", tool_call_id="a"),
    ]
    _, reply = await collect(TextTools(openai_model(server)), history)
    assert reply.message.tool_calls[0].arguments == {"code": "2"}
    sent = server.last
    assert "tools" not in sent and "```python" in sent["messages"][0]["content"]
    assert sent["messages"][2]["content"] == "Hm.\n\n```python\n1\n```"
    assert sent["messages"][3] == {"role": "user", "content": "<output>\n1\n</output>"}


# -- helpers --------------------------------------------------------------------------------


def test_partial_code():
    raw = json.dumps({"code": 'print("a\\n")\n# é'})
    pieces = [partial_code(raw[:i]) for i in range(len(raw) + 1)]
    assert pieces[-1] == 'print("a\\n")\n# é'
    assert all(pieces[-1].startswith(piece) for piece in pieces)


def test_parse_arguments():
    assert parse_arguments('{"code": "a\nb"}') == ({"code": "a\nb"}, None)  # raw newline
    assert parse_arguments('"{\\"code\\": \\"1\\"}"') == ({"code": "1"}, None)  # encoded twice
    assert parse_arguments("[1]")[1] and parse_arguments("{")[1]


def test_messages_survive_saving():
    call = ToolCall("a", "python", {"code": "1"})
    message = Message("assistant", "x", tool_calls=(call,), native={"a": 1}, native_model="m")
    assert Message.from_json(json.loads(json.dumps(message.to_json()))) == message
    image = Message("tool", "x", images=(Image("/a.jpg"),), tool_call_id="a", is_error=True)
    assert Message.from_json(json.loads(json.dumps(image.to_json()))) == image
