"""The parts of the desktop that can be checked without a display."""

import asyncio
import contextlib
import json
import os
import shutil
from pathlib import Path

import pytest
from patchright.async_api import async_playwright

from flow.sandbox import desktop, memory, settings
from flow.sandbox.desktop import (
    Browser,
    BrowserError,
    Browsers,
    DesktopConfig,
    chrome_command,
    cookie_for_import,
    responding,
    xauthority,
)
from flow.sandbox.memory import shortage
from flow.sandbox.settings import (
    DEFAULTS,
    SettingsError,
    add_bookmarks,
    clean,
    export_bookmarks,
)

from .conftest import find_chrome


@pytest.fixture(autouse=True)
def without_users(monkeypatch):
    monkeypatch.setattr(desktop, "identity_of", lambda user: desktop.Identity())


def chrome_policy(config, sites=(), **changes):
    return settings.policy(config, DEFAULTS | changes, sites)


def config(tmp_path, **options) -> DesktopConfig:
    return DesktopConfig(
        "1280x800", tmp_path / "profile", tmp_path, tmp_path, None, tmp_path / "browsers", **options
    )


def test_settings_and_bookmarks_go_into_the_profile(tmp_path):
    browser = Browser(config(tmp_path), 0, True, DEFAULTS | {"zoom": 120})
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "SingletonLock").symlink_to("an-old-container-27")
    browser._prepare_profile()
    assert not (profile / "SingletonLock").is_symlink()
    preferences = profile / "Default" / "Preferences"
    assert json.loads(preferences.read_text())["browser"] == {"custom_chrome_frame": False}
    preferences.write_text('{"mine": 1, "browser": {"x": 2}}')
    browser.new_bookmarks = {"bar": [{"title": "A", "url": "https://a.test/"}]}
    browser._prepare_profile()
    saved = json.loads(preferences.read_text())
    assert saved["mine"] == 1 and saved["browser"]["x"] == 2
    assert saved["partition"]["default_zoom_level"]["x"] == pytest.approx(1)
    bar = json.loads((profile / "Default" / "Bookmarks").read_text())["roots"]["bookmark_bar"]
    assert [node["url"] for node in bar["children"]] == ["https://a.test/"]
    assert browser.bookmarks_added == 1 and not browser.new_bookmarks


@pytest.mark.parametrize(
    "values",
    [
        {"zoom": "x"}, {"zoom": float("nan")}, {"zoom": None}, {"zoom": 1000}, {"languages": "de"},
        {"languages": ["de --flag"]}, {"timezone": "../../etc/passwd"}, {"timezone": ["UTC"]},
        {"theme": "pink"}, {"search": None}, {"start_page": "javascript:alert(1)"},
        {"start_page": "file:///etc/passwd"},
    ],
)  # fmt: skip
def test_settings_that_make_no_sense(values):
    with pytest.raises(SettingsError):
        clean(values)


def test_odd_bookmarks_are_left_out():
    odd = [
        1, None, {"title": None, "children": "x"}, {"title": "f", "children": [2]}, {},
        {"title": "x", "url": "javascript:alert(1)"}, {"url": "file:///etc/passwd"},
        {"url": "http://[broken"}, {"url": "https://fine.test/"},
    ]  # fmt: skip
    current, added = add_bookmarks({}, {"bar": odd, "other": "x"})
    assert added == 1 and len(current["roots"]["bookmark_bar"]["children"]) == 1


def test_bookmarks_are_merged():
    folder = {"title": "F", "children": [{"title": "B", "url": "https://b.test/"}]}
    new = {
        "bar": [{"title": "", "url": "https://a.test/"}, folder],
        "other": [{"title": "x", "url": "javascript:alert(1)"}, {"title": "E", "children": []}],
    }
    current, added = add_bookmarks({}, new)
    assert added == 2 and current["roots"]["other"]["children"] == []
    folder["children"].append({"title": "C", "url": "https://c.test/"})
    current, added = add_bookmarks(json.loads(json.dumps(current)), new)
    assert added == 1
    bar = current["roots"]["bookmark_bar"]["children"]
    assert [node["name"] for node in bar] == ["https://a.test/", "F"]
    assert [node["name"] for node in bar[1]["children"]] == ["B", "C"]


def test_bookmarks_survive_a_backup():
    folder = {"title": "F", "children": [{"title": "B", "url": "https://b.test/"}]}
    mine = {
        "bar": [{"title": "A", "url": "https://a.test/"}, folder],
        "other": [{"title": "O", "url": "https://o.test/"}],
    }
    current, _ = add_bookmarks({}, mine)
    current["roots"]["synced"] = {"children": [{"type": "url", "name": "S", "url": "https://s/"}]}
    saved = export_bookmarks(json.loads(json.dumps(current)))
    assert saved["bar"] == mine["bar"]
    assert saved["other"] == [*mine["other"], {"title": "S", "url": "https://s/"}]
    assert export_bookmarks({}) == {"bar": [], "other": []}


