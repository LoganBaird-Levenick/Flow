"""Watch one part of a page that the user has clicked in the live window. No model is needed."""

from __future__ import annotations

import json
from pprint import pformat
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .choices import choices_of
from .fleet import MAIN, Fleet
from .money import number
from .personal import body_of
from .problems import Problem

if TYPE_CHECKING:
    from .app import Server

KINDS = {"text": "text", "table": "table", "list": "list", "picture": "picture"}
SCRIPT = """\
# Watches a part of a page that you have clicked. If it cannot be found any more, the agent
# comes and repairs this. The clues tell where the part is and what it looked like.
goto({url!r})
{read}"""
REPORT = "report(read_part(clues, last))"
ALERT = """\
found = read_part(clues, last)
now = amount(found)
if now is None:
    raise ValueError(f"There is no number in {{found!r}}")
report(found, alert=f"Now {{found}}" if now {sign} {limit!r} else None)"""


class Watch:
    def __init__(self, server: Server) -> None:
        self.server = server

    def routes(self) -> list[Route]:
        return [
            Route("/api/browsers/{id}/pick", self.pick, methods=["POST"]),
            Route("/api/browsers/{id}/pick", self.stop, methods=["DELETE"]),
            Route("/api/browsers/{id}/watch", self.watch, methods=["POST"]),
        ]

    async def pick(self, request: Request) -> JSONResponse:
        """Wait for a click in the live window. Chrome shows what is under the mouse."""
        path = f"/browsers/{quote(request.path_params['id'], safe='')}/pick"
        found = (await self.server.sandbox.request("POST", path, timeout=200)).json()
        for choice in found.get("choices", []):
            choice["number"] = number(choice["value"]) is not None
        return JSONResponse(found)

    async def stop(self, request: Request) -> JSONResponse:
        path = f"/browsers/{quote(request.path_params['id'], safe='')}/pick"
        await self.server.sandbox.request("DELETE", path)
        return JSONResponse({})

    async def watch(self, request: Request) -> JSONResponse:
        """Make a routine from what was clicked, and run it for the first time."""
        body, routines = await body_of(request), self.server.routines
        url, clues = str(body.get("url") or ""), body.get("clues")
        if urlsplit(url).scheme not in ("http", "https"):
            raise Problem("Only pages on the web can be watched.")
        if not isinstance(clues, dict) or clues.get("kind") not in KINDS:
            raise Problem("Click the part of the page first.")
        what = str(clues.get("label") or clues.get("sample") or "").splitlines()
        host = (urlsplit(url).hostname or "").removeprefix("www.")
        task = f"Tell me what is in this {KINDS[clues['kind']]} on {url}"
        task += f"\nIt is near “{what[0][:80]}”." if what else ""
        if sample := str(clues.get("sample") or ""):
            task += f"\nWhen I chose it, it said: “{' '.join(sample.split())[:80]}”."
        routine = routines.store.edit({
            "title": f"{what[0][:50] if what else 'Picture'} on {host}", "task": task,
            **logins_of(self.server.fleet, request.path_params["id"]),
            "browsers": 1, "approve": "important",
            **{k: v for k, v in body.items() if k in ("title", "schedule", "zone", "notify")},
        })  # fmt: skip
        routines.store.edit({"script": script_for(url, clues, body.get("alert"))}, routine.id)
        routines.run(routine)
        return JSONResponse(routines.public([routine])[0], 201)


def logins_of(fleet: Fleet, browser: str) -> dict[str, Any]:
    """The same logins as in the browser where something was clicked."""
    lease = fleet.leases.get(browser)
    if browser == MAIN or lease is None or lease.task is None:
        return {"logins": browser == MAIN}
    chosen = choices_of(lease.task)
    return {"logins": chosen["logins"], "login_sites": chosen["login_sites"]}


def script_for(url: str, clues: dict[str, Any], alert: Any) -> str:
    return SCRIPT.format(url=url, read=read_part(clues, alert))


def read_part(clues: dict[str, Any], alert: Any) -> str:
    """The end of a script: what is in the part that was clicked, and when to raise an alarm."""
    known = {k: clues[k] for k in ("kind", "tag", "css", "path", "label", "sample", "names")}
    text = pformat(json.loads(json.dumps(known)), width=96, sort_dicts=False)
    report = REPORT
    if isinstance(alert, dict) and alert.get("limit") not in (None, ""):
        try:
            limit = float(alert["limit"])
        except (TypeError, ValueError):
            raise Problem("Enter the limit as a number.") from None
        report = ALERT.format(sign="<" if alert.get("when") != "above" else ">", limit=limit)
    return f"clues = {text}\n{report}"
