"""Examples of the user's own: tasks with gaps in [brackets], to start from again and again.

One can be saved as a file and given to somebody else. So what comes in as a file is only text and a
few choices that are shown before the start. It never brings along what lets a task do more.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from .choices import MAX_BROWSERS
from .problems import Problem

KIND = "flow-example"
MOST = 200
TITLE_SIZE, TEXT_SIZE = 80, 20_000


def clean(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise Problem("This is not an example from Flow.")
    text = str(data.get("text") or "").strip()
    if not text:
        raise Problem("Write what the task is.")
    if len(text) > TEXT_SIZE:
        raise Problem("This text is too long for an example.")
    title = " ".join(str(data.get("title") or "").split()) or text.splitlines()[0]
    browsers = data.get("browsers")
    many = isinstance(browsers, int) and 1 < browsers <= MAX_BROWSERS
    return {
        "title": title[:TITLE_SIZE], "text": text,
        "browsers": browsers if many else 1, "logins": data.get("logins") is True,
    }  # fmt: skip


class Examples:
    def __init__(self, file: Path) -> None:
        self.file = file
        self.all: list[dict[str, Any]] = json.loads(file.read_text()) if file.exists() else []

    def _save(self) -> None:
        partial = self.file.with_suffix(".part")
        partial.write_text(json.dumps(self.all, indent=2))
        partial.replace(self.file)

    def put(self, data: Any, id: str = "") -> dict[str, Any]:
        example = {"id": id or uuid.uuid4().hex[:12], **clean(data)}
        for place, old in enumerate(self.all):
            if old["id"] == id:
                self.all[place] = example
                break
        else:
            if len(self.all) >= MOST:
                raise Problem("There is no room for more examples. Delete some first.")
            self.all.append(example)
        self._save()
        return example

    def remove(self, id: str) -> None:
        self.all = [example for example in self.all if example["id"] != id]
        self._save()

    def add_file(self, data: Any) -> list[dict[str, Any]]:
        """One example, or several in a file. The same ones are not added twice."""
        if not isinstance(data, dict) or data.get("kind") != KIND:
            raise Problem("This file is not an example from Flow.")
        items = data.get("examples")
        if not isinstance(items, list) or not items:
            raise Problem("There is no example in this file.")
        known = {(example["title"], example["text"]) for example in self.all}
        wanted = [clean(item) for item in items[:MOST]]
        return [self.put(one) for one in wanted if (one["title"], one["text"]) not in known]

    def as_file(self, ids: list[str]) -> dict[str, Any]:
        chosen = [example for example in self.all if not ids or example["id"] in ids]
        return {
            "kind": KIND, "version": 1,
            "examples": [{k: v for k, v in one.items() if k != "id"} for one in chosen],
        }  # fmt: skip
