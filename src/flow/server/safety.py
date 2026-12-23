"""What the user has decided about safety, for all tasks: what is always allowed, which sites are
sensitive, and whether a second look is taken before clicks that matter."""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .choices import clean_sites
from .config import Settings
from .personal import body_of
from .problems import Problem
from .vault import host_of

if TYPE_CHECKING:
    from .sessions import Session

DEFAULTS = {
    "second_look": True, "sensitive": True, "more": [], "always": [],
    "programs_allow": True,  # another program may ask its user what Flow wants to know
}  # fmt: skip
SWITCHES = ("second_look", "sensitive", "programs_allow")
MAX_ALWAYS = 500


def permission(item: dict[str, Any]) -> str:
    """What a yes is for: a button with certain words on one host, or opening one site."""
    host = host_of(str(item.get("url") or ""))
    if item.get("kind") == "visit":
        return f"open {host}"
    words = " ".join(str(item.get("label") or "").lower().split())
    return f"press {host} {words}"


def wanted(item: dict[str, Any]) -> list[str]:
    """What a yes is for if a site is to get details of the user: one for each of them."""
    return [f"fill\n{item['label']}\n{item['profile']}\n{name}" for _, name in item["fields"]]


class Safety:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def __getitem__(self, name: str) -> Any:
        return self.settings.safety.get(name, DEFAULTS[name])

    # -- what is allowed without a question -----------------------------------------------

    def allowed(self, session: Session, item: dict[str, Any]) -> str:
        """Who has allowed this before: "always", "task", or nothing."""
        wanted = permission(item)
        if any(rule["what"] == wanted for rule in self["always"]):
            return "always"
        return "task" if wanted in (session.lead or session).allowed else ""

    def allow(self, session: Session, item: dict[str, Any], scope: str) -> str:
        """Remember a yes for the rest of the task, or for good. Returns what is allowed."""
        wanted = permission(item)
        if scope == "always" and not any(rule["what"] == wanted for rule in self["always"]):
            rule = {
                "id": uuid.uuid4().hex[:12], "what": wanted, "added": time.time(),
                "kind": "visit" if item.get("kind") == "visit" else "press",
                "site": host_of(str(item["url"])), "label": str(item.get("label") or ""),
            }  # fmt: skip
            self._save(always=[*self["always"], rule][-MAX_ALWAYS:])
        elif scope == "task":
            task = session.lead or session
            if wanted not in task.allowed:
                task.allowed.append(wanted)
                task.save()
        return wanted

    def allow_details(self, session: Session, item: dict[str, Any], scope: str) -> list[str]:
        """The same for details that a site may get. See details.py."""
        what = wanted(item)
        if scope == "always":
            known = {rule["what"] for rule in self["always"]}
            rules = [
                {"id": uuid.uuid4().hex[:12], "what": one, "added": time.time(), "kind": "details",
                 "site": item["label"], "label": one.split("\n")[-1]}
                for one in what if one not in known
            ]  # fmt: skip
            self._save(always=[*self["always"], *rules][-MAX_ALWAYS:])
        elif scope == "task":
            task = session.lead or session
            task.allowed += [one for one in what if one not in task.allowed]
            task.save()
        return what

    def visits_allowed(self, session: Session) -> list[str]:
        """Sensitive sites that a task may open."""
        task = session.lead or session
        rules = [*(rule["what"] for rule in self["always"]), *task.allowed]
        opened = [rule.removeprefix("open ") for rule in rules if rule.startswith("open ")]
        # Whoever names a bank among the sites of a task means it.
        return [*opened, *session.sites, *session.login_sites, *session.use_sites]

    # -- for the interface ----------------------------------------------------------------

    def _save(self, **values: Any) -> None:
        self.settings.safety = {**self.settings.safety, **values}
        self.settings.save()

    def public(self) -> dict[str, Any]:
        return {name: self[name] for name in DEFAULTS}

    def change(self, values: dict[str, Any]) -> None:
        new: dict[str, Any] = {name: bool(values[name]) for name in SWITCHES if name in values}
        if "more" in values:
            new["more"] = clean_sites(values["more"])
        self._save(**new)

    def routes(self) -> list[Route]:
        return [
            Route("/api/safety", self.show, methods=["GET"]),
            Route("/api/safety", self.put, methods=["PUT"]),
            Route("/api/safety/always/{id}", self.forget, methods=["DELETE"]),
        ]

    async def show(self, _: Request) -> JSONResponse:
        return JSONResponse(self.public())

    async def put(self, request: Request) -> JSONResponse:
        self.change(await body_of(request))
        return JSONResponse(self.public())

    async def forget(self, request: Request) -> JSONResponse:
        id = request.path_params["id"]
        kept = [rule for rule in self["always"] if rule["id"] != id]
        if len(kept) == len(self["always"]):
            raise Problem("This rule is gone already.")
        self._save(always=kept)
        return JSONResponse(self.public())
