"""Backups, clean-up, model downloads, and the bridge for MCP programs."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx2 as httpx
import pytest

from flow.server.backup import MAGIC, lock, unlock
from flow.server.cipher import MARK
from flow.server.config import Settings
from flow.server.downloads import CATALOG, Downloads
from flow.server.models import ModelConfig
from flow.server.problems import Problem

from .test_agent import browsers, flow, sandbox, say  # noqa: F401

GB = 10**9


def settings_in(folder: Path, **values) -> Settings:
    return Settings(data_dir=folder, control_dir=folder, **values)


# -- secrets on disk ------------------------------------------------------------------------


def test_keys_are_encrypted_in_the_settings_file(tmp_path, monkeypatch):
    settings = settings_in(tmp_path)
    settings.put_model(
        {"provider": "openai", "model": "m", "base_url": "http://local/v1", "api_key": "sk-1"}
    )
    settings.alerts = {"channels": [{"kind": "email", "password": "a pw", "to": "me@a.test"}]}
    settings.save()
    text = settings.file.read_text()
    assert "sk-1" not in text and "a pw" not in text and "me@a.test" in text
    monkeypatch.setenv("FLOW_DATA_DIR", str(tmp_path))
    again = Settings.load()
    assert again.models[0].api_key == "sk-1"
    assert again.alerts["channels"][0]["password"] == "a pw"


def test_settings_of_older_versions_are_read_and_encrypted(tmp_path, monkeypatch):
    model = {"id": "a", "provider": "openai", "model": "m", "name": "m", "api_key": "sk-1"}
    (tmp_path / "settings.json").write_text(json.dumps({"active": "a", "models": [model]}))
    monkeypatch.setenv("FLOW_DATA_DIR", str(tmp_path))
    settings = Settings.load()
    assert settings.models[0].api_key == "sk-1" and settings.keep_days == 0
    assert MARK in settings.file.read_text() and "sk-1" not in settings.file.read_text()


def test_a_changed_secret_key_loses_keys_but_not_the_rest(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FLOW_SECRET_KEY", "one")
    Settings.load().put_model({"provider": "openai", "model": "m", "api_key": "sk-1"})
    monkeypatch.setenv("FLOW_SECRET_KEY", "two")
    (model,) = Settings.load().models
    assert (model.model, model.api_key) == ("m", "")


# -- backups --------------------------------------------------------------------------------


def test_a_backup_opens_only_with_its_password():
    blob = lock({"a": [1, "ü"]}, "correct horse")
    assert blob.startswith(MAGIC) and unlock(blob, "correct horse") == {"a": [1, "ü"]}
    assert lock({}, "correct horse") != lock({}, "correct horse")
    for bad, password in ((blob, "wrong horse"), (blob[:-1], "correct horse"), (b"x", "y" * 9)):
        with pytest.raises(Problem):
            unlock(bad, password)
    with pytest.raises(Problem, match="at least 8"):
        lock({}, "short")


async def test_a_backup_moves_everything_to_another_flow(flow, browsers, tmp_path):  # noqa: F811
    server, http = flow.server, flow.http
    settings = server.settings
    settings.put_model(
        {"provider": "openai", "model": "m", "base_url": "http://local/v1", "api_key": "sk-1"}
    )
    await http.post("/api/logins", json={"site": "a.test", "username": "me", "password": "pw"})
    routine = (await http.post("/api/routines", json={"task": "Look", "run": False})).json()
    browsers.settings["zoom"] = 125
    browsers.cookies.append({"name": "s", "value": "1", "domain": "a.test"})
    reply = await http.post("/api/backup", json={"password": "correct horse"})
    assert reply.status_code == 200 and b"sk-1" not in reply.content

    # Everything is gone, as on a new computer
    settings.models, settings.active = [], ""
    server.vault.clear()
    server.routines.store.delete(routine["id"])
    browsers.settings["zoom"], browsers.cookies[:] = 100, []

    async def restore(password):
        first = json.dumps({"password": password}).encode()
        return await http.post("/api/restore", content=first + b"\n" + reply.content)

    assert (await restore("wrong horse")).status_code == 400 and not settings.models
    count = (await restore("correct horse")).json()
    assert count == {"models": 2, "logins": 1, "routines": 1, "bookmarks": 0, "cookies": 1}
    assert [m.api_key for m in settings.models] == ["", "sk-1"] and settings.active == "x"
    assert server.vault.reveal(server.vault.find("a.test")[0])["password"] == "pw"
    assert server.routines.store.routines[routine["id"]].task == "Look"
    assert browsers.settings["zoom"] == 125 and browsers.cookies[0]["name"] == "s"
    assert (await restore("correct horse")).json()["logins"] == 1 and len(settings.models) == 2

    without = await http.post("/api/backup", json={"password": "correct horse", "browser": False})
    assert "browser" not in unlock(without.content, "correct horse")


# -- clean-up -------------------------------------------------------------------------------


async def test_old_tasks_are_deleted_if_the_user_wants_that(flow):  # noqa: F811
    await flow.begin("Old", say("done"))
    await flow.finish()
    old, store = flow.session, flow.server.store
    old.updated = time.time() - 8 * 86400
    run = store.create(origin="routine", routine="r")
    run.updated = old.updated
    new = store.create()
    assert await flow.server.installation.tidy(time.time()) == 0  # not by default
    assert (await flow.http.put("/api/upkeep", json={"keep_days": 3})).status_code == 400
    reply = await flow.http.put("/api/upkeep", json={"keep_days": 7})
    assert reply.json() == {"deleted": 1}
    assert set(store.sessions) == {run.id, new.id} and not old.folder.exists()
    assert (await flow.http.get("/api/upkeep")).json()["keep_days"] == 7


# -- downloads ------------------------------------------------------------------------------


def ollama(*events: dict, status: int = 200):
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, json.loads(request.content)))
        return httpx.Response(status, text="".join(json.dumps(e) + "\n" for e in events))

    return asked, httpx.MockTransport(answer)


def downloads(tmp_path, transport, *servers):
    async def find():
        return list(servers)

    return Downloads(settings_in(tmp_path), transport, find)


HERE = {"provider": "ollama", "base_url": "http://ollama:11434", "models": ["qwen3.5:4b"]}


async def test_a_model_is_fetched_and_used(tmp_path, monkeypatch):
    asked, transport = ollama(
        {"status": "pulling manifest"},
        {"status": "pulling a", "digest": "a", "total": 100, "completed": 40},
        {"status": "pulling b", "digest": "b", "total": 50},
        {"status": "pulling a", "digest": "a", "total": 100, "completed": 100},
        {"status": "success"},
    )
    monkeypatch.setattr("flow.server.downloads.memory_of_machine", lambda: 16 * GB)
    work = downloads(tmp_path, transport, {"provider": "openai", "base_url": "x"}, HERE)
    options = await work.options()
    assert [m["model"] for m in options["models"] if m["suggested"]] == ["qwen3.5:9b"]
    assert [m["fits"] for m in options["models"]] == [True, True, False, False]
    assert [m["installed"] for m in options["models"]] == [True, False, False, False]

    await work.start("qwen3.5:9b")
    with pytest.raises(Problem, match="One at a time"):
        await work.start("another")
    await work._task
    assert asked == [("/api/pull", {"model": "qwen3.5:9b", "stream": True})]
    assert (work.state["done"], work.state["total"], work.state["trouble"]) == (100, 150, "")
    (model,) = work.settings.models
    assert (model.model, model.base_url) == ("qwen3.5:9b", HERE["base_url"])
    assert work.settings.active == model.id and not work.state["running"]


async def test_downloads_that_fail(tmp_path):
    _, transport = ollama({"status": "pulling manifest"}, {"error": "no such file"})
    work = downloads(tmp_path, transport, HERE)
    await work.start("nonsense")
    await work._task
    assert "no such file" in work.state["trouble"] and not work.settings.models
    with pytest.raises(Problem, match=r"\./flow up --ollama"):
        await downloads(tmp_path, transport).start("qwen3.5:4b")
    with pytest.raises(Problem, match="name of a model"):
        await work.start("two words")


async def test_a_download_can_be_stopped(tmp_path):
    async def slow(_):
        await asyncio.sleep(30)

    work = downloads(tmp_path, httpx.MockTransport(slow), HERE)
    await work.start(CATALOG[0]["model"])
    await asyncio.sleep(0.05)
    await work.stop()
    assert "goes on from here" in work.state["trouble"] and not work.state["running"]


# -- MCP for programs that want a command -----------------------------------------------------


async def test_the_bridge_for_programs_that_start_a_command(flow, monkeypatch, capsys):  # noqa: F811
    import io
    import sys

    from flow import cli

    from .test_ui import serve

    async with serve(flow.server.app()) as address:
        settings = flow.server.settings
        monkeypatch.setattr(Settings, "load", classmethod(lambda _: settings))
        settings.port = int(address.rsplit(":", 1)[1])
        about = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        lines = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "server/discover", "params": {"_meta": about}},
            {"jsonrpc": "2.0", "id": 3, "method": "nope", "params": {"_meta": about}},
        ]
        monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(x) + "\n" for x in lines)))
        assert await asyncio.to_thread(cli.main, ["mcp"]) == 0
        replies = {r["id"]: r for r in map(json.loads, capsys.readouterr().out.splitlines())}
        assert len(replies) == 3 and "browse_task" in json.dumps(replies[1])
        assert replies[2]["result"]["supportedVersions"][0] == "2026-07-28"
        assert replies[3]["error"]["code"] == -32601  # handed on as it is
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(lines[0]) + "\n"))
    assert await asyncio.to_thread(cli.main, ["mcp"]) == 0
    assert "Flow is not running" in json.loads(capsys.readouterr().out)["error"]["message"]


def test_a_model_from_the_environment_is_not_restored(tmp_path):
    settings = settings_in(tmp_path, models=[ModelConfig("environment", "ollama", "m")])
    assert settings.export()["models"][0]["id"] == "environment"
