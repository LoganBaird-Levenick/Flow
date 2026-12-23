"""What the user has saved about themselves, for forms: name, address and the like.

There can be several sets, such as one for work. All of it is encrypted on the disk. A model gets
to know the names of the details only. The values go to the sandbox when the user has agreed to
them for a site, and flow.sandbox.details types them in.
"""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cryptography.fernet import InvalidToken
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .cipher import Cipher
from .personal import body_of
from .problems import Problem
from .safety import Safety

if TYPE_CHECKING:
    from .sessions import Session

# In the order of the form. The values are for people, the keys for the agent.
FIELDS = {
    "first_name": "First name", "last_name": "Last name", "email": "Email", "phone": "Phone",
    "birthday": "Birthday", "company": "Company", "street": "Street and number",
    "address_extra": "Address, second line", "postcode": "Postcode", "city": "City",
    "state": "State or region", "country": "Country", "vat_number": "VAT number",
}  # fmt: skip
MAX_SETS, MAX_OWN, MAX_CHARS = 10, 40, 500
FIRST = "Me"


class Details:
    def __init__(self, folder: Path) -> None:
        self.file = folder / "details.json"
        self.cipher = Cipher(folder)
        self.sets: list[dict[str, Any]] = []
        self.unreadable = False
        if self.file.exists():
            try:
                self.sets = json.loads(
                    self.cipher.unlock(json.loads(self.file.read_text())["locked"])
                )
            except (InvalidToken, ValueError, KeyError):  # FLOW_SECRET_KEY has changed
                self.unreadable = True

    def _save(self) -> None:
        partial = self.file.with_suffix(".part")
        partial.touch(mode=0o600)
        partial.write_text(json.dumps({"locked": self.cipher.lock(json.dumps(self.sets))}))
        partial.replace(self.file)
        self.unreadable = False

    def put(self, data: dict[str, Any]) -> dict[str, Any]:
        """Add a set or change one."""
        name = _line(data.get("name"), 40) or FIRST
        id = str(data.get("id") or "")
        others = [one for one in self.sets if one["id"] != id]
        if any(one["name"].lower() == name.lower() for one in others):
            raise Problem(f"There is already a set called “{name}”.")
        if len(others) >= MAX_SETS:
            raise Problem(f"No more than {MAX_SETS} sets can be saved.")
        given = data.get("values") if isinstance(data.get("values"), dict) else {}
        values = {key: _line(given.get(key)) for key in FIELDS if _line(given.get(key))}
        if day := values.get("birthday"):
            try:
                values["birthday"] = date.fromisoformat(day).isoformat()
            except ValueError:
                raise Problem("Enter the birthday as a date.") from None
        ways = data.get("country_names") if isinstance(data.get("country_names"), list) else []
        own = [
            {"label": _line(one.get("label"), 60), "value": _line(one.get("value"))}
            for one in (data.get("own") or [])[:MAX_OWN] if isinstance(one, dict)
        ]  # fmt: skip
        own = [one for one in own if one["label"] and one["value"]]
        for value in [*values.values(), *(one["value"] for one in own)]:
            if is_card(value):
                raise Problem("Flow does not keep card numbers. Type them in yourself when asked.")
        if not values and not own:
            raise Problem("Fill in at least one of them.")
        new = {
            "id": id if len(others) < len(self.sets) else uuid.uuid4().hex[:12], "name": name,
            "values": values, "own": own, "country_names": [_line(one, 80) for one in ways[:60]],
        }  # fmt: skip
        self.sets = [new if one["id"] == id else one for one in self.sets]
        if new not in self.sets:
            self.sets.append(new)
        self._save()
        return new

    def remove(self, id: str) -> None:
        self.sets = [one for one in self.sets if one["id"] != id]
        self._save()

    # -- what can be filled in ------------------------------------------------------------

    @staticmethod
    def values(one: dict[str, Any]) -> dict[str, Any]:
        """All that a form can ask for, by the names that the agent uses."""
        saved = one["values"]
        found: dict[str, Any] = {}
        for name in FIELDS:
            if name in saved:
                found[name] = saved[name]
                found |= _parts(name, saved)
        if "country" in saved and one.get("country_names"):
            found["country"] = [saved["country"], *one["country_names"]]
        for item in one["own"]:
            if (name := slug(item["label"])) and name not in found:
                found[name] = item["value"]
        return found

    def names(self) -> dict[str, list[str]]:
        return {one["name"]: list(self.values(one)) for one in self.sets}

    def for_cell(self, session: Session, safety: Safety, code: str) -> dict[str, Any] | None:
        """What fill_details() gets to know when some code runs."""
        if "fill_details" not in code or not session.logins or not self.sets:
            return None
        allowed: dict[str, dict[str, Any]] = {}
        sets = {one["name"]: self.values(one) for one in self.sets}
        for host, profile, name in permissions(session, safety):
            if name in sets.get(profile, {}):
                allowed.setdefault(host, {})[f"{profile}/{name}"] = sets[profile][name]
        return {"names": self.names(), "values": allowed}

    def once(self, item: dict[str, Any]) -> dict[str, Any]:
        """The same, for the fields of one question that the user has just answered with yes."""
        profile = item["profile"]
        [values] = [self.values(one) for one in self.sets if one["name"] == profile] or [{}]
        return {
            "names": self.names(),
            "values": {item["label"]: {
                f"{profile}/{name}": values[name] for _, name in item["fields"] if name in values
            }},
        }  # fmt: skip

    def hidden(self, fields: list[list[str]]) -> list[list[str]]:
        """Fields of a form that is about to be sent, without the values that are from here."""
        known = {
            str(value): name for one in self.sets for name, all_ in self.values(one).items()
            for value in (all_ if isinstance(all_, list) else [all_]) if len(str(value)) > 1
        }  # fmt: skip
        return [[key, f"(your {known[value]})" if value in known else value]
                for key, value in fields]  # fmt: skip

    def recognize(self, text: str) -> tuple[str, str] | None:
        """Which detail this is, with the name of its set."""
        text = text.strip()
        for one in self.sets:
            for name, value in self.values(one).items():
                if len(text) > 2 and text == (value[0] if isinstance(value, list) else value):
                    return one["name"], name
        return None

    def prompt(self) -> str:
        """What an agent is told. Nothing if there are none."""
        if not self.sets:
            return ""
        sets = [f"{name}: {', '.join(names)}" for name, names in self.names().items()]
        text = (
            "The user has saved details about themselves for forms. You do not get to see them. "
            "fill_details(first_name=12, city=15) puts them into fields, by element id or locator, "
            "and the user is asked before a site gets them. Never make up such details.\n"
        )
        if len(sets) == 1:
            return f"{text}There are {', '.join(self.names()[self.sets[0]['name']])}.\n"
        listed = "\n".join(f"- {one}" for one in sets)
        return f'{text}Choose a set with profile="…". The first is the usual one:\n{listed}\n'

    # -- for the interface ----------------------------------------------------------------

    def public(self) -> dict[str, Any]:
        def shown(value: Any) -> str:
            return value[0] if isinstance(value, list) else value

        return {
            "fields": [{"name": name, "label": label} for name, label in FIELDS.items()],
            "sets": [
                {**one, "all": {name: shown(v) for name, v in self.values(one).items()}}
                for one in self.sets
            ],
            "unreadable": self.unreadable,
        }  # fmt: skip

    def routes(self) -> list[Route]:
        return [
            Route("/api/details", self.show, methods=["GET"]),
            Route("/api/details", self.save, methods=["POST"]),
            Route("/api/details/{id}", self.delete, methods=["DELETE"]),
        ]

    async def show(self, _: Request) -> JSONResponse:
        return JSONResponse(self.public())

    async def save(self, request: Request) -> JSONResponse:
        self.put(await body_of(request))
        return JSONResponse(self.public())

    async def delete(self, request: Request) -> JSONResponse:
        self.remove(request.path_params["id"])
        return JSONResponse(self.public())


