"""One page a day with everything that the routines have found, and one alert that brings it."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .languages import say
from .personal import body_of
from .problems import Problem
from .routines import clean_schedule, next_time

if TYPE_CHECKING:
    from .app import Server

LOOK_BACK_DAYS = 60


def _zone(name: Any) -> str:
    try:
        return ZoneInfo(str(name or "UTC")).key
    except (ZoneInfoNotFoundError, ValueError):
        raise Problem(f"There is no time zone {name!r}.") from None


class Daily:
    def __init__(self, server: Server) -> None:
        self.server = server

    def routes(self) -> list[Route]:
        return [
            Route("/api/today", self.get),
            Route("/api/today", self.put, methods=["PUT"]),
        ]

    async def get(self, request: Request) -> JSONResponse:
        zone = _zone(request.query_params.get("zone"))
        try:
            day = date.fromisoformat(request.query_params.get("day") or "")
        except ValueError:
            day = datetime.now(ZoneInfo(zone)).date()
        return JSONResponse(self.page(day, zone) | {"alert": self.public()})

    async def put(self, request: Request) -> JSONResponse:
        """When the page is to be sent, or that it is not."""
        body = await body_of(request)
        settings = self.server.settings
        if body.get("time"):
            schedule, zone = clean_schedule({"time": body["time"]}), _zone(body.get("zone"))
            due = next_time(schedule, zone, time.time())
            settings.daily = {"time": schedule["time"], "zone": zone, "next": due}
        else:
            settings.daily = {}
        settings.save()
        return JSONResponse(self.public())

    def public(self) -> dict[str, Any]:
        return {k: v for k, v in self.server.settings.daily.items() if k != "next"}

    # -- the page -------------------------------------------------------------------------

    def page(self, day: date, zone: str) -> dict[str, Any]:
        where = ZoneInfo(zone)
        start = datetime(day.year, day.month, day.day, tzinfo=where).timestamp()
        next = day + timedelta(days=1)
        end = datetime(next.year, next.month, next.day, tzinfo=where).timestamp()
        routines, days = [], set()
        store = self.server.routines.store
        for routine in store.routines.values():
            entries = list(store.history.read(routine.id, start - LOOK_BACK_DAYS * 86400))
            days |= {datetime.fromtimestamp(e["time"], where).date() for e in entries}
            runs = [e for e in entries if start <= e["time"] < end]
            if not runs:
                continue
            done = [e for e in runs if e["outcome"] == "done"]
            latest = done[-1] if done else None
            routines.append({
                "id": routine.id, "title": routine.title, "runs": len(runs),
                "last": runs[-1]["time"], "session": runs[-1]["session"],
                "value": latest and latest.get("value"), "text": latest and latest.get("text"),
                "changes": [
                    {"time": e["time"], "session": e["session"], "text": e["summary"]}
                    for e in done if e["changed"]
                ],
                "trouble": runs[-1]["summary"] if runs[-1]["outcome"] != "done" else "",
            })  # fmt: skip
        # What has news comes first, then what did not work.
        routines.sort(key=lambda r: (not r["changes"], not r["trouble"], -r["last"]))
        before, after = [d for d in days if d < day], [d for d in days if d > day]
        return {
            "day": day.isoformat(), "routines": routines,
            "before": max(before).isoformat() if before else "",
            "after": min(after).isoformat() if after else "",
        }  # fmt: skip

    # -- the alert ------------------------------------------------------------------------

    def start_due(self, now: float) -> None:
        daily = self.server.settings.daily
        if not daily or daily["next"] > now:
            return
        since = daily.get("last", now - 86400)
        schedule = {"time": daily["time"], "days": list(range(7))}
        self.server.settings.daily |= {
            "next": next_time(schedule, daily["zone"], now), "last": now,
        }  # fmt: skip
        self.server.settings.save()
        if text := self.as_text(since):
            day = datetime.fromtimestamp(now, ZoneInfo(daily["zone"])).date()
            self.server.alerts.send("What your routines found", text, None, page=f"today/{day}")

    def as_text(self, since: float) -> str:
        """What is new since then, short enough for a phone."""
        lines = []
        store = self.server.routines.store
        for routine in store.routines.values():
            entries = list(store.history.read(routine.id, since))
            news = [e["summary"] for e in entries if e["outcome"] == "done" and e["changed"]]
            if news:
                more = f" (+ {len(news) - 1})" if len(news) > 1 else ""
                lines.append(f"{routine.title}: {news[-1].splitlines()[0][:200]}{more}")
            elif entries and entries[-1]["outcome"] != "done":
                wrong = say("did not work the last time", self.server.settings.language)
                lines.append(f"{routine.title}: {wrong}")
        return "\n".join(lines)
