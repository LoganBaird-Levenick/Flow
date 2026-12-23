"""Packs a folder as an extension that Chrome installs from a file, for docker/Dockerfile.

    python extension.py <folder> <where to>

Chrome wants a signature, and takes the name of the extension from the key. Nobody needs the key
again, so it is made for this one time and not kept.
"""

import hashlib
import io
import json
import struct
import sys
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

UPDATE = """\
<?xml version='1.0' encoding='UTF-8'?>
<gupdate xmlns='http://www.google.com/update2/response' protocol='2.0'>
  <app appid='{id}'><updatecheck codebase='{file}' version='{version}'/></app>
</gupdate>
"""


def field(number: int, data: bytes) -> bytes:
    """One field of a protocol buffer."""

    def varint(value: int) -> bytes:
        out = b""
        while value > 127:
            out += bytes([value & 127 | 128])
            value >>= 7
        return out + bytes([value])

    return varint(number << 3 | 2) + varint(len(data)) + data


def pack(folder: Path) -> tuple[str, bytes]:
    """The name and the content of a CRX3 file."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file() and "_metadata" not in path.parts:  # Chrome's own notes
                archive.write(path, path.relative_to(folder))
    body = buffer.getvalue()
    key = rsa.generate_private_key(65537, 2048)
    public = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    name = hashlib.sha256(public).digest()[:16]
    signed = field(1, name)
    signature = key.sign(
        b"CRX3 SignedData\x00" + struct.pack("<I", len(signed)) + signed + body,
        padding.PKCS1v15(), hashes.SHA256(),
    )  # fmt: skip
    header = field(2, field(1, public) + field(2, signature)) + field(10000, signed)
    start = b"Cr24" + struct.pack("<II", 3, len(header)) + header
    return "".join(chr(ord("a") + int(digit, 16)) for digit in name.hex()), start + body


def main() -> None:
    folder, target = Path(sys.argv[1]), Path(sys.argv[2])
    target.mkdir(parents=True, exist_ok=True)
    id, data = pack(folder)
    file = target / f"{id}.crx"
    file.write_bytes(data)
    version = json.loads((folder / "manifest.json").read_text())["version"]
    text = UPDATE.format(id=id, file=file.absolute().as_uri(), version=version)
    file.with_suffix(".xml").write_text(text)


if __name__ == "__main__":
    main()
