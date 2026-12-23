"""The files for home servers and lists of apps have to fit the rest of the project."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from flow.cli import take_over

ROOT = Path(__file__).parent.parent
UMBREL = ROOT / "flow-browser"
CASAOS = ROOT / "stores" / "casaos" / "Apps" / "Flow" / "docker-compose.yml"


def test_versions_agree():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    entry = json.loads((ROOT / "server.json").read_text())
    assert entry["version"] == version and len(entry["description"]) <= 100
    assert entry["packages"][0]["identifier"].endswith(f":{version}")
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text()
    assert f'io.modelcontextprotocol.server.name="{entry["name"]}"' in dockerfile
    for file in (UMBREL / "docker-compose.yml", CASAOS):
        assert set(re.findall(r"image: .*:(\S+)", file.read_text())) == {version}, file
    for file in (UMBREL / "umbrel-app.yml", CASAOS):
        assert f'version: "{version}"' in file.read_text()


def test_the_seccomp_profile_is_the_same():
    """umbrelOS copies only the folder of the app."""
    assert (UMBREL / "seccomp.json").read_text() == (ROOT / "docker" / "seccomp.json").read_text()


def test_apps_have_the_names_that_umbrelos_wants():
    store = re.search(r"^id: (\S+)", (ROOT / "umbrel-app-store.yml").read_text(), re.M)[1]
    app = re.search(r"^id: (\S+)", (UMBREL / "umbrel-app.yml").read_text(), re.M)[1]
    assert app == UMBREL.name and app.startswith(f"{store}-")
    compose = (UMBREL / "docker-compose.yml").read_text()
    assert f"APP_HOST: {app}_server_1" in compose
    for folder in re.findall(r"\$\{APP_DATA_DIR\}/(data/[\w-]+):", compose):
        assert (UMBREL / folder / ".gitkeep").exists(), folder


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs the docker command")
@pytest.mark.parametrize("file", [UMBREL / "docker-compose.yml", CASAOS], ids=["umbrel", "casaos"])
def test_compose_reads_the_files_and_they_are_as_strict_as_ours(file, tmp_path):
    added = tmp_path / "added.yml"  # umbrelOS puts an image in there

    def read(path: Path, **variables: str) -> dict:
        proxy = "app_proxy: {image: x}" if path.parent == UMBREL else ""
        added.write_text(f"services: {{{proxy}}}")
        done = subprocess.run(
            ["docker", "compose", "-f", str(path), "-f", str(added), "config", "--format", "json"],
            env={**os.environ, **variables}, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        if "is not a docker command" in done.stderr:
            pytest.skip("needs docker compose")
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)["services"]

    ours = read(ROOT / "docker-compose.yml")
    theirs = read(
        file, APP_DATA_DIR=str(UMBREL), APP_PASSWORD="secret", AppID="flow", TZ="Europe/Berlin"
    )
    for name in ("server", "sandbox"):
        for key in ("read_only", "cap_drop", "pids_limit", "tmpfs"):
            assert theirs[name][key] == ours[name][key], (name, key)
        assert "no-new-privileges" in theirs[name]["security_opt"][0]
        places = {volume["target"] for volume in theirs[name]["volumes"]}
        assert places == {volume["target"] for volume in ours[name]["volumes"]}
    assert set(theirs["sandbox"]["cap_add"]) == set(ours["sandbox"]["cap_add"])


@pytest.mark.skipif(os.getuid() != 0, reason="needs root")
def test_taking_over_a_folder(tmp_path):
    """In a process of its own, because it gives up its rights."""
    folder = tmp_path / "data"
    code = """
import os, pwd, sys
from pathlib import Path
from flow import cli
nobody = pwd.getpwnam("nobody")
pwd.getpwnam = lambda name: nobody
cli.take_over(Path(sys.argv[1]))
print(os.getuid(), os.getgid(), os.getgroups(), nobody.pw_uid)
"""
    done = subprocess.run(
        ["python3", "-c", code, str(folder)], capture_output=True, text=True, timeout=30,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
    )  # fmt: skip
    owner = folder.stat()
    assert done.stdout.split() == [str(owner.st_uid), str(owner.st_gid), "[]", str(owner.st_uid)]
    assert owner.st_uid != 0, done.stderr
    take_over(folder)  # without the user `flow`, nothing happens
    assert os.getuid() == 0
