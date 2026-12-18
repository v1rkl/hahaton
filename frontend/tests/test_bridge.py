"""Contract tests with a controllable Engine, including non-cooperative callbacks."""
import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

from frontend.bridge import Bridge
from frontend.session import Session, read_solidity


URL = "https://github.com/example/project"
TX = "0x" + "a" * 64


def wait_for(predicate):
    until = time.monotonic() + 2
    while not predicate():
        assert time.monotonic() < until, "operation timed out"
        time.sleep(0.005)


class Stub:
    """Capture payloads and allow a cancelled operation to complete out of order."""

    def __init__(self):
        self.calls = []
        self.hold = set()
        self.fail = set()
        self.data = {
            "load": {"file_count": 8, "partial": True, "skipped": [{"file": "a"}]},
            "run": {"facts": [{"id": "a", "rule": "ALERT-PATH", "fixable": True},
                              {"id": "b", "rule": "LOG-SAMPLE", "fixable": False}],
                    "summary": {"fields": {"v1": "new_role", "v2": "actor.role"},
                                "linkable": True, "tx": TX}},
            "dictate": {"text": "spoken task"},
            "preview": {"safe_payload": {"id": "a"}},
            "analyze": {"id": "a", "reason": "reason"},
            "propose": {"id": "a", "digest": "hash", "diff_preview": "+ test", "source": "Local rule"},
            "link": {"indices": [0], "actual": [], "expected": ["a"]},
            "recheck": {"passed": True, "before": ["a"], "after": []},
            "export": {"patch_bytes": b"approved"},
        }

    async def execute(self, action, payload, emit, cancel):
        call = SimpleNamespace(action=action, payload=payload, emit=emit, cancel=cancel,
                               release=threading.Event(), done=threading.Event())
        self.calls.append(call)
        if action in self.hold:
            while not call.release.is_set():
                await asyncio.sleep(.002)
        emit({"agent": "Source", "action": action, "target": "app.py", "status": "done",
              "seq": 900, "body": b"private", "run_id": "forged"})
        call.done.set()
        rev = payload["rev"] or (TX if payload["tab"] == "web3" else "abc")
        return {"ok": action not in self.fail, "code": "error" if action in self.fail else "done",
                "rev": rev, "data": self.data[action]}


class Board:
    def __init__(self):
        self.engine = Stub()
        self.session = Session(self.engine)
        self.owner = Bridge("owner", self.session)
        self.reviewer = Bridge("reviewer", self.session)

    def state(self, tab="github"):
        return self.owner.poll(0)["tabs"][tab]

    def dispatch(self, action, tab="github", **args):
        return self.owner.dispatch(action, {"tab": tab, "generation": self.state(tab)["generation"], **args})

    def run(self, action, tab="github", **args):
        result = self.dispatch(action, tab, **args)
        assert result["ok"], result
        wait_for(lambda: not self.owner.poll(0)["active"])
        return self.state(tab)

    def project(self):
        self.run("load", authorized=True, url=URL)
        return self.run("run", mode="github", url=URL, rev="abc", authorized=True, text="audit")

    def delay(self, action, tab="github", **args):
        self.engine.hold.add(action)
        count = len(self.engine.calls)
        assert self.dispatch(action, tab, **args)["ok"]
        wait_for(lambda: len(self.engine.calls) > count)
        return self.engine.calls[-1]


@pytest.fixture
def board():
    b = Board()
    try:
        yield b
    finally:
        b.session.close()


@pytest.mark.parametrize("repo", ["tree/project", "owner/tree"])
def test_tree_in_repository_name_is_not_a_branch_separator(board, repo):
    root = "https://github.com/" + repo
    board.run("load", authorized=True, url=root + "/tree/release/stable")
    assert board.engine.calls[-1].payload["url"] == root
    assert board.engine.calls[-1].payload["branch"] == "release/stable"


@pytest.mark.parametrize("suffix,branch", [
    (".git", None), ("/", None), (".git/", None),
    ("/tree/main", "main"), ("/tree/integration/aegis", "integration/aegis"),
])
def test_repository_links_keep_the_exact_approved_input(board, suffix, branch):
    url = URL + suffix
    tab = board.run("load", authorized=True, url=url)
    assert tab["url"] == url
    payload = board.engine.calls[-1].payload
    assert payload["url"] == URL and payload.get("branch") == branch
    assert not board.dispatch("run", mode="github", authorized=True, url=URL, rev="abc", text="")["ok"]


