"""Signing in to a program that Flow uses, by OAuth: the user agrees on its own page.

As the Model Context Protocol wants it: the program says who its keys come from, Flow registers
there (or the user has done that and gives the id), and gets a key that is renewed from time to
time. See https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
import secrets
import time
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx2 as httpx

from .devices import is_at_home
from .mcp_client import ServiceError

ABOUT_PATH = "/oauth-client.json"
EARLY_S = 60  # a key is renewed that long before it ends
TIMEOUT = httpx.Timeout(20)
TAILNET = ipaddress.ip_network("100.64.0.0/10")  # encrypted by Tailscale itself


class NeedsClient(ServiceError):
    """Nobody can register there by a program. The user has to, on a page of theirs."""

    def __init__(self, issuer: str) -> None:
        super().__init__(
            f"{urlsplit(issuer).hostname} only lets apps in that you have registered there. Do "
            "that, and enter the client ID here."
        )


async def _get(http: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    try:
        response = await http.get(url, headers={"Accept": "application/json"})
        data = response.json() if response.is_success else None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def in_challenge(challenge: str, name: str) -> str:
    """A value from a WWW-Authenticate header."""
    match = re.search(rf'\b{name}=(?:"([^"]*)"|([^\s,]+))', challenge)
    return (match[1] or match[2] or "") if match else ""


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def is_safe(url: str) -> bool:
    """Keys only travel encrypted, or do not leave the house."""
    parts = urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and _is_private(parts.hostname or ""))


def _is_private(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return is_at_home(host) or host.endswith(".internal")
    return address.is_private or address in TAILNET


async def _find_resource(
    http: httpx.AsyncClient, url: str, challenge: str
) -> tuple[str, str, list[str]]:
    """Who gives keys for a program, how the program is called there, and for what."""
    origin, path = _origin(url), urlsplit(url).path.rstrip("/")
    places = [f"{origin}/.well-known/oauth-protected-resource{path}"] if path else []
    places.append(f"{origin}/.well-known/oauth-protected-resource")
    if given := in_challenge(challenge, "resource_metadata"):
        places = [given]
    for place in places:
        data = await _get(http, place)
        issuers = (data or {}).get("authorization_servers")
        if data and isinstance(issuers, list) and issuers:
            resource = str(data.get("resource") or url)
            if not url.startswith(resource.rstrip("/")):
                raise ServiceError("What it says about signing in belongs to another program.")
            return str(issuers[0]), resource, _words(data.get("scopes_supported"))
    return origin, url, []  # as it was before 2025-06-18


def _words(value: Any) -> list[str]:
    return [str(one) for one in value] if isinstance(value, list) else []


async def _find_issuer(http: httpx.AsyncClient, issuer: str) -> dict[str, Any]:
    origin, path = _origin(issuer), urlsplit(issuer).path.rstrip("/")
    places = [
        f"{origin}/.well-known/oauth-authorization-server{path}",
        f"{origin}/.well-known/openid-configuration{path}",
    ]
    if path:
        places.append(f"{origin}{path}/.well-known/openid-configuration")
    for place in places:
        data = await _get(http, place)
        if data and str(data.get("issuer") or "").rstrip("/") == issuer.rstrip("/"):
            ends = [str(data.get(f"{name}_endpoint") or "") for name in ("authorization", "token")]
            if not all(is_safe(end) for end in ends):
                raise ServiceError("Signing in there would not be encrypted.")
            if "S256" not in _words(data.get("code_challenge_methods_supported")):
                raise ServiceError("Its way of signing in is not safe enough (no PKCE).")
            return data
    raise ServiceError("It does not say how to sign in. Try it with a key instead.")


async def begin(
    url: str, challenge: str, back: str, client: dict[str, str] | None
) -> tuple[str, dict[str, Any]]:
    """Returns the page where the user agrees, and what has to be remembered until then.

    `client` is what the user has registered, or what Flow has registered there before.
    """
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as http:
        issuer, resource, scopes = await _find_resource(http, url, challenge)
        found = await _find_issuer(http, issuer)
        issuer = str(found["issuer"])
        # An id is only good where it comes from. One that the user has entered has no issuer yet.
        if not client or client.get("issuer", issuer) != issuer or client.get("back", back) != back:
            client = await _introduce(http, found, back)
    if wanted := in_challenge(challenge, "scope"):
        scopes = wanted.split()
    if "offline_access" in _words(found.get("scopes_supported")):
        scopes = [*scopes, "offline_access"]
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    digest = hashlib.sha256(verifier.encode()).digest()
    query = {
        "response_type": "code", "client_id": client["id"], "redirect_uri": back, "state": state,
        "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
        "code_challenge_method": "S256", "resource": resource,
    }  # fmt: skip
    if scopes:
        query["scope"] = " ".join(dict.fromkeys(scopes))
    if urlsplit(issuer).hostname == "accounts.google.com":  # else the key ends after an hour
        query |= {"access_type": "offline", "prompt": "consent"}
    page = str(found["authorization_endpoint"])
    page += ("&" if "?" in page else "?") + urlencode(query)
    return page, {
        "state": state, "verifier": verifier, "back": back, "resource": resource, "issuer": issuer,
        "names_itself": bool(found.get("authorization_response_iss_parameter_supported")),
        "token_endpoint": str(found["token_endpoint"]), "client": {**client, "issuer": issuer},
        "ways": _words(found.get("token_endpoint_auth_methods_supported")),
    }  # fmt: skip


def about_flow(back: str) -> dict[str, Any]:
    """What others are told about this Flow. `back` is where it wants to have the user again."""
    return {
        "client_name": "Flow", "redirect_uris": [back],
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "application_type": "web" if back.startswith("https:") else "native",
    }  # fmt: skip


async def _introduce(http: httpx.AsyncClient, found: dict[str, Any], back: str) -> dict[str, str]:
    """Get an id for Flow. It can be an address that says who Flow is, which has to be reachable
    from there: Home Assistant does it this way. Others have a form that programs can fill in."""
    issuer = str(found["issuer"])
    by_address = {"id": _origin(back) + ABOUT_PATH, "secret": "", "back": back}
    knows_addresses = bool(found.get("client_id_metadata_document_supported"))
    if knows_addresses and is_at_home(urlsplit(issuer).hostname or ""):
        return by_address
    where = str(found.get("registration_endpoint") or "")
    if where and is_safe(where):
        try:
            response = await http.post(where, json=about_flow(back))
            data = response.json()
        except (httpx.HTTPError, ValueError, OSError):
            data = None
        if isinstance(data, dict) and data.get("client_id"):
            secret = str(data.get("client_secret") or "")
            return {"id": str(data["client_id"]), "secret": secret, "back": back}
    if knows_addresses and back.startswith("https:"):
        return by_address
    raise NeedsClient(issuer)


async def finish(waiting: dict[str, Any], code: str, issuer: str) -> dict[str, Any]:
    """The user has agreed. Returns the keys, and what is needed to renew them."""
    if issuer != waiting["issuer"] if issuer or waiting["names_itself"] else False:
        raise ServiceError("The answer came from somebody else, so it was thrown away.")
    sign_in = {key: waiting[key] for key in ("client", "token_endpoint", "resource", "ways")}
    return await _ask_for_key(sign_in, {
        "grant_type": "authorization_code", "code": code, "redirect_uri": waiting["back"],
        "code_verifier": waiting["verifier"],
    })  # fmt: skip


async def renew(sign_in: dict[str, Any]) -> dict[str, Any]:
    if not sign_in.get("refresh"):
        raise ServiceError("The sign-in has ended.")
    return await _ask_for_key(
        sign_in, {"grant_type": "refresh_token", "refresh_token": sign_in["refresh"]}
    )


async def _ask_for_key(sign_in: dict[str, Any], form: dict[str, str]) -> dict[str, Any]:
    client, headers = sign_in["client"], {"Accept": "application/json"}
    form = {**form, "resource": sign_in["resource"]}
    if client.get("secret") and "client_secret_post" not in sign_in["ways"]:
        pair = f"{quote(client['id'], safe='')}:{quote(client['secret'], safe='')}"
        headers["Authorization"] = f"Basic {base64.b64encode(pair.encode()).decode()}"
    else:
        form["client_id"] = client["id"]
        if client.get("secret"):
            form["client_secret"] = client["secret"]
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as http:
            response = await http.post(sign_in["token_endpoint"], data=form, headers=headers)
        data = response.json()
    except (httpx.HTTPError, ValueError, OSError) as error:
        raise ServiceError(f"The key could not be fetched: {error}") from None
    if not isinstance(data, dict) or not data.get("access_token"):
        said = data if isinstance(data, dict) else {}
        why = said.get("error_description") or said.get("error") or response.status_code
        raise ServiceError(f"The key was refused: {str(why)[:300]}")
    try:
        lasts = float(data.get("expires_in") or 0)
    except (TypeError, ValueError):
        lasts = 0
    return {
        **sign_in, "access": str(data["access_token"]),
        "refresh": str(data.get("refresh_token") or sign_in.get("refresh") or ""),
        "ends": time.time() + lasts if lasts else 0,
    }  # fmt: skip


def is_over(sign_in: dict[str, Any]) -> bool:
    return bool(sign_in["ends"]) and time.time() > sign_in["ends"] - EARLY_S