# -- permissions -------------------------------------------------------------------------------


def permissions(session: Session, safety: Safety) -> list[tuple[str, str, str]]:
    """(site, set, detail) of all that the user has agreed to, for this task or for good."""
    task = session.lead or session
    rules = [*(rule["what"] for rule in safety["always"]), *task.allowed]
    return [tuple(rule.split("\n")[1:]) for rule in rules if rule.startswith("fill\n")]


# -- small things ------------------------------------------------------------------------------


def _line(value: Any, limit: int = MAX_CHARS) -> str:
    return " ".join(str(value or "").split())[:limit]


def slug(label: str) -> str:
    """ "Customer number" -> customer_number"""
    plain = unicodedata.normalize("NFKD", label.replace("ß", "ss")).encode("ascii", "ignore")
    name = re.sub(r"[^a-z0-9]+", "_", plain.decode().lower()).strip("_")
    return name if name and not name[0].isdigit() else f"number_{name}".strip("_")


def _parts(name: str, saved: dict[str, str]) -> dict[str, Any]:
    """Details that follow from another one, because many forms ask for them like that."""
    if name == "last_name" and "first_name" in saved:
        return {"full_name": f"{saved['first_name']} {saved['last_name']}"}
    if name == "birthday":
        year, month, day = saved[name].split("-")
        word = date(2000, int(month), 1).strftime("%B")
        return {"birth_day": [str(int(day)), day], "birth_month": [str(int(month)), month, word],
                "birth_year": year}  # fmt: skip
    if name == "street":
        text = saved[name]
        if found := re.fullmatch(r"(.*\D)\s+(\d+\s?[a-zA-Z]?(?:[-/]\d+\s?[a-zA-Z]?)?)", text):
            return {"street_name": found[1].strip(" ,"), "house_number": found[2]}
        if found := re.fullmatch(r"(\d+\s?[a-zA-Z]?(?:[-/]\d+)?),?\s+(\D.*)", text):
            return {"street_name": found[2], "house_number": found[1]}
    return {}


def is_card(text: str) -> bool:
    """Whether this looks like the number of a payment card."""
    digits = re.sub(r"[ -]", "", text)
    if not re.fullmatch(r"[2-6]\d{12,18}", digits):
        return False
    total = 0
    for at, digit in enumerate(reversed(digits)):
        number = int(digit) * (1 + at % 2)
        total += number - 9 * (number > 9)
    return total % 10 == 0
