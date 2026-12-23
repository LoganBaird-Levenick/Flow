"""Tabs that are frozen, because a script in them never ends or a dialog waits for an answer.

Playwright waits for every tab when it connects, so a single one of these keeps the agent out.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import urllib.request

from .devtools import FAILURES, DevTools

log = logging.getLogger("flow.frozen")

PATIENCE_S = 5  # for a tab, after a new one has answered
SLOWEST_S = 20  # a computer on which even a new tab takes longer is slow. Nothing is frozen then.


def _address(url: str) -> str:
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct.open(f"{url}/json/version", timeout=SLOWEST_S) as reply:
        return json.load(reply)["webSocketDebuggerUrl"]


async def _wait_for(chrome: DevTools, tab: str) -> None:
    attached = await chrome.send("Target.attachToTarget", {"targetId": tab, "flatten": True})
    await chrome.send(
        "Runtime.evaluate", {"expression": "1"}, session=attached["sessionId"], timeout=60
    )


async def close_frozen(url: str) -> list[str]:
    """Close the tabs that do not answer although a new one does. Returns their addresses."""
    async with DevTools(await asyncio.to_thread(_address, url)) as chrome:
        found = (await chrome.send("Target.getTargets"))["targetInfos"]
        tabs = {target["targetId"]: target["url"] for target in found if target["type"] == "page"}
        new = (
            await chrome.send("Target.createTarget", {"url": "about:blank", "background": True})
        )["targetId"]
        waiting = {tab: asyncio.create_task(_wait_for(chrome, tab)) for tab in (*tabs, new)}
        frozen: list[str] = []
        try:
            began = time.monotonic()
            await asyncio.wait([waiting[new]], timeout=SLOWEST_S)
            if waiting[new].done() and not waiting[new].exception():
                took = time.monotonic() - began
                await asyncio.wait(waiting.values(), timeout=max(PATIENCE_S, 4 * took))
                frozen = [tab for tab in tabs if not waiting[tab].done()]
        finally:
            for task in waiting.values():
                task.cancel()
            await asyncio.gather(*waiting.values(), return_exceptions=True)
        # Without any tab, Chrome would quit.
        for tab in frozen if len(frozen) == len(tabs) else [*frozen, new]:
            with contextlib.suppress(*FAILURES):
                await chrome.send("Target.closeTarget", {"targetId": tab})
        await _gone(chrome, frozen)
    if frozen:
        log.info("closed %d tabs that were frozen", len(frozen))
    return [tabs[tab] for tab in frozen]


async def _gone(chrome: DevTools, tabs: list[str]) -> None:
    """Chrome gives such a tab a moment before it closes it."""
    for _ in range(40):
        found = (await chrome.send("Target.getTargets"))["targetInfos"]
        if not any(target["targetId"] in tabs for target in found):
            return
        await asyncio.sleep(0.25)
