"""Alerts that a phone or computer shows by itself, even when Flow is not open there.

The browser gives us an address at the push service of its maker (Apple, Google, Mozilla or
Microsoft) and a key. The service only carries the message: it is encrypted for the browser
(RFC 8291), and signed, so that nobody else can send there (RFC 8292).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx2 as httpx
from cryptography.hazmat.primitives import hashes, hmac, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .config import Settings
from .devices import Device, Devices, address_of
from .languages import say
from .problems import Problem

log = logging.getLogger("flow.push")

CURVE = ec.SECP256R1()
POINT = serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
LIFE_S = 12 * 3600  # how long the service keeps a message for a device that is off
CONTACT = "https://github.com/LoganBaird-Levenick/Flow"  # whom the service can ask
MARK = 8030  # tells a browser that it can show the message without help from sw.js


def encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(key: bytes, data: bytes) -> bytes:
    mac = hmac.HMAC(key, hashes.SHA256())
    mac.update(data)
    return mac.finalize()


def encrypt(
    text: bytes, theirs: bytes, secret: bytes,
    ours: ec.EllipticCurvePrivateKey | None = None, salt: bytes | None = None,
) -> bytes:  # fmt: skip
    """Encrypt for one browser. `theirs` and `secret` come from its subscription."""
    ours = ours or ec.generate_private_key(CURVE)
    salt = salt or os.urandom(16)
    own_point = ours.public_key().public_bytes(*POINT)
    shared = ours.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(CURVE, theirs))
    start = _mac(_mac(secret, shared), b"WebPush: info\0" + theirs + own_point + b"\1")
    seed = _mac(salt, start)
    key = _mac(seed, b"Content-Encoding: aes128gcm\0\1")[:16]
    nonce = _mac(seed, b"Content-Encoding: nonce\0\1")[:12]
    head = salt + (4096).to_bytes(4) + bytes([len(own_point)]) + own_point
    return head + AESGCM(key).encrypt(nonce, text + b"\2", None)


class Push:
    def __init__(
        self, settings: Settings, devices: Devices,
        transport: httpx.AsyncBaseTransport | None = None,
        wants: Callable[[Device], bool] = lambda _: True,
    ) -> None:  # fmt: skip
        self.settings = settings  # of the first person, as there is one key for all
        self.devices = devices
        self.wants = wants  # whether these alerts are for the person with this device
        self.transport = transport

    @property
    def key(self) -> ec.EllipticCurvePrivateKey:
        """What all messages of this Flow are signed with. Made once."""
        path = self.settings.data_dir / "push.key"
        if not path.exists():
            number = ec.generate_private_key(CURVE).private_numbers().private_value
            path.touch(mode=0o600)
            path.write_text(encode(number.to_bytes(32)))
        return ec.derive_private_key(int.from_bytes(decode(path.read_text())), CURVE)

    @property
    def public_key(self) -> str:
        return encode(self.key.public_key().public_bytes(*POINT))

    def _signature(self, endpoint: str) -> str:
        parts = urlsplit(endpoint)
        claims = {
            "aud": f"{parts.scheme}://{parts.netloc}", "exp": int(time.time()) + LIFE_S,
            "sub": CONTACT,
        }  # fmt: skip
        signed = ".".join(
            encode(json.dumps(part).encode()) for part in ({"typ": "JWT", "alg": "ES256"}, claims)
        )
        r, s = decode_dss_signature(self.key.sign(signed.encode(), ec.ECDSA(hashes.SHA256())))
        return f"{signed}.{encode(r.to_bytes(32) + s.to_bytes(32))}"

    async def send(
        self, title: str, text: str, path: str, urgent: bool = False,
        answer: dict[str, str] | None = None, only: Device | None = None,
    ) -> str:  # fmt: skip
        """To every device that wants alerts, or to one. Returns what went wrong, if anything."""
        trouble = ""
        for device in [only] if only else list(self.devices.known.values()):
            if not device.push or not (only or self.wants(device)):
                continue
            message = {
                "web_push": MARK,
                "notification": {
                    "title": title, "body": text[:700], "tag": path or "flow",
                    "navigate": device.push["home"] + path,
                },
                "answer": answer,
            }  # fmt: skip
            try:
                await self._deliver(device, json.dumps(message).encode(), urgent)
            except (OSError, httpx.HTTPError, ValueError) as error:
                trouble = f"{device.name}: {error}"
                log.warning("could not send an alert to %s: %s", device.name, error)
        return trouble

    async def _deliver(self, device: Device, message: bytes, urgent: bool) -> None:
        there = device.push
        async with httpx.AsyncClient(transport=self.transport, timeout=20) as client:
            response = await client.post(
                there["endpoint"],
                content=encrypt(message, decode(there["p256dh"]), decode(there["auth"])),
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Encoding": "aes128gcm",
                    "TTL": str(LIFE_S),
                    "Urgency": "high" if urgent else "normal",
                    "Authorization": f"vapid t={self._signature(there['endpoint'])}, "
                    f"k={self.public_key}",
                },
            )
        if response.status_code in (404, 410):  # the user has taken the permission back
            device.push = {}
            self.devices.save()
        elif response.status_code >= 300:
            raise ValueError(f"the push service answered {response.status_code}")

    # -- API ------------------------------------------------------------------------------

    def routes(self) -> list[Route]:
        path = "/api/devices/push"
        return [
            Route(path, self.describe, methods=["GET"]),
            Route(path, self.subscribe, methods=["PUT"]),
            Route(path, self.unsubscribe, methods=["DELETE"]),
            Route(f"{path}/test", self.test, methods=["POST"]),
        ]

    @staticmethod
    def _device(request: Request) -> Device:
        device = getattr(request.state, "device", None)
        if device is None:
            raise Problem("Reload the page first.")  # which gives this browser a key of its own
        return device

    async def describe(self, request: Request) -> JSONResponse:
        device = getattr(request.state, "device", None)
        return JSONResponse({"key": self.public_key, "on": bool(device and device.push)})

    async def subscribe(self, request: Request) -> Response:
        device, data = self._device(request), await request.json()
        keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
        endpoint = str(data.get("endpoint") or "")
        if urlsplit(endpoint).scheme != "https" or not (keys.get("p256dh") and keys.get("auth")):
            raise Problem("This browser did not say where its alerts go.")
        device.push = {
            "endpoint": endpoint, "p256dh": str(keys["p256dh"]), "auth": str(keys["auth"]),
            "home": address_of(request),
        }  # fmt: skip
        self.devices.save()
        return Response(status_code=204)

    async def unsubscribe(self, request: Request) -> Response:
        self._device(request).push = {}
        self.devices.save()
        return Response(status_code=204)

    async def test(self, request: Request) -> Response:
        device = self._device(request)
        language = self.settings.language
        title = say("Flow can reach you", language)
        text = say("This is a test. Messages look like this.", language)
        if trouble := await self.send(title, text, "/", only=device):
            raise Problem(f"That did not work. {trouble}")
        if not device.push:
            raise Problem("This browser does not take alerts any more. Switch them on again.")
        return Response(status_code=204)
