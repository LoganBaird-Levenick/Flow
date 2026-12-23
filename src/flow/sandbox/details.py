"""Fills in forms with what the user has saved about themselves: name, address and the like.

The agent only says which field is for which detail. The values arrive together with a cell, and
only for a site where the user has agreed to them. In the page state, a field that was filled in
here shows the name of the detail and not its value.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from .tools import BrowserSession

LABEL_JS = """(el) => {
  const text = el.labels?.[0]?.innerText || el.getAttribute("aria-label") || el.placeholder
    || el.closest("label")?.innerText || el.name || el.id || "";
  return text.replace(/\\s+/g, " ").trim().slice(0, 60);
}"""
KIND_JS = """(el) => ({
  tag: el.localName, type: el.type || "", hint: el.placeholder || el.title || "",
  language: document.documentElement.lang || "",
})"""
OPTIONS_JS = """(el) => [...el.options].map((one) => [one.value, one.label || one.text])"""
# The page state reads this, see page.js.
MARK_JS = """(el, name) => {
  const KEY = Symbol.for("flow.registry");
  if (!window[KEY]) Object.defineProperty(window, KEY, { value: { ids: new WeakMap(), els: new Map() } });
  (window[KEY].filled ||= new WeakMap()).set(el, name);
}"""  # noqa: E501


class NotFilled(ValueError):
    """Why nothing was filled in, for the agent."""


async def fill(
    session: BrowserSession, emit: Callable[..., None], profile: str, fields: dict[str, Any]
) -> str:
    """Fill in some fields, or have the user asked about it first."""
    known: dict[str, list[str]] = session.details.get("names") or {}
    if not known:
        raise NotFilled("The user has saved no details for this task. Ask them with ask_user.")
    profile = profile or next(iter(known))
    if profile not in known:
        raise NotFilled(f"There are no details for {profile!r}. There are: {', '.join(known)}.")
    if not fields:
        raise NotFilled("Say which field is for what, as in fill_details(first_name=12, city=15).")
    if unknown := [name for name in fields if name not in known[profile]]:
        raise NotFilled(
            f"There is no {', '.join(unknown)} among the user's details, only: "
            f"{', '.join(known[profile])}."
        )
    places = []
    for name, where in fields.items():
        for one in where if isinstance(where, (list, tuple)) else [where]:
            handle = await _element(session, one)
            places.append((name, handle, await _host(handle)))
    hosts = {host for _, _, host in places}
    if len(hosts) > 1:
        raise NotFilled(
            f"These fields belong to different sites: {', '.join(sorted(hosts))}. Fill in those of "
            "one site at a time."
        )
    [host] = hosts
    values = (session.details.get("values") or {}).get(host) or {}
    if any(f"{profile}/{name}" not in values for name in fields):
        session.asked_details += 1
        session.details_wanted = (profile, fields)
        emit(
            type="held", id=f"details-{session.asked_details}", kind="details", label=host,
            url=f"https://{host}/", profile=profile,
            fields=[[await handle.evaluate(LABEL_JS), name] for name, handle, _ in places],
        )  # fmt: skip
        raise NotFilled(
            f"The user is asked whether {host} may get these. If they agree, the fields are filled "
            "in right after this cell, so go on with the form in the next one."
        )
    for name, handle, _ in places:
        await _put(handle, name, values[f"{profile}/{name}"])
    await session.settle()
    return f"Filled in: {', '.join(fields)}."


async def _element(session: BrowserSession, where: Any) -> Any:
    if hasattr(where, "element_handle") and not hasattr(where, "owner_frame"):  # a locator
        return await where.element_handle()
    if hasattr(where, "owner_frame"):
        return where
    return await session.element(where)


async def _host(handle: Any) -> str:
    """The site that gets what is typed into a field, which may be in a frame of another one."""
    frame = await handle.owner_frame()
    while frame.parent_frame and not frame.url.startswith("http"):
        frame = frame.parent_frame
    return (urlsplit(frame.url).hostname or "").removeprefix("www.")


async def _put(handle: Any, name: str, value: Any) -> None:
    """Fill in one field, in the way it wants to have it. A value may be a list of ways."""
    ways = [str(one) for one in (value if isinstance(value, list) else [value])]
    kind = await handle.evaluate(KIND_JS)
    await handle.evaluate(MARK_JS, name)
    if kind["tag"] == "select":
        choice = choose(await handle.evaluate(OPTIONS_JS), ways, name)
        if choice is None:
            raise NotFilled(
                f"None of the options fits the user's {name}. Look at them, and ask the user which "
                "one it is."
            )
        await handle.select_option(index=choice)
        return
    if name == "birthday" and kind["type"] != "date":
        ways = [written(ways[0], kind["hint"], kind["language"])]
    await handle.fill(ways[0])


def choose(options: list[list[str]], ways: list[str], name: str = "") -> int | None:
    """The option of a select that says one of these."""
    wanted = [way.casefold().strip() for way in ways]
    texts = [[text.casefold().strip() for text in option] for option in options]
    for test in (
        lambda have, want: have == want,
        lambda have, want: have.lstrip("0") == want.lstrip("0") != "",
        lambda have, want: len(want) > 3 and have.startswith(want),
        lambda have, want: len(want) > 3 and want in have,
    ):
        for want in wanted:
            for at, option in enumerate(texts):
                if any(test(have, want) for have in option):
                    return at
    if name == "birth_month" and len(options) in (12, 13):  # names in another language
        return int(wanted[0]) - 1 + len(options) - 12
    return None


def written(day: str, hint: str, language: str) -> str:
    """A date as a text field wants it, such as 17.05.1990."""
    year, month, date = day.split("-")
    order = re.findall(r"[yja]{4}|[djt]{1,2}|m{1,2}", hint.lower())
    marks = re.findall(r"[./-]", hint)
    if len(order) == 3 and len(marks) == 2:
        parts = {"m": month}
        words = [year if len(one) == 4 else parts.get(one[0], date) for one in order]
        return marks[0].join(words)
    if language.lower().startswith("en-us"):
        return f"{month}/{date}/{year}"
    if language[:2].lower() in ("de", "pl", "cs", "fi", "da", "nb", "no", "ru", "tr", "uk", "ro"):
        return f"{date}.{month}.{year}"
    if language[:2].lower() in ("fr", "es", "it", "pt", "en"):
        return f"{date}/{month}/{year}"
    return day
