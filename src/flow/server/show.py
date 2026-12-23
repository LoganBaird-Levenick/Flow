"""Show it once: the user does something in the live window, and Flow makes a routine of it.

The steps come from sandbox/recorder.py. Here they become a script, and a text for the agent that
steps in when the script does not work any more. No model is needed for this.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import re
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .personal import body_of
from .problems import Problem
from .safety import wanted
from .sandbox import SandboxError
from .watch import KINDS, logins_of, read_part

if TYPE_CHECKING:
    from .app import Server

FORGOTTEN_S = 600  # without anybody looking, the user has gone away
FINDERS = {
    "get_by_role", "get_by_text", "get_by_label", "get_by_placeholder", "get_by_alt_text",
    "get_by_title", "get_by_test_id", "locator", "frame_locator", "filter", "nth",
}  # fmt: skip
PARTS = {"first", "last", "content_frame"}
SIGN_IN = re.compile(
    r"^(sign|log)[ -]?(in|on)\b|^(anmelden|einloggen|login|connexion|se connecter|iniciar sesi[oó]n"
    r"|acceder|entrar|accedi|inloggen|logga in|logg inn|log ind|zaloguj)",
    re.IGNORECASE,
)
HEAD = """\
# Flow has written this from what you did in the browser. If a step does not work any more, the
# agent does the task and repairs this."""
TASK = """\
{title}

The user has shown how this is done, step by step:
{steps}
{end}
Pages change: what counts is what the user wanted to get done, not how it was done that day."""


# -- from steps to a script --------------------------------------------------------------------


def finder(code: str) -> str:
    """Code that finds an element, if it is no more than that. Names in it come from web pages."""

    def fine(node: ast.AST) -> bool:
        match node:
            case ast.Name("page"):
                return True
            case ast.Attribute(inner, name):
                return name in PARTS and fine(inner)
            case ast.Call(ast.Attribute(inner, name), values, keys):
                parts = [*values, *(key.value for key in keys if key.arg)]
                return name in FINDERS and fine(inner) and all(
                    isinstance(part, ast.Constant) or fine(part) for part in parts
                )  # fmt: skip
        return False

    try:
        tree = ast.parse(f"page.{code}", mode="eval")
    except (SyntaxError, ValueError):
        tree = None
    if tree is None or not fine(tree.body):
        raise Problem("Flow does not know how to find something that you clicked again.")
    return ast.unparse(tree).removeprefix("page.")


def place(step: dict[str, Any]) -> str:
    """Where the element of a step is: a tab, and perhaps a frame in it."""
    name = tab(step["page"])
    if frame := step.get("frame"):
        if frame["own"]:
            return f"{name}.{finder(frame['own'])}.content_frame"
        name += '.frame_locator("iframe")' * (min(frame["depth"], 5) - 1)
        url = urlsplit(frame["url"])
        path = url.path if len(url.path) > 1 else url.netloc
        css = f"name={_quoted(frame['name'])}" if frame["name"] else f"src*={_quoted(path)}"
        name += f".frame_locator({f'iframe[{css}]'!r})"
    return name


def _quoted(text: str) -> str:
    return '"' + re.sub(r'["\\\n]', lambda m: f"\\{m[0]}" if m[0] != "\n" else "\\a ", text) + '"'


def tab(number: int) -> str:
    return "page" if number == 1 else f"page{number}"


def action(step: dict[str, Any]) -> str:
    match step["kind"]:
        case "click":
            return "click()"
        case "double":
            return "dblclick()"
        case "fill":
            return f"fill({step['value']!r})"
        case "enter":
            return "press('Enter')"
        case "tick":
            return "check()"
        case "untick":
            return "uncheck()"
        case "choose":
            values = step["values"]
            return f"select_option(label={(values[0] if len(values) == 1 else values)!r})"
        case "file":
            return f"set_input_files({step['values']!r})"
    raise Problem(f"Flow does not know how to repeat this: {step['kind']}")


def code_of(step: dict[str, Any], known: set[int]) -> list[str]:
    """The lines for one step. `known` are the tabs that the script has so far."""
    name, number = tab(step["page"]), step["page"]
    if step["kind"] == "open":
        if number in known:
            return [f"{name}.goto({step['url']!r})" if number > 1 else f"goto({step['url']!r})"]
        known.add(number)
        return [f"{name} = context.new_page()", f"{name}.goto({step['url']!r})"]
    if step["kind"] == "back":
        return [f"{name}.go_back()"]
    if step["kind"] == "secret":
        what = "a card number" if step.get("card") else "a password or a code"
        return [f"raise ValueError({f'Here {what} is needed, which Flow has not kept.'!r})"]
    if own := step.get("detail"):
        profile, detail = own
        return [f"fill_details({profile!r}, {detail}={place(step)}.{finder(step['locator'])})"]
    lines = [f"{place(step)}.{finder(step['locator'])}.{action(step)}"]
    if step.get("download"):
        lines.append("files.append({'file': downloaded()})")
    elif opened := step.get("opens"):
        known.add(opened)
        lines = ["with context.expect_page() as opened:", f"    {lines[0]}",
                 f"{tab(opened)} = opened.value"]  # fmt: skip
    if step.get("accepts"):
        lines.insert(0, "accept_dialogs()")
    return lines


