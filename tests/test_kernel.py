"""The REPL process: state, output, interrupts, and the syscall filter."""

from __future__ import annotations

import asyncio
import sys

import pytest

from flow.sandbox.kernels import KernelConfig, KernelPool, OutputLimiter


@pytest.fixture
async def pool(workspace):
    pool = KernelPool(KernelConfig(workspace=workspace))
    yield pool
    await pool.close()


async def run(pool: KernelPool, code: str, name: str = "s", **options):
    events = [e async for e in pool.execute(name, code, **options)]
    done = events[-1]
    assert done["type"] == "done"
    done["output"] = "".join(e["text"] for e in events if e["type"] == "output")
    done["images"] = [e for e in events if e["type"] == "image"]
    done["reports"] = [e for e in events if e["type"] == "report"]
    done["fresh"] = events[0].get("fresh")
    return done


async def test_state_persists_and_last_expression_is_echoed(pool):
    first = await run(pool, "x = 41\ndef f(n):\n    return n + 1")
    assert first["status"] == "ok" and first["fresh"] and first["output"] == ""
    second = await run(pool, "f(x)")
    assert second["output"] == "42\n" and not second["fresh"]
    assert second["variables"] == ["x", "f"]
    assert second["state"] is None  # the browser was not used


async def test_sessions_do_not_share_state(pool):
    await run(pool, "secret = 1", "a")
    other = await run(pool, "secret", "b")
    assert other["status"] == "error" and "NameError" in other["output"]


async def test_errors_show_only_the_users_code(pool):
    result = await run(pool, "def g():\n    return 1 / 0\ng()")
    assert result["status"] == "error"
    assert "ZeroDivisionError: division by zero" in result["output"]
    assert "return 1 / 0" in result["output"]
    assert "kernel.py" not in result["output"]
    assert "SyntaxError" in (await run(pool, "for x in"))["output"]
    assert (await run(pool, "'still alive'"))["output"] == "'still alive'\n"


async def test_what_is_there_already_needs_no_import(pool):
    for package in ("playwright.sync_api", "browser"):
        told = (await run(pool, f"from {package} import Page, goto, read"))["output"]
        assert "Error: " in told and "(goto, read: there already. Leave out the import.)" in told
    assert "already" not in (await run(pool, "from json import goat"))["output"]


async def test_a_function_that_was_overwritten_comes_back(pool):
    await run(pool, "display = [1, 2]")
    assert (await run(pool, "display[1]"))["output"] == "2\n"  # may be what it was meant for
    assert "It is the function again" in (await run(pool, "display('x')"))["output"]
    assert (await run(pool, "display('x')"))["status"] == "ok"
    assert "again" not in (await run(pool, "mine = 1\nmine()"))["output"]


async def test_await_is_optional_everywhere(pool):
    code = """
import asyncio
async def real():
    await asyncio.sleep(0)
    return "real"
async def mixed():
    return (await real(), await "plain")
print(await real(), await "plain")
print(asyncio.run(mixed()))
"""
    assert (await run(pool, code))["output"] == "real plain\n('real', 'plain')\n"


async def test_shell_escapes_and_subprocess_output(pool):
    result = await run(pool, "print('before')\n!echo from-shell; exit 3\nprint('after')")
    assert result["output"] == "before\nfrom-shell\n(exit status 3)\nafter\n"
    # A `!` inside a string is left alone.
    assert (await run(pool, 'print("""\n!no\n""")'))["output"] == "\n!no\n\n"


async def test_timeout_interrupts_but_keeps_state(pool):
    await run(pool, "kept = 'yes'")
    result = await run(pool, "import time\nprint('go')\ntime.sleep(60)", timeout=1)
    assert result["status"] == "timeout" and result["output"].startswith("go\n")
    assert (await run(pool, "kept"))["output"] == "'yes'\n"


async def test_code_that_ignores_the_interrupt_is_killed(pool):
    code = """
import time
while True:
    try:
        time.sleep(60)
    except KeyboardInterrupt:
        pass
"""
    result = await run(pool, code, timeout=0.5)
    assert result["status"] == "timeout-died"
    after = await run(pool, "1 + 1")
    assert after["fresh"] and after["output"] == "2\n"


async def test_interrupt_from_outside(pool):
    task = asyncio.create_task(run(pool, "import time\ntime.sleep(60)", timeout=60))
    await asyncio.sleep(1.5)
    assert pool.interrupt("s")
    assert (await asyncio.wait_for(task, 10))["status"] == "interrupted"
    assert not pool.interrupt("s")  # nothing is running now


async def test_crash_is_reported(pool):
    result = await run(pool, "import os\nprint('bye', flush=True)\nos._exit(1)")
    assert result["status"] == "died" and "bye" in result["output"]
    assert (await run(pool, "2"))["fresh"]


async def test_exit_does_not_end_the_session(pool):
    await run(pool, "a = 1")
    assert "stays alive" in (await run(pool, "exit()"))["output"]
    assert (await run(pool, "a"))["output"] == "1\n"


async def test_large_output_keeps_head_and_tail(pool):
    result = await run(pool, "for i in range(200_000): print(i)", limit=3000)
    assert result["output"].startswith("0\n1\n2\n")
    assert result["output"].endswith("199999\n")
    assert "characters omitted" in result["output"] and len(result["output"]) < 3200


async def test_display_emits_images(pool):
    result = await run(pool, "from PIL import Image\ndisplay(Image.new('RGB', (4, 4)))")
    assert result["status"] == "ok", result["output"]
    assert result["images"][0]["mime"] == "image/jpeg"


async def test_daemon_environment_does_not_leak(pool, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "hunter2")
    assert "hunter2" not in (await run(pool, "import os\nprint(dict(os.environ))"))["output"]


@pytest.mark.skipif(sys.platform != "linux", reason="these are system calls of Linux")
async def test_namespaces_and_ptrace_are_denied(pool):
    code = """
import ctypes, os
libc = ctypes.CDLL(None, use_errno=True)
def attempt(name, *args):
    ctypes.set_errno(0)
    result = getattr(libc, name)(*args)
    print(name, result, os.strerror(ctypes.get_errno()))
attempt("unshare", 0x10000000)
attempt("ptrace", 0, 0, 0, 0)
attempt("mount", b"none", b"/tmp", b"tmpfs", 0, None)
print(open("/proc/self/status").read().split("NoNewPrivs:")[1].split()[0])
"""
    lines = (await run(pool, code))["output"].splitlines()
    assert lines == [
        "unshare -1 Operation not permitted",
        "ptrace -1 Operation not permitted",
        "mount -1 Operation not permitted",
        "1",
    ]
    # Ordinary process creation and threads still work.
    ok = await run(pool, "import subprocess\nsubprocess.check_output(['echo', 'hi'])")
    assert ok["output"] == "b'hi\\n'\n"


def test_limiter_passes_short_output_through():
    limiter = OutputLimiter(100)
    assert limiter.feed("hello") == "hello" and limiter.finish() == ""
