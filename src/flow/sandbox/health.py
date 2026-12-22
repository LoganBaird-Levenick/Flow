"""Container health check: is the control API up, and is Chrome running?"""

from __future__ import annotations

import json
import os
import socket
import sys


def main() -> int:
    path = os.path.join(os.environ.get("FLOW_CONTROL_DIR", "/run/flow/control"), "sandbox.sock")
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(8)
        connection.connect(path)
        connection.sendall(b"GET /health HTTP/1.0\r\nHost: sandbox\r\n\r\n")
        reply = b"".join(iter(lambda: connection.recv(4096), b""))
    return 0 if json.loads(reply.partition(b"\r\n\r\n")[2])["chrome"] else 1


if __name__ == "__main__":
    sys.exit(main())
