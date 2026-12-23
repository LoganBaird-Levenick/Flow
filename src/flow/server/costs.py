"""What models read and write for a task, what that costs, and where to stop.

Prices are in US dollars, as all providers name them that way. Models on this computer are free.
A price comes from what the user has entered, from the provider's list if it has one, or from the
table below. If there is none, only tokens are counted.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import re
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .choices import clean_budget
from .config import Settings
from .models import Capabilities, ChatModel, Delta, Message, ModelConfig, Reply, Tool, Usage

if TYPE_CHECKING:
    from .sessions import Session

WRITING_TO_CACHE = 1.25  # times the price of input, at Anthropic
MONTHS_KEPT = 24

# Per million tokens: input, output, input that was in the cache. As of December 2026.
CLAUDE = {
    "claude-fable-5-2": (8, 40, 0.2), "claude-fable-5-1": (10, 50, 0.25),
    "claude-fable-5": (10, 50, 1), "claude-opus-5-6": (4, 20, 0.2), "claude-opus-5-5": (4, 20, 0.2),
    "claude-opus-5": (5, 25, 0.5), "claude-opus-4-8": (5, 25, 0.5), "claude-opus-4-7": (5, 25, 0.5),
    "claude-opus-4-6": (5, 25, 0.5), "claude-sonnet-5-6": (2, 10, 0.1),
    "claude-sonnet-5-5": (2, 10, 0.1), "claude-sonnet-5": (2, 10, 0.2),
    "claude-sonnet-4-6": (3, 15, 0.3), "claude-haiku-5-5": (0.1, 0.5, 0.01),
    "claude-haiku-4-5": (1, 5, 0.1),
}  # fmt: skip
LONG_PROMPT, LONG_PROMPT_TIMES = 100_000, 5  # Haiku 5.5 costs more above that size


def is_local(config: ModelConfig) -> bool:
    """Whether a model runs on this computer or at home, where nobody sends a bill."""
    if not config.base_url:
        return config.provider == "ollama"
    host = urlsplit(config.base_url).hostname or ""
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(host).is_private
    return "." not in host or host.endswith((".internal", ".local", ".lan", ".home.arpa"))


def cost_of(config: ModelConfig, usage: Usage, listed: Sequence[float] | None) -> float | None:
    """In dollars, or None if nobody knows the price."""
    if config.price_input is not None or config.price_output is not None:
        fresh = config.price_input or 0
        cached = fresh if config.price_cached is None else config.price_cached
        prices: Sequence[float] = (fresh, config.price_output or 0, cached)
    elif is_local(config):
        return 0.0
    elif usage.cost is not None:
        return usage.cost
    elif listed:
        prices = listed
    elif config.provider == "anthropic" and not config.base_url:
        prices = CLAUDE.get(re.sub(r"-\d{8}$", "", config.model), ())
        if config.model.startswith("claude-haiku-5-5") and usage.input_tokens > LONG_PROMPT:
            prices = [price * LONG_PROMPT_TIMES for price in prices]
    else:
        prices = ()
    if not prices:
        return None
    fresh = usage.input_tokens - usage.cached - usage.written
    fresh += usage.written * WRITING_TO_CACHE
    millions = fresh * prices[0] + usage.output_tokens * prices[1] + usage.cached * prices[2]
    return millions / 1_000_000


def dollars(amount: float) -> str:
    """$0.42, $12.30, and $0.004 for what is less than a cent."""
    return f"${amount:,.2f}" if amount >= 0.01 or not amount else f"${amount:.2g}"


class Metered:
    """A model whose use is counted for a task."""

    def __init__(self, model: ChatModel, costs: Costs, session: Session) -> None:
        self.model = model
        self.config = model.config
        self.costs = costs
        self.session = session
        self.listed: Sequence[float] | None = None

    async def capabilities(self) -> Capabilities:
        capabilities = await self.model.capabilities()
        self.listed = capabilities.price
        return capabilities

    async def close(self) -> None:
        await self.model.close()

    async def stream(
        self, system: str, messages: Sequence[Message], tools: Sequence[Tool]
    ) -> AsyncIterator[Delta | Reply]:
        async with contextlib.aclosing(self.model.stream(system, messages, tools)) as events:
            async for event in events:
                if isinstance(event, Reply):
                    cost = cost_of(self.config, event.usage, self.listed)
                    self.costs.note(self.session, self.config, event.usage, cost)
                    event = replace(event, usage=replace(event.usage, cost=cost))
                yield event


class Costs:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.file = settings.data_dir / "costs.json"
        self.months: dict[str, dict[str, dict[str, float]]] = {}
        with contextlib.suppress(OSError, ValueError):
            self.months = json.loads(self.file.read_text())

    @property
    def month(self) -> str:
        return time.strftime("%Y-%m")

    def note(self, session: Session, config: ModelConfig, usage: Usage, cost: float | None) -> None:
        if not usage.input_tokens and not usage.output_tokens:
            return
        for one in (session, session.lead):
            if one is not None:
                one.tokens["input"] = one.tokens.get("input", 0) + usage.input_tokens
                one.tokens["output"] = one.tokens.get("output", 0) + usage.output_tokens
                one.cost += cost or 0
                if cost is None:
                    one.tokens["unpriced"] = 1
        models = self.months.setdefault(self.month, {})
        total = models.setdefault(config.label, {"input": 0, "output": 0, "cost": 0})
        total["input"] += usage.input_tokens
        total["output"] += usage.output_tokens
        total["cost"] += cost or 0
        if cost is None:
            total["unpriced"] = 1
        for old in sorted(self.months)[:-MONTHS_KEPT]:
            del self.months[old]
        partial = self.file.with_suffix(".part")
        partial.write_text(json.dumps(self.months))
        partial.replace(self.file)

    def spent(self) -> float:
        """In this month, for all tasks."""
        return sum(model["cost"] for model in self.months.get(self.month, {}).values())

    # -- limits ---------------------------------------------------------------------------

    def limit_for(self, session: Session) -> float:
        task = session.lead or session
        return task.budget or self.settings.limits.get("task", 0)

    def reached(self, session: Session) -> dict[str, Any] | None:
        """The limit that keeps a task from going on, if there is one."""
        task = session.lead or session
        most = self.settings.limits.get("month", 0)
        if most and self.spent() >= most:
            text = (
                f"The limit of {dollars(most)} for all models in this month is reached. "
                "You can raise it in the settings, under Models."
            )
            return {"kind": "month", "limit": most, "cost": self.spent(), "text": text}
        most = self.limit_for(session)
        if most and task.cost >= most:
            text = f"This task has reached its limit of {dollars(most)} for the model."
            return {"kind": "task", "limit": most, "cost": task.cost, "text": text}
        return None

    def set_limits(self, values: dict[str, Any]) -> None:
        for name in ("task", "month"):
            if name in values:
                self.settings.limits[name] = clean_budget(values[name])
        self.settings.save()

    def public(self) -> dict[str, Any]:
        return {"month": self.month, "months": self.months, "spent": self.spent()}
