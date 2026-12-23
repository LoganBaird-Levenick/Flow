"""The sandbox's control API: runs REPL cells and serves workspace files.

It listens on a Unix socket in a directory that only the control plane shares. There is no
TCP port, so neither web pages in Chrome nor code in the REPL can reach it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import socket
import time
from collections.abc import AsyncIterator, Coroutine
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from .chrome import Chrome
from .desktop import (
    MAIN,
    Browser,
    BrowserError,
    Browsers,
    DesktopConfig,
    identity_of,
    responding,
)  # fmt: skip
from .devtools import FAILURES
from .guard import Rules
from .kernels import KernelConfig, KernelPool
from .pages import host_of
from .parts import Picker
from .recorder import Recorder
from .settings import SEARCH_ENGINES, SettingsError, engines, site_of
from .signin import Login
from .viewer import Viewer

log = logging.getLogger("flow.sandbox")

MAX_UPLOAD = 512 * 1024 * 1024
MAX_LISTED = 2_000
TABLE_SIZE = 30 * 1024 * 1024  # of one to work through, row by row
PASSKEYS_S = 60  # they stay in the user's window for as long as it is open, and a little longer
PICKING_S = 180  # for the user to click what they want to watch
# In lists of files, the folder of tasks without logins looks like one inside the other folder.
VISITORS = "without-logins"


class Api:
    def __init__(
        self, pool: KernelPool, workspace: Path, browsers: Browsers | None = None,
        visitors: Path | None = None,
    ) -> None:  # fmt: skip
        self.pool = pool
        self.workspace = workspace.resolve()
        self.visitors = visitors.resolve() if visitors else None
        self.browsers = browsers
        self.running: set[asyncio.Task[None]] = set()
        self.spare_passkeys: list[dict[str, Any]] = []  # that the server has not heard of yet
        self.passkeys_asked = 0.0  # when somebody last wanted to know
        self.picking: dict[str, asyncio.Task[Any] | None] = {}  # browser -> who waits for a click
        self.recorders: dict[str, Recorder] = {}  # browser -> who notes what the user does
        config = getattr(browsers, "config", None)
        self.viewer = Viewer(config.chrome if config else os.environ.get("FLOW_CHROME", "chromium"))

    def app(self) -> Starlette:
        async def failed(_: Request, error: Exception) -> JSONResponse:
            return JSONResponse({"error": str(error)}, 409)

        async def refused(_: Request, error: Exception) -> JSONResponse:
            return JSONResponse({"error": str(error)}, 400)

        return Starlette(
            routes=[
                Route("/health", self.health),
                Route("/browsers", self.create_browser, methods=["POST"]),
                Route("/browsers/{id}", self.remove_browser, methods=["DELETE"]),
                Route("/browsers/{id}/screenshot", self.screenshot),
                Route("/browsers/{id}/walls", self.walls),
                Route("/browsers/{id}/sign_in", self.sign_in, methods=["POST"]),
                Route("/browsers/{id}/code", self.enter_code, methods=["POST"]),
                Route("/browsers/{id}/pick", self.pick, methods=["POST"]),
                Route("/browsers/{id}/pick", self.stop_picking, methods=["DELETE"]),
                Route("/browsers/{id}/record", self.record, methods=["POST"]),
                Route("/browsers/{id}/record", self.recorded, methods=["GET"]),
                Route("/browsers/{id}/record", self.stop_recording, methods=["DELETE"]),
                Route("/passkeys", self.get_passkeys),
                Route("/passkeys", self.put_passkeys, methods=["PUT"]),
                Route("/passkeys", self.delete_passkeys, methods=["DELETE"]),
                Route("/browsers/{id}/held/{held}", self.decide, methods=["POST"]),
                Route("/settings", self.get_settings),
                Route("/settings", self.put_settings, methods=["PUT"]),
                Route("/passes", self.forget_passes, methods=["DELETE"]),
                Route("/cookies", self.get_sites),
                Route("/cookies", self.put_cookies, methods=["PUT"]),
                Route("/cookies/{site}", self.forget_site, methods=["DELETE"]),
                Route("/profile", self.get_profile),
                Route("/kernels/{name}/execute", self.execute, methods=["POST"]),
                Route("/kernels/{name}/interrupt", self.interrupt, methods=["POST"]),
                Route("/kernels/{name}", self.remove, methods=["DELETE"]),
                Route("/files", self.list_files),
                Route("/preview/{path:path}", self.preview),
                Route("/rows", self.rows, methods=["POST"]),
                Route("/pdf", self.pdf, methods=["POST"]),
                Route("/files/{path:path}", self.get_file, methods=["GET"]),
                Route("/files/{path:path}", self.put_file, methods=["PUT"]),
                Route("/files/{path:path}", self.delete_file, methods=["DELETE"]),
            ],
            exception_handlers={BrowserError: failed, SettingsError: refused},
        )

    async def health(self, _: Request) -> JSONResponse:
        browsers = self.browsers
        running = browsers.browsers if browsers else {}
        return JSONResponse(
            {
                "chrome": await running[MAIN].version() if MAIN in running else None,
                "chrome_built": browsers.built if browsers else None,
                "regular": self._regular(),
                "chrome_sandbox": bool(browsers and browsers.sandboxed),
                "browsers": [browser.describe() for browser in running.values()],
                "max_browsers": browsers.maximum if browsers else 1,
                "own_folder": self.visitors is not None,  # for tasks without logins
                "machine": bool(os.environ.get("FLOW_VM")),  # a virtual one of its own
                "firewall": os.environ.get("FLOW_FIREWALL_STATE", "unknown"),
                "repl_network": os.environ.get("FLOW_REPL_NETWORK_STATE", "unknown"),
            }
        )

    def _regular(self) -> dict[str, Any] | None:
        """About regular Chrome: whether it is in use, or on its way."""
        config = getattr(self.browsers, "config", None)
        if config is None or config.regular is None:
            return None
        in_use = self.browsers.program != config.chrome
        return {"in_use": in_use, **config.regular.public()}

    # -- browsers -------------------------------------------------------------------------

    def _browsers(self) -> Browsers:
        if self.browsers is None:
            raise BrowserError("There is only one browser here.")
        return self.browsers

    async def create_browser(self, request: Request) -> JSONResponse:
        body = await request.json()
        browser = await self._browsers().create(
            logins=bool(body.get("logins")),
            **{name: body.get(name) or () for name in ("sites", "login_sites", "use_sites")},
        )
        return JSONResponse(browser.describe(), 201)

    async def remove_browser(self, request: Request) -> Response:
        browser = self._browsers().get(request.path_params["id"])
        await self.pool.remove_all(browser.kernel_config)
        await self._browsers().remove(browser.id)
        return Response(status_code=204)

    async def screenshot(self, request: Request) -> Response:
        browser = self._browsers().get(request.path_params["id"])
        return Response(await browser.screenshot(), media_type="image/jpeg")

    async def walls(self, request: Request) -> JSONResponse:
        """What sites show instead of their pages. Whoever waits for the user asks again."""
        browser = self._browsers().get(request.path_params["id"])
        return JSONResponse({"walls": await self._browsers().look(browser)})

    async def sign_in(self, request: Request) -> JSONResponse:
        """Type a saved password into a page, with none of the agent's code around."""
        browser = self._browsers().get(request.path_params["id"])
        body = await request.json()
        fields = ("site", "username", "password", "url", "code")
        login = Login(
            **{name: str(body.get(name) or "") for name in fields},
            passkeys=list(body.get("passkeys") or []),
        )
        if not browser.free.is_set():
            raise BrowserError("Flow is signing in here already.")
        browser.free.clear()
        try:
            await self.pool.remove_all(browser.kernel_config)
            self.spare_passkeys += await browser.put_passkeys_away()
            return JSONResponse(await browser.sign_in(login))
        finally:
            browser.free.set()

    async def pick(self, request: Request) -> JSONResponse:
        """Wait until the user clicks a part of a page, and say what it is."""
        browser = self._browsers().get(request.path_params["id"])
        self._stop_picking(browser.id)
        self.picking[browser.id] = task = asyncio.current_task()
        picker = Picker(await browser.address())
        try:
            await picker.open()
            async with asyncio.timeout(PICKING_S):
                return JSONResponse(await picker.describe())
        except asyncio.CancelledError:
            return JSONResponse({"stopped": True})
        except (*FAILURES, ValueError) as error:
            raise BrowserError(str(error) or "Nothing was clicked.") from None
        finally:
            if self.picking.get(browser.id) is task:
                del self.picking[browser.id]
            await asyncio.shield(self._put_away(picker))

    @staticmethod
    async def _put_away(picker: Picker) -> None:
        await picker.leave()
        await picker.close()

    def _stop_picking(self, id: str) -> None:
        if task := self.picking.pop(id, None):
            task.cancel()

    async def stop_picking(self, request: Request) -> Response:
        self._stop_picking(request.path_params["id"])
        return Response(status_code=204)

    async def record(self, request: Request) -> JSONResponse:
        """Note what the user does from now on."""
        browser = self._browsers().get(request.path_params["id"])
        await self._stop_recording(browser.id)
        recorder = Recorder(await browser.address())
        try:
            await recorder.open()
        except (*FAILURES, LookupError) as error:
            await recorder.close()
            raise BrowserError(f"Flow cannot follow what you do here: {error}") from None
        self.recorders[browser.id] = recorder
        return JSONResponse({"steps": recorder.steps})

    async def _stop_recording(self, id: str) -> list[dict[str, Any]]:
        recorder = self.recorders.pop(id, None)
        if recorder is None:
            return []
        await recorder.settle()
        await recorder.close()
        return recorder.steps

    async def recorded(self, request: Request) -> JSONResponse:
        recorder = self.recorders.get(request.path_params["id"])
        return JSONResponse({"steps": recorder.steps if recorder else None})

    async def stop_recording(self, request: Request) -> JSONResponse:
        return JSONResponse({"steps": await self._stop_recording(request.path_params["id"])})

    async def enter_code(self, request: Request) -> JSONResponse:
        """Finish signing in with a one-time code. The agent's code is still out."""
        browser = self._browsers().get(request.path_params["id"])
        body = await request.json()
        await self.pool.remove_all(browser.kernel_config)
        return JSONResponse(await browser.enter_code(str(body["site"]), str(body["code"])))

    async def put_passkeys(self, request: Request) -> JSONResponse:
        """The user wants to make or use passkeys in the window that has their logins."""
        browser = self._browsers().get(MAIN)
        self.spare_passkeys += await browser.put_passkeys_away()
        await self.pool.remove_all(browser.kernel_config)
        await browser.use_passkeys((await request.json())["passkeys"])
        self.passkeys_asked = time.monotonic()
        self._in_background(self._forget_passkeys(browser))
        return await self.get_passkeys(request)

    def _in_background(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self.running.add(task)
        task.add_done_callback(self.running.discard)
        return task

    async def _forget_passkeys(self, browser: Browser) -> None:
        """Nobody looks at the window any more, so it does not need them either."""
        keyring = browser.keyring
        while browser.keyring is keyring:
            await asyncio.sleep(5)
            if time.monotonic() - self.passkeys_asked > PASSKEYS_S:
                self.spare_passkeys += await browser.put_passkeys_away()

    async def get_passkeys(self, _: Request) -> JSONResponse:
        self.passkeys_asked = time.monotonic()
        keyring = self._browsers().get(MAIN).keyring
        changed = self.spare_passkeys + (keyring.take_changed() if keyring else [])
        self.spare_passkeys = []
        return JSONResponse({"on": keyring is not None, "changed": changed})

    async def delete_passkeys(self, request: Request) -> JSONResponse:
        self.spare_passkeys += await self._browsers().get(MAIN).put_passkeys_away()
        return await self.get_passkeys(request)

    async def decide(self, request: Request) -> JSONResponse:
        """Let a click happen that was held back, or drop it."""
        browser = self._browsers().get(request.path_params["id"])
        id, allowed = request.path_params["held"], bool((await request.json()).get("allowed"))
        done = False
        if id.startswith("open-"):  # a tab with a sensitive site. See Rules.approved for a yes.
            if not allowed:
                await browser.leave(id.removeprefix("open-"))
            done = True
        elif browser.guard:
            done = await browser.guard.decide(id, allowed)
        return JSONResponse({"done": done})

    # -- the user's settings and logins ---------------------------------------------------

    async def get_settings(self, _: Request) -> JSONResponse:
        browsers = self._browsers()
        more = {
            "search_engines": list(SEARCH_ENGINES), "passes": sorted(browsers.passes.sites),
            "untouched": browsers.untouched,
        }  # fmt: skip
        return JSONResponse({**browsers.settings, **more})

    async def forget_passes(self, _: Request) -> Response:
        self._browsers().passes.forget()
        return Response(status_code=204)

    async def put_settings(self, request: Request) -> JSONResponse:
        body = await request.json()
        bookmarks = body.pop("bookmarks", None)
        added = await self._browsers().change_settings(body, bookmarks)
        return JSONResponse({**self._browsers().settings, "bookmarks_added": added})

    async def get_sites(self, _: Request) -> JSONResponse:
        with responding():
            return JSONResponse(await self._main_browser().known_sites())

    async def put_cookies(self, request: Request) -> JSONResponse:
        cookies = (await request.json())["cookies"]
        with responding():
            added = await self._main_browser().add_cookies(cookies)
        sites = len({site_of(cookie["domain"]) for cookie in cookies})
        return JSONResponse({"added": added, "refused": len(cookies) - added, "sites": sites})

    async def forget_site(self, request: Request) -> JSONResponse:
        with responding():
            removed = await self._main_browser().forget(request.path_params["site"])
        self._browsers().passes.forget(request.path_params["site"])
        return JSONResponse({"removed": removed})

    async def get_profile(self, _: Request) -> JSONResponse:
        """Everything a backup keeps of the user's browser."""
        main = self._main_browser()
        with responding():
            cookies = await main.cookies()
        return JSONResponse(
            {
                "settings": self._browsers().settings,
                "bookmarks": await asyncio.to_thread(main.bookmarks),
                "cookies": cookies,
            }
        )

    def _main_browser(self) -> Browser:
        return self._browsers().get(MAIN)

    # -- REPLs ----------------------------------------------------------------------------

    async def execute(self, request: Request) -> StreamingResponse:
        name = request.path_params["name"]
        body = await request.json()
        browser = None
        if self.browsers is not None:
            browser = self.browsers.get(str(body.get("browser") or MAIN))
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        async def pump() -> None:
            # Runs to the end even if the client goes away, which keeps the pipes in step.
            guard = None
            pace = {}
            try:
                if browser is not None:
                    browser.cells += 1
                    if browser.manners:
                        browser.manners.take_missed()
                    pace = {
                        "pace": browser.settings["pace"], "pauses": browser.pace.pauses(),
                        "engines": engines(browser.settings),
                    }  # fmt: skip
                    self.spare_passkeys += await browser.put_passkeys_away()
                    await browser.ready()
                    rules = Rules.from_json(body.get("guard") or {})
                    if rules.visits and (tabs := await browser.sensitive_tabs(rules)):
                        for tab in tabs:
                            queue.put_nowait(tab)
                        queue.put_nowait({"type": "done", "status": "waiting"})
                        return  # the code has not run, and is sent again after the answer
                    if rules.clicks:
                        guard = await browser.watch(queue.put_nowait, rules)
                async for event in self.pool.execute(
                    name,
                    str(body["code"]),
                    timeout=float(body.get("timeout", 120)),
                    limit=int(body.get("limit", 12_000)),
                    observe=bool(body.get("observe", True)),
                    config=browser.kernel_config if browser else None,
                    cited=int(body.get("cited", 0)),
                    details=body.get("details"),
                    **pace,
                ):
                    if browser and event["type"] == "asked":  # without a browser
                        for site, times in event["sites"].items():
                            browser.pace.count(str(site), int(times))
                        continue
                    if browser and event["type"] == "limited":
                        seconds = min(float(event["seconds"]), 900)  # it may not be true
                        browser.pace.limited(str(event["host"]), seconds)
                        continue
                    if event["type"] == "done":
                        if guard:
                            await guard.disarm()
                            guard = None
                        if browser and browser.fence and (sites := browser.fence.take_stopped()):
                            queue.put_nowait({"type": "stopped", "sites": sites})
                        if browser and (walls := await self._browsers().look(browser)):
                            queue.put_nowait({"type": "walls", "walls": walls})
                        if browser and browser.manners:
                            if missed := browser.manners.take_missed():
                                pauses = browser.pace.pauses()
                                pages = [
                                    {"url": url, "kind": kind,
                                     "until": pauses.get(site_of(host_of(url)), 0)}
                                    for url, kind in list(missed.items())[:50]
                                ]  # fmt: skip
                                queue.put_nowait({"type": "missed", "pages": pages})
                    queue.put_nowait(event)
            except Exception as error:
                log.exception("cell failed")
                queue.put_nowait({"type": "output", "text": f"Sandbox error: {error}"})
                queue.put_nowait({"type": "done", "status": "died", "state": None, "duration": 0})
            finally:
                if browser is not None:
                    browser.cells -= 1
                if guard:
                    await guard.disarm()
                queue.put_nowait(None)

        task = self._in_background(pump())

        async def stream() -> AsyncIterator[str]:
            try:
                while (event := await queue.get()) is not None:
                    yield json.dumps(event) + "\n"
            finally:
                if not task.done():
                    self.pool.interrupt(name)

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    async def interrupt(self, request: Request) -> JSONResponse:
        return JSONResponse({"interrupted": self.pool.interrupt(request.path_params["name"])})

    async def remove(self, request: Request) -> Response:
        await self.pool.remove(request.path_params["name"])
        return Response(status_code=204)

    # -- files ----------------------------------------------------------------------------

    def _find(self, request: Request) -> tuple[Path, Path]:
        """Where a file is, and the folder that it must not lead out of."""
        name, base = request.path_params["path"], self.workspace
        if self.visitors and name.startswith(f"{VISITORS}/"):
            name, base = name.removeprefix(f"{VISITORS}/"), self.visitors
        path = (base / name).resolve()
        if path == base or not path.is_relative_to(base):
            raise HTTPException(400, "The path is outside the workspace.")
        return path, base

    def _name(self, path: Path, base: Path) -> str:
        name = str(path.relative_to(base))
        return f"{VISITORS}/{name}" if base == self.visitors else name

    async def list_files(self, _: Request) -> JSONResponse:
        def scan() -> list[dict[str, Any]]:
            bases = [self.workspace, *([self.visitors] if self.visitors else [])]
            return [file for base in bases for file in self._scan(base)]

        return JSONResponse(await asyncio.to_thread(scan))

    def _scan(self, base: Path) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for root, folders, files in os.walk(base):
            folders[:] = sorted(f for f in folders if not f.startswith((".", "__pycache__")))
            for name in sorted(files):
                path = Path(root) / name
                if name.startswith(".") or path.is_symlink():
                    continue
                with contextlib.suppress(OSError):
                    info = path.stat()
                    shown = self._name(path, base)
                    found.append({"path": shown, "size": info.st_size, "mtime": info.st_mtime})
                if len(found) >= MAX_LISTED:
                    return found
        return found

    async def get_file(self, request: Request) -> FileResponse:
        path, _ = self._find(request)
        if not path.is_file():
            raise HTTPException(404, "There is no such file.")
        return FileResponse(path, filename=path.name)

    async def preview(self, request: Request) -> JSONResponse:
        path, _ = self._find(request)
        if not path.is_file():
            raise HTTPException(404, "There is no such file.")
        first = request.query_params.get("first", "0")
        return JSONResponse(await self.viewer.look(path, int(first) if first.isdecimal() else 0))

    async def rows(self, request: Request) -> JSONResponse:
        data = b""
        async for chunk in request.stream():
            data += chunk
            if len(data) > TABLE_SIZE:
                raise HTTPException(413, "This file is too large for a table.")
        asked = request.query_params
        table = await self.viewer.table(asked.get("name", ""), data, asked.get("head", ""))
        return JSONResponse(table)

    async def pdf(self, request: Request) -> Response:
        self.viewer.sandboxed = bool(getattr(self.browsers, "sandboxed", False))
        return Response(await self.viewer.pdf(await request.body()), media_type="application/pdf")

    async def put_file(self, request: Request) -> JSONResponse:
        path, base = self._find(request)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f".{path.name}.part")
        partial.unlink(missing_ok=True)
        # The agent can write to this folder too. An exclusive, freshly made file makes sure
        # that root never changes the owner of something the agent put in its place.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        size = 0
        try:
            with os.fdopen(os.open(partial, flags, 0o664), "wb") as file:
                config = self.pool.config
                if config.uid is not None:
                    os.fchown(file.fileno(), config.uid, -1)
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise HTTPException(413, "The file is too large.")
                    file.write(chunk)
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
        return JSONResponse({"path": self._name(path, base), "size": size})

    async def delete_file(self, request: Request) -> Response:
        path, _ = self._find(request)
        if path.is_dir():
            await asyncio.to_thread(shutil.rmtree, path)
        else:
            path.unlink(missing_ok=True)
        return Response(status_code=204)


