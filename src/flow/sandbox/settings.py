"""How the user likes their browser: turned into policy, preferences and bookmarks for Chrome."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from zoneinfo import available_timezones

if TYPE_CHECKING:
    from .desktop import DesktopConfig

SEARCH_ENGINES = {
    "DuckDuckGo": "https://duckduckgo.com/?q={searchTerms}",
    "Google": "https://www.google.com/search?q={searchTerms}",
    "Bing": "https://www.bing.com/search?q={searchTerms}",
    "Brave": "https://search.brave.com/search?q={searchTerms}",
    "Ecosia": "https://www.ecosia.org/search?q={searchTerms}",
    "Startpage": "https://www.startpage.com/do/search?q={searchTerms}",
    "Qwant": "https://www.qwant.com/?q={searchTerms}",
    "Kagi": "https://kagi.com/search?q={searchTerms}",
}
SPARE_ENGINES = ("DuckDuckGo", "Brave", "Bing")  # if the user's one does not answer
UBLOCK = (  # uBlock Origin Lite, with the address that its Web Store gives updates from
    "ddkjiahejlhfcafbddmgiahcphecmpfh;https://clients2.google.com/service/update2/crx"
)
DEFAULTS: dict[str, Any] = {
    "languages": [],  # such as ["de-DE", "en"]. Empty: English
    "timezone": "",  # empty: the container's
    "theme": "",  # light, dark, or empty for what Chrome does by itself
    "search": "DuckDuckGo",
    "start_page": "",
    "zoom": 100,
    "bookmark_bar": False,
    "block_third_party_cookies": False,
    "block_ads": True,
    "ad_blocker": "flow",  # or ublock. See blocker()
    "pace": "normal",  # careful, normal or off. See manners.py
    "matched": False,  # language and time zone have been taken from the user's own browser
}
# These are read when Chrome starts. The others are policy, which it picks up while it runs.
NEED_RESTART = ("timezone", "zoom", "theme")

# Where the services sit that ask whether somebody is a person. A task that may open certain sites
# only has to get there as well, or nobody can answer.
CHECKS = (
    "challenges.cloudflare.com", "www.google.com/recaptcha/", "www.recaptcha.net/recaptcha/",
    "hcaptcha.com", "captcha-delivery.com", "arkoselabs.com", "funcaptcha.com", "awswaf.com",
    "geetest.com", "px-cloud.net", "px-cdn.net", "perimeterx.net",
)  # fmt: skip


def is_check(url: str) -> bool:
    """Whether a page asks for something that only has to do with such a service."""
    parts = urlsplit(url)
    if parts.path.startswith("/cdn-cgi/challenge-platform/"):  # Cloudflare, on any site
        return True
    for one in CHECKS:
        host, _, path = one.partition("/")
        if belongs(parts.hostname or "", host) and parts.path.startswith(f"/{path}"):
            return True
    return False


class SettingsError(ValueError):
    pass


def clean(values: dict[str, Any]) -> dict[str, Any]:
    """Check settings that come from outside. Unknown names are left out."""
    result: dict[str, Any] = {}
    for name, value in values.items():
        match name:
            case "languages":
                if not isinstance(value, list):
                    raise SettingsError("The languages have to be a list.")
                tags = [str(tag).strip() for tag in value]
                if not all(re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", tag) for tag in tags):
                    raise SettingsError("A language is written like “de” or “pt-BR”.")
                result[name] = list(dict.fromkeys(tags))[:12]
            case "timezone":
                if value and str(value) not in available_timezones():
                    raise SettingsError(f"There is no time zone {value!r}.")
                result[name] = value or ""
            case "theme":
                if value not in ("", "light", "dark"):
                    raise SettingsError("The theme is light or dark.")
                result[name] = value
            case "ad_blocker":
                if value not in ("flow", "ublock"):
                    raise SettingsError("Choose one of the ad blockers.")
                result[name] = value
            case "pace":
                if value not in ("careful", "normal", "off"):
                    raise SettingsError("The pace is careful, normal or off.")
                result[name] = value
            case "search":
                if value not in SEARCH_ENGINES:
                    raise SettingsError(f"Choose one of {', '.join(SEARCH_ENGINES)}.")
                result[name] = value
            case "start_page":
                value = str(value or "").strip()
                if value and "://" not in value:
                    value = f"https://{value}"
                if value and not _is_address(value):
                    raise SettingsError("The start page is the address of a website.")
                result[name] = value
            case "zoom":
                try:
                    percent = float(value)
                except (TypeError, ValueError):
                    percent = 0
                if not 50 <= percent <= 300:
                    raise SettingsError("The zoom is between 50 and 300 %.")
                result[name] = round(percent)
            case "bookmark_bar" | "block_third_party_cookies" | "block_ads" | "matched":
                result[name] = bool(value)
    return result


def _is_address(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
    except ValueError:  # such as a port that is not a number
        return False


def policy(
    config: DesktopConfig, settings: dict[str, Any], sites: Iterable[str] = (),
    downloads: Path | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Enterprise policy: enforced by the browser itself, whoever is driving it."""
    result: dict[str, Any] = {
        # Save downloads where both the human and the REPL can find them.
        "DownloadDirectory": str(downloads or config.workspace / "downloads"),
        "PromptForDownloadLocation": False,
        # Keep the browser quiet, both on screen and on the network.
        "AutofillAddressEnabled": False,
        "AutofillCreditCardEnabled": False,
        "BackgroundModeEnabled": False,
        "BookmarkBarEnabled": settings["bookmark_bar"],
        "BrowserSignin": 0,
        "DefaultBrowserSettingEnabled": False,
        "DefaultGeolocationSetting": 2,
        "DefaultNotificationsSetting": 2,
        "MetricsReportingEnabled": False,
        "NewTabPageLocation": settings["start_page"] or "about:blank",
        "PasswordManagerEnabled": False,
        "PromotionsEnabled": False,
        "SearchSuggestEnabled": False,
        "ShowHomeButton": False,
        # Agents do try to click past certificate warnings. Devices at home often have
        # certificates of their own, so it stays possible where those can be reached.
        "SSLErrorOverrideAllowed": config.lan,
        "SyncDisabled": True,
        "TranslateEnabled": False,
        "UrlKeyedAnonymizedDataCollectionEnabled": False,
        "DefaultSearchProviderEnabled": True,
        "DefaultSearchProviderName": settings["search"],
        "DefaultSearchProviderSearchURL": SEARCH_ENGINES[settings["search"]],
        # Only the address that sites see anyway, and not the one behind a proxy or a VPN.
        "WebRtcIPHandling": "disable_non_proxied_udp"
        if config.proxy
        else "default_public_interface_only",
        # Chrome would fetch models of its own, of some gigabytes.
        "GenAILocalFoundationalModelSettings": 1,
        "GenAiDefaultSettings": 2,
        "BlockThirdPartyCookies": settings["block_third_party_cookies"],
        "BrowserColorScheme": {"light": 1, "dark": 2}.get(settings["theme"], 0),
    }
    if settings["block_ads"]:
        result |= blocker(settings["ad_blocker"], config.extensions_dir)
    if settings["languages"]:
        result["ForcedLanguages"] = settings["languages"]
    if config.blocked_domains:
        result["URLBlocklist"] = list(config.blocked_domains)
    if only := list(sites) or list(config.allowed_domains):
        result["URLBlocklist"] = ["*"]
        never = config.blocked_domains
        checks = [one for one in CHECKS if not any(belongs(one.split("/")[0], n) for n in never)]
        result["URLAllowlist"] = ["about:blank", *only, *checks]
    return result


