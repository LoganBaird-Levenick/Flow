"""Models that see pictures and answer with places to click, as Fara does."""

from __future__ import annotations

import json

import pytest

from flow.server import models
from flow.server.models import Message, ModelConfig, Reply, ToolCall, Usage
from flow.server.models.base import Image
from flow.server.models.clicks import BadAction, Clicks, code_for, parse, suits
from flow.server.prompts import TOOLS

from .test_agent import (
    TOKEN,  # noqa: F401 - the fixtures use it
    Script,
    browsers,  # noqa: F401
    flow,  # noqa: F401
    sandbox,  # noqa: F401
)


def act(text: str = "", **action) -> Reply:
    body = json.dumps({"name": "computer_use", "arguments": action})
    return Reply(Message("assistant", f"{text}\n<tool_call>\n{body}\n</tool_call>"), Usage(9, 1))


@pytest.mark.parametrize(
    ("action", "code"),
    [
        ({"action": "left_click", "coordinate": [10.4, 20]}, "click_at(10, 20)"),
        ({"action": "double_click", "coordinate": [1, 2]}, "click_at(1, 2, double=True)"),
        ({"action": "key", "keys": ["ctrl", "a"]}, 'press("Control+a")'),
        ({"action": "key", "text": "Page_Down"}, 'press("PageDown")'),
        ({"action": "visit_url", "url": 'https://a.b/"x'}, 'goto("https://a.b/\\"x")'),
        ({"action": "web_search", "query": "a & b"}, 'goto("https://duckduckgo.com/?q=a+%26+b")'),
        ({"action": "history_back"}, "back()"),
        ({"action": "wait", "time": 99}, "wait(30)"),
        ({"action": "pause_and_memorize_fact", "fact": "x"}, 'noted = "x"'),
        (
            {"action": "scroll", "pixels": -300, "coordinate": [5, 6]},
            "page.mouse.move(5, 6)\npage.mouse.wheel(0, 300)\nwait(0.5)",
        ),
        (
            {"action": "type", "text": 'say "hi"', "coordinate": [1, 2], "press_enter": True,
             "delete_existing_text": True},
            'click_at(1, 2)\npress("Control+a")\npress("Delete")\ntype_text("say \\"hi\\"")\n'
            'press("Enter")',
        ),
        (
            {"action": "left_click_drag", "start_coordinate": [1, 2], "coordinate": [3, 4]},
            "page.mouse.move(1, 2)\npage.mouse.down()\npage.mouse.move(3, 4, steps=12)\n"
            "page.mouse.up()\nwait(0.3)",
        ),
    ],
)  # fmt: skip
def test_actions_become_python(action, code):
    assert code_for(action) == code


def test_what_is_no_action():
    with pytest.raises(BadAction, match="coordinate"):
        code_for({"action": "left_click", "coordinate": "here"})
    with pytest.raises(BadAction, match="no action 'fly'"):
        code_for({"action": "fly"})
    [call] = parse(act(action="fly")).message.tool_calls
    assert call.error.startswith("There is no action 'fly'.")
    broken = Reply(Message("assistant", "Now.\n<tool_call>\n{'name': 1"))
    assert parse(broken).message.tool_calls[0].error == "This is not valid JSON."


def test_the_end_and_questions():
    done = parse(act("I am done", action="terminate", answer="It costs 5."))
    assert done.message.text == "It costs 5." and not done.message.tool_calls
    assert parse(act("It costs 6.", action="terminate")).message.text == "It costs 6."
    assert parse(Reply(Message("assistant", "<think>hm</think>Hello"))).message.text == "Hello"
    [call] = parse(act(action="ask_user_question", question="Which?")).message.tool_calls
    assert call.name == "ask_user" and call.arguments["question"] == "Which?"


def test_which_models_work_this_way():
    assert suits("microsoft/Fara1.5-9B") and suits("fara:7b") and not suits("safarai")


async def test_fara_works_on_a_task(flow, monkeypatch):  # noqa: F811
    monkeypatch.setattr("flow.server.models._adapter", lambda config: flow.inner)
    flow.server.connect = models.connect
    flow.server.settings.models[0] = ModelConfig("x", "openai", "microsoft/Fara1.5-9B")
    # A stand-in for the browser: every picture is a small dot.
    dot = ("from PIL import Image\ndef screenshot(): display(Image.new('RGB', (2, 2)))\n"
           "def click_at(x, y): print('clicked', x, y)")  # fmt: skip
    flow.inner = Script(
        act("I click.", action="left_click", coordinate=[3, 4]),
        act(action="ask_user_question", question="Which?"),
        act(action="terminate", answer="Done with it."),
        vision=False,
    )
    session = flow.server.new_session({})
    await flow.server.sandbox.execute(session.id, dot, browser="main")
    flow.session = session
    flow.server.say(session, "click it")
    await flow.until("waiting")
    session.answer({"text": "The red one"})
    await flow.finish()
    assert session.conclusion == "Done with it.", flow.events()
    codes = [e["code"] for e in flow.events("code")]
    # It looks first, and again after a question, because only then it sees something.
    assert codes == ["screenshot()", "click_at(3, 4)\nscreenshot()", "screenshot()"]
    first, second, last = flow.inner.seen
    assert [m.role for m in first] == ["user", "assistant", "user"] and first[2].images
    assert "<browser_state>" not in first[0].text and first[0].text.startswith("click it")
    assert '"action": "left_click"' in second[3].text and second[3].text.startswith("I click.")
    assert second[4].text.startswith("<tool_response>\nclicked 3 4") and second[4].images
    assert "The red one" in "".join(m.text for m in last)


async def test_it_only_gets_the_latest_pictures():
    inner = Script(act(action="wait"))
    history = [Message("user", "go")]
    for n in range(5):
        call = ToolCall(str(n), "python", {"code": "screenshot()", "action": {"action": "wait"}})
        history += [
            Message("assistant", tool_calls=(call,)),
            Message("tool", f"{n}", images=(Image(f"{n}.jpg", "image/jpeg"),)),
        ]
    async for _ in Clicks(inner).stream("", history, TOOLS):
        pass
    assert [i.path for m in inner.seen[0] for i in m.images] == ["2.jpg", "3.jpg", "4.jpg"]
