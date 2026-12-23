"""The texts of the interface and what is missing in its languages.

    python scripts/words.py           what is missing or left over, for each language
    python scripts/words.py --all     every text, as JSON

A text of the interface is in English in the code, inside of t(), t`` or plural(), or in the HTML.
What the server says is English too, and is translated where it is shown. The translations are in
src/flow/server/static/languages/<code>.json, and those of the browser extension, which is a program
of its own, in extension/languages.js.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

FLOW = Path(__file__).parent.parent / "src" / "flow"
STATIC = FLOW / "server" / "static"
LANGUAGES = STATIC / "languages"
EXTENSION = Path(__file__).parent.parent / "extension"
EXAMPLE = "http://localhost:7860/#…"  # is the same in every language
VOID = {"meta", "link", "input", "img", "br", "path"}

# Only programs, models or people at a terminal read what these say.
NOT_SHOWN = {
    "cli.py", "server/mcp.py", "server/models/clicks.py", "server/bench.py", "server/web.py",
    "sandbox/tools.py", "sandbox/details.py", "sandbox/kernel.py", "sandbox/kernels.py",
    "sandbox/devtools.py", "sandbox/recorder.py", "sandbox/machine.py", "sandbox/site_check.py",
    "sandbox/courtesy.py",
}  # fmt: skip
NOT_SAID = {"AssertionError", "SystemExit", "OSError", "TypeError", "KeyError", "Refused"}
FOR_MODELS = (
    "Today is",
    "The user has saved",
    "Images produced",
    "Give a list",
    "That is too much at",
)
# Keywords and names of what is shown as it is.
SHOWN = {"text", "detail", "step", "trouble", "failure", "about", "note", "problem"}
# Texts that are put together, or come from a list.
SAID = """\
Agreed to the plan.
Allowed.
Not allowed.
Signs in to {0}
this page
a button without words
May Flow press {0} on {1}?
May Flow press {0} on {1}? It costs {2}.
May Flow press {0} on {1}? It could cost {2}.
May Flow press {0} on {1}? A second look is not sure about it: {2}
May Flow press {0} on {1}? It costs {2}. A second look is not sure about it: {3}
May Flow press {0} on {1}? It could cost {2}. A second look is not sure about it: {3}
May Flow fill in your {0} on {1}?
May Flow use “{0}” of {1}?
May Flow use “{0}” of {1}? With {2}.
May Flow open {0} with your login? It is {1}.
a bank
a payment or investment service
a health service
a government service
one of the sites that you want to be asked about
a sensitive site
Done: {0}
Needs you: {0}
Did not finish: {0}
{0} wants to see a person.
{0} wants to see that you are a person. Please do that in the browser window.
{0} does not let Flow in.
{0} did not give out all pages.
{0} wants to be left alone for a while.
A site wants fewer visits than this script makes.
What your routines found
It wants to run some code.
It did not finish.
It uses element ids, which are different every time. Use locators.
It sets given itself, so it would do the same every time. Leave out that line.
It only defines a function, and nothing calls it. Add a last line: {0}
It did not call report(value).
It found nothing, although there was something the last time.
First result
No change
Allow
Allow for this whole task
Refuse
Open
Go ahead
No
Allowed
Refused
Stopped
This was settled already
Start a new task, even if a question is open
What Flow is doing, and what it did last
Stop what it is doing
How this works
Waiting for your answer.
Telegram does not know this bot any more. Enter its new token.
Another program, or another Flow, listens to this bot as well.
This has been answered already
Flow could not be reached
Your answer did not get through. Open Flow to try again.""".splitlines()


def _template(code: str, start: int) -> str:
    """The key of the template that begins after the ` at `start`."""
    key, count, at = "", 0, start
    while code[at] != "`":
        if code[at] == "\\":
            key += {"n": "\n"}.get(code[at + 1], code[at + 1])
            at += 2
        elif code.startswith("${", at):
            key += f"{{{count}}}"
            count += 1
            at = _expression(code, at + 2)
        else:
            key += code[at]
            at += 1
    return key


def _expression(code: str, at: int) -> int:
    """Where the expression ends that begins at `at`: after its }."""
    depth = 1
    while depth:
        if code[at] in "\"'":
            quote = code[at]
            at += 1
            while code[at] != quote:
                at += 2 if code[at] == "\\" else 1
        elif code[at] == "`":
            at += 1
            while code[at] != "`":
                if code.startswith("${", at):
                    at = _expression(code, at + 2)
                else:
                    at += 2 if code[at] == "\\" else 1
        depth += {"{": 1, "}": -1}.get(code[at], 0)
        at += 1
    return at


STRING = r'"(?:[^"\\]|\\.)*"'


def in_script(code: str) -> list[str]:
    keys = [_template(code, found.end()) for found in re.finditer(r"(?<![\w.$])t`", code)]
    keys += [json.loads(found[1]) for found in re.finditer(rf"(?<![\w.$])t\(({STRING})", code)]
    for found in re.finditer(rf"(?<![\w.$])plural\((?!{STRING})", code):
        both = re.compile(rf"[^;]*?, ({STRING}), ({STRING})").match(code, found.end())
        assert both, code[found.start() :][:80]
        keys += [json.loads(both[1]), json.loads(both[2])]
    return keys


