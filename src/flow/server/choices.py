"""What is chosen for a task: how many browsers, whose logins, which sites, when to ask.

A session has these as attributes. So does a routine, which hands them on to its runs, and a
helper gets those of the task it works for.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from starlette.exceptions import HTTPException

from .vault import host_of

MAX_BROWSERS = 16
MAX_SITES = 50

# When the user is asked. "important": before clicks that send, buy, publish or delete.
APPROVE = ("important", "each", "never")


def approval(value: Any) -> str:
    """Yes and no are how this was saved, and sent, at first."""
    if isinstance(value, bool):
        return "each" if value else "important"
    return value if value in APPROVE else "important"


def number_of_browsers(value: Any) -> int:
    if not isinstance(value, int) or not 1 <= value <= MAX_BROWSERS:
        raise HTTPException(400, f"Choose between 1 and {MAX_BROWSERS} browsers.")
    return value


def clean_sites(value: Any) -> list[str]:
    """Host names, from whatever people type: addresses, several in a line."""
    items = re.split(r"[\s,;]+", value) if isinstance(value, str) else value or []
    if not isinstance(items, list):
        raise HTTPException(400, "The sites have to be a list.")
    sites = []
    for item in items:
        if not str(item).strip():
            continue
        host = host_of(str(item))
        if not host or ("." not in host and host != "localhost"):
            raise HTTPException(400, f"“{item}” is not the address of a site.")
        sites.append(host)
    if len(sites) > MAX_SITES:
        raise HTTPException(400, f"Choose at most {MAX_SITES} sites.")
    return list(dict.fromkeys(sites))


CHOICES: dict[str, Callable[[Any], Any]] = {
    "approve": approval,
    "browsers": number_of_browsers,
    "logins": bool,
    "sites": clean_sites,
    "model": lambda value: str(value or ""),
}


def chosen(data: dict[str, Any]) -> dict[str, Any]:
    """The choices in a request, checked. What is not in there keeps its default."""
    return {name: clean(data[name]) for name, clean in CHOICES.items() if name in data}


def choices_of(source: Any) -> dict[str, Any]:
    """Those of a session or a routine, for another one."""
    return {name: getattr(source, name) for name in CHOICES}
