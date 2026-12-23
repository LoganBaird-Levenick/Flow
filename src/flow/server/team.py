"""Several agents on one task: the lead hands out parts, helpers do them at the same time."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from .agent import Agent
from .fleet import Fleet
from .sessions import Session, SessionStore
from .sources import renumber

HELPER_MESSAGE = """\
You are one of several agents that work on a larger task at the same time, each in a browser \
of its own.

<background>
The whole task, which is not yours to do:
{task}
{others}</background>

<your_part>
{part}
</your_part>

Do only your part. As soon as you have what it asks for, stop and answer. The answer goes to the \
agent that puts everything together, not to the user: give the facts it needs, complete and \
short, each with the mark of its source from cite(). Say plainly what you could not find."""


class Team:
    def __init__(
        self, store: SessionStore, fleet: Fleet, agent: Callable[[Session], Agent]
    ) -> None:
        self.store = store
        self.fleet = fleet
        self.agent = agent

    async def delegate(self, lead: Session, call: str, parts: list[tuple[str, str]]) -> str:
        """Have the parts done, as many at a time as the task has browsers."""
        helpers = [self.store.create_helper(lead, title) for title, _ in parts]
        shown = [{"session": h.id, "title": h.title} for h in helpers]
        lead.emit("delegate", id=call, parts=shown)
        gate = asyncio.Semaphore(lead.browsers)
        whole = "\n\n".join(lead.user_messages[-3:])

        async def work(helper: Session, part: str) -> None:
            others = "; ".join(h.title for h in helpers if h is not helper)
            others = f"Other agents do these parts: {others[:1000]}\n" if others else ""
            message = HELPER_MESSAGE.format(task=whole, others=others, part=part)
            try:
                async with gate:
                    await self.agent(helper).run(message)
            except asyncio.CancelledError:  # while it was waiting for its turn
                helper.end("stopped")

        self.fleet.release(lead)  # its browser is one of those that the helpers use
        for helper, (_, part) in zip(helpers, parts, strict=True):
            helper.set_status("queued")
            helper.task = asyncio.create_task(work(helper, part), name=f"helper-{helper.id}")
        tasks = [helper.task for helper in helpers if helper.task]
        try:
            await asyncio.wait(tasks)
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            await asyncio.wait(tasks)
            raise
        finally:
            lead.emit("delegated", id=call)
        await self.fleet.reclaim(lead)
        return "\n\n".join(self._report(n, h, lead) for n, h in enumerate(helpers, 1))

    @staticmethod
    def _report(number: int, helper: Session, lead: Session) -> str:
        outcome = {
            "done": "",
            "stopped": "The user stopped this part. Do not start it again.",
            "failed": f"This part failed: {helper.trouble or 'unknown reason'}",
        }[helper.outcome or "failed"]
        answer = helper.conclusion
        if answer:
            answer = renumber(answer, lead.adopt_sources(helper, answer))
        text = "\n".join(t for t in (outcome, answer) if t) or "(no answer)"
        return f'<part number="{number}" title="{helper.title}">\n{text}\n</part>'