def blocker(kind: str, folder: Path | None) -> dict[str, Any]:
    """What leaves out ads: less for the model to read, and fewer places to hide instructions in.

    Flow's own one is an extension without code: a list of the largest networks, for Chrome itself
    to go by. It lies in the image. The other one comes from the Chrome Web Store.
    """
    if kind == "ublock":
        return {"ExtensionInstallForcelist": [UBLOCK]}
    found = sorted(folder.glob("*.xml")) if folder else []
    return {
        "ExtensionInstallForcelist": [f"{one.stem};{one.as_uri()}" for one in found],
        "ExtensionInstallSources": [f"{folder.as_uri()}/*"] if folder and found else [],
    }  # fmt: skip


def engines(settings: dict[str, Any]) -> list[str]:
    """Where to search: first with the engine of the user."""
    return [SEARCH_ENGINES[name] for name in dict.fromkeys((settings["search"], *SPARE_ENGINES))]


def preferences(current: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """Chrome's own preferences file, with what has no policy."""
    # No window buttons: without a task bar, a minimized window would be gone.
    current.setdefault("browser", {})["custom_chrome_frame"] = False
    # Zoom levels are powers of 1.2. "x" is Chrome's name for the ordinary profile.
    level = math.log(settings["zoom"] / 100, 1.2)
    current.setdefault("partition", {})["default_zoom_level"] = {"x": level}
    return current


# -- sites ----------------------------------------------------------------------------------

# Registries below a country, where the name of a site has one more part: example.co.uk.
SECOND_LEVEL = {
    "ac", "asn", "co", "com", "edu", "gob", "gouv", "gov", "govt", "ltd", "mil", "ne", "net",
    "nom", "or", "org", "plc", "sch",
}  # fmt: skip


def site_of(host: str) -> str:
    """The part of a host name that somebody registered. An approximation, for display."""
    parts = host.strip(".").lower().split(".")
    if re.fullmatch(r"[\d.]+", host) or ":" in host:
        return host
    size = 3 if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in SECOND_LEVEL else 2
    return ".".join(parts[-size:])


def belongs(host: str, site: str) -> bool:
    """Whether a host is a site or a subdomain of it."""
    host, site = host.strip(".").lower(), site.strip(".").lower()
    return bool(site) and (host == site or host.endswith(f".{site}"))


# -- bookmarks ------------------------------------------------------------------------------


def _addresses(nodes: Iterable[dict[str, Any]]) -> set[str]:
    found: set[str] = set()
    for node in nodes:
        if node.get("type") == "url":
            found.add(node.get("url", ""))
        found |= _addresses(node.get("children") or [])
    return found


def add_bookmarks(current: dict[str, Any], new: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Merge {"bar": [...], "other": [...]} into Chrome's bookmarks file.

    An entry is {"title", "url"} or {"title", "children"}. Addresses that are there already
    are skipped, so doing this twice changes nothing.
    """
    roots = current.setdefault("roots", {})
    for name, title in (
        ("bookmark_bar", "Bookmarks bar"), ("other", "Other bookmarks"),
        ("synced", "Mobile bookmarks"),
    ):  # fmt: skip
        roots.setdefault(name, {"type": "folder", "name": title, "children": []})
    known = _addresses(roots[name] for name in ("bookmark_bar", "other", "synced"))
    added = 0

    def convert(entries: Any, into: list[dict[str, Any]], depth: int) -> None:
        nonlocal added
        for entry in entries if isinstance(entries, list) else ():
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or "")[:300]
            if entry.get("children") is not None:
                if depth > 20:
                    continue
                folder = next(
                    (n for n in into if n.get("type") == "folder" and n.get("name") == title), None
                )
                fresh = folder is None
                folder = folder or {"type": "folder", "name": title, "children": []}
                convert(entry["children"], folder["children"], depth + 1)
                if fresh and folder["children"]:
                    into.append(folder)
                continue
            url = str(entry.get("url") or "")
            if not _is_address(url) or url in known or len(url) > 8000:
                continue
            known.add(url)
            into.append({"type": "url", "name": title or url, "url": url})
            added += 1

    convert(new.get("bar") or [], roots["bookmark_bar"]["children"], 0)
    convert(new.get("other") or [], roots["other"]["children"], 0)
    current.pop("checksum", None)
    current.setdefault("version", 1)
    number = 0

    def label(node: dict[str, Any]) -> None:
        nonlocal number
        number += 1
        node["id"] = str(number)
        node.setdefault("date_added", "0")
        for child in node.get("children") or []:
            label(child)

    for name in ("bookmark_bar", "other", "synced"):
        label(roots[name])
    return current, added


def export_bookmarks(current: dict[str, Any]) -> dict[str, Any]:
    """The opposite of add_bookmarks: from Chrome's file to {"bar": [...], "other": [...]}."""

    def convert(node: dict[str, Any]) -> dict[str, Any]:
        title = str(node.get("name") or "")
        if node.get("type") == "url":
            return {"title": title, "url": str(node.get("url") or "")}
        return {
            "title": title,
            "children": [convert(child) for child in node.get("children") or []],
        }

    roots = current.get("roots") or {}

    def inside(name: str) -> list[dict[str, Any]]:
        return convert(roots.get(name) or {})["children"]

    return {"bar": inside("bookmark_bar"), "other": inside("other") + inside("synced")}


def read_json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
