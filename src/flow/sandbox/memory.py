"""How much memory there is."""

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
