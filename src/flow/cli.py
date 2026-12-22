"""The `flow` command: starts the server, and works with a running one from the terminal."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from typing import Any

from . import __version__

DIM, RED, RESET = "\x1b[2m", "\x1b[31m", "\x1b[0m"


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

    def __init__(self) -> None:
        import httpx2 as httpx

        from .server.config import Settings

        settings = Settings.load()
        self.errors = httpx.HTTPError
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{settings.port}/api/",
            headers={"Authorization": f"Bearer {settings.token()}"},
            timeout=60,
        )

    def call(self, method: str, path: str, body: Any = None) -> Any:
        try:
            response = self.http.request(method, path, json=body)
        except self.errors as error:
            raise CommandError(f"Flow is not running: {error}") from None
        if response.status_code >= 400:
            try:
                message = response.json()["error"]
            except (ValueError, KeyError, TypeError):
                message = response.text
            raise CommandError(message)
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
            "approve": options.approve,
            "browsers": options.browsers,
            "logins": not options.clean,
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
    answer: str | None = None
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
            case "approval":
                reply = terminal.ask("Run this code? [y/N, or say what to do instead]")
                client.call("POST", path, decision(reply))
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
        print(answer)
    return 0 if answer is not None and not failed else 1


def decision(reply: str) -> dict[str, Any]:
    yes = reply.lower() in ("y", "yes")
    return {"approved": yes, "text": "" if yes or reply.lower() in ("n", "no") else reply}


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
        else:
            question = f"{pending['code']}\n{helper['title']}: run this code? [y/N, or say what "
            body = decision(self.terminal.ask(question + "to do instead]"))
        with contextlib.suppress(CommandError):  # it has been answered in the UI
            self.client.call("POST", f"sessions/{helper['id']}/answer", body)


def serve(_: argparse.Namespace) -> int:
    import uvicorn

    from .server.config import Settings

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
    task.add_argument("--clean", action="store_true", help="work without your logins")
    task.add_argument("--approve", action="store_true", help="ask before running each cell")
    task.add_argument("-q", "--quiet", action="store_true", help="print only the answer")
    task.set_defaults(action=run)
    commands.add_parser("status", help="check all parts").set_defaults(action=status)
    commands.add_parser("url", help="print the address of the UI").set_defaults(action=show_url)
    commands.add_parser("serve", help="start the server").set_defaults(action=serve)

    options = parser.parse_args(argv)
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
