"""How Flow behaves on strict websites, tried on one that keeps count."""

import json
import time
import urllib.request

import pytest

from flow.sandbox.fence import Fence
from flow.sandbox.kernels import KernelConfig, KernelPool
from flow.sandbox.manners import Manners, Pace, is_local, seconds_in
from flow.sandbox.pages import host_of
from flow.sandbox.settings import is_check

from . import gate as gates


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def still(monkeypatch):
    """Without chance."""
    monkeypatch.setattr("random.uniform", lambda low, high: 1.0)


def test_a_few_pages_at_once_and_then_one_after_the_other(still):
    clock = Clock()
    pace = Pace("normal", clock)
    assert [pace.wait("www.a.test") for _ in range(6)] == [0] * 6
    assert [round(pace.wait("a.test"), 1) for _ in range(3)] == [2.5, 5, 7.5]
    assert pace.wait("b.test") == 0  # every site has its own
    clock.now += 60
    assert pace.wait("a.test") == 0
    assert all(Pace("off", clock).wait("a.test") == 0 for _ in range(50))
    slow = Pace("normal", clock)
    assert [slow.wait("html.duckduckgo.com") for _ in range(3)] == [0, 0, 7.5]


def test_who_would_wait_too_long_does_not_take_a_turn(still):
    pace = Pace("careful", Clock())
    waits = [pace.wait("a.test", patience=10) for _ in range(6)]
    assert waits == [0, 0, 0, 6, 12, 12]


def test_a_pause_is_for_all_and_the_pace_is_slower_afterwards(still):
    clock = Clock()
    pace = Pace("normal", clock)
    pace.wait("a.test")
    assert pace.limited("a.test", 60) == 1061
    assert pace.limited("www.a.test", 20) == 1061  # was on its way already
    assert pace.sites["a.test"].times == 1 and pace.pauses() == {"a.test": 1061}
    assert pace.wait("a.test") == 61 and pace.wait("a.test", again=True) == 61
    clock.now = 1062
    assert not pace.pauses()
    assert pace.wait("a.test") == 0 and 3 < pace.wait("a.test") < 5  # not six at once
    assert pace.limited("a.test") == 1062 + 60 + 1  # nothing said, and the second time
    assert Pace(clock=Clock()).limited("b.test", 10) == 1011
    clock.now += 700
    pace.fine("a.test")
    assert pace.sites["a.test"].times == 1


def test_how_long_a_site_wants_to_be_left_alone():
    assert seconds_in("120") == 120 and seconds_in("soon") is None
    later = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(time.time() + 90))
    assert 85 < seconds_in(later) <= 90
    assert Pace(clock=Clock()).limited("a.test", 1e9) < 1000 + 24 * 3600 + 2


def test_nobody_counts_at_home():
    assert all(map(is_local, ("localhost", "127.0.0.1", "192.168.1.4", "nas", "nas.local", "::1")))
    assert not any(map(is_local, ("example.com", "8.8.8.8")))


@pytest.fixture
def gate():
    gate = gates.start()
    yield gate
    gate.shutdown()


def address(chrome: str) -> str:
    with urllib.request.urlopen(f"{chrome}/json/version") as reply:
        return json.load(reply)["webSocketDebuggerUrl"]


@pytest.fixture
async def looked_after(chrome):
    """Chrome with Flow's manners, as in the sandbox. Yields the pace, too."""
    manners = Manners(address(chrome), Pace("off"))
    await manners.open()
    yield manners
    await manners.close()


@pytest.fixture
async def tab(chrome, looked_after):
    from patchright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(chrome, is_local=True)
        context = await browser.new_context()
        page = await context.new_page()
        await looked_after.settle()
        yield page
        await context.close()


async def test_a_pause_is_explained_and_then_the_page_comes(tab, gate, looked_after):
    site = f"http://shop.test:{gate.server_port}"
    for n in range(1, 10):
        response = await tab.goto(f"{site}/shop/{n}")
    assert response.status == 429 and "Flow is waiting" in await tab.inner_text("body")
    await tab.wait_for_selector("text=Shop 9", timeout=12_000)  # it loads itself again
    assert gate.bans == 1 and gate.count("/shop")[429] == 1  # told once, and that was enough
    assert not looked_after.take_missed()


async def test_a_long_pause_is_explained_without_asking_again(tab, gate, looked_after):
    gate.pause = 300
    site = f"http://long.test:{gate.server_port}"
    for n in range(1, 10):
        response = await tab.goto(f"{site}/shop/{n}")
    assert response.status == 429 and "Flow is waiting" in await tab.inner_text("body")
    seen = len(gate.log)
    await tab.goto(f"{site}/shop/11")
    assert "Flow is waiting" in await tab.inner_text("body") and len(gate.log) == seen
    [wall] = (await looked_after.walls()).values()
    assert wall["kind"] == "wait" and 290 < wall["until"] - time.time() < 303
    assert set(looked_after.take_missed().values()) == {"limit"}


@pytest.fixture
async def pool(workspace, chrome, looked_after):
    pool = KernelPool(KernelConfig(workspace=workspace, cdp_url=chrome))
    yield pool
    await run(pool, "for p in context.pages[1:]: p.close()\ngoto('about:blank')")
    await pool.close()


async def run(pool, code, **options):
    events = [e async for e in pool.execute("a", code, **options)]
    return {
        **events[-1],
        "events": events,
        "waiting": [e["why"] for e in events if e["type"] == "waiting"],
        "output": "".join(e["text"] for e in events if e["type"] == "output"),
    }


