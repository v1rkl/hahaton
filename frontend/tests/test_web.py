"""Loopback HTTP boundary and browser-specific owner semantics. No external calls."""
import base64
import hashlib
import http.client
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from frontend import web_session
from frontend.session import SOL_LIMIT
from frontend.web import WebServer
from frontend.tests.test_bridge import Stub, wait_for


class Client:
    def __init__(self, server):
        self.server = server
        self.host = f"127.0.0.1:{server.server_port}"
        self.token = ""

    def request(self, path, body=None, status=200, **extra):
        headers = {"Host": self.host, "Origin": "http://" + self.host,
                   "Content-Type": "application/json", "X-Aegis-Session": self.token}
        headers.update(extra)
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
        with closing(http.client.HTTPConnection(self.host, timeout=4)) as connection:
            connection.request("GET" if body is None else "POST", path, body, headers)
            with connection.getresponse() as response:
                assert response.status == status
                assert response.getheader("Cache-Control") == "no-store"
                assert not response.getheader("Access-Control-Allow-Origin")
                data = response.read()
                if response.headers.get_content_type() == "application/json":
                    data = json.loads(data)
                return data, response.headers

    def start(self):
        data, _ = self.request("/api/session", {})
        self.token = data["token"]
        return data

    def poll(self):
        return self.request("/api/poll", {"seq": 0})[0]

    def dispatch(self, action, tab="github", **args):
        if "generation" not in args:
            args["generation"] = self.poll()["tabs"][tab]["generation"]
        return self.request("/api/dispatch", dict(action=action, args=dict(tab=tab, **args)))[0]

    def run(self, action, tab="github", **args):
        assert self.dispatch(action, tab, **args)["ok"]
        wait_for(lambda: not self.poll()["active"])
        return self.poll()["tabs"][tab]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    with WebServer(0, Stub) as server:
        thread = threading.Thread(target=server.serve_forever, args=(.03,))
        thread.start()
        try:
            yield Client(server)
        finally:
            server.shutdown()
            thread.join()


def test_static_allowlist_and_headers(client):
    page, headers = client.request("/")
    csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp and "unsafe" not in csp
    assert b"BOARD_HASH" not in page and b"unsafe-eval" not in page
    assert b"<!-- WEB HOME -->" not in page
    assert page.index(b"/board.js") < page.index(b"/diagram.js") < page.index(b"/web.js")
    for path in ("/style.css", "/web.css", "/board.js", "/diagram.js", "/web.js"):
        assert path.encode() in page and client.request(path)[0]
    for path in ("/index.html", "/../web.py", "/board.js?query", "/api/poll", "/api/session"):
        client.request(path, status=404)
    client.request("/", Host="localhost", status=403)


def test_same_origin_and_strict_json(client):
    for changes in (dict(Origin="null"), dict(Origin=""), dict(Origin="http://localhost:8787"),
                    dict(Host="other.local")):
        client.request("/api/session", {}, status=403, **changes)
    client.request("/api/session", {}, status=415, **{"Content-Type": "text/plain"})
    for body in (b"\xff", b"{", b'{"a":NaN}', b"[" * 2000, [], {"extra": "value"}):
        client.request("/api/session", body, status=400)
    client.request("/api/session", b" " * (384 * 1024 + 1), status=413)
    for endpoint in ("/api/poll", "/api/dispatch"):
        client.request(endpoint, {}, status=401)
    assert not client.server.sessions
    created = client.start()
    assert len(client.token) >= 32 and created["grok"] is False
    assert client.poll()["grok"] is False
    client.request("/api/poll", {"seq": True}, status=400)
    client.request("/api/poll", b'{"seq": 0, "seq": 1}', status=400)
    for body in ({}, {"action": [], "args": {}}, {"action": "run", "args": []}):
        client.request("/api/dispatch", body, status=400)
    client.token += "invalid"
    client.request("/api/poll", {"seq": 0}, status=401)


def test_isolated_owner_and_capability(client, monkeypatch):
    client.start()
    for action in ("dictate", "invite", "share", "__dict__", "preview", "analyze"):
        assert not client.dispatch(action)["ok"]
    assert not client.dispatch("load", authorized=True, url="https://github.com/x/y", generation=True)["ok"]
    assert not client.dispatch("run", mode="local_project", text="", path="/tmp")["ok"]
    assert not client.dispatch("run", mode="local_project", text="x" * 2001)["ok"]
    active = client.run("run", mode="local_project", text="")
    assert active["facts"]
    assert not client.dispatch("load", authorized=True, url="https://github.com/x/y", generation=0)["ok"]
    assert not client.dispatch("propose", provider="grok", consent=True, id="a", text="")["ok"]
    other = Client(client.server)
    monkeypatch.setenv("XAI_API_KEY", "test-only")
    assert other.start()["grok"] is True and other.token != client.token
    state = other.poll()
    assert state["grok"] and not state["events"] and not state["tabs"]["github"]["facts"]
    assert "test-only" not in json.dumps(state)
    other.run("run", mode="local_project", text="")
    assert other.run("preview", text="example", id="a")["preview"]
    assert not other.dispatch("analyze", text="example", id="a", consent=False)["ok"]
    assert other.run("draft", text="edited")["preview"] is None
    assert not other.dispatch("analyze", text="example", id="a", consent=True)["ok"]