def script_of(steps: list[dict[str, Any]], end: str = "") -> str:
    """A script that does the same. `end` reports what the user wants to know."""
    known, lines = {1}, [HEAD]
    files = any(step.get("download") for step in steps)
    if files:
        lines.append("files = []")
    for step in steps:
        lines += code_of(step, known)
    last = steps[-1].get("opens") or steps[-1]["page"] if steps else 1
    if end:
        if last > 1:
            lines.append(f"switch_tab(context.pages.index({tab(last)}))")
        lines += ["wait(1)  # until the page is up to date", end]
    elif files:
        lines.append("report(files)")
    else:
        lines += ["wait(1)", f"report(f'Done: {{{tab(last)}.title()}}')"]
    script = "\n".join(lines)
    compile(script, "script", "exec")
    return script


# -- in words ----------------------------------------------------------------------------------


def words(step: dict[str, Any]) -> str:
    """A step as the user sees it, and as the agent reads it."""
    label = f"“{step['label']}”" if step.get("label") else "a part of the page"
    match step["kind"]:
        case "open":
            return f"Open {step['url']}"
        case "back":
            return "Go back"
        case "fill" if step.get("detail"):
            return f"Fill in your {step['detail'][1].replace('_', ' ')}"
        case "fill":
            value = " ".join(step["value"].split())
            shown = value if len(value) < 120 else value[:119] + "…"
            return f"Type “{shown}” into {label}" if value else f"Clear {label}"
        case "secret":
            return f"Type {'the card number' if step.get('card') else 'the password'} (not kept)"
        case "enter":
            return f"Press Enter in {label}"
        case "tick":
            return f"Tick {label}"
        case "untick":
            return f"Untick {label}"
        case "choose":
            return f"Choose {', '.join(f'“{value}”' for value in step['values'])} in {label}"
        case "file":
            return f"Attach {', '.join(step['values'])} to {label}"
        case "double":
            return f"Double-click {label}"
    more = f", which saves {step['download']}" if step.get("download") else ""
    return f"Click {label}{more}"


# -- signing in --------------------------------------------------------------------------------


