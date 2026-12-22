"""Read what other browsers and password managers export: passwords, cookies and bookmarks."""

from __future__ import annotations

import csv
import io
import json
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from .problems import Problem


class ImportProblem(Problem):
    pass


# -- passwords --------------------------------------------------------------------------------

# Column names of Chrome, Edge, Brave, Firefox, Safari, Bitwarden, 1Password, LastPass, KeePass,
# Dashlane, NordPass and Proton Pass.
COLUMNS = {
    "url": ("url", "login_uri", "website", "web site", "urls", "location", "login url", "site"),
    "username": ("username", "login_username", "user name", "login name", "login", "email", "user"),
    "password": ("password", "login_password", "pass"),
    "code": ("login_totp", "otpauth", "one-time password", "totp", "otpsecret", "otpurl"),
}


def passwords(text: str) -> list[dict[str, str]]:
    """Rows of a CSV file as {url, username, password, code}."""
    text = text.lstrip("\ufeff")
    try:
        dialect: Any = csv.Sniffer().sniff(text.split("\n", 1)[0], ",;\t")
    except csv.Error:
        dialect = csv.excel
    dialect.doublequote, dialect.quotechar = True, '"'
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    names = {(name or "").strip().lower(): name for name in reader.fieldnames or []}
    columns = {
        field: next((names[name] for name in known if name in names), None)
        for field, known in COLUMNS.items()
    }
    if not columns["password"] or not columns["url"]:
        raise ImportProblem(
            "This is not a list of passwords. Export them from your browser or password "
            "manager as a CSV file."
        )
    rows = []
    for row in reader:
        entry = {
            field: (row.get(name) or "").strip() if field != "password" else row.get(name) or ""
            for field, name in columns.items()
            if name
        }
        entry["url"] = entry["url"].split(",")[0].strip()
        scheme = urlsplit(entry["url"]).scheme if "://" in entry["url"] else "https"
        if entry["password"] and scheme in ("http", "https"):  # not android://
            rows.append(entry)
    return rows


# -- cookies ----------------------------------------------------------------------------------

SAME_SITE = {
    "no_restriction": "None", "none": "None", "lax": "Lax", "strict": "Strict",
}  # fmt: skip


def _cookie(item: dict[str, Any]) -> dict[str, Any] | None:
    """From the format of browser extensions, or of Playwright, to that of DevTools."""
    name, domain = str(item.get("name") or ""), str(item.get("domain") or "").strip().lower()
    host = domain.lstrip(".")
    if not host or not isinstance(item.get("value"), str):
        return None
    if item.get("hostOnly") is True:
        domain = host
    elif item.get("hostOnly") is False:
        domain = f".{host}"
    cookie: dict[str, Any] = {
        "name": name, "value": item["value"], "domain": domain,
        "path": str(item.get("path") or "/"), "secure": bool(item.get("secure")),
        "httpOnly": bool(item.get("httpOnly")),
    }  # fmt: skip
    if same := SAME_SITE.get(str(item.get("sameSite") or "").lower()):
        cookie["sameSite"] = same
    expires = item.get("expirationDate", item.get("expires"))
    if isinstance(expires, int | float) and expires > 0 and not item.get("session"):
        cookie["expires"] = expires
    else:
        cookie["session"] = True
    if top := (item.get("partitionKey") or {}).get("topLevelSite"):
        cookie["partitionKey"] = {
            "topLevelSite": top,
            "hasCrossSiteAncestor": bool(item["partitionKey"].get("hasCrossSiteAncestor")),
        }
    return cookie


def cookies(data: Any) -> list[dict[str, Any]]:
    """A cookies.txt, a JSON export, or a list as extensions have it."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = _cookies_txt(data)
    if isinstance(data, dict):
        data = data.get("cookies")
    if not isinstance(data, list):
        raise ImportProblem("There are no cookies in this file.")
    found = [_cookie(item) for item in data if isinstance(item, dict)]
    return [cookie for cookie in found if cookie]


def _cookies_txt(text: str) -> list[dict[str, Any]]:
    """The format of Netscape, curl and yt-dlp."""
    found = []
    for line in text.splitlines():
        http_only = line.startswith("#HttpOnly_")
        line = line.removeprefix("#HttpOnly_")
        fields = line.split("\t")
        if line.startswith("#") or len(fields) != 7:
            continue
        domain, wide, path, secure, expires, name, value = fields
        found.append({
            "name": name, "value": value, "domain": domain, "path": path,
            "hostOnly": wide.upper() != "TRUE", "secure": secure.upper() == "TRUE",
            "httpOnly": http_only, "expires": int(expires) if expires.isdigit() else 0,
        })  # fmt: skip
    if not found:
        raise ImportProblem("There are no cookies in this file.")
    return found


# -- bookmarks --------------------------------------------------------------------------------


class _Bookmarks(HTMLParser):
    """The HTML file that every browser exports."""

    def __init__(self) -> None:
        super().__init__()
        self.top: list[dict[str, Any]] = []
        self.open = [self.top]
        self.bar: list[dict[str, Any]] = []
        self.entry: dict[str, Any] | None = None  # whose name is being read
        self.folder: dict[str, Any] | None = None  # whose content comes next

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a":
            self.entry = {"title": "", "url": values.get("href") or ""}
            self.open[-1].append(self.entry)
        elif tag == "h3":
            self.entry = self.folder = {"title": "", "children": []}
            if values.get("personal_toolbar_folder"):
                self.bar = self.entry["children"]
            else:
                self.open[-1].append(self.entry)
        elif tag == "dl":
            self.open.append(self.folder["children"] if self.folder else self.open[-1])
            self.folder = None

    def handle_endtag(self, tag: str) -> None:
        if tag in ("a", "h3"):
            self.entry = None
        elif tag == "dl" and len(self.open) > 1:
            self.open.pop()

    def handle_data(self, data: str) -> None:
        if self.entry is not None:
            self.entry["title"] += data


def bookmarks(html: str) -> dict[str, list[dict[str, Any]]]:
    parser = _Bookmarks()
    parser.feed(html)
    parser.close()
    if not parser.top and not parser.bar:
        raise ImportProblem("There are no bookmarks in this file.")
    return {"bar": parser.bar, "other": parser.top}
