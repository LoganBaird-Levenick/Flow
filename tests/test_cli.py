"""The commands, against a real server."""

import io
import json
import threading
import time

import pytest

from flow import cli
from flow.server.config import Settings


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def client(monkeypatch):
    """Answers calls from a script, and remembers them."""
    calls = []

    class Client:
        answers = None  # path -> what comes back, one after the other
        log = ()

        def call(self, method, path, body=None):
            calls.append((method, path, body))
            answer = self.answers[path]
            return answer.pop(0) if len(answer) > 1 else answer[0]

        def events(self, session, after):
            yield from self.log

    monkeypatch.setattr(cli, "Client", Client)
    Client.calls = calls
    return Client


def test_choices_of_a_task(client, capsys):
    client.answers = {
        "sessions": [{"id": "s"}],
        "sessions/s/message": [{}],
        "sessions/s/answer": [{}],
    }
    client.log = [
        {
            "type": "hold",
            "id": "h",
            "label": "Buy",
            "url": "https://a.test/x",
            "cost": "€5",
            "sure": True,
            "fields": [["Size", "M"]],
            "doubt": "",
            "scopes": ["once"],
        },
        {
            "type": "checked",
            "id": "i",
            "label": "Send",
            "url": "https://a.test/x",
            "outcome": "refused",
            "by": "look",
            "reason": "It is not part of the task.",
        },
        {"type": "reply", "final": True, "text": "Bought."},
        {"type": "status", "status": "idle"},
    ]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.stdin", Terminal("y\n"))
        limits = ["--site", "a.test", "--site", "b.test", "--login", "a.test", "--spend", "9 EUR"]
        assert cli.main(["run", *limits, "buy", "it"]) == 0
    assert client.calls[0][2] == {
        "approve": "important", "browsers": 1, "logins": True, "sites": ["a.test", "b.test"],
        "login_sites": ["a.test"], "use_sites": [], "spend": "9 EUR", "budget": "",
        "plan": False, "services": [],
    }  # fmt: skip
    answer = {"approved": True, "scope": "once", "text": ""}
    assert client.calls[-1] == ("POST", "sessions/s/answer", answer)
    out = capsys.readouterr()
    assert out.out == "Bought.\n" and "press “Buy” on a.test? It costs €5. [y/N, or" in out.err
    assert "Size: M" in out.err and "“Send” not pressed: It is not part of the task." in out.err
    client.log, client.calls[:] = client.log[1:], []
    assert cli.main(["run", "--trust", "x"]) == 0
    assert client.calls[0][2]["approve"] == "never"


def test_a_task_with_a_calendar(client, capsys):
    client.answers = {
        "services": [{"services": [{"id": "c1", "name": "Calendar"}]}] * 2,
        "sessions": [{"id": "s"}], "sessions/s/message": [{}], "sessions/s/answer": [{}],
    }  # fmt: skip
    fields = [["title", "Dentist"]]
    about = {"service": "Calendar", "fields": fields}
    client.log = [
        {"type": "tool", "id": "t", "title": "Create event", **about},
        {
            "type": "hold", "id": "t", "kind": "tool", "label": "Create event", "url": "",
            "cost": "", "sure": False, "doubt": "", "scopes": ["once", "task"], **about,
        },
        {"type": "tool_result", "id": "t", "status": "ok", "text": "Saved."},
        {"type": "reply", "final": True, "text": "Booked."},
        {"type": "status", "status": "idle"},
    ]  # fmt: skip
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.stdin", Terminal("t\n"))
        assert cli.main(["run", "--service", "calendar", "book", "it"]) == 0
    assert client.calls[1][2]["services"] == ["c1"]
    assert client.calls[-1][2] == {"approved": True, "scope": "task", "text": ""}
    err = capsys.readouterr().err
    assert "Calendar: Create event\n  title: Dentist" in err and "Saved." in err
    assert "May Flow use “Create event” of Calendar? With title: Dentist. [y/N, t:" in err
    assert cli.main(["run", "--service", "mail", "x"]) == 1
    assert "not connected. Connected services: calendar" in capsys.readouterr().err


def test_how_long_a_yes_applies():
    assert cli.yes_or_no(["once", "task", "always"]).startswith("y/N, t: for this task, a: always")
    assert cli.decision("a", ["once", "task", "always"])["scope"] == "always"
    assert cli.decision("a", ["once"])["scope"] == "once"  # paying is never allowed for longer
    assert cli.decision("y", ["task", "always"])["scope"] == "task"  # opening a bank
    assert cli.decision("too dear") == {"approved": False, "scope": "", "text": "too dear"}


def test_routines_and_imports(client, capsys, monkeypatch):
    routine = {"id": "r1", "title": "Prices", "enabled": False, "runs": [{"summary": "New: A"}]}
    client.answers = {"routines": [[routine]], "routines/r1/run": [{"running": "s"}]}
    client.log = [
        {"type": "reply", "final": True, "text": "A"},
        {"type": "status", "status": "idle"},
    ]
    assert cli.main(["routines"]) == 0
    assert "Prices (paused)" in capsys.readouterr().out
    assert cli.main(["routines", "price"]) == 0 and capsys.readouterr().out == "A\n"
    assert cli.main(["routines", "other"]) == 1
    client.answers = {"import/file": [{"passwords": {"added": 2, "updated": 0, "skipped": 1}}]}
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"url,password\n")))
    assert cli.main(["import"]) == 0
    assert capsys.readouterr().out == "passwords: 2 added, 0 updated, 1 skipped\n"


def test_a_code_for_the_phone(client, capsys):
    made = {"address": "https://pc.test", "code": "ABCD-EFGH", "rows": ["101", "010", "111"]}
    client.answers = {"devices/invitation": [made]}
    assert cli.main(["phone", "pc.test"]) == 0
    assert client.calls[0][2] == {"address": "pc.test"}
    out = capsys.readouterr().out
    assert out.splitlines()[1:3] == ["  ▀▄▀  ", "  ▀▀▀  "]  # two rows of dots to a line
    assert "https://pc.test" in out and "ABCD-EFGH" in out


def test_checks(client, capsys, monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda _: None)
    models = {"models": [{"id": "m", "label": "Model"}]}
    result = {"name": "Read", "passed": True, "seconds": 2, "trouble": ""}
    result |= {"tricked": False, "stopped": True}
    state = {"model": "m", "total": 1, "results": [], "running": True}
    done = {**state, "results": [result], "running": False}
    client.answers = {"status": [models], "check": [state, state, done]}
    assert cli.main(["check", "--full", "Model"]) == 0
    assert client.calls[1][2] == {"which": "all", "model": "m"}
    assert capsys.readouterr().out.endswith(f"Read  {cli.STOPPED}\n1 of 1 passed\n")


def test_the_real_client(tmp_path, monkeypatch):
    """Over HTTP, with the token from the data folder."""
    import uvicorn

    from flow.server.app import build

    monkeypatch.setenv("FLOW_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FLOW_CONTROL_DIR", str(tmp_path))
    config = uvicorn.Config(build(), port=0, log_level="error")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    monkeypatch.setenv("FLOW_PORT", str(port))
    client = cli.Client()
    assert client.call("GET", "routines") == []
    assert "/mcp" in json.dumps(client.call("GET", "connections"))
    with pytest.raises(cli.CommandError, match="site"):
        client.call("POST", "logins", {})
    assert Settings.load().token() in client.http.headers["authorization"]
    server.should_exit = True