def without_sign_ins(steps: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Take out what the user did to sign in, and say on which sites.

    The browser stays signed in, so these steps are not there the next time. When it has been
    signed out, Flow signs in with the login that is saved for the site.
    """
    gone: set[int] = set()
    sites: list[str] = []
    typing = ("fill", "tick", "untick", "secret")
    for at, step in enumerate(steps):
        if step["kind"] != "secret" or step.get("card"):
            continue
        host = (urlsplit(step["url"]).hostname or "").removeprefix("www.")
        if host not in sites:
            sites.append(host)
        gone.add(at)
        for after in range(at + 1, len(steps)):  # up to the button that sends it
            other = steps[after]
            if other["page"] != step["page"] or other["load"] != step["load"]:
                break
            if other["kind"] not in (*typing, "click", "enter"):
                break
            gone.add(after)
            if other["kind"] in ("click", "enter"):
                break
        before = at - 1
        named = False
        while before >= 0 and steps[before]["page"] == step["page"]:
            other = steps[before]
            name = other["kind"] == "fill" and other.get("login")
            same = other["load"] == step["load"]
            sends = other["kind"] in ("click", "enter") and not named and (
                same or (before > 0 and steps[before - 1].get("login"))
            )  # fmt: skip  # sites that ask for the name first, and then for the password
            leads = other["kind"] == "click" and SIGN_IN.search(other.get("label", ""))
            if not (name or sends or leads or (same and other["kind"] in typing)):
                break
            named = named or bool(name)
            gone.add(before)
            before -= 1
            if leads:
                break
    return [step for at, step in enumerate(steps) if at not in gone], sites


# -- for the interface -------------------------------------------------------------------------


class Show:
    def __init__(self, server: Server) -> None:
        self.server = server
        self.looked: dict[str, float] = {}  # browser -> when somebody asked how it is going
        self._watching: dict[str, asyncio.Task[None]] = {}

    def routes(self) -> list[Route]:
        path = "/api/browsers/{id}/record"
        return [
            Route(path, self.begin, methods=["POST"]),
            Route(path, self.look, methods=["GET"]),
            Route(path, self.stop, methods=["DELETE"]),
            Route(f"{path}/routine", self.finish, methods=["POST"]),
        ]

    async def _ask(self, method: str, browser: str) -> list[dict[str, Any]] | None:
        path = f"/browsers/{quote(browser, safe='')}/record"
        return (await self.server.sandbox.request(method, path)).json()["steps"]

    async def begin(self, request: Request) -> JSONResponse:
        browser = request.path_params["id"]
        if browser not in self.looked:
            self.server.fleet.hold(browser)
        try:
            steps = await self._ask("POST", browser)
        except BaseException:
            self._forget(browser)
            raise
        self.looked[browser] = time.monotonic()
        if browser not in self._watching:
            self._watching[browser] = asyncio.create_task(self._watch(browser))
        return JSONResponse({"steps": self._public(steps or [])})

    def _forget(self, browser: str) -> None:
        self.looked.pop(browser, None)
        self.server.fleet.let_go(browser)
        if task := self._watching.pop(browser, None):
            task.cancel()

    async def _watch(self, browser: str) -> None:
        """Do not keep the tasks waiting for a user who has gone away."""
        left = FORGOTTEN_S
        while left > 0:
            await asyncio.sleep(left)
            left = self.looked[browser] + FORGOTTEN_S - time.monotonic()
        self._watching.pop(browser, None)
        with contextlib.suppress(SandboxError):
            await self._ask("DELETE", browser)
        self._forget(browser)

    def _public(self, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept, _ = without_sign_ins(steps)
        ids = {step["id"] for step in kept}
        return [{"id": step["id"], "kind": step["kind"], "words": words(step),
                 "signs_in": step["id"] not in ids} for step in steps]  # fmt: skip

    async def look(self, request: Request) -> JSONResponse:
        browser = request.path_params["id"]
        steps = await self._ask("GET", browser) if browser in self.looked else None
        if steps is None:
            self._forget(browser)
            return JSONResponse({"steps": None})
        self.looked[browser] = time.monotonic()
        _, sites = without_sign_ins(steps)
        saved = [site for site in sites if self.server.vault.find(site)]
        return JSONResponse({
            "steps": self._public(steps), "sites": sites,
            "unsaved": [site for site in sites if site not in saved],
        })  # fmt: skip

    async def stop(self, request: Request) -> JSONResponse:
        browser = request.path_params["id"]
        try:
            await self._ask("DELETE", browser)
        finally:
            self._forget(browser)
        return JSONResponse({})

    async def finish(self, request: Request) -> JSONResponse:
        """Make a routine of it: {title, drop: ids of steps, clues, alert, schedule, …}."""
        browser, body = request.path_params["id"], await body_of(request)
        steps = await self._ask("GET", browser)
        if steps is None:
            raise Problem("Flow is not watching any more. Please show it again.")
        drop = body.get("drop") if isinstance(body.get("drop"), list) else []
        kept, sites = without_sign_ins([step for step in steps if step["id"] not in drop])
        if not kept:
            raise Problem("Show Flow at least one step.")
        title = " ".join(str(body.get("title") or "").split())[:120]
        if not title:
            raise Problem("Give it a name.")
        clues, end, last = body.get("clues"), "", "Then say that it is done, and what came of it."
        if isinstance(clues, dict) and clues.get("kind") in KINDS:
            end = read_part(clues, body.get("alert"))
            near = str(clues.get("label") or "").splitlines()
            last = f"Then tell what is in this {KINDS[clues['kind']]} on the page"
            last += f", near “{near[0][:80]}”." if near else "."
            if sample := " ".join(str(clues.get("sample") or "").split())[:80]:
                last += f" That day it said: “{sample}”."
        # What the user has typed about themselves comes from their details, not from the script.
        allowed = []
        for step in kept:
            if step["kind"] == "fill" and (own := self.server.details.recognize(step["value"])):
                step["detail"] = own
                url = (step.get("frame") or {}).get("url") or step["url"]
                host = (urlsplit(url).hostname or "").removeprefix("www.")
                allowed += wanted({"label": host, "profile": own[0], "fields": [["", own[1]]]})
        script = script_of(kept, end)
        told = "\n".join(f"{n}. {words(step)}" for n, step in enumerate(kept, 1))
        routines = self.server.routines
        routine = routines.store.edit({
            "title": title, "task": TASK.format(title=title, steps=told, end=last),
            **logins_of(self.server.fleet, browser), "browsers": 1, "approve": "important",
            **{k: v for k, v in body.items() if k in ("schedule", "zone", "notify")},
        })  # fmt: skip
        routines.store.edit({"script": script}, routine.id)
        routine.sign_in = [site for site in sites if self.server.vault.find(site)]
        routine.allowed = list(dict.fromkeys([*routine.allowed, *allowed]))
        routines.store.save(routine)
        with contextlib.suppress(SandboxError):
            await self._ask("DELETE", browser)
        self._forget(browser)
        if body.get("run", True):
            routines.run(routine)
        return JSONResponse(routines.public([routine])[0], 201)
