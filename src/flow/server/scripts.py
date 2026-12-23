"""Scripts that do a task without a model: how they are tried, and how they run.

The agent writes one after it has done something once. A routine runs it again and again, and a
table runs it for each of its rows. See routines.py and rows.py.
"""

from __future__ import annotations

import ast
import contextlib
import json
import re
import symtable
from typing import TYPE_CHECKING, Any, Protocol

from .sandbox import CellResult, SandboxError
from .sessions import Session
from .steps import Steps

if TYPE_CHECKING:
    from .app import Server

MAX_ATTEMPTS = 3  # at writing a script, before the agent just does the work each time
SCRIPT_TIME_S = 600
# The user's own browser may be the one that is used. It should look the same afterwards.
OPEN_TAB = 'before_ = list(context.pages)\ngoto("about:blank", new_tab=True)'
CLOSE_TABS = "for tab_ in list(context.pages):\n    if tab_ not in before_: tab_.close()"


class Learner(Protocol):
    """What keeps the scripts that an agent writes, and what the user has agreed to for them."""

    async def save_script(self, session: Session, script: str) -> tuple[bool, str]: ...
    def save_row(self, session: Session, values: Any, note: str) -> tuple[bool, str]: ...
    def note_allowed(self, session: Session, what: str) -> None: ...
    def note_sign_in(self, session: Session, site: str) -> None: ...


class Scripts:
    def __init__(self, server: Server) -> None:
        self.server = server

    async def run(
        self, session: Session, script: str, given: Any = None, last: Any = None,
        show: bool = True,
    ) -> CellResult:  # fmt: skip
        """Run one for real. Clicks that matter are decided on as in every task."""
        with contextlib.suppress(SandboxError):  # as in a REPL that has just been started
            await self.server.sandbox.remove_kernel(session.id)
        steps: Steps = self.server.steps(session)
        await steps.execute(prepare(given, last), observe=False)
        for _ in range(4):
            id = f"script_{len(session.events)}"
            if show:
                session.emit("code", id=id, code=script, by="routine")
            result = await steps.execute(
                script, timeout=SCRIPT_TIME_S, observe=False, guard="words",
                step=id if show else "",
            )  # fmt: skip
            if show:
                steps.show_result(id, result)
            await steps.settle_held(result, look=False)
            await steps.walls.face(result)
            if result.again and not result.blocked:
                continue  # from the start, as nothing that it has found so far can be trusted
            # If it was not allowed to open a page, it has stopped there. Now it may be.
            visits = [item["url"] for item in result.held if item["kind"] == "visit"]
            open_now = any(map(steps.may_open, visits))
            if result.status == "ok" or not (open_now or steps.may_fill(result.held)):
                break
        if result.again and not result.blocked:
            result.blocked = "A site wants fewer visits than this script makes."
        return result

    async def close_tabs(self, session: Session) -> None:
        with contextlib.suppress(SandboxError):
            await self.server.steps(session).execute(CLOSE_TABS, observe=False)

    async def try_out(
        self, session: Session, script: str, given: Any = None, last: Any = None,
        timeout: float = SCRIPT_TIME_S,
    ) -> CellResult:  # fmt: skip
        """See whether one works. A trial does not buy, send or delete anything."""
        sandbox, name = self.server.sandbox, f"{session.id}-trial"
        where = {"browser": session.browser, "observe": False}
        try:
            await sandbox.execute(name, prepare(given, last), **where)
            steps = self.server.steps(session)
            for _ in range(2):
                result = await sandbox.execute(
                    name, script, timeout=timeout, guard=steps.rules("words"),
                    details=steps.details.for_cell(session, steps.safety, script), **where,
                )  # fmt: skip
                await steps.walls.face(result)
                if not result.again or result.blocked:
                    break
            for item in result.held:
                if item["id"] and item["kind"] != "details":
                    await sandbox.decide(session.browser, item["id"], False)
            await sandbox.execute(name, CLOSE_TABS, **where)
            return result
        finally:
            with contextlib.suppress(SandboxError):
                await sandbox.remove_kernel(name)


def prepare(given: Any, last: Any) -> str:
    """What runs before a script: an empty tab, what it was started with, the last result."""
    data = json.dumps([given, last])
    return f"import json as json_\ngiven, last = json_.loads({data!r})\n{OPEN_TAB}"


def uses_ids(script: str) -> bool:
    pattern = r"(?<![\w.])(click|fill|select|hover|upload|el)\(\s*\[?\d+"
    details = r"fill_details\([^()]*=\s*\[?\d+"
    return re.search(pattern, script) is not None or re.search(details, script) is not None


def trouble_in(script: str, result: CellResult | None, before: Any = None) -> str:
    """Why a script or its result cannot be trusted, or nothing."""
    if uses_ids(script):
        return "It uses element ids, which are different every time. Use locators."
    if sets_given(script):
        return "It sets given itself, so it would do the same every time. Leave out that line."
    if result is None:
        return ""
    if result.held and result.status == "ok":
        return ""  # it got to a click that a trial does not make
    return problem(script, result, before)


def _read(script: str) -> ast.Module:
    try:
        return ast.parse(script)
    except (SyntaxError, ValueError, RecursionError):
        return ast.Module([], [])  # what is wrong with it shows when it runs


def _names(node: ast.AST) -> set[str]:
    return {one.id for one in ast.walk(node) if isinstance(one, ast.Name)}


def sets_given(script: str) -> bool:
    """Whether it replaces what Flow hands over with something fixed.

    Models write `given = {"package": "x"}` for a trial. Each row would get the result of that one.
    """
    for node in _read(script).body:
        if isinstance(node, ast.Assign) and "given" in {getattr(t, "id", "") for t in node.targets}:
            with contextlib.suppress(ValueError):
                ast.literal_eval(node.value)
                return True
    return False


def looks_at_given(script: str) -> bool:
    """Whether it uses what Flow hands over. A parameter of the same name is something else."""

    def seen(table: symtable.SymbolTable) -> bool:
        if "given" in table.get_identifiers():
            symbol = table.lookup("given")
            if symbol.is_referenced() and (table.get_type() == "module" or symbol.is_global()):
                return True
        return any(seen(inner) for inner in table.get_children())

    try:
        return seen(symtable.symtable(script, "script", "exec"))
    except (SyntaxError, ValueError, RecursionError):
        return True  # such as `await` outside of a function, which Flow allows


def never_called(script: str) -> str:
    """The call that is missing in a script that only says what to do. Small models write that."""
    tree = _read(script)
    used = _names(tree)
    for node in reversed(tree.body):
        if isinstance(node, ast.FunctionDef) and node.name not in used:
            return f"{node.name}({'given' if node.args.args else ''})"
    return ""


def problem(script: str, result: CellResult, before: Any) -> str:
    """Why the result of a script cannot be trusted, or nothing."""
    if result.blocked:
        return f"{result.blocked} That is not the fault of the script."
    if result.status != "ok":
        return f"It ended with an error:\n{result.output[-3000:].strip() or result.status}"
    if not result.reports:
        if call := never_called(script):
            return f"It only defines a function, and nothing calls it. Add a last line: {call}"
        return "It did not call report(value)."
    value = result.reports[-1]["value"]
    if value in (None, "", [], {}) and before not in (None, "", [], {}):
        return "It found nothing, although there was something the last time."
    return ""