def test_solidity_bytes_only(client):
    client.start()
    large = base64.b64encode(b"a" * (SOL_LIMIT + 1)).decode()
    for name, body in (("../x.sol", "WA=="), ("C:\\x.sol", "WA=="), ("x.sol.txt", "WA=="),
                       ("x.sol", ""), ("x.sol", "**"), ("x.sol", large), ("x.sol", [])):
        assert not client.dispatch("choose", "web3", name=name, body=body)["ok"]
    body = base64.b64encode(b"x" * SOL_LIMIT).decode()
    tab = client.run("choose", "web3", name="Example.sol", body=body)
    assert tab["filename"] == "Example.sol" and body not in json.dumps(client.poll())
    assert not client.dispatch("choose", "web3", generation=0, name="late.sol", body="WA==")["ok"]
    client.run("run", "web3", text="", mode="solidity", tx="")
    session = client.server.sessions[client.token].session
    assert session.engine.calls[-1].payload["body"] == b"x" * SOL_LIMIT


def test_rejected_replacement_cannot_run_previously_selected_bytes(client):
    client.start()
    client.run("choose", "web3", name="Last.sol", body="WA==")
    assert not client.dispatch("choose", "web3", name="Empty.sol", body="")["ok"]
    assert not client.poll()["tabs"]["web3"]["filename"]
    assert not client.dispatch("run", "web3", mode="solidity", text="")["ok"]


def test_expiry_capacity_and_cancel_only_observed_operation(client):
    client.start()
    owner = client.server.sessions[client.token]
    owner.session.engine.hold.add("run")
    assert client.dispatch("run", mode="local_project", text="")["ok"]
    active = client.poll()["active"]
    owner.last_dispatch -= 1801
    assert client.poll()["active"] == active
    op = active["operation"]
    assert not client.dispatch("cancel", operation=True)["ok"]
    assert not client.dispatch("cancel", "web3", operation=op)["ok"]
    assert client.dispatch("cancel", operation=op)["ok"]
    assert client.dispatch("run", mode="local_project", text="")["ok"]
    assert not client.dispatch("cancel", operation=op)["ok"]
    assert client.dispatch("cancel", operation=client.poll()["active"]["operation"])["ok"]
    for _ in range(7):
        Client(client.server).start()
    client.request("/api/session", {}, status=503)
    then = owner.last_dispatch
    client.poll()
    assert then == owner.last_dispatch
    owner.last_dispatch -= 1801
    client.request("/api/poll", {"seq": 0}, status=401)
    assert owner.session.closed
    assert Client(client.server).start()["token"] != client.token


PATCH = b"--- a/file\n+++ b/file\n"


def approved(client):
    client.start()
    engine = client.server.sessions[client.token].session.engine
    engine.data["propose"]["digest"] = hashlib.sha256(PATCH).hexdigest()
    engine.data["export"]["patch_bytes"] = PATCH
    client.run("run", mode="local_project", text="")
    client.run("propose", id="a", provider="local", text="", consent=False)
    checked = client.run("recheck")
    assert not client.dispatch("export")["ok"]
    key = checked["review"]["key"]
    assert not client.dispatch("review", op="accept", key=key | {"digest": "forged"})["ok"]
    client.run("review", op="accept", key=key)
    return engine, checked["generation"]


def test_approved_attachment_and_replay(client):
    engine, generation = approved(client)
    data, headers = client.request("/api/dispatch", dict(action="export", args=dict(
        tab="github", generation=generation)))
    assert data == PATCH and headers["Content-Disposition"] == 'attachment; filename="aegis.diff"'
    assert headers.get_content_type() == "application/octet-stream"
    assert not client.dispatch("export", generation=generation)["ok"]
    assert "patch_bytes" not in json.dumps(client.poll())
    engine.data["export"]["patch_bytes"] = b"wrong"
    assert not client.dispatch("export")["ok"]


def test_export_timeout_and_no_late_download(client, monkeypatch):
    engine, generation = approved(client)
    engine.hold.add("export")
    monkeypatch.setattr(web_session, "EXPORT_TIMEOUT", .15)
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(client.dispatch, "export", generation=generation)
        wait_for(lambda: engine.calls[-1].action == "export")
        old = engine.calls[-1]
        assert not client.dispatch("cancel", operation=client.poll()["active"]["operation"])["ok"]
        assert not client.dispatch("export", generation=generation)["ok"]
        assert result.result(timeout=2) == {"ok": False, "code": "timeout"}
    assert old.cancel.is_set()
    engine.hold.clear()
    old.release.set()
    wait_for(old.done.is_set)
    assert not client.dispatch("export", generation=generation)["ok"]
    assert client.dispatch("export") == PATCH


def test_invalidated_export_discards_late_bytes(client):
    engine, generation = approved(client)
    key = client.poll()["tabs"]["github"]["review"]["key"]
    engine.hold.add("export")
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(client.dispatch, "export", generation=generation)
        wait_for(lambda: engine.calls[-1].action == "export")
        old = engine.calls[-1]
        assert client.dispatch("review", op="changes", key=key)["ok"]
        assert not future.result(timeout=2)["ok"] and old.cancel.is_set()
    old.release.set()
    wait_for(old.done.is_set)
    assert not client.dispatch("export")["ok"]
    assert not client.poll()["tabs"]["github"]["review"]["can_export"]
