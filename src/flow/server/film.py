"""What a task has done, picture by picture, so that it can be watched like a film afterwards.

While a step runs, the browser is photographed now and then, and once more when it is over. Pictures
that show nothing new are not kept.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
from collections.abc import AsyncIterator
from typing import Any

from .sandbox import Sandbox, SandboxError
from .sessions import Session, headline, held_question

EVERY_S = 3
MOST_PER_STEP = 20
PATIENCE_S = 4  # a page that hangs must not hold up the task

ANSWERED = {True: "Allowed.", False: "Not allowed."}


@contextlib.asynccontextmanager
async def filming(session: Session, sandbox: Sandbox, step: str) -> AsyncIterator[None]:
    async def now_and_then() -> None:
        for _ in range(MOST_PER_STEP):
            await asyncio.sleep(EVERY_S)
            await take_picture(session, sandbox, step)

    camera = asyncio.create_task(now_and_then())
    try:
        yield
    finally:
        camera.cancel()
    await take_picture(session, sandbox, step)


async def take_picture(session: Session, sandbox: Sandbox, step: str) -> None:
    try:
        async with asyncio.timeout(PATIENCE_S):
            picture = await sandbox.screenshot(session.browser)
    except (SandboxError, TimeoutError, OSError):
        return
    looks = hashlib.sha256(picture).hexdigest()
    if picture and looks != session.looks:
        session.looks = looks
        session.emit("picture", step=step, image=session.keep_picture(picture))


def scenes(task: Session) -> list[dict[str, Any]]:
    """The film of a task, with everything that its helpers have done, in the order of time."""
    found = [scene for session in (task, *task.helpers) for scene in _of_one(session, task)]
    found.sort(key=lambda scene: scene["time"])
    start = found[0]["time"] if found else 0
    for scene in found:
        scene["at"] = round(scene.pop("time") - start, 1)
    return found


def _used(code: str, page: str) -> str:
    """The element that a step uses, as the agent saw it on the page: [5] button "Buy now"."""
    number = re.search(r"\(\D{0,3}(\d+)", code)
    element = number and re.search(rf'\[{number[1]}\] \w+ "[^"\n]*', page)
    return element[0] if element else ""


def _of_one(session: Session, task: Session) -> list[dict[str, Any]]:
    number = task.helpers.index(session) + 1 if session is not task else 0
    found: list[dict[str, Any]] = []
    steps: dict[str, dict[str, Any]] = {}
    page = ""

    def add(event: dict[str, Any], kind: str, text: str, image: str = "", code: str = "") -> None:
        picture = f"sessions/{session.id}/images/{image}" if image else ""
        found.append({
            "time": event["time"], "kind": kind, "text": text, "image": picture, "code": code,
            "part": number, "title": session.title if number else "", "used": _used(code, page),
        })  # fmt: skip

    for event in session.events:
        if event["type"] == "result":
            page = event["state"] or page
        match event["type"]:
            case "user" if not number:
                add(event, "user", event["text"])
            case "planned" if event["approved"]:
                add(event, "user", "Agreed to the plan.")
            case "code" if event["by"] != "user":
                add(event, "step", headline(event["code"]), code=event["code"])
                steps[event["id"]] = found[-1]
            case "picture" if event["step"] in steps:
                step = steps[event["step"]]
                # The step itself is shown with what came of it, not with what was there before.
                if step["image"]:
                    add(event, "step", step["text"], event["image"], step["code"])
                else:
                    step["image"] = f"sessions/{session.id}/images/{event['image']}"
            case "result" if event["images"] and event["id"] in steps:
                step = steps[event["id"]]  # from before every step had its picture
                step["image"] = (
                    step["image"] or f"sessions/{session.id}/images/{event['images'][-1]}"
                )
            case "ask":
                add(event, "you", event["question"])
            case "answer":
                add(event, "user", event["text"])
            case "hold":
                add(event, "you", held_question(event))
            case "decision":
                add(event, "user", event["text"] or ANSWERED[bool(event["approved"])])
            case "sign_in":
                add(event, "sign_in", f"Signs in to {event['site']}")
            case "tool":
                add(event, "tool", f"{event['title']}, {event['service']}")
            case "source":
                add(event, "source", f"“{event['quote']}”", event["image"])
            case "notice" if event["level"] == "error":
                add(event, "trouble", event["text"])
            case "reply" if event["final"]:
                add(event, "report" if number else "answer", event["text"])
    return found
