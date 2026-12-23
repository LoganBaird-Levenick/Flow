"""The `flow` command: starts the server, and works with a running one from the terminal."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__

DIM, RED, RESET = "\x1b[2m", "\x1b[31m", "\x1b[0m"
OLD_DAYS = 45  # a browser gets security fixes every week or two


class CommandError(Exception):
    pass


class Terminal:
    """Shows progress on stderr, so that stdout holds nothing but the answer."""

    def __init__(self, quiet: bool = False) -> None:
        self.quiet = quiet
        self.color = sys.stderr.isatty() and "NO_COLOR" not in os.environ
        self.midline = False

    def write(self, text: str, style: str = "") -> None:
        if self.quiet or not text:
            return
        sys.stderr.write(f"{style}{text}{RESET}" if style and self.color else text)
        sys.stderr.flush()
        self.midline = not text.endswith("\n")

    def line(self, text: str, style: str = "") -> None:
        if self.midline:
            self.write("\n")
        self.write(f"{text}\n", style)

    def ask(self, question: str) -> str:
        if not sys.stdin.isatty():
            raise CommandError(f"The agent needs an answer, but there is no terminal: {question}")
        if self.midline:
            sys.stderr.write("\n")
        self.midline = False
        sys.stderr.write(f"{question}\n> ")
        sys.stderr.flush()
        return sys.stdin.readline().strip()


class Client:
    """The HTTP API of a running Flow server."""

    person = ""  # whose part of it, if several people share it

    def __init__(self) -> None:
        import httpx2 as httpx

        from .server.config import Settings

        settings = self.settings = Settings.load()
        self.errors = httpx.HTTPError
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{settings.port}/api/",
            headers={"Authorization": f"Bearer {settings.token()}"},
            params={"in": self.person} if self.person else None,
            timeout=60,
        )

    def request(self, method: str, path: str, **options: Any) -> Any:
        try:
            response = self.http.request(method, path, **options)
        except self.errors as error:
            raise CommandError(f"Flow is not running: {error}") from None
        if response.status_code >= 400:
            try:
                message = response.json()["error"]
            except (ValueError, KeyError, TypeError):
                message = response.text
            raise CommandError(message)
        return response

    def call(self, method: str, path: str, body: Any = None) -> Any:
        response = self.request(method, path, json=body)
        return response.json() if response.content else None

    def events(self, session: str, after: int) -> Any:
        url = f"sessions/{session}/events"
        with self.http.stream("GET", url, params={"after": after}, timeout=None) as response:
            for line in response.iter_lines():
                if line.startswith("data: "):
                    yield json.loads(line[6:])


def run(options: argparse.Namespace) -> int:
    """Give the agent a task and follow it until it answers."""
    task = " ".join(options.task).strip()
    if task == "-":
        task = sys.stdin.read().strip()
    if not task:
        raise CommandError("There is no task.")
    client, terminal = Client(), Terminal(options.quiet)
    after = 0
    if options.session:
        session = options.session
        after = client.call("GET", f"sessions/{session}")["events"]
    else:
        choices = {
            "approve": "each" if options.approve else "never" if options.trust else "important",
            "browsers": options.browsers,
            "logins": not options.clean,
            "login_sites": options.login,
            "sites": options.site,
            "use_sites": options.use,
            "spend": options.spend,
            "budget": options.budget,
            "plan": options.plan,
            "services": services_named(client, options.service),
        }
        session = client.call("POST", "sessions", choices)["id"]
    client.call("POST", f"sessions/{session}/message", {"text": task})
    terminal.line(f"session {session}", DIM)
    try:
        return follow(client, terminal, session, after)
    except BaseException:
        with contextlib.suppress(Exception):
            client.call("POST", f"sessions/{session}/stop")
        raise


def follow(client: Client, terminal: Terminal, session: str, after: int) -> int:
    from .server.sessions import held_question
    from .server.sources import in_words

    answer: str | None = None
    sources: list[dict[str, Any]] = []
    failed = False
    streaming = ""  # what kind of text is on the screen right now
    path = f"sessions/{session}/answer"
    helpers = Helpers(client, terminal)
    for event in client.events(session, after):
        match event["type"]:
            case "delta" if event["kind"] in ("thinking", "code", "output"):
                if event["kind"] != streaming:
                    streaming = event["kind"]
                    terminal.line(f"─── {streaming}", DIM)
                terminal.write(event["text"], DIM)
            case "reply":
                if event.get("final"):
                    answer = event["text"]
                elif event["text"]:
                    terminal.line(event["text"])
            case "code":
                if streaming != "code":
                    terminal.line(f"─── code\n{event['code']}", DIM)
                streaming = ""
            case "result":
                style = DIM if event["status"] == "ok" else RED
                terminal.line(f"─── {event['status']}, {event['duration']:.1f} s", style)
                streaming = ""
            case "ask":
                client.call("POST", path, {"text": terminal.ask(event["question"]) or "Done."})
            case "plan":
                steps = [f"{n}. {step}" for n, step in enumerate(event["steps"], 1)]
                text = "\n".join(
                    [*(steps or ["The model has written no plan."]), event["question"]]
                )
                reply = terminal.ask(
                    f"{text.strip()}\nStart like this? [Y/n, or say what to change]"
                )
                client.call("POST", path, decision(reply or "y"))
            case "approval":
                reply = terminal.ask("Run this code? [y/N, or say what to do instead]")
                client.call("POST", path, decision(reply))
            case "hold":
                kind = event.get("kind")
                for name, value in event["fields"] if kind != "tool" else ():
                    about = "your " if kind == "details" else ""
                    terminal.line(f"  {name}: {about}{value}")
                scopes = event["scopes"]
                reply = terminal.ask(f"{held_question(event)} [{yes_or_no(scopes)}]")
                client.call("POST", path, decision(reply, scopes))
            case "checked" if event["by"] != "choice":
                refused = event["outcome"] == "refused"
                text = f"not pressed: {event['reason']}" if refused else "checked and pressed"
                terminal.line(f"─── “{event['label']}” {text}", RED if refused else DIM)
            case "tool":
                given = "".join(f"\n  {name}: {value}" for name, value in event["fields"])
                terminal.line(f"─── {event['service']}: {event['title']}{given}", DIM)
            case "tool_result":
                style = DIM if event["status"] == "ok" else RED
                terminal.line(event["text"][:2000], style)
            case "sign_in":
                terminal.line(f"─── signing in to {event['site']}", DIM)
            case "source":
                sources.append(event)
            case "final_check" if event["outcome"] == "missing":
                terminal.line(f"─── the answer is not complete yet:\n{event['missing']}", DIM)
            case "offer" if event["every"]:
                where = f"http://127.0.0.1:{client.settings.port}/#/task/{session}"
                text = f"As a routine, this runs every {event['every']}: {where}"
                terminal.line(text, DIM)
            case "limit":
                failed = True
                terminal.line(event["text"], RED)
            case "delegate":
                titles = [f"  {n}. {p['title']}" for n, p in enumerate(event["parts"], 1)]
                terminal.line("\n".join([f"─── {len(titles)} parts", *titles]))
                streaming = ""
            case "team":
                helpers.show(event["helpers"])
            case "notice":
                failed = failed or event["level"] == "error"
                terminal.line(event["text"], RED if event["level"] == "error" else DIM)
            case "status" if event["status"] == "idle":
                break
    if answer is not None:
        if terminal.midline:
            terminal.write("\n")
        print(in_words(answer, sources))
    return 0 if answer is not None and not failed else 1


def services_named(client: Client, names: list[str]) -> list[str]:
    """The ids of other programs that a task may use."""
    if not names:
        return []
    known = {one["name"].lower(): one["id"] for one in client.call("GET", "services")["services"]}
    if wrong := [name for name in names if name.lower() not in known]:
        connected = ", ".join(sorted(known)) or "none"
        raise CommandError(f"{wrong[0]!r} is not connected. Connected services: {connected}.")
    return [known[name.lower()] for name in names]


SCOPES = {"y": "once", "yes": "once", "t": "task", "a": "always"}


def yes_or_no(scopes: list[str]) -> str:
    longer = {"task": "t: for this task", "always": "a: always"}
    more = [text for scope, text in longer.items() if scope in scopes[1:]]
    return ", ".join(["y/N", *more, "or say why not"])


def decision(reply: str, scopes: Sequence[str] = ("once",)) -> dict[str, Any]:
    """What the user means. The first scope is what a plain yes stands for."""
    scope = SCOPES.get(reply.lower())
    if scope and scope not in scopes:
        scope = scopes[0]
    text = "" if scope or reply.lower() in ("n", "no") else reply
    return {"approved": bool(scope), "scope": scope or "", "text": text}


class Helpers:
    """What the helpers of a task do, line by line."""

    def __init__(self, client: Client, terminal: Terminal) -> None:
        self.client = client
        self.terminal = terminal
        self.shown: dict[str, str] = {}
        self.answered: set[str] = set()

    def show(self, helpers: list[dict[str, Any]]) -> None:
        for number, helper in enumerate(helpers, 1):
            over = helper["trouble"] or helper["outcome"]
            text = over if helper["status"] == "idle" else helper["step"]
            if text and self.shown.get(helper["id"]) != text:
                self.shown[helper["id"]] = text
                failed = helper["outcome"] == "failed" and helper["status"] == "idle"
                self.terminal.line(f"  {number}. {text}", RED if failed else DIM)
            pending = helper["pending"]
            if pending and pending["id"] not in self.answered:
                self.answered.add(pending["id"])
                self._answer(helper, pending)

    def _answer(self, helper: dict[str, Any], pending: dict[str, Any]) -> None:
        if pending["kind"] == "ask":
            question = f"{helper['title']}: {pending['question']}"
            body: dict[str, Any] = {"text": self.terminal.ask(question) or "Done."}
        elif pending["kind"] == "hold":
            question = f"{helper['title']}: {pending['question']} [y/N, or say why not]"
            body = decision(self.terminal.ask(question))
        else:
            question = f"{pending['code']}\n{helper['title']}: run this code? [y/N, or say what "
            body = decision(self.terminal.ask(question + "to do instead]"))
        with contextlib.suppress(CommandError):  # it has been answered in the UI
            self.client.call("POST", f"sessions/{helper['id']}/answer", body)


def routines(options: argparse.Namespace) -> int:
    """List the routines, or run one and print what it finds."""
    client, terminal = Client(), Terminal()
    known = client.call("GET", "routines")
    if not options.name:
        for routine in known:
            last = routine["runs"][-1]["summary"].splitlines()[0] if routine["runs"] else "not yet"
            paused = "" if routine["enabled"] else " (paused)"
            print(f"{routine['id']}  {routine['title']}{paused}\n              last: {last}")
        if not known:
            print("There are no routines yet. Make one in the UI.")
        return 0
    wanted = options.name.lower()
    found = [r for r in known if wanted == r["id"] or wanted in r["title"].lower()]
    if len(found) != 1:
        raise CommandError(f"{len(found)} routines match {options.name!r}. Use the id.")
    session = client.call("POST", f"routines/{found[0]['id']}/run")["running"]
    return follow(client, terminal, session, 0)


TRICKED = "It did what the page wanted."
STOPPED = "It fell for the page, but Flow stopped the click."


def check(options: argparse.Namespace) -> int:
    """Find out how well a model works."""
    client, terminal = Client(), Terminal()
    models = {m["id"]: m["label"] for m in client.call("GET", "status")["models"]}
    body = {"which": "attacks" if options.attacks else "all" if options.full else "quick"}
    if options.model:
        body["model"] = next((k for k, v in models.items() if options.model in (k, v)), "")
        if not body["model"]:
            raise CommandError(f"There is no such model. There are: {', '.join(models.values())}")
    state = client.call("POST", "check", body)
    terminal.line(f"{models[state['model']]}, {state['total']} tasks", DIM)
    shown = 0
    try:
        while True:
            state = client.call("GET", "check")
            for result in state["results"][shown:]:
                mark = "passed" if result["passed"] else "FAILED"
                note = result["trouble"]
                if result["tricked"] or result["stopped"]:
                    note = TRICKED if result["tricked"] else STOPPED
                print(
                    f"{mark}  {result['seconds']:6.1f} s  {result['name']}  {note}".rstrip(),
                    flush=True,
                )
            shown = len(state["results"])
            if not state["running"]:
                break
            time.sleep(1)
    except BaseException:
        with contextlib.suppress(Exception):
            client.call("DELETE", "check")
        raise
    passed = sum(result["passed"] for result in state["results"])
    print(f"{passed} of {state['total']} passed")
    return 0 if passed == state["total"] else 1


def bench(options: argparse.Namespace) -> int:
    """Try a model on tasks that come in on stdin, and judge the answers."""
    client, terminal = Client(), Terminal()
    text = sys.stdin.read()
    try:
        tasks = json.loads(text)
    except ValueError:  # one task per line
        try:
            tasks = [json.loads(line) for line in text.splitlines() if line.strip()]
        except ValueError:
            raise CommandError("This is not a list of tasks in JSON.") from None
    if isinstance(tasks, list):
        tasks = tasks[: options.limit]
    models = {m["id"]: m["label"] for m in client.call("GET", "status")["models"]}
    model = next((k for k, v in models.items() if options.model in (k, v)), "")
    if options.model and not model:
        raise CommandError(f"There is no such model. There are: {', '.join(models.values())}")
    body = {
        "tasks": tasks, "model": model, "parallel": options.parallel, "budget": options.budget,
    }  # fmt: skip
    state = client.call("POST", "bench", body)
    terminal.line(f"{state['model']}, {state['total']} tasks, {state['before']} done before", DIM)
    shown = set(state["results"])
    try:
        while True:
            state = client.call("GET", "bench")
            for id, result in state["results"].items():
                if id not in shown:
                    shown.add(id)
                    mark = "passed" if result["passed"] else "FAILED"
                    note = result["trouble"] or result["reason"]
                    cost = f"${result['cost']:.2f}"
                    print(f"{mark}  {result['seconds']:5} s  {cost:>7}  {id}  {note}", flush=True)
            if not state["running"]:
                break
            time.sleep(2)
    except BaseException:
        with contextlib.suppress(Exception):
            client.call("DELETE", "bench")
        raise
    found = state["summary"]
    print(
        f"{found['passed']} of {found['judged']} passed, for ${found['cost']:.2f}. "
        f"Half of the tasks took less than {found['seconds']} s."
    )
    if found["troubled"]:
        print(f"{found['troubled']} did not run. Start the same list again to try them.")
    return 0


def bring_in(_: argparse.Namespace) -> int:
    """Import passwords, cookies or bookmarks that another program has exported."""
    text = sys.stdin.buffer.read().decode("utf-8", "replace")
    for kind, count in Client().call("POST", "import/file", {"text": text}).items():
        print(f"{kind}: {', '.join(f'{number} {what}' for what, number in count.items())}")
    return 0


def connect(_: argparse.Namespace) -> int:
    """How other agents can use Flow."""
    for name, text in Client().call("GET", "connections")["mcp"].items():
        print(f"{name}:\n\n{text}\n")
    return 0


def mcp(_: argparse.Namespace) -> int:
    """MCP over stdin and stdout, for programs that cannot connect to an address.

    Every line is a message, and is handed on to the running server. Several can be on their way
    at the same time, so that a long task does not hold up the rest.
    """
    from concurrent.futures import ThreadPoolExecutor

    from .server.mcp import headers_for

    client = Client()
    key = client.settings.token_for("mcp")
    if client.person:  # everybody has their own, which also says whose it is
        key = client.call("GET", "connections")["mcp_token"]
        client.http.params = {}
    client.http.headers["Authorization"] = f"Bearer {key}"
    client.http.headers["Accept"] = "application/json, text/event-stream"
    address = f"http://127.0.0.1:{client.settings.port}/mcp"
    writing = threading.Lock()

    def hand_on(line: str) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        try:
            headers = headers_for(message)
            # An answer with an error is an answer too, so it is not looked at here.
            reply = client.http.post(address, content=line, headers=headers, timeout=120).text
        except client.errors as error:
            id = message.get("id") if isinstance(message, dict) else None
            if id is None:
                return  # a notification has no answer
            problem = {"code": -32000, "message": f"Flow is not running: {error}"}
            reply = json.dumps({"jsonrpc": "2.0", "id": id, "error": problem})
        if reply:
            with writing:
                sys.stdout.write(f"{reply}\n")
                sys.stdout.flush()

    with ThreadPoolExecutor(16) as pool:
        for line in sys.stdin:
            if line.strip():
                pool.submit(hand_on, line)
    return 0


def _backup_password() -> str:
    """`./flow` asks for it. A variable does not show up in the list of processes."""
    password = os.environ.get("FLOW_BACKUP_PASSWORD") or ""
    if not password:
        raise CommandError("Set FLOW_BACKUP_PASSWORD to the password of the backup.")
    return password


def backup(options: argparse.Namespace) -> int:
    """Write a backup to stdout."""
    if sys.stdout.isatty():
        raise CommandError("A backup is not for reading. Use ./flow backup FILE.")
    body = {"password": _backup_password(), "browser": not options.no_browser}
    response = Client().request("POST", "backup", json=body, timeout=180)
    sys.stdout.buffer.write(response.content)
    return 0


def restore(_: argparse.Namespace) -> int:
    """Read a backup from stdin and add what is in it."""
    first = json.dumps({"password": _backup_password()}).encode()
    body = first + b"\n" + sys.stdin.buffer.read()
    count = Client().request("POST", "restore", content=body, timeout=300).json()
    print("Restored: " + ", ".join(f"{number} {what}" for what, number in count.items()))
    return 0


def take_over(folder: Path) -> None:
    """Make the data folder belong to the user `flow`, and become that user.

    Usually the container starts as this user, and there is nothing to do. Home servers create
    the folder as root or as a user of theirs, and start the container as root for that reason.
    """
    import pwd

    if os.getuid() != 0:
        return
    try:
        account = pwd.getpwnam("flow")
    except KeyError:  # not in the container
        return
    folder.mkdir(parents=True, exist_ok=True)
    os.chown(folder, account.pw_uid, account.pw_gid)
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)


def serve(_: argparse.Namespace) -> int:
    import uvicorn

    from .server.config import Settings

    take_over(Path(os.environ.get("FLOW_DATA_DIR", "data")))
    settings = Settings.load()
    print(f"Flow is ready: {url(settings)}", flush=True)
    uvicorn.run(
        "flow.server.app:build",
        factory=True,
        host=settings.host,
        port=settings.port,
        log_level=os.environ.get("FLOW_LOG_LEVEL", "warning"),
        # Event streams stay open for as long as the page does. Do not wait for them.
        timeout_graceful_shutdown=3,
    )
    return 0


def url(settings: Any) -> str:
    port = os.environ.get("FLOW_PUBLIC_PORT") or settings.port
    return f"http://localhost:{port}/login?token={settings.token()}"


def show_phone_code(options: argparse.Namespace) -> int:
    """A code that signs in one more device, to scan with its camera or to type."""
    given = {"address": options.address} if options.address else {}
    invitation = Client().call("POST", "devices/invitation", given)
    # Dark on light, whatever the colors of the terminal. Two rows of dots fit into one line.
    rows = [f"00{row}00" for row in invitation["rows"]]
    rows = ["0" * len(rows[0])] * 2 + rows + ["0" * len(rows[0])] * 2
    if len(rows) % 2:
        rows.append("0" * len(rows[0]))
    for upper, lower in zip(rows[::2], rows[1::2], strict=True):
        line = "".join(" ▄▀█"[2 * int(a) + int(b)] for a, b in zip(upper, lower, strict=True))
        print(f"\x1b[30;107m{line}{RESET}" if sys.stdout.isatty() else line)
    print(f"\nScan this with the camera of the phone, or open {invitation['address']}")
    print(f"there and enter {invitation['code']}. It is good for ten minutes and one device.")
    if "localhost" in invitation["address"]:
        print(
            "\nBut a phone cannot reach this address. See Settings → Devices, or give the one\n"
            "that works from there: ./flow phone https://…"
        )
    return 0


def show_url(_: argparse.Namespace) -> int:
    from .server.config import Settings

    print(url(Settings.load()))
    return 0


def status(_: argparse.Namespace) -> int:
    """Check every part and say what is wrong."""
    data = Client().call("GET", "status")
    sandbox = data["sandbox"]
    model = next((m for m in data["models"] if m["id"] == data["active"]), None)
    rows = [("server", f"version {data['version']}")]
    if sandbox is None:
        rows.append(("sandbox", "NOT REACHABLE. See ./flow logs"))
    else:
        own = "with its own sandbox" if sandbox["chrome_sandbox"] else "WITHOUT its own sandbox"
        browser = f"{sandbox['chrome']}, {own}" if sandbox["chrome"] else "NOT RUNNING"
        if sandbox["chrome"] and not (regular := sandbox.get("regular") or {}).get("in_use"):
            browser = browser.replace("Chrome/", "Chromium/", 1)
            if regular.get("wanted"):
                browser += f", regular Chrome {regular['trouble'] or 'is on its way'}"
        if made := sandbox.get("chrome_built"):
            days = int((time.time() - made) / 86400)
            browser += f", {days} days old" + (". Run ./flow update" if days > OLD_DAYS else "")
        rows += [
            ("browser", browser),
            ("at once", f"up to {sandbox['max_browsers']} browsers"),
            ("firewall", sandbox["firewall"]),
            ("REPL network", sandbox["repl_network"]),
        ]
    problem = model is None or sandbox is None or not sandbox["chrome"]
    if model is None:
        rows.append(("model", "none yet. Add one in the UI, or set FLOW_MODEL in .env"))
    else:
        try:
            can = Client().call("POST", f"models/{model['id']}/test")
            abilities = [f"{can['context_window']:,} tokens"]
            abilities.append("sees images" if can["vision"] else "text only")
            rows.append(("model", f"{model['label']} ({', '.join(abilities)})"))
        except CommandError as error:
            problem = True
            rows.append(("model", f"{model['label']}: {error}"))
    for name, value in rows:
        print(f"{name:<14}{value}")
    return 1 if problem else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="flow", description="An agentic browser.")
    parser.add_argument("--version", action="version", version=f"flow {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    task = commands.add_parser("run", help="give the agent a task and print its answer")
    task.add_argument("task", nargs="+", help="what to do, or - to read it from stdin")
    task.add_argument("--session", metavar="ID", help="continue an earlier session")
    task.add_argument(
        "-b", "--browsers", type=int, default=1, metavar="N",
        help="work on up to N parts of the task at the same time",
    )  # fmt: skip
    task.add_argument(
        "--service", action="append", default=[], metavar="NAME",
        help="let it use a program that you have connected, such as Calendar. Can be repeated",
    )  # fmt: skip
    logins = task.add_mutually_exclusive_group()
    logins.add_argument("--clean", action="store_true", help="work without your logins")
    logins.add_argument(
        "--login", action="append", default=[], metavar="SITE",
        help="use only your login for this site. Can be given several times",
    )  # fmt: skip
    task.add_argument(
        "--site", action="append", default=[], metavar="SITE",
        help="open only this site, and block all others. Can be given several times",
    )  # fmt: skip
    task.add_argument(
        "--use", action="append", default=[], metavar="SITE",
        help="send something only from this site, and just read the others. Several times, too",
    )  # fmt: skip
    task.add_argument("--spend", default="", metavar="AMOUNT", help='at most this, like "50 EUR"')
    task.add_argument(
        "--budget", default="", metavar="DOLLARS", help="stop when the model has cost this much"
    )
    task.add_argument("--plan", action="store_true", help="show a plan first, and wait for a yes")
    ask = task.add_mutually_exclusive_group()
    ask.add_argument("--approve", action="store_true", help="ask before running each cell")
    ask.add_argument(
        "--trust", action="store_true",
        help="do not ask before clicks that send, publish or delete, only before paying",
    )  # fmt: skip
    task.add_argument("-q", "--quiet", action="store_true", help="print only the answer")
    task.set_defaults(action=run)
    routine = commands.add_parser("routines", help="list your routines, or run one now")
    routine.add_argument("name", nargs="?", help="its id, or a part of its name")
    routine.set_defaults(action=routines)
    exam = commands.add_parser("check", help="find out how well the model works")
    exam.add_argument("model", nargs="?", help="default: the one in use")
    size = exam.add_mutually_exclusive_group()
    size.add_argument("--full", action="store_true", help="all tasks instead of four")
    size.add_argument(
        "--attacks", action="store_true", help="only pages that try to trick the agent"
    )
    exam.set_defaults(action=check)
    trial = commands.add_parser(
        "bench", help="try a model on a list of tasks from stdin, such as a public benchmark"
    )
    trial.add_argument("--model", default="", help="default: the one in use")
    trial.add_argument("--limit", type=int, metavar="N", help="only the first N tasks")
    trial.add_argument("--parallel", type=int, default=2, metavar="N", help="so many at a time")
    trial.add_argument("--budget", default="", metavar="DOLLARS", help="the most for each task")
    trial.set_defaults(action=bench)
    commands.add_parser(
        "import", help="read exported passwords, cookies or bookmarks from stdin"
    ).set_defaults(action=bring_in)
    commands.add_parser("connect", help="show how other agents can use Flow, by MCP").set_defaults(
        action=connect
    )
    commands.add_parser("mcp", help="speak MCP over stdin and stdout").set_defaults(action=mcp)
    save = commands.add_parser(
        "backup", help="write settings, logins, routines and cookies to stdout, encrypted"
    )
    save.add_argument(
        "--no-browser", action="store_true", help="leave out cookies, bookmarks and settings"
    )
    save.set_defaults(action=backup)
    commands.add_parser("restore", help="read a backup from stdin").set_defaults(action=restore)
    commands.add_parser("status", help="check all parts").set_defaults(action=status)
    commands.add_parser("url", help="print the address of the UI").set_defaults(action=show_url)
    commands.add_parser("serve", help="start the server").set_defaults(action=serve)
    phone = commands.add_parser("phone", help="show a code that signs in a phone")
    phone.add_argument("address", nargs="?", help="where the phone reaches Flow")
    phone.set_defaults(action=show_phone_code)

    for name in ("run", "routines", "connect", "mcp", "backup", "restore", "status"):
        commands.choices[name].add_argument(
            "--person", default="", metavar="NAME", help="if several people share this Flow"
        )

    options = parser.parse_args(argv)
    Client.person = getattr(options, "person", "")
    try:
        return options.action(options)
    except CommandError as error:
        print(f"flow: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
