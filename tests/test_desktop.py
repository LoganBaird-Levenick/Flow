"""The parts of the desktop that can be checked without a display."""

import json

import pytest

from flow.sandbox import desktop
from flow.sandbox.desktop import (
    Browser,
    BrowserError,
    Browsers,
    DesktopConfig,
    chrome_command,
    chrome_policy,
    cookie_for_import,
    xauthority,
)


@pytest.fixture(autouse=True)
def without_users(monkeypatch):
    monkeypatch.setattr(desktop, "identity_of", lambda user: desktop.Identity())


def config(tmp_path, **options) -> DesktopConfig:
    return DesktopConfig(
        "1280x800", tmp_path / "profile", tmp_path, tmp_path, None, tmp_path / "browsers", **options
    )


def test_a_new_profile_gets_settings_and_an_old_one_keeps_its_own(tmp_path):
    browser = Browser(config(tmp_path), 0, True)
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "SingletonLock").symlink_to("an-old-container-27")
    browser._prepare_profile()
    assert not (profile / "SingletonLock").is_symlink()
    preferences = profile / "Default" / "Preferences"
    assert json.loads(preferences.read_text())["browser"] == {"custom_chrome_frame": False}
    preferences.write_text("mine")
    browser._prepare_profile()
    assert preferences.read_text() == "mine"


def test_site_lists_become_policy(tmp_path):
    assert "URLBlocklist" not in chrome_policy(config(tmp_path))
    allowed = chrome_policy(config(tmp_path, allowed_domains=("example.com",)))
    assert allowed["URLBlocklist"] == ["*"]
    assert allowed["URLAllowlist"] == ["about:blank", "example.com"]
    blocked = chrome_policy(config(tmp_path, blocked_domains=("bad.test",)))
    assert blocked["URLBlocklist"] == ["bad.test"]


def test_certificate_warnings_are_final_except_on_the_own_network(tmp_path):
    assert chrome_policy(config(tmp_path))["SSLErrorOverrideAllowed"] is False
    assert chrome_policy(config(tmp_path, lan=True))["SSLErrorOverrideAllowed"] is True


def test_chrome_keeps_its_sandbox_unless_told_otherwise(tmp_path):
    command = chrome_command(config(tmp_path), True, tmp_path)
    assert "--no-sandbox" not in command and "--remote-debugging-address=127.0.0.1" in command
    assert "--no-sandbox" in chrome_command(config(tmp_path), False, tmp_path)


async def test_browsers_get_numbers_and_give_them_back(tmp_path, monkeypatch):
    started = []

    async def start(self):
        started.append(self.number)
        if self.number == 3:
            raise BrowserError("no luck")

    monkeypatch.setattr(Browser, "start", start)
    browsers = Browsers(config(tmp_path, max_browsers=4))
    await browsers.start()
    one, two = await browsers.create(), await browsers.create()
    assert [one.number, two.number] == [1, 2] and one.id != two.id
    assert one.profile != two.profile and one.kernel_config != two.kernel_config
    with pytest.raises(BrowserError, match="no luck"):
        await browsers.create()
    await browsers.remove(one.id)
    with pytest.raises(BrowserError, match="closed"):
        browsers.get(one.id)
    assert (await browsers.create()).number == 1
    with pytest.raises(BrowserError, match="stays open"):
        await browsers.remove("main")
    with pytest.raises(BrowserError):
        await browsers.create()
    with pytest.raises(BrowserError, match="No more than 2"):
        browsers.maximum = 2
        await browsers.create()


def test_logins_keep_their_scope_when_copied():
    base = {"name": "a", "value": "1", "path": "/x", "size": 2, "secure": True}
    host = cookie_for_import({**base, "domain": "a.test", "session": True, "expires": -1})
    assert host["url"] == "https://a.test/x" and "domain" not in host and "expires" not in host
    wide = cookie_for_import({**base, "domain": ".a.test", "session": False, "expires": 99.5})
    assert wide["domain"] == ".a.test" and "url" not in wide and wide["expires"] == 99.5


def test_the_number_of_browsers_follows_the_memory(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop.os, "sysconf", lambda name: 2**20 if "SIZE" in name else 4096)
    monkeypatch.setattr(desktop, "Path", lambda path: tmp_path)
    assert desktop.browsers_that_fit() == 5  # 4 GB
    (tmp_path / "memory.max").write_text("max\n")
    assert desktop.browsers_that_fit() == 5
    (tmp_path / "memory.max").write_text(str(2 * 2**30))
    assert desktop.browsers_that_fit() == 1


def test_xauthority_format():
    assert xauthority("2", b"s" * 16) == (
        b"\xff\xff\0\0\0\x012\0\x12MIT-MAGIC-COOKIE-1\0\x10" + b"s" * 16
    )