WAYS = {
    "tool": "goto(url)",
    "page": "page.goto(url)",
    "script": "page.evaluate('(u) => { location = u }', url)",
}


@pytest.mark.parametrize("way", WAYS)
async def test_code_waits_for_the_page_that_it_wants(pool, gate, way):
    code = f"""
url = "http://{way}.test:{gate.server_port}/shop/9"
for n in range(1, 9):
    goto(url[:-1] + str(n))
{WAYS[way]}
page.wait_for_selector("text=Shop 9", timeout=15000)
print(page.title())"""
    result = await run(pool, code)
    assert result["output"] == "Shop 9\n" and gate.count("/shop")[429] == 1
    assert result["waiting"] == ["limit"] or way == "script"


async def test_waiting_for_a_site_does_not_use_up_the_time(pool, gate):
    gate.pause, port = 6, gate.server_port
    code = f"for n in range(1, 10): goto('http://time.test:{port}/shop/' + str(n))\npage.title()"
    result = await run(pool, code, timeout=5)
    assert result["output"] == "'Shop 9'\n" and result["duration"] > 6


async def test_a_check_that_ends_by_itself(pool, gate):
    gate.forgives = {"headless", "no 3D"}  # which is only so in tests
    code = f"goto('http://check.test:{gate.server_port}/checked/3'); page.title()"
    result = await run(pool, code)
    assert result["output"] == "'Checked 3'\n" and result["waiting"] == ["check"]
    assert gate.signs == [[]]


async def test_requests_without_a_browser_mind_their_manners(pool, gate):
    gate.window = 2  # shorter than the pause, or that would not be enough
    code = f"""
import time, requests, httpx2
import flow.sandbox.courtesy as c
c.is_local = lambda host: False
at = "http://127.0.0.1:{gate.server_port}/api/"
began = time.time()
with httpx2.Client(trust_env=False) as client:
    print([client.get(at + str(n)).status_code for n in range(4)])
session = requests.Session(); session.trust_env = False
print([session.get(at + str(n)).status_code for n in range(6)])
print(time.time() - began > 3)"""
    result = await run(pool, code)
    assert result["output"] == "[200, 200, 200, 200]\n[200, 200, 200, 200, 429, 200]\nTrue\n"
    assert gate.bans == 1
    events = {e["type"]: e for e in result["events"]}
    assert events["limited"]["seconds"] > 3 and events["asked"]["sites"] == {"127.0.0.1": 10}
    pauses = {"127.0.0.1": time.time() + 3}
    told = await run(pool, "session.get(at + '1').status_code", pauses=pauses)
    assert told["output"] == "200\n" and told["duration"] > 2.5


async def test_what_stands_in_the_way(tab, gate, looked_after):
    site = f"http://strict.test:{gate.server_port}"

    async def wall(path):
        await tab.goto(f"{site}{path}")
        found = [w for w in (await looked_after.walls()).values()]
        return (found[0]["kind"], found[0]["by"], found[0]["whole"]) if found else None

    gate.check_ms = 3000
    assert await wall("/") is None and await wall("/shop/1") is None
    assert await wall("/checked/1") == ("check", "", True)
    assert looked_after.checked == {"strict.test"}
    assert await wall("/captcha/1") == ("captcha", "reCAPTCHA", True)
    assert await wall("/refused") == ("refused", "", True)
    assert host_of(tab.url) == "strict.test"


async def test_a_limit_that_is_only_told_in_words(pool, gate):
    code = f"""
import flow.sandbox.tools as t
t.LIMIT_S = 1
goto("http://127.0.0.1:{gate.server_port}/quiet/1")
print(page.locator("h1").inner_text())"""
    result = await run(pool, code)
    assert result["output"] != "Rate limit exceeded\n" and result["waiting"] == ["limit"]
    assert gate.count("/quiet") == {200: 2}


async def test_a_check_works_on_a_site_that_is_only_read(tab, gate, looked_after, chrome):
    """What a check finds out has to get out of the browser, and nothing else."""
    fence = Fence(address(chrome), ["other.test"], lambda host: host in looked_after.checked)
    await fence.open()
    try:
        gate.forgives = {"headless", "no 3D"}
        await tab.goto(f"http://strict.test:{gate.server_port}/checked/1")
        await tab.wait_for_selector("text=Checked", timeout=8000)
        send = "() => fetch('/solved', {method: 'POST', body: 'yes'}).then(() => 1, () => 0)"
        assert await tab.evaluate(send) == 0 and gate.solved == 0
        assert fence.take_stopped() == {"strict.test": "POST"}

        form = """(to) => { const form = document.createElement('form'); form.method = 'POST';
          form.action = to; document.body.append(form); form.submit(); }"""
        for to, sent in (("/form", 0), ("/form?__cf_chl_f_tk=1", 1)):
            await tab.goto(f"http://strict.test:{gate.server_port}/")
            await tab.evaluate(form, to)
            await tab.wait_for_timeout(400)
            assert gate.count("/form")[404] == sent
    finally:
        await fence.close()


def test_what_belongs_to_a_check():
    for url in (
        "https://strict.test/cdn-cgi/challenge-platform/h/g/flow",
        "https://newassets.hcaptcha.com/captcha/v1/x",
        "https://www.google.com/recaptcha/api2/userverify?k=1",
    ):
        assert is_check(url), url
    for url in (
        "https://www.google.com/search?q=recaptcha/", "https://hcaptcha.com.evil.test/",
        "https://strict.test/?u=/cdn-cgi/challenge-platform/", "https://evil.test/hcaptcha.com/",
    ):  # fmt: skip
        assert not is_check(url), url
