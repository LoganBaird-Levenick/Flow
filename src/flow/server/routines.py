"""Tasks that repeat.

The first time, the agent does the task and then writes a script that does it again. From then
on the script runs by itself, without a model: in seconds, for free, and the same way each time.
Only if the script fails, because a site has changed, does the agent come back, do the task and
repair the script. What the script reports is compared with the last time, so that the user
hears about it when something has changed.
"""

from __future__ import annotations

import asyncio
import calendar
import contextlib
import json
import logging
import re
import time
import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .alerts import Alerts
from .choices import choices_of, chosen
from .problems import Problem
from .sandbox import CellResult, SandboxError
from .sessions import Session
from .steps import Steps

if TYPE_CHECKING:
    from .app import Server

log = logging.getLogger("flow.routines")

KEEP_RUNS = 30
MAX_ATTEMPTS = 3  # at writing a script, before the agent just does the task each time
SCRIPT_TIME_S = 600
# The user's own browser may be the one that is used. It should look the same afterwards.
OPEN_TAB = 'before_ = list(context.pages)\ngoto("about:blank", new_tab=True)'
CLOSE_TABS = "for tab_ in list(context.pages):\n    if tab_ not in before_: tab_.close()"
NOTIFY = ("changes", "always", "failures")
KEYS = ("id", "url", "link", "href", "sku", "name", "title", "product", "company")


class RoutineError(Problem):
    pass


@dataclass
class Routine:
    id: str
    title: str
    task: str  # what to do, in the user's words
    script: str = ""  # Python that does it, or nothing if the agent has to
    schedule: dict[str, Any] | None = None  # None: only when the user says so
    zone: str = "UTC"
    enabled: bool = True
    notify: str = "changes"
    browsers: int = 1
    logins: bool = True
    sites: list[str] = field(default_factory=list)
    login_sites: list[str] = field(default_factory=list)
    use_sites: list[str] = field(default_factory=list)
    spend: str = ""
    budget: float = 0
    approve: str = "important"
    model: str = ""
    allowed: list[str] = field(default_factory=list)  # clicks that need no question any more
    created: float = field(default_factory=time.time)
    next_run: float = 0
    attempts: int = 0  # at writing a script
    sign_in: list[str] = field(default_factory=list)  # sites it needs saved logins for
    value: Any = None  # what the last run reported
    last_alert: str = ""
    runs: list[dict[str, Any]] = field(default_factory=list)  # the latest one last

    def public(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if k not in ("value", "attempts")}


# -- when -------------------------------------------------------------------------------------


def clean_schedule(data: Any) -> dict[str, Any] | None:
    """{"every": minutes} or {"time": "08:00", "days": [0, …]} or {"time": …, "day": 1}."""
    if not data:
        return None
    try:
        if data.get("every"):
            minutes = int(data["every"])
            if not 5 <= minutes <= 7 * 24 * 60:
                raise RoutineError("The shortest interval is 5 minutes, the longest a week.")
            return {"every": minutes}
        at = datetime.strptime(str(data["time"]), "%H:%M").strftime("%H:%M")
        if data.get("day"):
            day = int(data["day"])
            if not 1 <= day <= 31:
                raise RoutineError("The day of the month is between 1 and 31.")
            return {"time": at, "day": day}
        days = sorted({int(day) for day in data.get("days") or range(7)})
        if not all(0 <= day <= 6 for day in days):
            raise RoutineError("The days are numbers from 0, Monday, to 6.")
        return {"time": at, "days": days}
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        if isinstance(error, RoutineError):
            raise
        raise RoutineError("This is not a schedule.") from None


def next_time(schedule: dict[str, Any] | None, zone: str, after: float) -> float:
    """When a schedule comes round again. Follows the clocks of its time zone."""
    if schedule is None:
        return 0
    if every := schedule.get("every"):
        return after + every * 60
    now = datetime.fromtimestamp(after, ZoneInfo(zone))
    hour, minute = map(int, schedule["time"].split(":"))
    for offset in range(63):
        day = now.date() + timedelta(days=offset)
        if wanted := schedule.get("day"):
            if day.day != min(wanted, calendar.monthrange(day.year, day.month)[1]):
                continue
        elif day.weekday() not in schedule["days"]:
            continue
        at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo(zone))
        if at.timestamp() > after:
            return at.timestamp()
    raise AssertionError("every month has such a day")


