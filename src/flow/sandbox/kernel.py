"""The persistent Python REPL that the agent works in.

One process per session. The parent (`kernels.py`) sends cells as JSON lines on one pipe and
reads events as JSON lines from another. Stdout and stderr share a third, ordinary pipe, so
output of subprocesses is captured as well.
"""

from __future__ import annotations

import ast
import builtins
import importlib
import importlib.abc
import importlib.util
import inspect
import json
import linecache
import os
import re
import signal
import site
import subprocess
import sys
import threading
import traceback
from collections.abc import Callable
from types import CodeType
from typing import Any

from . import lockdown
from .bridge import Bridge, Proxy
from .courtesy import Courtesy
from .tools import BrowserSession, Text, ToolError, build_namespace, encode_image

MAX_IMAGES_PER_CELL = 6
PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))


class AwaitTolerant(ast.NodeTransformer):
    """Make `await` optional.

    Models know Playwright from both its sync and its async API and mix them freely. The
    objects in this REPL are synchronous, so awaiting one is turned into a no-op; real
    awaitables still work, at the top level and inside `async def`.
    """

    def __init__(self) -> None:
        self.in_async = False

    def _call(self, name: str, node: ast.expr) -> ast.Call:
        call = ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=[node], keywords=[])
        return ast.copy_location(call, node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        outer, self.in_async = self.in_async, True
        self.generic_visit(node)
        self.in_async = outer
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        outer, self.in_async = self.in_async, False
        self.generic_visit(node)
        self.in_async = outer
        return node

    def visit_Await(self, node: ast.Await) -> ast.AST:
        self.generic_visit(node)
        if self.in_async:
            node.value = self._call("__flow_awaitable", node.value)
            return node
        return self._call("__flow_await", node.value)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> ast.AST:
        self.generic_visit(node)
        if self.in_async:
            for item in node.items:
                item.context_expr = self._call("__flow_async_cm", item.context_expr)
            return node
        for item in node.items:
            item.context_expr = self._call("__flow_cm", item.context_expr)
        return ast.copy_location(ast.With(items=node.items, body=node.body), node)


OWN_BROWSER = re.compile(r"sync_playwright|\.launch\(|playwright\W+install|webdriver")
OWN_BROWSER_HINT = (
    "Note: Chrome is already open and connected. Do not start another browser. Use goto(url), "
    "click(id), fill(id, text), read() and the other functions, or the Playwright object `page`."
)


class Kernel:
    def __init__(self, request_fd: int, event_fd: int, cdp_url: str) -> None:
        self.requests = os.fdopen(request_fd, encoding="utf-8")
        self.events = os.fdopen(event_fd, "w", buffering=1, encoding="utf-8")
        self.events_lock = threading.Lock()
        self.bridge = Bridge()
        self.session = BrowserSession(self.bridge, cdp_url)
        self.session.emit = self.send
        self.courtesy = Courtesy(self.send)
        self.busy = False
        self.cell = 0
        self.limit = 12_000
        self.images = 0
        self.namespace: dict[str, Any] = {
            "__name__": "__main__",
            "__builtins__": builtins,
            **build_namespace(self.session, self._emit_image, lambda: self.limit, self.send),
            "__flow_await": self._await,
            "__flow_awaitable": self._awaitable,
            "__flow_cm": self._context_manager,
            "__flow_async_cm": self._async_context_manager,
            "__flow_shell": self._shell,
        }
        self.initial = dict(self.namespace)

    # -- talking to the parent ------------------------------------------------------------

    def send(self, **event: Any) -> None:
        with self.events_lock:
            self.events.write(json.dumps(event) + "\n")

    def _emit_image(self, data: bytes, mime: str) -> None:
        self.images += 1
        if self.images > MAX_IMAGES_PER_CELL:
            raise ToolError(f"At most {MAX_IMAGES_PER_CELL} images can be shown per cell.")
        self.send(type="image", mime=mime, data=encode_image(data))

    # -- helpers that rewritten code calls ------------------------------------------------

    def _await(self, value: Any) -> Any:
        return self.bridge.call(lambda: value) if inspect.isawaitable(value) else value

    async def _awaitable(self, value: Any) -> Any:
        return await value if inspect.isawaitable(value) else value

    def _context_manager(self, value: Any) -> Any:
        return value if isinstance(value, Proxy) else _SyncContext(self.bridge, value)

    def _async_context_manager(self, value: Any) -> Any:
        return _AsyncContext(value) if isinstance(value, Proxy) else value

    def _shell(self, command: str) -> None:
        sys.stdout.flush()
        done = subprocess.run(command, shell=True, stdin=subprocess.DEVNULL)  # noqa: S602
        if done.returncode:
            print(f"(exit status {done.returncode})")
        site.addsitedir(site.getusersitepackages())  # in case that was `pip install`

    # -- running cells --------------------------------------------------------------------

    def compile(self, source: str, name: str) -> tuple[CodeType | None, CodeType | None]:
        try:
            tree = ast.parse(source, name)
        except SyntaxError:
            # Notebook habits: `!ls` and `%pip install x`.
            shell = re.sub(
                r"^([ \t]*)[!%][ \t]*(?:sh[ \t]+)?(.+)$",
                lambda m: f"{m[1]}__flow_shell({m[2]!r})",
                source,
                flags=re.MULTILINE,
            )
            if shell == source:
                raise
            try:
                tree = ast.parse(shell, name)
            except SyntaxError:
                tree = ast.parse(source, name)  # report the error against the original
        tree = ast.fix_missing_locations(AwaitTolerant().visit(tree))
        last = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last = compile(ast.Expression(tree.body.pop().value), name, "eval")
        body = compile(tree, name, "exec") if tree.body else None
        return body, last

    def run_cell(self, source: str) -> str:
        """Run one cell and return its status. Everything printed goes to stdout."""
        self.cell += 1
        name = f"<cell {self.cell}>"
        linecache.cache[name] = (len(source), None, source.splitlines(keepends=True), name)
        importlib.invalidate_caches()
        try:
            body, last = self.compile(source, name)
            if body is not None:
                exec(body, self.namespace)  # noqa: S102 - this is a REPL
            if last is not None:
                value = eval(last, self.namespace)  # noqa: S307
                if value is not None:
                    self.namespace["_"] = value
                    self.echo(value)
            return "ok"
        except KeyboardInterrupt:
            print("\nInterrupted.")
            return "interrupted"
        except SystemExit:
            print("exit() was ignored: this REPL stays alive between cells.")
            return "ok"
        except BaseException as error:
            self.print_error(error, name)
            return "error"

    def echo(self, value: Any) -> None:
        if hasattr(type(value), "savefig"):  # a matplotlib figure as the last expression
            self.namespace["display"](value)
        elif isinstance(value, Text):
            print(value)
        elif hasattr(value, "to_string") and type(value).__name__ in ("DataFrame", "Series"):
            print(value.to_string(max_rows=60))
        else:
            print(repr(value))

    def print_error(self, error: BaseException, name: str) -> None:
        if isinstance(error, SyntaxError) and error.filename == name:
            print("".join(traceback.format_exception_only(error)).rstrip())
            return
        frames = traceback.extract_tb(error.__traceback__)
        mine = [f for f in frames if f.filename.startswith("<cell ")]
        # Add the innermost library frame, unless the error comes from Flow or Playwright.
        inner = frames[-1] if frames else None
        if (
            inner is not None
            and inner not in mine
            and not inner.filename.startswith(PACKAGE_DIR)
            and "patchright" not in inner.filename
        ):
            mine.append(inner)
        text = str(error)
        if type(error).__module__.startswith("patchright"):
            text = "\n".join(line for line in text.splitlines() if line.strip()).strip()
            text = text[:1500]
        kind = "Error" if isinstance(error, ToolError) else type(error).__name__
        if mine and not isinstance(error, ToolError):
            print("Traceback (most recent call last):")
            print("".join(traceback.format_list(mine)), end="")
        elif mine:
            print(f"Line {mine[-1].lineno}: {(mine[-1].line or '').strip()}")
        print(f"{kind}: {text}" if text else kind)
        if mine:
            self.help_with(error, mine[-1].line or "")

    def help_with(self, error: BaseException, line: str) -> None:
        """What small models do again and again, as the error alone does not tell them why."""
        if isinstance(error, ImportError):  # from playwright.sync_api import goto
            wanted = re.findall(r"\w+", line.partition("import ")[2])
            if ready := [name for name in wanted if name in self.initial]:
                print(f"({', '.join(ready)}: there already. Leave out the import.)")
        elif isinstance(error, TypeError) and "not callable" in str(error):  # links = links()
            for name in dict.fromkeys(re.findall(r"\b(\w+)\(", line)):
                if name in self.initial and not callable(self.namespace.get(name)):
                    self.namespace[name] = self.initial[name]
                    print(f"(You had put something else into {name}. It is the function again.)")

    def describe_browser(self) -> str | None:
        """What the page looks like after the cell, if the cell used the browser."""
        if not self.session.touched:
            return None
        try:
            self.bridge.call(self.session.end_cell)
            self.bridge.call(self.session.settle)
            state = self.bridge.call(self.session.observe, False, self.limit)
        except KeyboardInterrupt:
            return None
        except Exception as error:
            state = f"(could not read the page: {error})"
        notes, self.session.notes = self.session.notes, []
        return "".join(f"Note: {note}\n" for note in notes) + state

    def variables(self) -> list[str]:
        """Names the agent has defined, so it can be reminded of them."""
        names = [n for n in self.namespace if n not in self.initial and not n.startswith("_")]
        return names[-60:]

    def handle(self, request: dict[str, Any]) -> None:
        self.limit = int(request.get("limit", self.limit))
        self.images = 0
        self.session.cited = int(request.get("cited", self.session.cited))
        self.session.details = request.get("details") or {}
        self.session.engines = request.get("engines") or self.session.engines
        self.session.pauses = request.get("pauses") or {}
        self.courtesy.begin_cell(request.get("pace") or "normal", self.session.pauses)
        status, state = "interrupted", None
        self.busy = True
        try:
            self.bridge.call(self.session.begin_cell)
            status = self.run_cell(request["code"])
            if OWN_BROWSER.search(request["code"]):  # a habit of small models in particular
                print(OWN_BROWSER_HINT)
            if request.get("observe", True) and status != "interrupted":
                state = self.describe_browser()
        except KeyboardInterrupt:
            status = "interrupted"
        finally:
            self.busy = False
            self.session.cell_running = False
        sys.stdout.flush()
        sys.stderr.flush()
        # The marker tells the parent that all output of this cell has gone through the pipe.
        os.write(1, f"\x1e{request['marker']}\x1e".encode())
        self.courtesy.end_cell()
        self.send(type="done", status=status, state=state, variables=self.variables())

    def serve(self) -> None:
        def on_interrupt(*_: Any) -> None:
            if self.busy:
                raise KeyboardInterrupt

        signal.signal(signal.SIGINT, on_interrupt)
        self.send(type="ready")
        for line in self.requests:
            self.handle(json.loads(line))


class _SyncContext:
    """`async with` at the top level of a cell, on something that is not Playwright's."""

    def __init__(self, bridge: Bridge, value: Any) -> None:
        self.call: Callable[..., Any] = bridge.call
        self.value = value

    def __enter__(self) -> Any:
        if hasattr(self.value, "__aenter__"):
            return self.call(self.value.__aenter__)
        return self.value.__enter__()

    def __exit__(self, *exc: Any) -> Any:
        if hasattr(self.value, "__aexit__"):
            return self.call(self.value.__aexit__, *exc)
        return self.value.__exit__(*exc)


class _AsyncContext:
    """`async with page.expect_popup()` inside an `async def`."""

    def __init__(self, value: Proxy) -> None:
        self.value = value

    async def __aenter__(self) -> Any:
        return self.value.__enter__()

    async def __aexit__(self, *exc: Any) -> Any:
        return self.value.__exit__(*exc)


class Playwright(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """`playwright` is called patchright in here. Code that imports it does not need to know."""

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name.partition(".")[0] == "playwright":
            return importlib.util.spec_from_loader(name, self)
        return None

    def create_module(self, spec: Any) -> Any:
        return importlib.import_module(spec.name.replace("playwright", "patchright", 1))

    def exec_module(self, module: Any) -> None:
        """It has run already."""


def main() -> None:
    os.umask(0o002)  # Chrome shares the workspace through a common group
    sys.stdout.reconfigure(line_buffering=True, errors="replace")  # type: ignore[union-attr]
    sys.stderr.reconfigure(line_buffering=True, errors="replace")  # type: ignore[union-attr]
    os.environ.setdefault("MPLBACKEND", "agg")
    if os.environ.get("FLOW_LOCKDOWN", "1") != "0":
        lockdown.apply()
    request_fd, event_fd = int(sys.argv[1]), int(sys.argv[2])
    for fd in (request_fd, event_fd):
        os.set_inheritable(fd, False)  # subprocesses of the agent must not hold our pipes
    sys.argv = [""]
    sys.meta_path.insert(0, Playwright())
    sys.path.append(os.getcwd())  # modules the agent writes, after all installed ones
    kernel = Kernel(request_fd, event_fd, os.environ.get("FLOW_CDP_URL", "http://127.0.0.1:9222"))
    sys.meta_path.insert(0, kernel.courtesy.attend())
    kernel.serve()


if __name__ == "__main__":
    main()