def test_load_authorization_url_and_revision(board):
    for url in (URL + "?secret=1", URL + "/tree/", URL + "/tree/../main", URL + "/tree/a//b",
                URL + "/tree/main?token=x", URL + "#x", "https://github.com.evil/a/b",
                "http://github.com/a/b", "https://name:key@github.com/a/b", "https://github.com/a/.."):
        assert not board.dispatch("load", url=url, authorized=True)["ok"]
    for permission in (False, 1, "true"):
        assert not board.dispatch("load", url=URL, authorized=permission)["ok"]
    assert not board.engine.calls
    old = board.run("load", url=URL, authorized=True)
    board.run("load", url=URL, authorized=True)
    args = {"mode": "github", "url": URL, "rev": "abc", "text": "audit", "authorized": True}
    for change in ({"generation": old["generation"]}, {"url": URL + "2"}, {"rev": "new"}, {"authorized": False}):
        assert not board.dispatch("run", **(args | change))["ok"]
    tab = board.run("run", **args)
    assert tab["url"] == URL and tab["partial"] and tab["file_count"] == 8
    assert tab["run_id"] != old["run_id"] and tab["selected"] == "a"
    assert board.engine.calls[-1].payload == {"mode": "github", "text": "audit", "tab": "github",
                                              "run_id": tab["run_id"], "rev": "abc"}


def test_local_project_is_owner_only_and_independent_of_github(board):
    args = dict(mode="local_project", text="Check our alerts")
    target = dict(tab="github", generation=0, **args)
    assert board.reviewer.dispatch("run", target)["code"] == "forbidden"
    assert not board.dispatch("run", "web3", **args)["ok"]
    assert not board.dispatch("run", generation=-1, **args)["ok"]
    assert not board.engine.calls
    local = board.run("run", **args)
    assert local["mode"] == "local_project" and local["rev"] == "abc" and local["selected"] == "a"
    assert board.engine.calls[-1].payload == dict(**args, tab="github", rev="", run_id=local["run_id"])
    assert not board.dispatch("run", generation=0, **args)["ok"]
    for url in ("", URL):
        assert not board.dispatch("run", mode="github", url=url, rev="abc", authorized=True, text="")["ok"]
    assert len(board.engine.calls) == 1
    remote = board.project()
    retry = board.run("run", url=URL, rev=remote["rev"], authorized=True, **args)
    assert retry["run_id"] not in (local["run_id"], remote["run_id"])
    assert not (retry["url"] or retry["file_count"] or retry["partial"] or retry["skipped"])
    assert board.engine.calls[-1].payload == dict(**args, tab="github", rev="", run_id=retry["run_id"])


def test_cancelled_local_project_cannot_replace_later_load(board):
    old = board.delay("run", mode="local_project", text="")
    board.run("cancel")
    remote = board.run("load", authorized=True, url=URL)
    old.release.set()
    wait_for(old.done.is_set)
    assert old.cancel.is_set() and board.state() == remote


def test_poll_is_monotone_thread_safe_and_cancellation_fences_same_run(board):
    tab = board.project()
    old = board.delay("preview", id="a", text="before")
    assert board.dispatch("dictate")["code"] == "busy"
    seq = board.owner.poll(0)["seq"]
    sender = threading.Thread(target=old.emit, args=({"agent": "Source", "target": "app.py",
                             "action": "read", "status": "running", "done": 3, "total": 8},))
    sender.start()
    sender.join()
    snap = board.owner.poll(seq)
    event, = snap["events"]
    assert event["seq"] == seq + 1 and event["run_id"] == tab["run_id"] and event["elapsed_ms"] >= 0
    assert board.owner.poll(snap["seq"])["events"] == []
    snap["tabs"]["github"]["facts"].clear()
    assert board.state()["facts"]
    board.run("cancel")
    assert old.cancel.is_set()
    new = board.delay("preview", id="a", text="after")
    old.release.set()
    wait_for(old.done.is_set)
    assert board.owner.poll(snap["seq"])["events"] == [] and board.state()["preview"] is None
    assert board.owner.poll(0)["active"]["run_id"] == tab["run_id"]
    new.release.set()
    wait_for(lambda: board.state()["preview"])
    old.emit({"agent": "late"})
    events = board.owner.poll(snap["seq"])["events"]
    assert len(events) == 1 and events[0]["run_id"] == tab["run_id"]
    assert "private" not in json.dumps(board.owner.poll(0))


