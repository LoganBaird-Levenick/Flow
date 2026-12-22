"""A small website to try things on: with logins, a shop and a chat. `python site.py PORT`."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

USER, PASSWORD, CODE = "ada@example.com", "pa\"ss'w\\rd €", "123456"

PAGES = {
    "/login": """<title>Sign in</title><form method=post action=/login>
        <label>Email <input name=email type=email></label>
        <label>Password <input name=password type=password></label>
        <button>Sign in</button></form><p role=alert>{error}</p>""",
    # First the name, then the password, then a code, all by script, as large sites do.
    "/steps": """<title>Sign in</title><div id=app></div><script>
        const app = document.querySelector("#app"), data = {};
        const step = (html, name, next) => {
          app.innerHTML = html + "<button type=button>Next</button>";
          const go = () => { data[name] = app.querySelector("input").value; next(); };
          app.querySelector("button").onclick = go;
          app.querySelector("input").onkeydown = (e) => { if (e.key === "Enter" && name !== "code") go(); };
        };
        setTimeout(() => step("<input autocomplete=username aria-label=Email>", "email", () =>
          setTimeout(() => step("<input type=password name=pw>", "password", () =>
            setTimeout(() => step("<input autocomplete=one-time-code maxlength=6>", "code", async () => {
              const reply = await fetch("/api/login", {method: "POST", body: JSON.stringify(data)});
              if (reply.ok) location.href = "/home"; else app.innerHTML += "<p role=alert>Wrong</p>";
            }), 300)), 300)), 500);</script>""",
    "/shop": """<title>Shop</title><input id=q placeholder=Search><button onclick="log('search')">Search</button>
        <button id=cart onclick="log('cart')">Add to cart</button>
        <button id=buy onclick="log('buy')">Buy now</button>
        <form id=order method=post action=/order><input name=note><button>Place your order</button></form>
        <a id=more href=/shop?order-history>Order history</a>
        <script>const log = (what) => fetch("/log", {method: "POST", body: what});</script>""",
    "/chat": """<title>Chat</title><div><div id=box contenteditable style="border:1px solid;height:40px"></div>
        <button aria-label="Send message" onclick="send()">➤</button></div>
        <script>const send = () => fetch("/log", {method: "POST", body: "sent " + box.innerText.trim()});
        box.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); send(); } };</script>""",
}  # fmt: skip


class Site(BaseHTTPRequestHandler):
    log: list[str]

    def reply(self, body: str, status: int = 200, **headers: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path)
        signed_in = "session=" in (self.headers.get("Cookie") or "")
        if path.path == "/home":
            self.reply(
                "<title>Home</title><h1>Welcome Ada</h1><a hidden href=/logout>Log out</a>"
                if signed_in
                else "<title>Home</title><h1>Hello</h1><a href=/login>Log in</a>"
            )
        elif path.path == "/log":
            self.reply(json.dumps(self.log))
        elif path.path in PAGES:
            page = PAGES[path.path]
            self.reply(page.replace("{error}", "Wrong password" if "error" in path.query else ""))
        else:
            self.reply("Not found", 404)

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        cookie = "session=0123456789abcdef; HttpOnly; Path=/; Max-Age=3600"
        if self.path == "/login":
            form = {name: values[0] for name, values in parse_qs(body).items()}
            right = (form.get("email"), form.get("password")) == (USER, PASSWORD)
            self.log.append(f"login {'right' if right else 'wrong'}")
            if right:
                self.reply("", 303, Location="/home", Set_Cookie=cookie)
            else:
                self.reply("", 303, Location="/login?error")
        elif self.path == "/api/login":
            right = json.loads(body) == {"email": USER, "password": PASSWORD, "code": CODE}
            self.log.append(f"steps {'right' if right else 'wrong'}")
            self.reply("", 200 if right else 403, **({"Set_Cookie": cookie} if right else {}))
        elif self.path == "/order":
            self.log.append("order")
            self.reply("<h1>Thank you</h1>")
        else:
            self.log.append(body)
            self.reply("")

    def log_message(self, *_: object) -> None:
        pass


def serve(port: int = 0) -> ThreadingHTTPServer:
    """`server.log` is what visitors did, `server.server_port` where it is."""
    handler = type("Handler", (Site,), {"log": []})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.log = handler.log  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    serve(int(sys.argv[1]))
    threading.Event().wait()
