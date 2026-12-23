"""What sites give to a browser that has passed their check, so that they do not ask again.

Tasks without logins start with an empty browser. For a site with a check that is a stranger every
time, so it asks every time. Flow keeps the cookies that such a browser had when it got through, and
nothing else from it: not what happened before on other sites, and not what comes afterwards.

A browser with the user's logins gives and gets only cookies that are known to be about the check.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .settings import belongs, site_of

KEPT_S = 30 * 86400
MAX_SITES = 300
# Cookies of the large services that protect sites. They say nothing about who somebody is.
KNOWN = re.compile(
    r"cf_clearance|__cf_bm|_cfuvid|cf_chl_\w+|datadome|aws-waf-token|_abck|ak_bmsc|bm_\w+|reese84"
    r"|incap_ses_\w+|visid_incap_\w+|nlbi_\w+|_px\w*|_vcrcs|GOOGLE_ABUSE_EXEMPTION|__ddg\w+"
)


def known(cookies: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [cookie for cookie in cookies if KNOWN.fullmatch(cookie["name"])]


class Passes:
    """Kept in a file that only root can read."""

    def __init__(self, file: Path) -> None:
        self.file = file
        self.sites: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(OSError, ValueError, AttributeError):
            self.sites = dict(json.loads(file.read_text()))

    def keep(self, site: str, cookies: Iterable[dict[str, Any]], all: bool) -> list[dict[str, Any]]:
        """Returns the cookies that are kept. `all`: nobody is signed in there."""
        own = [cookie for cookie in cookies if belongs(cookie["domain"], site)]
        kept = own if all else known(own)
        if kept:
            old = self.sites.pop(site, {}).get("cookies", []) if not all else []
            names = {(c["name"], c["domain"], c["path"]) for c in kept}
            old = [c for c in old if (c["name"], c["domain"], c["path"]) not in names]
            self.sites.pop(site, None)
            self.sites[site] = {"time": time.time(), "cookies": old + kept}
            for oldest in list(self.sites)[:-MAX_SITES]:
                del self.sites[oldest]
            self._save()
        return kept

    def cookies(self, all: bool) -> list[dict[str, Any]]:
        """For a browser that has just been opened."""
        now, found = time.time(), []
        for site, entry in list(self.sites.items()):
            if entry["time"] < now - KEPT_S:
                del self.sites[site]
                continue
            found += [c for c in entry["cookies"] if not 0 < c.get("expires", -1) < now]
        return found if all else known(found)

    def forget(self, site: str = "") -> None:
        """Without a name: all of them."""
        for one in [s for s in self.sites if not site or s == site_of(site)]:
            del self.sites[one]
        self._save()

    def _save(self) -> None:
        partial = self.file.with_suffix(".new")
        partial.touch(mode=0o600)
        partial.chmod(0o600)
        partial.write_text(json.dumps(self.sites))
        partial.replace(self.file)
