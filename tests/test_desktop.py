"""The parts of the desktop that can be checked without a display."""

import json

from flow.sandbox.desktop import Desktop, DesktopConfig, chrome_command, chrome_policy


def config(tmp_path, **options) -> DesktopConfig:
    return DesktopConfig("1280x800", tmp_path / "profile", tmp_path, tmp_path, None, **options)


def test_a_new_profile_gets_settings_and_an_old_one_keeps_its_own(tmp_path):
    desktop = Desktop(config(tmp_path))
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "SingletonLock").symlink_to("an-old-container-27")
    desktop._prepare_profile()
    assert not (profile / "SingletonLock").is_symlink()
    preferences = profile / "Default" / "Preferences"
    assert json.loads(preferences.read_text())["browser"] == {"custom_chrome_frame": False}
    preferences.write_text("mine")
    desktop._prepare_profile()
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
    assert "--no-sandbox" not in chrome_command(config(tmp_path), sandboxed=True)
    assert "--no-sandbox" in chrome_command(config(tmp_path), sandboxed=False)
    assert "--remote-debugging-address=127.0.0.1" in chrome_command(config(tmp_path), True)