class _Page(HTMLParser):
    """The same as translatePage() in words.js does with it."""

    def __init__(self) -> None:
        super().__init__()
        self.keys: list[str] = []
        self.open: list[list[str | None]] = [[]]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.keys += [
            value
            for name, value in attrs
            if name in ("title", "placeholder", "aria-label") and value
        ]
        self.open[-1].append(None)
        if tag not in VOID:
            self.open.append([])

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.open[-1].append(None)

    def handle_data(self, data: str) -> None:
        self.open[-1].append(re.sub(r"\s+", " ", data))

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            return
        inside = self.open.pop()
        texts = [part.strip() for part in inside if part and part.strip()]
        if tag in ("script", "style") or not texts:
            return
        if len(texts) == 1:
            self.keys.append(texts[0])
            return
        key, count = "", 0
        for part in inside:
            key += f"{{{count}}}" if part is None else part
            count += part is None
        self.keys.append(key.strip())


def in_page(html: str) -> list[str]:
    page = _Page()
    page.feed(html)
    return [
        key for key in page.keys if key not in ("Flow", "") and not re.fullmatch(r"[{}\w]+}", key)
    ]


def _said(node: ast.expr) -> list[str]:
    """The texts that an expression may be, with {0} where something is put in."""
    if isinstance(node, ast.IfExp):
        return _said(node.body) + _said(node.orelse)
    if isinstance(node, ast.BoolOp):
        return [text for one in node.values for text in _said(one)]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        text, count = "", 0
        for part in node.values:
            text += str(part.value) if isinstance(part, ast.Constant) else f"{{{count}}}"
            count += not isinstance(part, ast.Constant)
        return [text]
    return []


def _name(node: ast.expr) -> str:
    """Of what something is assigned to: name, self.name or it["name"]."""
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return str(node.slice.value)
    return getattr(node, "attr", getattr(node, "id", ""))


def in_server(path: Path) -> list[str]:
    keys: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
            name = getattr(node.exc.func, "id", getattr(node.exc.func, "attr", ""))
            if name not in NOT_SAID:
                keys += [text for one in node.exc.args for text in _said(one)]
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "say":
            keys += [text for text in _said(node.args[0]) if not re.fullmatch(r"[{}\d ]*", text)]
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "say":
            keys += [text for text in _said(node.args[0]) if not re.fullmatch(r"[{}\d ]*", text)]
        elif isinstance(node, ast.keyword) and node.arg in SHOWN:
            keys += _said(node.value)
        elif isinstance(node, ast.Assign):
            names = {_name(one) for one in node.targets}
            keys += _said(node.value) if names & SHOWN else []
        elif isinstance(node, ast.Dict):
            for name, value in zip(node.keys, node.values, strict=True):
                if isinstance(name, ast.Constant) and name.value in SHOWN:
                    keys += _said(value)
    keys = [re.sub(r"^#+ *", "", key) for key in keys if not key.startswith(FOR_MODELS)]
    return [key for key in keys if re.search(r"[A-Za-z]{2}.*[ .]", key)]


def _help() -> str:
    """What Telegram says to somebody new, which is a text of several lines."""
    code = ast.parse((FLOW / "server" / "telegram.py").read_text(encoding="utf-8"))
    [text] = [
        node.value.value for node in code.body
        if isinstance(node, ast.Assign) and _name(node.targets[0]) == "HELP"
        and isinstance(node.value, ast.Constant)
    ]  # fmt: skip
    return str(text)


def _on_pages(folder: Path, leave_out: tuple[str, ...]) -> list[str]:
    found: dict[str, None] = {}
    for path in sorted(folder.glob("*.js")):
        if path.name not in leave_out:
            found |= dict.fromkeys(in_script(path.read_text(encoding="utf-8")))
    for path in sorted(folder.glob("*.html")):
        found |= dict.fromkeys(in_page(path.read_text(encoding="utf-8")))
    return list(found)


def texts() -> dict[str, list[str]]:
    server = dict.fromkeys([*SAID, "It ended with an error:\n{0}", _help()])
    for path in sorted(FLOW.rglob("*.py")):
        if path.relative_to(FLOW).as_posix() not in NOT_SHOWN:
            server |= dict.fromkeys(in_server(path))
    return {
        "page": _on_pages(STATIC, ("words.js", "icons.js", "sw.js", "theme.js")),
        "server": list(server),
        "extension": _on_pages(EXTENSION, ("words.js", "languages.js")),
    }


def translations(code: str) -> dict[str, dict[str, str]]:
    words = json.loads((LANGUAGES / f"{code}.json").read_text(encoding="utf-8"))
    script = (EXTENSION / "languages.js").read_text(encoding="utf-8")
    extension = json.loads(script.partition("export default ")[2]).get(code, {})
    return {**words, "extension": {EXAMPLE: EXAMPLE, **extension}}


def problems(code: str) -> list[str]:
    """What is wrong with a language."""
    words = translations(code)
    found = []
    for part, wanted in texts().items():
        found += [f"missing in {part}: {key}" for key in wanted if not words[part].get(key)]
        found += [f"left over in {part}: {key}" for key in words[part].keys() - set(wanted)]
        for key, text in words[part].items():
            if set(re.findall(r"\{\d\}", key)) != set(re.findall(r"\{\d\}", text)):
                # "one file" may become "{0} file" and the other way round.
                if set(re.findall(r"\{[1-9]\}", key)) != set(re.findall(r"\{[1-9]\}", text)):
                    found.append(f"something else is put in: {key} | {text}")
    return found


if __name__ == "__main__":
    if "--all" in sys.argv:
        print(json.dumps(texts(), ensure_ascii=False, indent=1))
    else:
        for path in sorted(LANGUAGES.glob("*.json")):
            found = problems(path.stem)
            print(f"{path.stem}: {len(found)} problems", *found, sep="\n  ")
