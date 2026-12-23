"""How much memory there is, and what the computer is short of."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path


def available() -> int:
    """What this container may use, in bytes, or the whole machine if there is no limit."""
    limit = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    for name in ("memory.max", "memory/memory.limit_in_bytes"):  # cgroups v2 and v1
        with contextlib.suppress(OSError, ValueError):  # "max" means no limit
            limit = min(limit, int((Path("/sys/fs/cgroup") / name).read_text()))
    return limit


def shortage() -> str:
    """How much of the last ten seconds some program had to wait, and for what."""
    waits = []
    for name, file in (("processor", "cpu"), ("disk", "io"), ("memory", "memory")):
        with contextlib.suppress(OSError, IndexError):  # not every system keeps count
            share = Path(f"/proc/pressure/{file}").read_text().split("avg10=")[1].split()[0]
            waits.append(f"{name} {float(share):.0f} %")
    return f"Time spent waiting for: {', '.join(waits)}" if waits else ""