def test_the_age_of_the_browser(tmp_path, monkeypatch):
    chrome = tmp_path / "chrome"
    chrome.touch(mode=0o755)
    os.utime(chrome, (1_700_000_000, 1_700_000_000))
    monkeypatch.setenv("PATH", str(tmp_path))
    assert desktop.built("chrome") == 1_700_000_000
    assert desktop.built("not-there") is None


def test_settings_are_checked():
    good = {
        "languages": ["pt-BR", "de", "de"], "timezone": "Europe/Berlin", "start_page": "a.test",
        "zoom": "110", "unknown": 1, "bookmark_bar": 1, "block_ads": 0,
    }  # fmt: skip
    assert settings.clean(good) == {
        "languages": ["pt-BR", "de"], "timezone": "Europe/Berlin", "zoom": 110,
        "start_page": "https://a.test", "bookmark_bar": True, "block_ads": False,
    }  # fmt: skip
    for bad in (
        {"languages": ["x; rm"]}, {"timezone": "Mars/Base"}, {"theme": "pink"}, {"zoom": 9},
        {"search": "https://evil.test"}, {"start_page": "file:///etc/passwd"},
    ):  # fmt: skip
        with pytest.raises(SettingsError):
            settings.clean(bad)


async def test_new_settings_reach_all_browsers(tmp_path, monkeypatch):
    restarts = []

    async def start(self):
        self.write_policy()

    async def restart(self):
        restarts.append(self.settings["zoom"])

    monkeypatch.setattr(Browser, "start", start)
    monkeypatch.setattr(Browser, "restart_chrome", restart)
    own = config(tmp_path, max_browsers=3)
    object.__setattr__(own, "policy_dir", tmp_path / "policies")
    browsers = Browsers(own)
    await browsers.start()
    (tmp_path / "browsers" / "main").mkdir()
    await browsers.create(sites=["a.test"])

    def policy(number):
        return json.loads((tmp_path / "policies" / str(number) / "flow.json").read_text())

    await browsers.change_settings({"languages": ["fr"]})
    assert policy(0)["ForcedLanguages"] == policy(1)["ForcedLanguages"] == ["fr"]
    assert "URLAllowlist" not in policy(0)
    assert policy(1)["URLAllowlist"][:2] == ["about:blank", "a.test"]
    assert restarts == []
    await browsers.change_settings({"zoom": 150})
    assert restarts == [150]
    again = Browsers(own)
    await again.start()
    assert again.settings["languages"] == ["fr"] and again.settings["zoom"] == 150


async def test_a_task_cannot_widen_what_the_installation_allows(tmp_path):
    browsers = Browsers(config(tmp_path, allowed_domains=("a.test",)))
    assert browsers._allowed(["x.a.test", "b.test"]) == ("x.a.test",)
    with pytest.raises(BrowserError, match="do not allow"):
        await browsers.create(sites=["b.test"])
    browsers = Browsers(config(tmp_path, blocked_domains=("bad.test",)))
    assert browsers._allowed(["www.bad.test", "b.test"]) == ("b.test",)


def test_site_lists_become_policy(tmp_path):
    assert "URLBlocklist" not in chrome_policy(config(tmp_path))
    allowed = chrome_policy(config(tmp_path, allowed_domains=("example.com",)))
    assert allowed["URLBlocklist"] == ["*"]
    assert allowed["URLAllowlist"] == ["about:blank", "example.com", *settings.CHECKS]
    strict = config(tmp_path, allowed_domains=("example.com",), blocked_domains=("google.com",))
    assert not any("google" in url for url in chrome_policy(strict)["URLAllowlist"])
    blocked = chrome_policy(config(tmp_path, blocked_domains=("bad.test",)))
    assert blocked["URLBlocklist"] == ["bad.test"]


def test_certificate_warnings_are_final_except_on_the_own_network(tmp_path):
    assert chrome_policy(config(tmp_path))["SSLErrorOverrideAllowed"] is False
    assert chrome_policy(config(tmp_path, lan=True))["SSLErrorOverrideAllowed"] is True


def test_chrome_keeps_its_sandbox_unless_told_otherwise(tmp_path):
    command = chrome_command(config(tmp_path), True, tmp_path)
    assert "--no-sandbox" not in command and "--remote-debugging-address=127.0.0.1" in command
    assert "--no-sandbox" in chrome_command(config(tmp_path), False, tmp_path)


