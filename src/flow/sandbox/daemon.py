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
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from .desktop import MAIN, BrowserError, Browsers, DesktopConfig, identity_of
from .kernels import KernelConfig, KernelPool

log = logging.getLogger("flow.sandbox")

MAX_UPLOAD = 512 * 1024 * 1024
MAX_LISTED = 2_000


class Api:
    def __init__(self, pool: KernelPool, workspace: Path, browsers: Browsers | None = None) -> None:
        self.pool = pool
        self.workspace = workspace.resolve()
        self.browsers = browsers
        self.running: set[asyncio.Task[None]] = set()

    def app(self) -> Starlette:
        async def failed(_: Request, error: Exception) -> JSONResponse:
            return JSONResponse({"error": str(error)}, 409)

        return Starlette(
            routes=[
                Route("/health", self.health),
                Route("/browsers", self.create_browser, methods=["POST"]),
                Route("/browsers/{id}", self.remove_browser, methods=["DELETE"]),
                Route("/browsers/{id}/screenshot", self.screenshot),
                Route("/kernels/{name}/execute", self.execute, methods=["POST"]),
                Route("/kernels/{name}/interrupt", self.interrupt, methods=["POST"]),
                Route("/kernels/{name}", self.remove, methods=["DELETE"]),
                Route("/files", self.list_files),
                Route("/files/{path:path}", self.get_file, methods=["GET"]),
                Route("/files/{path:path}", self.put_file, methods=["PUT"]),
                Route("/files/{path:path}", self.delete_file, methods=["DELETE"]),
            ],
            exception_handlers={BrowserError: failed},
        )

    async def health(self, _: Request) -> JSONResponse:
        browsers = self.browsers
        running = browsers.browsers if browsers else {}
        return JSONResponse(
            {
                "chrome": await running[MAIN].version() if MAIN in running else None,
                "chrome_sandbox": bool(browsers and browsers.sandboxed),
                "browsers": [browser.describe() for browser in running.values()],
                "max_browsers": browsers.maximum if browsers else 1,
                "firewall": os.environ.get("FLOW_FIREWALL_STATE", "unknown"),
                "repl_network": os.environ.get("FLOW_REPL_NETWORK_STATE", "unknown"),
            }
        )

    # -- browsers -------------------------------------------------------------------------

    def _browsers(self) -> Browsers:
        if self.browsers is None:
            raise BrowserError("There is only one browser here.")
        return self.browsers

    async def create_browser(self, request: Request) -> JSONResponse:
        body = await request.json()
        browser = await self._browsers().create(logins=bool(body.get("logins")))
        return JSONResponse(browser.describe(), 201)

    async def remove_browser(self, request: Request) -> Response:
        browser = self._browsers().get(request.path_params["id"])
        await self.pool.remove_all(browser.kernel_config)
        await self._browsers().remove(browser.id)
        return Response(status_code=204)

    async def screenshot(self, request: Request) -> Response:
        browser = self._browsers().get(request.path_params["id"])
        return Response(await browser.screenshot(), media_type="image/jpeg")

    # -- REPLs ----------------------------------------------------------------------------

    async def execute(self, request: Request) -> StreamingResponse:
        name = request.path_params["name"]
        body = await request.json()
        config = None
        if self.browsers is not None:
            config = self.browsers.get(str(body.get("browser") or MAIN)).kernel_config
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        async def pump() -> None:
            # Runs to the end even if the client goes away, which keeps the pipes in step.
            try:
                async for event in self.pool.execute(
                    name,
                    str(body["code"]),
                    timeout=float(body.get("timeout", 120)),
                    limit=int(body.get("limit", 12_000)),
                    observe=bool(body.get("observe", True)),
                    config=config,
                ):
                    queue.put_nowait(event)
            except Exception as error:
                log.exception("cell failed")
                queue.put_nowait({"type": "output", "text": f"Sandbox error: {error}"})
                queue.put_nowait({"type": "done", "status": "died", "state": None, "duration": 0})
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(pump())
        self.running.add(task)
        task.add_done_callback(self.running.discard)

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

    def _path(self, request: Request) -> Path:
        path = (self.workspace / request.path_params["path"]).resolve()
        if path == self.workspace or not path.is_relative_to(self.workspace):
            raise HTTPException(400, "The path is outside the workspace.")
        return path

    async def list_files(self, _: Request) -> JSONResponse:
        return JSONResponse(await asyncio.to_thread(self._scan))

    def _scan(self) -> list[dict[str, Any]]:
        found = []
        for root, folders, files in os.walk(self.workspace):
            folders[:] = sorted(f for f in folders if not f.startswith((".", "__pycache__")))
            for name in sorted(files):
                path = Path(root) / name
                if name.startswith(".") or path.is_symlink():
                    continue
                with contextlib.suppress(OSError):
                    info = path.stat()
                    relative = str(path.relative_to(self.workspace))
                    found.append({"path": relative, "size": info.st_size, "mtime": info.st_mtime})
                if len(found) >= MAX_LISTED:
                    return found
        return found

    async def get_file(self, request: Request) -> FileResponse:
        path = self._path(request)
        if not path.is_file():
            raise HTTPException(404, "There is no such file.")
        return FileResponse(path, filename=path.name)

    async def put_file(self, request: Request) -> JSONResponse:
        path = self._path(request)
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
        return JSONResponse({"path": str(path.relative_to(self.workspace)), "size": size})

    async def delete_file(self, request: Request) -> Response:
        path = self._path(request)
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
    browsers = Browsers(
        DesktopConfig(
            screen=setting("SCREEN", "1280x800"),
            profile_dir=Path(setting("PROFILE_DIR", "/data/profile")),
            workspace=workspace,
            control_dir=control,
            policy_dir=Path(policies) if (policies := setting("POLICY_DIR")) else None,
            browsers_dir=Path(setting("BROWSERS_DIR", "/data/browsers")),
            max_browsers=int(setting("MAX_BROWSERS", "0")),
            chrome=setting("CHROME", "chromium"),
            chrome_sandbox=setting("CHROME_SANDBOX", "auto"),
            allowed_domains=split_list(setting("ALLOWED_DOMAINS")),
            blocked_domains=split_list(setting("BLOCKED_DOMAINS")),
            proxy=setting("PROXY"),
            lan=bool(setting("ALLOW_LAN")),
        )
    )
    agent = identity_of("agent")
    pool = KernelPool(
        KernelConfig(workspace=workspace, uid=agent.uid, gid=agent.gid, groups=agent.groups)
    )
    api = Api(pool, workspace, browsers)

    path = control / "sandbox.sock"
    path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    if os.geteuid() == 0:
        os.chown(path, 0, control.stat().st_gid)
    path.chmod(0o660)

    server = uvicorn.Server(uvicorn.Config(api.app(), log_level="warning", lifespan="off"))
    server.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
    stopping = asyncio.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, stopping.set)

    serving = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        await browsers.start()
        log.info(
            "sandbox is ready: %s, up to %s browsers",
            await browsers.browsers[MAIN].version(), browsers.maximum,
        )  # fmt: skip
        await stopping.wait()
    finally:
        server.should_exit = True
        await pool.close()
        await browsers.stop()
        await serving


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    os.umask(0o002)  # the workspace is shared between Chrome and the REPL through a group
    asyncio.run(serve())


if __name__ == "__main__":
    main()
