"""What is chosen for a task: how many browsers, which logins, which sites, when to ask.

A session has these as attributes. So does a routine, which hands them on to its runs, and a
helper gets those of the task it works for.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from starlette.exceptions import HTTPException

from . import money
from .problems import Problem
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


def clean_limit(value: Any) -> str:
    """The most that a task may spend, as in "50 EUR". Empty: no limit, only questions."""
    if value in (None, "", 0, False):
        return ""
    if isinstance(value, dict):
        value = f"{value.get('amount')} {value.get('currency')}"
    limit = money.parse(str(value))
    if limit is None:
        raise HTTPException(400, "Write the limit as an amount with its currency, as in 50 EUR.")
    return limit.plain()


def clean_budget(value: Any) -> float:
    """Dollars for the model, as somebody types them. Nothing: the limit from the settings."""
    if value in (None, "", False):
        return 0.0
    try:
        amount = float(str(value).strip().removeprefix("$").removesuffix("USD").replace(",", "."))
    except ValueError:
        amount = -1
    if not 0 <= amount < 1_000_000:
        raise Problem("Write the limit as an amount in dollars, as in 2.50.")
    return round(amount, 4)


def clean_ids(value: Any) -> list[str]:
    items = value if isinstance(value, list) else []
    return list(dict.fromkeys(str(item)[:40] for item in items[:50]))


CHOICES: dict[str, Callable[[Any], Any]] = {
    "approve": approval,
    "browsers": number_of_browsers,
    "logins": bool,
    "login_sites": clean_sites,  # the only ones it is signed in to. Empty: all
    "sites": clean_sites,  # the only ones it may open. Empty: all
    "use_sites": clean_sites,  # it may send something from these only, and read the rest
    "spend": clean_limit,
    "budget": clean_budget,
    "services": clean_ids,  # other programs whose tools it may use, see services.py. Empty: none
    "model": lambda value: str(value or ""),
}


def chosen(data: dict[str, Any]) -> dict[str, Any]:
    """The choices in a request, checked. What is not in there keeps its default."""
    return {name: clean(data[name]) for name, clean in CHOICES.items() if name in data}


def again(session: Any) -> dict[str, Any]:
    """The choices of a task, to do the same thing once more."""
    return {**choices_of(session), "plan": session.plan}


def choices_of(source: Any) -> dict[str, Any]:
    """Those of a session or a routine, for another one."""
    return {name: getattr(source, name) for name in CHOICES}