def split_list(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


async def serve() -> None:
    def setting(name: str, default: str = "") -> str:
        return os.environ.get(f"FLOW_{name}") or default

    control = Path(setting("CONTROL_DIR", "/run/flow/control"))
    workspace = Path(setting("WORKSPACE", "/workspace"))
    visitors = Path(folder) if (folder := setting("VISITORS_DIR")) else None
    proxy, spare = setting("PROXY"), setting("CHROME", "chromium")
    folder = Path(place) if (place := setting("CHROME_DIR")) else None
    chrome = Chrome(
        folder if setting("BROWSER", "chrome") == "chrome" else None, spare, proxy,
        identity_of("browser"),
    )  # fmt: skip
    browsers = Browsers(
        DesktopConfig(
            screen=setting("SCREEN", "1280x800"),
            profile_dir=Path(setting("PROFILE_DIR", "/data/profile")),
            workspace=workspace,
            visitors_dir=visitors,
            control_dir=control,
            policy_dir=Path(policies) if (policies := setting("POLICY_DIR")) else None,
            browsers_dir=Path(setting("BROWSERS_DIR", "/data/browsers")),
            max_browsers=int(setting("MAX_BROWSERS", "0")),
            chrome=spare,
            regular=chrome,
            extensions_dir=Path(place) if (place := setting("EXTENSIONS_DIR")) else None,
            chrome_sandbox=setting("CHROME_SANDBOX", "auto"),
            allowed_domains=split_list(setting("ALLOWED_DOMAINS")),
            blocked_domains=split_list(setting("BLOCKED_DOMAINS")),
            proxy=proxy,
            lan=bool(setting("ALLOW_LAN")),
        )
    )
    agent = identity_of("agent")
    pool = KernelPool(
        KernelConfig(workspace=workspace, uid=agent.uid, gid=agent.gid, groups=agent.groups)
    )
    api = Api(pool, workspace, browsers, visitors)
    from .people import People  # which needs Api

    people = People(api, Path(root) if (root := setting("PEOPLE_DIR")) else None)

    path = control / "sandbox.sock"
    path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    if os.geteuid() == 0:
        os.chown(path, 0, control.stat().st_gid)
    path.chmod(0o660)

    server = uvicorn.Server(uvicorn.Config(people, log_level="warning", lifespan="off"))
    server.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
    stopping = asyncio.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, stopping.set)

    serving = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        await chrome.start()
        await browsers.start()
        log.info(
            "sandbox is ready: %s, up to %s browsers",
            await browsers.browsers[MAIN].version(), browsers.maximum,
        )  # fmt: skip
        await people.start()
        await stopping.wait()
    finally:
        server.should_exit = True
        await people.stop()
        await pool.close()
        await browsers.stop()
        await chrome.stop()
        await serving


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    os.umask(0o002)  # the workspace is shared between Chrome and the REPL through a group
    asyncio.run(serve())


if __name__ == "__main__":
    main()
