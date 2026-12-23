"""A strict website to try Flow's manners on. `python gate.py PORT`.

It behaves like those that turn robots away, with shorter times:

- /shop/N       pages with a limit. Too many get 429 and Retry-After, and going on makes it longer.
- /slow/N       the same, but it says so with a page and without a time.
- /checked/N    a check that finishes by itself in a real browser, and is remembered by a cookie.
- /captcha/N    a question that only a person answers, in a frame of another host. Remembered, too.
- /refused      no, whoever asks.
- /search?q=    results, with the same limit as a page.
- /api/N        data, for the same limit.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections import Counter, defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

# What scripts of such sites look at. Something is wrong if any of it is true.
SIGNS = """
const signs = [];
if (navigator.webdriver) signs.push("webdriver");
const old = Error.prepareStackTrace;
let read = false;
Error.prepareStackTrace = () => { read = true; return ""; };
console.debug(new Error("x"));
Error.prepareStackTrace = old;
if (read) signs.push("somebody listens to the console");
if (/Headless/.test(navigator.userAgent)) signs.push("headless");
if (!document.createElement("canvas").getContext("webgl")) signs.push("no 3D");
const traces = Object.getOwnPropertyNames(window).some((n) => /playwright|__pw|cdc_|flow/i.test(n));
if (traces) signs.push("traces");
"""
CHECKING = """<title>Just a moment...</title><h1>{host}</h1>
<p>Checking your browser before you go on.</p><script>
setTimeout(async () => {{ {signs}
  const body = JSON.stringify(signs);
  await fetch("/cdn-cgi/challenge-platform/passed", {{method: "POST", body}});
  location.reload();
}}, {ms});</script>"""
CAPTCHA = """<title>{host}</title><h1>One more step</h1><p>Please verify you are human.</p>
<iframe src="{frame}" title="Widget containing a security challenge" width=320 height=90></iframe>
<script>addEventListener("message", async (e) => {{
  await fetch("/solved", {{method: "POST", body: String(e.data)}});
  location.reload(); }});</script>"""
WIDGET = """<title>Challenge</title><button id=human>I am human</button><script>
document.querySelector("#human").onclick = (e) => e.isTrusted && parent.postMessage("yes", "*");
</script>"""
PAGE = (
    "<title>{what} {n}</title><h1>{what} {n}</h1><p id=price>{price} EUR</p><a href={next}>Next</a>"
)


class Gate(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0, pages: int = 8, window: float = 4, pause: float = 3) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.pages, self.window, self.pause = pages, window, pause  # allowed in a window; seconds
        self.check_ms = 700
        self.forgives: set[str] = set()  # signs of a robot that it does not mind
        self.log: list[tuple[float, str, int]] = []  # when, what, answer
        self.visits: dict[str, deque[float]] = defaultdict(deque)
        self.banned: dict[str, float] = {}
        self.bans = 0
        self.signs: list[list[str]] = []
        self.solved = 0
        self.quiet = False
        self.lock = threading.Lock()

    def forget(self) -> None:
        with self.lock:
            self.log.clear()
            self.visits.clear()
            self.banned.clear()
            self.signs.clear()
            self.bans = self.solved = 0

    def count(self, start: str = "/") -> Counter[int]:
        """How often it gave which answer."""
        return Counter(code for _, path, code in self.log if path.startswith(start))

    def wait_for(self, who: str) -> float:
        """How long somebody has to stay away. Coming back too early starts it again."""
        with self.lock:
            now, seen = time.monotonic(), self.visits[who]
            if self.banned.get(who, 0) > now:
                self.banned[who] = now + self.pause
                return self.pause
            while seen and seen[0] < now - self.window:
                seen.popleft()
            seen.append(now)
            if len(seen) > self.pages:
                self.bans += 1
                self.banned[who] = now + self.pause
                return self.pause
            return 0


class Handler(BaseHTTPRequestHandler):
    server: Gate
    protocol_version = "HTTP/1.1"

    def answer(self, code: int, body: str, kind: str = "text/html", **headers: str) -> None:
        data = body.encode()
        self.server.log.append((time.monotonic(), self.path, code))
        self.send_response(code)
        for name, value in {"Content-Type": f"{kind}; charset=utf-8", **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parts, host = urlsplit(self.path), self.headers.get("Host", "")
        _, what, *rest = parts.path.split("/")
        n, cookies = (rest or [""])[0], self.headers.get("Cookie", "")
        n = n if n.isdigit() else ""
        about = {
            "what": what.title(), "n": n or 1, "price": 100 + int(n or 1) % 50,
            "next": f"/{what}/{int(n or 1) + 1}",
        }  # fmt: skip
        page = PAGE.format(**about)
        match what:
            case "shop" | "api" | "search":
                if wait := self.server.wait_for("site"):
                    self.answer(429, "Too many requests", Retry_After=f"{wait:.0f}")
                elif what == "api":
                    self.answer(200, json.dumps({"n": n, "price": about["price"]}), "text/json")
                elif what == "search":
                    query = parse_qs(parts.query).get("q", [""])[0]
                    links = "".join(
                        f'<li><h2><a href="/shop/{i}">{query} {i}</a></h2><p>About {query}'
                        for i in range(1, 6)
                    )
                    self.answer(200, f"<title>{query}</title><ol>{links}</ol>")
                else:
                    self.answer(200, page)
            case "slow":
                if self.server.wait_for("slow"):
                    text = "<title>Slow down</title><h1>You are being rate limited</h1>"
                    self.answer(503, text)
                else:
                    self.answer(200, page)
            case "checked":
                if "passed=1" in cookies:
                    self.answer(200, page)
                else:
                    text = CHECKING.format(host=host, signs=SIGNS, ms=self.server.check_ms)
                    self.answer(403, text, cf_mitigated="challenge")
            case "captcha":
                if "solved=1" in cookies:
                    self.answer(200, page)
                else:
                    port = self.server.server_port
                    frame = f"http://localhost:{port}/recaptcha/widget"
                    self.answer(403, CAPTCHA.format(host=host, frame=frame))
            case "recaptcha":
                self.answer(200, WIDGET)
            case "refused":
                text = "<title>Access Denied</title><h1>Access Denied</h1><p>Reference #18.2d351ab8"
                self.answer(403, text)
            case "quiet":  # says that it is too much, but only in words
                self.server.quiet = not self.server.quiet
                self.answer(200, "<h1>Rate limit exceeded</h1>" if self.server.quiet else page)
            case "favicon.ico":
                self.answer(404, "")
            case _:
                self.answer(200, "<title>Welcome</title><h1>Welcome</h1><a href=/shop/1>Shop</a>")

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        forever = "Max-Age=86400; Path=/; HttpOnly"
        if self.path == "/cdn-cgi/challenge-platform/passed":
            signs = [sign for sign in json.loads(body) if sign not in self.server.forgives]
            self.server.signs.append(signs)
            self.answer(200, "", Set_Cookie=f"passed={int(not signs)}; {forever}")
        elif self.path == "/solved" and body == "yes":
            self.server.solved += 1
            self.answer(200, "", Set_Cookie=f"solved=1; {forever}")
        else:
            self.answer(404, "")

    def log_message(self, *_: object) -> None:
        pass


def start(**options: float) -> Gate:
    gate = Gate(**options)
    threading.Thread(target=gate.serve_forever, daemon=True).start()
    return gate


if __name__ == "__main__":
    Gate(int(sys.argv[1])).serve_forever()