# -- what has changed -------------------------------------------------------------------------


def _short(value: Any, limit: int = 80) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _name(row: Any) -> str:
    if not isinstance(row, dict):
        return _short(row)
    for key in ("title", "name", "product", "company", *row):
        if value := next((v for k, v in row.items() if k.lower() == key.lower()), None):
            return _short(value)
    return _short(row)


def _by_key(old: list[Any], new: list[Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Rows by what identifies them, if there is a column for that."""
    rows = [*old, *new]
    if not rows or not all(isinstance(row, dict) for row in rows):
        return None
    for wanted in KEYS:
        key = next((k for k in rows[0] if k.lower() == wanted), None)
        if key is None or not all(row.get(key) not in (None, "") for row in rows):
            continue
        before, after = ({_short(row[key], 500): row for row in side} for side in (old, new))
        if len(before) == len(old) and len(after) == len(new):
            return before, after
    return None


def changes(old: Any, new: Any) -> list[str]:
    """What is different, one line each. Nothing if there was no result before."""
    if old is None or old == new:
        return []
    if isinstance(old, list) and isinstance(new, list):
        if pair := _by_key(old, new):
            before, after = pair
            lines = [f"New: {_name(after[k])}" for k in after if k not in before]
            for key in after.keys() & before.keys():
                fields_changed = [
                    f"{name} {_short(before[key].get(name), 40)} → {_short(value, 40)}"
                    for name, value in after[key].items()
                    if before[key].get(name) != value
                ]
                if fields_changed:
                    lines.append(f"{_name(after[key])}: {', '.join(fields_changed)}")
            return lines + [f"Gone: {_name(before[k])}" for k in before if k not in after]
        known = {json.dumps(row, sort_keys=True) for row in old}
        now = {json.dumps(row, sort_keys=True) for row in new}
        lines = [f"New: {_name(r)}" for r in new if json.dumps(r, sort_keys=True) not in known]
        lines += [f"Gone: {_name(r)}" for r in old if json.dumps(r, sort_keys=True) not in now]
        return lines  # the order alone does not matter
    if isinstance(old, dict) and isinstance(new, dict):
        return [
            f"{name}: {_short(old.get(name))} → {_short(new.get(name))}"
            for name in dict.fromkeys([*new, *old])
            if old.get(name) != new.get(name)
        ]
    return [f"{_short(old)} → {_short(new)}"]


def as_markdown(value: Any) -> str:
    """A result for people."""

    def cell(item: Any) -> str:
        text = "" if item is None else item if isinstance(item, str) else json.dumps(item)
        text = " ".join(text.split()).replace("|", "\\|")
        return f"<{text}>" if text.startswith("http") else text

    if isinstance(value, list) and value and all(isinstance(row, dict) for row in value):
        names = list(dict.fromkeys(name for row in value for name in row))
        lines = [f"| {' | '.join(map(cell, names))} |", f"|{'---|' * len(names)}"]
        lines += [f"| {' | '.join(cell(r.get(n)) for n in names)} |" for r in value[:200]]
        rest = f"\n\n… and {len(value) - 200} more" if len(value) > 200 else ""
        return "\n".join(lines) + rest
    if isinstance(value, list):
        return "\n".join(f"- {cell(item)}" for item in value[:200]) or "Nothing found."
    if isinstance(value, dict):
        return "\n".join(f"- **{cell(name)}**: {cell(item)}" for name, item in value.items())
    return value if isinstance(value, str) else json.dumps(value)


# -- on disk ----------------------------------------------------------------------------------


class RoutineStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.routines: dict[str, Routine] = {}
        root.mkdir(parents=True, exist_ok=True)
        self.known = {f.name for f in fields(Routine)}
        for file in sorted(root.glob("*.json")):
            with contextlib.suppress(OSError, ValueError, TypeError):
                data = json.loads(file.read_text())
                routine = Routine(**{k: v for k, v in data.items() if k in self.known})
                self.routines[routine.id] = routine

    def save(self, routine: Routine) -> None:
        self.routines[routine.id] = routine
        partial = self.root / f"{routine.id}.part"
        partial.write_text(json.dumps(asdict(routine)))
        partial.replace(self.root / f"{routine.id}.json")

    def delete(self, id: str) -> None:
        self.routines.pop(id, None)
        (self.root / f"{id}.json").unlink(missing_ok=True)

    def export(self) -> list[dict[str, Any]]:
        """For a backup. The runs stay here, with the tasks they were."""
        return [asdict(routine) | {"runs": []} for routine in self.routines.values()]

    def restore(self, saved: list[dict[str, Any]]) -> int:
        for data in saved:
            routine = Routine(**{k: v for k, v in data.items() if k in self.known})
            routine.next_run = next_time(routine.schedule, routine.zone, time.time())
            if current := self.routines.get(routine.id):
                routine.runs = current.runs
            self.save(routine)
        return len(saved)

    def edit(self, data: dict[str, Any], id: str = "") -> Routine:
        """Create a routine, or change what the user can change."""
        routine = self.routines.get(id)
        new = routine is None
        if routine is None:
            task = str(data.get("task") or "").strip()
            if not task:
                raise RoutineError("Say what the routine should do.")
            routine = Routine(id=uuid.uuid4().hex[:12], title="", task=task)
        before = (routine.task, routine.schedule, routine.zone, routine.enabled)
        for name in ("title", "task", "script"):
            if name in data:
                setattr(routine, name, str(data[name] or "").strip())
        if not routine.task:
            raise RoutineError("Say what the routine should do.")
        if not routine.title:
            first = routine.task.splitlines()[0]
            routine.title = first if len(first) <= 60 else first[:59] + "…"
        for name, value in chosen(data).items():
            setattr(routine, name, value)
        if "enabled" in data:
            routine.enabled = bool(data["enabled"])
        if data.get("allowed") == []:  # it can only be taken back here, not given
            routine.allowed = []
        if "notify" in data:
            routine.notify = data["notify"] if data["notify"] in NOTIFY else "changes"
        if "schedule" in data:
            routine.schedule = clean_schedule(data["schedule"])
        if zone := data.get("zone"):
            try:
                routine.zone = ZoneInfo(str(zone)).key
            except (ZoneInfoNotFoundError, ValueError):
                raise RoutineError(f"There is no time zone {zone!r}.") from None
        if not new and routine.task != before[0] and "script" not in data:
            routine.script, routine.attempts, routine.value = "", 0, None  # it is another task
        if new or (routine.task, routine.schedule, routine.zone, routine.enabled) != before:
            routine.next_run = next_time(routine.schedule, routine.zone, time.time())
        self.save(routine)
        return routine


# -- running ----------------------------------------------------------------------------------

LEARN = """\
The user wants this to happen again and again, as a routine. Write a Python script that does the \
whole task by itself, from start to end, and save it with the tool `save_script`.

The script starts in an empty browser tab, in a new REPL without your variables. It must:
- open every page itself with goto(url), and find things with Playwright locators, links() or \
read(). Do not use click(id), fill(id) or other functions with ids: ids differ every time.
- end with report(value), where value is what the user wants to know: a list of dicts with the \
same keys each time, or a short text or a number. Flow compares it with the last time to notice \
changes, so leave out what differs each time without being of interest, such as the time.
- raise an error if it cannot find what it needs. Then you are called to repair it.
- if the user wants to hear about something only under a condition, such as a price below a \
limit, call report(value, alert="a short message") when it is true, and report(value) if not.

If the task needs a judgement or a text of yours every time, a script cannot do it. Then do not \
save one, and say so."""

AGAIN = """\
This is a routine: it runs again and again, and the user is probably not there. Do not ask \
questions unless there is no other way."""

REPAIR = """\
The script that does this has failed. Most likely a page has changed. Find out why, do the task, \
and save a corrected script with `save_script`.

The script:
```
{script}
```
What happened:
{trouble}"""

LAST_TIME = """\
Last time, your answer was:
{answer}

If nothing the user would care about is different now, begin your answer with "No change."."""


class Routines:
    """Starts routines when they are due, and deals with what they report."""

    def __init__(self, server: Server, alerts: Alerts) -> None:
        self.server = server
        self.alerts = alerts
        self.store = RoutineStore(server.settings.data_dir / "routines")
        self.running: dict[str, Session] = {}
        self.reports: dict[str, dict[str, Any]] = {}  # session id -> what its script reported

    # -- time -----------------------------------------------------------------------------

    async def keep_time(self) -> None:
        while True:
            try:
                self.start_due(time.time())
            except Exception:
                log.exception("could not start a routine")
            await asyncio.sleep(15)

    def start_due(self, now: float) -> None:
        """Start what is due. A run that was missed while the computer slept happens once."""
        for routine in list(self.store.routines.values()):
            if not (routine.enabled and routine.next_run and routine.next_run <= now):
                continue
            routine.next_run = next_time(routine.schedule, routine.zone, now)
            self.store.save(routine)
            if routine.id not in self.running:
                self.run(routine)

    # -- a run ----------------------------------------------------------------------------

    def run(self, routine: Routine) -> Session:
        if routine.id in self.running:
            raise RoutineError("This routine is running already.")
        session = self.server.store.create(
            title=routine.title, origin="routine", routine=routine.id,
            allowed=list(routine.allowed), **choices_of(routine),
        )  # fmt: skip
        session.emit("user", text=routine.task)
        session.user_messages.append(routine.task)
        self.running[routine.id] = session
        session.set_status("running")
        session.task = asyncio.create_task(self._work(routine, session), name=session.id)
        session.task.add_done_callback(lambda _: self._over(routine))
        return session

    def _over(self, routine: Routine) -> None:
        self.running.pop(routine.id, None)
        self.server.fleet.wake()

    async def _work(self, routine: Routine, session: Session) -> None:
        how, trouble = "script", ""
        try:
            if routine.script:
                trouble = await self._replay(routine, session)
            if not routine.script or trouble:
                how = "agent"
                await self.server.agent(session).run(self._instructions(routine, trouble))
                await self._drain(session)
        finally:
            if session.outcome == "stopped":
                self._record(routine, session, how, "Stopped", False)
            else:
                self._conclude(routine, session, how)

    async def _drain(self, session: Session) -> None:
        while session.inbox:  # what the user said while the last answer was being written
            text = "\n\n".join(session.inbox)
            session.inbox.clear()
            await self.server.agent(session).run(text)

    def _instructions(self, routine: Routine, trouble: str) -> str:
        parts = [routine.task, AGAIN]
        if trouble:
            parts.append(REPAIR.format(script=routine.script, trouble=trouble))
        elif self.may_learn(routine):
            parts.append(f"When you have done it once: {LEARN}")
        if last := self._last_answer(routine):
            parts.append(LAST_TIME.format(answer=last[:4000]))
        return "\n\n".join(parts)

    @staticmethod
    def may_learn(routine: Routine) -> bool:
        return routine.attempts < MAX_ATTEMPTS

    def _last_answer(self, routine: Routine) -> str:
        for run in reversed(routine.runs):
            session = self.server.store.get(run["session"])
            if run["outcome"] == "done" and session and session.conclusion:
                return session.conclusion
        return ""

    async def _replay(self, routine: Routine, session: Session) -> str:
        """Run the script. Returns what went wrong, for the agent."""
        session.begin()
        trouble = "It was stopped."
        try:
            async with self.server.fleet.use(session, photo=False):
                result = await self._run_script(session, routine.script)
                trouble = problem(result, routine.value)
                if trouble and routine.sign_in and session.logins:
                    for site in routine.sign_in:  # most likely it has been signed out
                        await self.server.steps(session).sign_in(f"again_{site}", site, "")
                    result = await self._run_script(session, routine.script)
                    trouble = problem(result, routine.value)
                with contextlib.suppress(SandboxError):
                    session.save_photo(await self.server.sandbox.screenshot(session.browser))
                    if not trouble:  # the agent may want to see where it got stuck
                        await self.server.steps(session).execute(CLOSE_TABS, observe=False)
        except asyncio.CancelledError:
            session.emit("notice", level="info", text="Stopped.")
            session.end("stopped")
            raise
        except SandboxError as error:
            trouble = str(error)
        except Exception as error:
            log.exception("a routine failed")
            trouble = f"{type(error).__name__}: {error}"
        if trouble:
            text = "The script did not work this time, so the agent takes over."
            session.emit("notice", level="info", text=text)
            return trouble
        self.reports[session.id] = result.reports[-1]
        text = as_markdown(result.reports[-1]["value"])
        session.emit("reply", text=text, thinking="", final=True, usage=None)
        session.end("done")
        return ""

    async def _run_script(self, session: Session, script: str) -> CellResult:
        with contextlib.suppress(SandboxError):  # as in a REPL that has just been started
            await self.server.sandbox.remove_kernel(session.id)
        steps: Steps = self.server.steps(session)
        await steps.execute(OPEN_TAB, observe=False)
        for _ in range(4):
            id = f"script_{len(session.events)}"
            session.emit("code", id=id, code=script, by="routine")
            result = await steps.execute(
                script, timeout=SCRIPT_TIME_S, observe=False, guard="words"
            )  # fmt: skip
            steps.show_result(id, result)
            await steps.settle_held(result, look=False)
            # If it was not allowed to open a page, it has stopped there. Now it may be.
            visits = [item["url"] for item in result.held if item["kind"] == "visit"]
            if result.status == "ok" or not any(map(steps.may_open, visits)):
                break
        return result

    # -- learning -------------------------------------------------------------------------

    async def save_script(self, session: Session, script: str) -> tuple[bool, str]:
        """Try a script that the agent wrote, and keep it if it works. For its tool."""
        routine = self.store.routines.get(session.routine)
        if routine is None:
            return False, "This is not a routine."
        result = CellResult()
        if _uses_ids(script):
            trouble = "It uses element ids, which are different every time. Use locators."
        else:
            result = await self._try(session, script)
            trouble = "" if result.held and result.status == "ok" else problem(result, None)
        if trouble:
            routine.attempts += 1
            self.store.save(routine)
            return False, f"The script was not saved. {trouble}"
        routine.script, routine.attempts = script, 0
        report = result.reports[-1] if result.reports else {"value": None, "alert": ""}
        if session.origin == "routine":
            self.reports[session.id] = report  # compared when the run is over
        else:  # made from a task that the user has just seen
            routine.value = report["value"]
        self.store.save(routine)
        shown = json.dumps(report["value"], ensure_ascii=False)
        return True, (
            "The script works and was saved. It reported: "
            f"{shown if len(shown) < 1500 else shown[:1500] + '…'}\n"
            "Now give the user the result, in the way they asked for it."
        )

    async def _try(self, session: Session, script: str) -> CellResult:
        sandbox, name = self.server.sandbox, f"{session.id}-trial"
        where = {"browser": session.browser, "observe": False}
        try:
            await sandbox.execute(name, OPEN_TAB, **where)
            rules = self.server.steps(session).rules("words")
            result = await sandbox.execute(
                name, script, timeout=SCRIPT_TIME_S, guard=rules, **where
            )  # fmt: skip
            for item in result.held:  # a trial does not buy anything
                if item["id"]:
                    await sandbox.decide(session.browser, item["id"], False)
            await sandbox.execute(name, CLOSE_TABS, **where)
            return result
        finally:
            with contextlib.suppress(SandboxError):
                await sandbox.remove_kernel(name)

    def note_allowed(self, session: Session, what: str) -> None:
        """The user said yes for the whole task. For a routine, that means every run."""
        routine = self.store.routines.get(session.routine)
        if routine and session.origin == "routine" and what not in routine.allowed:
            routine.allowed.append(what)
            self.store.save(routine)

    def note_sign_in(self, session: Session, site: str) -> None:
        routine = self.store.routines.get(session.routine)
        if routine and site not in routine.sign_in:
            routine.sign_in.append(site)
            self.store.save(routine)

    # -- afterwards -----------------------------------------------------------------------

    def _conclude(self, routine: Routine, session: Session, how: str) -> None:
        report = self.reports.pop(session.id, None)
        first = not any(run["outcome"] == "done" for run in routine.runs)
        if session.outcome != "done":
            self._record(routine, session, how, session.trouble or "It did not finish.", False)
            self.alerts.send(f"Did not finish: {routine.title}", session.trouble, session)
            return
        answer = session.conclusion
        if report is not None:
            lines = changes(routine.value, report["value"])
            routine.value = report["value"]
            alert = report["alert"]
            changed = bool(lines)
            condition = "alert=" in routine.script.replace(" ", "")
            text = "\n".join(lines[:12])
            text += f"\n… {len(lines) - 12} more" if len(lines) > 12 else ""
        else:
            changed = not first and not answer.lower().lstrip("*_ ").startswith("no change")
            alert, text, condition = "", answer if changed else "", False
            if not routine.script:
                routine.attempts += 1
        summary = alert or text or ("First result" if first else "No change")
        self._record(routine, session, how, summary, changed)
        news = alert if alert != routine.last_alert else ""
        routine.last_alert = alert
        self.store.save(routine)
        # If the script has a condition, the user only wants to hear when that is true.
        if routine.notify != "failures" and (news or (changed and not condition)):
            self.alerts.send(routine.title, news or text, session)
        elif routine.notify == "always":
            self.alerts.send(routine.title, answer if first else summary, session)

    def _record(
        self, routine: Routine, session: Session, how: str, summary: str, changed: bool
    ) -> None:
        routine.runs.append({
            "session": session.id, "started": session.started, "finished": time.time(),
            "outcome": session.outcome or "failed", "how": how, "changed": changed,
            "summary": summary[:600],
        })  # fmt: skip
        for run in routine.runs[:-KEEP_RUNS]:
            if self.server.store.get(run["session"]):
                self.server.store.delete(run["session"])
        routine.runs = routine.runs[-KEEP_RUNS:]
        if routine.id in self.store.routines:
            self.store.save(routine)

    async def delete(self, routine: Routine) -> None:
        if session := self.running.get(routine.id):
            await self.server.stop_session(session)
        self.store.delete(routine.id)
        for run in routine.runs:
            if self.server.store.get(run["session"]):
                self.server.store.delete(run["session"])

    def public(self, routines: Iterable[Routine]) -> list[dict[str, Any]]:
        result = []
        for routine in sorted(routines, key=lambda r: r.created, reverse=True):
            session = self.running.get(routine.id)
            result.append({
                **routine.public(), "running": session.id if session else "",
                "needs_you": bool(session and session.summary()["pending"]),
            })  # fmt: skip
        return result


def _uses_ids(script: str) -> bool:
    pattern = r"(?<![\w.])(click|fill|select|hover|upload|el)\(\s*\[?\d+"
    return re.search(pattern, script) is not None


def problem(result: CellResult, before: Any) -> str:
    """Why the result of a script cannot be trusted, or nothing."""
    if result.status != "ok":
        return f"It ended with an error:\n{result.output[-3000:].strip() or result.status}"
    if not result.reports:
        return "It did not call report(value)."
    value = result.reports[-1]["value"]
    if value in (None, "", [], {}) and before not in (None, "", [], {}):
        return "It found nothing, although there was something the last time."
    return ""
