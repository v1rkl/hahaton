"""Loopback-only HTTP transport for the AEGIS owner dashboard."""
import argparse
import json
import secrets
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .web_session import WebSession


UI = Path(__file__).with_name("ui")
STYLES = ("/style.css", "/web.css")
SCRIPTS = ("/board.js", "/diagram.js", "/web.js")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
BODY_LIMIT = 384 * 1024
IDLE_SECONDS = 30 * 60
CAPACITY = 8


def _page():
    template = (UI / "index.html").read_text(encoding="utf-8")
    page = "\n".join(line for line in template.splitlines()
                     if '<meta http-equiv="Content-Security-Policy"' not in line)
    styles = "\n".join(f'<link rel="stylesheet" href="{path}">' for path in STYLES)
    scripts = "\n".join(f'<script defer src="{path}"></script>' for path in SCRIPTS)
    page = page.replace("<style>/* STYLE */</style>", styles)
    page = page.replace("<script>/* SCRIPT */</script>", scripts)
    return page.replace("<!-- WEB HOME -->", (UI / "home.html").read_text(encoding="utf-8")).encode()


class WebServer(ThreadingHTTPServer):
    def __init__(self, port, engine_factory):
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.engine_factory = engine_factory
        self.sessions = {}
        self.lock = threading.Lock()
        self.closed = False

    def _expire(self):
        cutoff = time.monotonic() - IDLE_SECONDS
        for token, owner in list(self.sessions.items()):
            if owner.last_dispatch < cutoff:
                with owner.session.lock:
                    if owner.session.active:
                        continue
                    del self.sessions[token]
                owner.session.close()

    def service_actions(self):
        with self.lock:
            self._expire()

    def create(self):
        with self.lock:
            self._expire()
            if self.closed or len(self.sessions) >= CAPACITY:
                return None
            token = secrets.token_urlsafe(32)
            owner = WebSession(self.engine_factory())
            self.sessions[token] = owner
            return {"token": token, "grok": owner.grok}

    def lookup(self, token, dispatch):
        with self.lock:
            self._expire()
            owner = self.sessions.get(token)
            if owner and dispatch:
                owner.last_dispatch = time.monotonic()
            return owner

    def server_close(self):
        super().server_close()
        with self.lock:
            self.closed = True
            for owner in self.sessions.values():
                owner.session.close()
            self.sessions.clear()


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _invalid_number(value):
    raise ValueError


class Handler(BaseHTTPRequestHandler):
    timeout = 12

    def log_message(self, *args):
        # Avoid writing URLs, including rejected requests, to a terminal.
        pass

    def _send(self, status, content_type, data, download=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if download:
            self.send_header("Content-Disposition", 'attachment; filename="aegis.diff"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, data, status=200):
        self._send(status, "application/json", json.dumps(data, allow_nan=False).encode())

    def send_error(self, code, message=None, explain=None):
        self._json({"ok": False, "code": "invalid"}, code)

    def do_GET(self):
        if self.headers.get_all("Host") != [self.server.host]:
            return self.send_error(403)
        if self.path == "/":
            return self._send(200, "text/html; charset=utf-8", _page())
        if self.path not in STYLES + SCRIPTS:
            return self.send_error(404)
        kind = "text/css" if self.path in STYLES else "text/javascript"
        self._send(200, kind + "; charset=utf-8", (UI / self.path[1:]).read_bytes())

    def do_POST(self):
        host = self.server.host
        if self.headers.get_all("Host") != [host] or self.headers.get_all("Origin") != ["http://" + host]:
            return self.send_error(403)
        if self.path not in ("/api/session", "/api/poll", "/api/dispatch"):
            return self.send_error(404)
        if (len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"):
            return self.send_error(415)
        sizes = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(sizes) != 1
                or not sizes[0].isascii() or not sizes[0].isdigit()):
            return self.send_error(400)
        if len(sizes[0]) > 10:
            return self.send_error(413)
        size = int(sizes[0])
        if size > BODY_LIMIT:
            self.send_error(413)
            # Let a bounded in-flight upload finish so closing the connection
            # does not reset a client still writing when we rejected the body.
            self.connection.settimeout(.25)
            self.rfile.read(min(size, BODY_LIMIT * 2))
            return
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                              parse_constant=_invalid_number, parse_float=_invalid_number)
        except (ValueError, RecursionError):
            return self.send_error(400)
        if not isinstance(body, dict):
            return self.send_error(400)
        if self.path == "/api/session":
            if body:
                return self.send_error(400)
            session = self.server.create()
            if not session:
                return self._json({"ok": False, "code": "busy"}, 503)
            return self._json(session)
        tokens = self.headers.get_all("X-Aegis-Session", [])
        owner = self.server.lookup(tokens[0], self.path == "/api/dispatch") if len(tokens) == 1 else None
        if not owner:
            return self._json({"ok": False, "code": "expired"}, 401)
        if self.path == "/api/poll":
            if body.keys() != {"seq"} or type(body["seq"]) is not int or body["seq"] < 0:
                return self.send_error(400)
            return self._json(owner.poll(body["seq"]))
        if (body.keys() != {"action", "args"} or not isinstance(body["action"], str)
                or not isinstance(body["args"], dict)):
            return self.send_error(400)
        result = owner.dispatch(body["action"], body["args"])
        if isinstance(result, bytes):
            return self._send(200, "application/octet-stream", result, download=True)
        self._json(result)


def main():
    parser = argparse.ArgumentParser(description="AEGIS local web dashboard")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("Choose a port from 0 to 65535.")
    try:
        from backend.api import Engine
    except ModuleNotFoundError as exc:
        parser.error(f"Install the backend and its dependencies. Missing {exc.name}.")
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with WebServer(args.port, Engine) as server:
            print(f"http://{server.host}/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