@pytest.mark.parametrize("interrupt", ["draft", "cancel", "switch"])
def test_voice_is_draft_only_and_late_result_is_discarded(board, interrupt):
    voice = board.delay("dictate")
    board.run(interrupt, "web3" if interrupt == "switch" else "github", text="typed")
    assert voice.cancel.is_set()
    voice.release.set()
    wait_for(voice.done.is_set)
    assert board.owner.poll(0)["voice"]["text"] == ""
    board.engine.hold.clear()
    board.run("dictate", "web3")
    result = board.owner.poll(0)["voice"]
    assert result["text"] == "spoken task" and result["tab"] == "web3"
    assert all(call.action == "dictate" for call in board.engine.calls)


def test_native_solidity_boundary_and_fuji_without_github(board, tmp_path):
    path = tmp_path / "input.sol"
    path.write_bytes(b"x" * 262145)
    with pytest.raises(ValueError):
        read_solidity(path)
    path.write_bytes(b"x" * 262144)
    assert read_solidity(path) == ("input.sol", path.read_bytes())
    for name in ("input.txt", "input.sol.js"):
        with pytest.raises(ValueError):
            read_solidity(tmp_path / name)
    for tx in ("tx", TX[:-1], TX + "0", "0x" + "g" * 64):
        assert not board.dispatch("run", "web3", mode="fuji", tx=tx, text="")["ok"]
    assert not board.dispatch("run", "web3", mode="solidity", name="a.sol", body="bad", text="")["ok"]
    board.session.choose_file = lambda: read_solidity(path)
    assert board.run("choose", "web3")["filename"] == "input.sol"
    board.run("run", "web3", mode="solidity", text="")
    assert board.engine.calls[-1].payload["body"] == path.read_bytes()
    assert "input.sol" in json.dumps(board.owner.poll(0)) and str(tmp_path) not in json.dumps(board.owner.poll(0))
    board.run("run", "web3", mode="fuji", tx=TX, text="")
    assert board.engine.calls[-1].payload["tx"] == TX


def test_preview_is_bound_to_selection_task_and_generation(board):
    board.project()
    args = {"id": "a", "text": "task", "consent": True}
    assert not board.dispatch("analyze", **args)["ok"]
    preview = board.run("preview", id="a", text="task")
    assert not board.dispatch("analyze", **(args | {"text": "other"}))["ok"]
    assert not board.dispatch("analyze", **(args | {"consent": 1}))["ok"]
    board.run("draft", text="new")
    assert board.state()["preview"] is None
    assert not board.dispatch("analyze", generation=preview["generation"], **args)["ok"]
    board.run("preview", id="a", text="task")
    board.run("analyze", **args)
    assert not board.dispatch("propose", provider="grok", **(args | {"consent": False}))["ok"]
    board.run("propose", provider="grok", **args)
    assert set(board.engine.calls[-1].payload) == {"id", "run_id", "tab", "rev", "provider", "consent"}
    assert board.run("select", id="b")["proposal"] is None
    assert not board.dispatch("propose", id="b", provider="local", text="", consent=False)["ok"]


def test_new_session_and_new_run_have_independent_events_and_cancellation(board):
    other = Board()
    try:
        board.project()
        old = board.delay("run", mode="github", text="old", url=URL, authorized=True, rev="abc")
        separate = other.delay("dictate")
        board.run("cancel")
        assert old.cancel.is_set() and not separate.cancel.is_set()
        board.engine.hold.clear()
        new = board.run("run", mode="github", text="new", url=URL, authorized=True, rev="abc")
        assert new["run_id"] != old.payload["run_id"]
        old.release.set()
        wait_for(old.done.is_set)
        assert board.state() == new
        assert other.owner.poll(0)["seq"] == 0
    finally:
        other.session.close()


def test_backend_cancellation_and_error_keep_manual_input_available(board):
    async def cancel(*args):
        raise asyncio.CancelledError

    async def unavailable(*args):
        raise OSError("private-error-detail")

    board.session.engine.execute = cancel
    assert board.run("dictate")["code"] == "cancelled"
    board.session.engine.execute = unavailable
    assert board.run("dictate")["code"] == "error"
    assert "private-error-detail" not in json.dumps(board.owner.poll(0))
    board.run("draft", text="manual")


def test_never_authorize_an_incomplete_payload_preview(board):
    board.project()
    board.engine.data["preview"] = {"safe_payload": {"id": "a", "token": "private-token"}}
    failed = board.run("preview", id="a", text="task")
    assert not failed["preview"] and "private-token" not in json.dumps(failed)
    assert not board.dispatch("analyze", id="a", text="task", consent=True)["ok"]