def test_which_ad_blocker(tmp_path):
    (tmp_path / "abc.xml").write_text("")
    chosen = {
        name: value for name, value in chrome_policy(config(tmp_path)).items() if "Ext" in name
    }
    assert chosen["ExtensionInstallForcelist"] == []  # in development, there is no such folder
    here = config(tmp_path, extensions_dir=tmp_path)
    flow = chrome_policy(here)
    assert flow["ExtensionInstallForcelist"] == [f"abc;file://{tmp_path}/abc.xml"]
    assert flow["ExtensionInstallSources"] == [f"file://{tmp_path}/*"]
    [ublock] = chrome_policy(here, ad_blocker="ublock")["ExtensionInstallForcelist"]
    assert ublock.endswith(";https://clients2.google.com/service/update2/crx")
    assert "ExtensionInstallForcelist" not in chrome_policy(here, block_ads=False)
    with pytest.raises(SettingsError):
        clean({"ad_blocker": "another"})


async def test_ads_are_left_out(tmp_path):
    """The browser itself does it, by the list in the folder `lighter`."""
    if (chrome := find_chrome(chromium=True)) is None:
        pytest.skip("Chrome is not installed")
    lighter = shutil.copytree(Path(desktop.__file__).with_name("lighter"), tmp_path / "lighter")
    extension = f"--load-extension={lighter}"
    page_with_ads = (
        "<img src='https://ad.doubleclick.net/a.png'><img src='https://pictures.test/b.png'>"
        "<iframe src='https://www.taboola.com/'></iframe>"
    )
    left_out = []

    async def answer(route):
        body = page_with_ads if "//news.test" in route.request.url else "Buy this"
        await route.fulfill(body=body, content_type="text/html")

    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            tmp_path / "profile", executable_path=chrome, args=["--no-sandbox", extension],
            ignore_default_args=["--disable-extensions"],
        )  # fmt: skip
        page = await context.new_page()
        page.on("requestfailed", lambda request: left_out.append(request.url))
        await page.route("**/*", answer)
        await page.goto("https://news.test/")
        assert set(left_out) == {"https://ad.doubleclick.net/a.png", "https://www.taboola.com/"}
        assert await page.evaluate("document.querySelector('iframe').offsetWidth") == 0
        await page.goto("https://www.taboola.com/")  # who wants to go there may
        assert await page.inner_text("body") == "Buy this"
        await context.close()


async def test_a_browser_that_takes_its_time(tmp_path, caplog):
    """A slow computer may stand still for a few seconds. That is not the end of a task."""

    async def late(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        await asyncio.sleep(2.5)
        body = b'{"Browser": "Chrome/1", "webSocketDebuggerUrl": "ws://x"}'
        with contextlib.suppress(ConnectionError):
            writer.write(b"HTTP/1.0 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(late, "127.0.0.1", 0)
    browser = Browser(config(tmp_path), 0, True)
    browser.port = server.sockets[0].getsockname()[1]
    async with server:
        waiting = asyncio.create_task(browser.address())
        assert await browser.version() is None  # what the status shows does not wait
        assert await waiting == "ws://x"
    assert "Chrome needed 2." in caplog.text
    with pytest.raises(BrowserError, match="does not respond"), responding():
        await browser.address()  # gone: this shows at once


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
    monkeypatch.setattr(memory.os, "sysconf", lambda name: 2**20 if "SIZE" in name else 4096)
    monkeypatch.setattr(memory, "Path", lambda path: tmp_path)
    assert desktop.browsers_that_fit() == 5  # 4 GB
    (tmp_path / "memory.max").write_text("max\n")
    assert desktop.browsers_that_fit() == 5
    (tmp_path / "memory.max").write_text(str(2 * 2**30))
    assert desktop.browsers_that_fit() == 1


def test_xauthority_format():
    assert xauthority("2", b"s" * 16) == (
        b"\xff\xff\0\0\0\x012\0\x12MIT-MAGIC-COOKIE-1\0\x10" + b"s" * 16
    )


def test_what_the_computer_is_short_of(monkeypatch):
    kept = {"cpu": "some avg10=12.60 avg60=3.00", "io": "some avg10=80.00 avg60=9.00"}

    def read(path):
        if path.name not in kept:
            raise FileNotFoundError(path)
        return kept[path.name]

    monkeypatch.setattr(Path, "read_text", read)
    assert shortage() == "Time spent waiting for: processor 13 %, disk 80 %"
    kept.clear()  # as on a Mac
    assert shortage() == ""
