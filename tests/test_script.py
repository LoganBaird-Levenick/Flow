"""./flow and install.sh, which run on the user's own computer. The rest runs in Docker."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
WINDOWS = sys.platform == "win32"
# On Windows, plain `bash` can be the one of WSL. Flow is started from Git Bash there.
BASH = os.environ.get("FLOW_TEST_BASH", "bash")

DOCKER = r"""#!/usr/bin/env bash
echo "$* | fresh=${FLOW_FRESH:-} memory=${FLOW_SANDBOX_MEMORY:-}" \
  "key=${FLOW_BACKUP_PASSWORD:-}" >> "$LOG"
case "$*" in
  info*) echo 17179869184 ;;
  *"flow url"*) echo "http://localhost:7860/login?token=t" ;;
  *"flow backup"*) echo "the backup" ;;
  *"flow restore"*) cat ;;
  *"port server"*) echo "127.0.0.1:7861" ;;
  *" pull") exit "${PULL_FAILS:-0}" ;;
esac
"""
TAILSCALE = r"""#!/usr/bin/env bash
echo "tailscale $*" >> "$LOG"
[[ $1 == status ]] && cat <<'JSON'
{
  "Self": {
    "HostName": "my-pc",
    "DNSName": "my-pc.tail1.ts.net.",
    "OS": "linux"
  },
  "Peer": {
    "x": {
      "DNSName": "phone.tail1.ts.net."
    }
  }
}
JSON
exit 0
"""


@pytest.fixture
def script(tmp_path):
    """Runs ./flow in a copy of its folder, with a docker that only takes notes."""
    folder, tools, log = tmp_path / "Flow here", tmp_path / "bin", tmp_path / "docker.log"
    folder.mkdir()
    tools.mkdir()
    for name in ("flow", "install.sh", *(path.name for path in ROOT.glob("docker-compose.*yml"))):
        if name != "docker-compose.override.yml":
            shutil.copy(ROOT / name, folder)
    (tools / "docker").write_text(DOCKER)
    (tools / "docker").chmod(0o755)
    environment = {
        **os.environ,
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "LOG": str(log),
    }

    def run(*arguments, ok=True, source=True, command="./flow", input="", **variables):
        (folder / "docker").mkdir(exist_ok=True)
        (folder / "docker" / "Dockerfile").unlink(missing_ok=True)
        if source:
            (folder / "docker" / "Dockerfile").touch()
        log.write_text("")
        done = subprocess.run(
            [BASH, command, *arguments],
            cwd=folder, env={**environment, **variables}, input=input,
            capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        assert (done.returncode == 0) == ok, done.stdout + done.stderr
        run.calls = [line for line in log.read_text().splitlines() if "version" not in line]
        return done.stdout + done.stderr

    run.folder, run.home = folder, tmp_path
    return run


def test_up_builds_or_fetches(script):
    assert "http://localhost:7860/login?token=t" in script("up")
    up = script.calls[1]
    assert "compose -f docker-compose.yml up --detach --wait --build |" in up
    assert "memory=9830m" in up
    script("up", source=False)
    assert "--build" not in script.calls[1] and "--no-build" in script.calls[1]
    assert "newest images" not in script("up", "--ollama", "--gpu", "--pull")
    pull, up = script.calls[1:3]
    assert "-f docker-compose.gpu.yml --profile ollama pull |" in pull
    assert "-f docker-compose.gpu.yml --profile ollama up" in up
    assert "--no-build" in up and "memory=6553m" in up
    said = script("up", "--pull", PULL_FAILS="1")
    assert "Flow is ready" in said and "newest images could not be downloaded" in said
    assert "unknown option" in script("up", "--fast", ok=False)


def test_a_virtual_machine_around_the_browsers(script):
    script("up", "--vm", FLOW_KVM="/dev/null")
    assert "-f docker-compose.vm.yml up" in script.calls[1]
    if sys.platform == "linux" and not os.path.exists("/dev/kvm"):
        assert "no /dev/kvm" in script("up", "--vm", ok=False)
    script("reset", input="y\n")
    assert "docker-compose.vm.yml --profile * down --volumes" in script.calls[0]  # and its disk


def test_backups_by_the_script(script):
    assert "Saved my.backup" in script("backup", "my.backup", FLOW_BACKUP_PASSWORD="secret pass")
    saved = script.folder / "my.backup"
    assert saved.read_text() == "the backup\n" and (WINDOWS or saved.stat().st_mode & 0o77 == 0)
    assert (
        "secret pass" not in script.calls[0].split("|")[0]
    )  # it would be in the list of processes
    assert "key=secret pass" in script.calls[0]
    assert "there already" in script("backup", "my.backup", ok=False, FLOW_BACKUP_PASSWORD="x")
    assert "the backup" in script("restore", "my.backup", FLOW_BACKUP_PASSWORD="secret pass")
    assert "FLOW_BACKUP_PASSWORD" in script("backup", ok=False)
    assert "which file" in script("restore", "none", ok=False)


def test_a_phone_by_tailscale(script):
    script("phone", "https://flow.example.com")
    assert "exec -T server flow phone https://flow.example.com" in script.calls[0]
    fake = script.home / "bin" / "tailscale"
    fake.write_text(TAILSCALE)
    fake.chmod(0o755)
    script("phone")
    assert "tailscale serve --bg 7861" in script.calls
    assert "exec -T server flow phone https://my-pc.tail1.ts.net |" in script.calls[-1]


def test_updating_the_source(script, tmp_path):
    """The options are remembered, and Chromium is fetched again from then on."""
    git = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    names = ["-c", "user.name=t", "-c", "user.email=t@t.test", "-c", "init.defaultBranch=main"]

    def run_git(*arguments, where):
        subprocess.run(
            ["git", *names, *arguments], cwd=where, env={**os.environ, **git}, check=True
        )

    script("up", "--ollama")
    assert "fresh= " in script.calls[1]
    run_git("init", "-q", where=script.folder)
    run_git("add", "flow", "install.sh", "docker/Dockerfile", where=script.folder)
    run_git("commit", "-qm", "one", where=script.folder)
    assert "could not be updated" in script("update", ok=False)  # it has no origin
    copy = tmp_path / "origin"
    run_git("clone", "-q", "--bare", str(script.folder), str(copy), where=tmp_path)
    run_git("remote", "add", "origin", str(copy), where=script.folder)
    run_git("fetch", "-q", "origin", where=script.folder)
    run_git("branch", "-q", "--set-upstream-to=origin/main", where=script.folder)
    script("update")
    up = next(call for call in script.calls if " up " in call)
    assert "--profile ollama" in up and "fresh=1" in up
    script("up")
    assert "fresh=1" in script.calls[1]  # or Docker would go back to the old one


def test_installing_and_updating_without_the_source(script, tmp_path):
    archive, home = tmp_path / "flow.tar.gz", tmp_path / "home"
    home.mkdir()
    with tarfile.open(archive, "w:gz") as tar:
        for name in (
            "flow", "install.sh", "docker-compose.yml", "docker-compose.gpu.yml",
            "docker-compose.vm.yml",
            "docker/seccomp.json", ".env.example", "extension", "LICENSE", "README.md",
            "docker/Dockerfile",
        ):  # fmt: skip
            tar.add(ROOT / name, f"Flow-main/{name}")
    where = {"HOME": str(home), "FLOW_SOURCE": archive.as_uri()}
    said = script("--ollama", command="install.sh", **where)
    installed = home / "flow"
    # Git Bash writes C:\Users as /c/Users.
    assert "Flow is ready" in said and f"{home.parent.name}/home/flow" in said
    assert "--profile ollama pull" in script.calls[1]
    assert "--profile ollama up --detach --wait --no-build" in script.calls[2]
    assert (installed / "extension" / "manifest.json").exists()
    assert not (installed / "docker" / "Dockerfile").exists()

    # The update comes from the same script, and keeps the user's own settings
    (installed / ".env").write_text("FLOW_PORT=1")
    done = subprocess.run(
        [BASH, str(installed / "flow"), "update"],
        env={**os.environ, **where, "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
             "LOG": str(tmp_path / "docker.log")},
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert (installed / ".env").read_text() == "FLOW_PORT=1"
    assert "--profile ollama" in (tmp_path / "docker.log").read_text().splitlines()[-2]

    assert "holds the source" in script(command="install.sh", ok=False, FLOW_DIR=str(ROOT))
    (home / "other").mkdir()
    (home / "other" / "photo.jpg").touch()
    said = script(command="install.sh", ok=False, FLOW_DIR=str(home / "other"))
    assert "not empty" in said
