"""Tool use for models that have no tool calling.

The model writes ordinary Markdown: a ```python block is a call of the python tool, and the
sections of a ```delegate block are the parts of a delegated task. This works with practically
every chat model, since all of them know that format.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace

from .base import Capabilities, ChatModel, Delta, Message, Reply, Tool, ToolCall

INSTRUCTIONS = """

# How to act

To run code, reply with one fenced block and nothing after it:

```python
goto("https://example.com")
```

Its output is sent to you in the next message. Never write the output yourself. To ask the \
user something, use a block of this form and wait for the answer:

```ask_user
Which account should I use?
```

Reply without any fenced python or ask_user block only when the task is finished. That reply is \
your final answer.
"""

DELEGATE = """
To have helpers do parts of the task at the same time, use a block of this form. Each heading \
starts a part:

```delegate
# Price of product A
Find the current price of product A on example.com. Report the price and the URL.
# Price of product B
Find the current price of product B on example.com. Report the price and the URL.
```
"""

SIGN_IN = """
To sign in to a site with a login that the user has saved, use a block with the name of the \
site, and the user name after a space if there are several logins for it:

```sign_in
example.com
```
"""

SAVE_SCRIPT = """
To save the script of a routine, use a block of this form:

```save_script
goto("https://example.com")
report(page.locator("h1").inner_text())
```
"""

EXTRAS = {"delegate": DELEGATE, "sign_in": SIGN_IN, "save_script": SAVE_SCRIPT}

BLOCK = re.compile(
    r"^[ \t]*```[ \t]*(python|py|ask_user|delegate|sign_in|save_script)\b[^\n]*\n"
    r"(.*?)(?:^[ \t]*```|\Z)",
    re.M | re.S,
)
THINK = re.compile(r"\A\s*<think(?:ing)?>(.*?)(?:</think(?:ing)?>|\Z)", re.S)


class TextTools:
    """Wraps another model and speaks Markdown with it instead of tool calls."""

    def __init__(self, inner: ChatModel) -> None:
        self.inner = inner
        self.config = inner.config

    async def capabilities(self) -> Capabilities:
        return await self.inner.capabilities()

    async def close(self) -> None:
        await self.inner.close()

    async def stream(
        self, system: str, messages: Sequence[Message], tools: Sequence[Tool]
    ) -> AsyncIterator[Delta | Reply]:
        if tools:
            system += INSTRUCTIONS
            system += "".join(EXTRAS.get(tool.name, "") for tool in tools)
        async for event in self.inner.stream(system, [_to_text(m) for m in messages], []):
            if isinstance(event, Reply) and tools:
                event = parse(event)
            yield event


def _to_text(message: Message) -> Message:
    if message.role == "tool":
        text = f"<output>\n{message.text or '(no output)'}\n</output>"
        return Message("user", text=text, images=message.images)
    if message.role == "assistant":
        text = message.text
        for call in message.tool_calls:
            match call.name:
                case "ask_user":
                    body = call.arguments.get("question", "")
                case "delegate":
                    parts = call.arguments.get("parts")
                    parts = [p for p in parts if isinstance(p, dict)] if parts else []
                    body = "\n".join(f"# {p.get('title', '')}\n{p.get('task', '')}" for p in parts)
                case "sign_in":
                    names = (call.arguments.get(k) for k in ("site", "account"))
                    body = " ".join(str(name) for name in names if name)
                case _:
                    body = call.arguments.get("code", "")
            language = call.name if call.name in ("ask_user", *EXTRAS) else "python"
            block = f"```{language}\n{body}\n```"
            text = f"{text}\n\n{block}" if text else block
        return Message("assistant", text=text)
    return message


def parse(reply: Reply) -> Reply:
    text, thinking = reply.message.text, reply.thinking
    if match := THINK.match(text):
        thinking = thinking or match[1].strip()
        text = text[match.end() :].lstrip()
    match = BLOCK.search(text)
    if not match:
        message = Message("assistant", text=text)
        return replace(reply, message=message, thinking=thinking)
    body = match[2].strip("\n")
    id = f"call_{uuid.uuid4().hex[:12]}"
    if match[1] == "ask_user":
        call = ToolCall(id, "ask_user", {"question": body.strip()})
    elif match[1] == "delegate":
        sections = re.split(r"^#+[ \t]*(.*)$", body, flags=re.M)[1:]
        pairs = zip(sections[::2], sections[1::2], strict=False)
        parts = [{"title": title.strip(), "task": task.strip()} for title, task in pairs]
        call = ToolCall(id, "delegate", {"parts": parts})
    elif match[1] == "sign_in":
        site, _, account = body.strip().partition(" ")
        call = ToolCall(id, "sign_in", {"site": site, "account": account.strip()})
    else:
        call = ToolCall(id, "python" if match[1] == "py" else match[1], {"code": body})
    # Whatever follows the block is usually an imagined result, so it is dropped.
    message = Message("assistant", text=text[: match.start()].strip(), tool_calls=(call,))
    return replace(
        reply,
        message=message,
        thinking=thinking,
        stop="tools" if reply.stop == "end" else reply.stop,
    )
