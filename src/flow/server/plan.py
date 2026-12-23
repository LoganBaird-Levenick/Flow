"""Plan first: what the agent is going to do, for the user to agree to or to change.

The plan is made in a conversation of its own, before any browser is taken. So it works with every
model, and a plan that was turned down leaves no trace in the history.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .models.base import ChatModel, Usage
from .review import ask, shortened

MOST_STEPS = 12
STEP_SIZE = 400
PATIENCE_S = 180  # a model on an ordinary processor takes its time

SYSTEM = """\
A user gives you a task that you will do in a web browser, with Python at hand. Before you start, \
tell the user how you will go about it, so that they can correct you. You have not seen any page \
yet.

Answer with a numbered list of 2 to 7 steps and nothing else. Each step is one short, plain \
sentence: which site, what you do there, what you take from it. Name sites if the user did or if \
they are obvious. If something will be sent, bought, booked, published or deleted, say so in a \
step of its own. The last step says what the user gets. Write in the language of the task.

If you cannot start without knowing something, add one last line: QUESTION and what you need to \
know. Do not ask what you can find out yourself."""
CHANGE = """

<your_plan>
{plan}
</your_plan>

<user_says>
{remark}
</user_says>

Write the whole plan again, changed as the user says."""
AGREED = """\
{text}

<plan>
The user has read this plan and agreed to it:
{plan}
</plan>
Follow it. If a step turns out not to work, find another way to the same goal, and say so at the \
end. Ask before you do something that matters and is not in the plan."""

LINE = re.compile(r"^\s*(?:\d+\s*[.):]|[-–•*])\s*(.+)$")
QUESTION = re.compile(r"^\W*QUESTION\b\W*(.*)$", re.IGNORECASE)


@dataclass
class Plan:
    steps: list[str] = field(default_factory=list)
    question: str = ""

    def __str__(self) -> str:
        return "\n".join(f"{n}. {step}" for n, step in enumerate(self.steps, 1))


def read(text: str) -> Plan:
    """The steps in an answer, however the model has numbered them."""
    plan, plain = Plan(), []
    for line in text.splitlines():
        if not line.strip():
            continue
        if found := QUESTION.match(line):
            plan.question = found[1].strip()[:STEP_SIZE]
        elif found := LINE.match(line):
            plan.steps.append(found[1].strip())
        elif plan.steps and line[:1].isspace():
            plan.steps[-1] += f" {line.strip()}"
        else:
            plain.append(line.strip())
    plan.steps = clean(plan.steps or plain)
    return plan


def clean(steps: Any) -> list[str]:
    """Also for a plan that the user has changed."""
    if not isinstance(steps, list):
        return []
    texts = [" ".join(str(step).split())[:STEP_SIZE] for step in steps]
    return [text for text in texts if text][:MOST_STEPS]


async def make(
    connect: Callable[[], Awaitable[ChatModel]], asked: Sequence[str], browsers: int = 1,
    before: Plan | None = None, remark: str = "",
) -> tuple[Plan, Usage]:  # fmt: skip
    question = f"<task>\n{shortened(asked)}\n</task>"
    if browsers > 1:
        question += f"\nYou can work on up to {browsers} parts at the same time."
    if before is not None:
        question += CHANGE.format(plan=before, remark=remark)
    text, usage = await ask(connect, SYSTEM, question, PATIENCE_S)
    return read(text), usage
