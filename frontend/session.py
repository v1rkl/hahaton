"""Shared dashboard state. Engine calls and native dialogs never hold the state lock."""
import asyncio
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .review import Review


SOL_LIMIT = 256 * 1024


def read_solidity(path):
    path = Path(path)
    if path.suffix.lower() != ".sol" or not path.is_file() or path.stat().st_size > SOL_LIMIT:
        raise ValueError("Choose one .sol file of at most 256 KiB.")
    with path.open("rb") as stream:
        body = stream.read(SOL_LIMIT + 1)
    if len(body) > SOL_LIMIT:
        raise ValueError("File exceeds 256 KiB.")
    return path.name, body


@dataclass
class Tab:
    generation: int = 0
    run_id: str = ""
    rev: str = ""
    url: str = ""
    branch: str = ""
    mode: str = ""
    code: str = ""
    message: str = ""
    filename: str = ""
    file_count: int = 0
    partial: bool = False
    skipped: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    facts: list = field(default_factory=list)
    selected: str = ""
    preview: dict | None = None
    analysis: dict | None = None
    provider: str = ""
    proposal: dict | None = None
    check: dict | None = None
    link: dict | None = None
    link_pending: bool = False
    review: Review = field(default_factory=Review)
    _reviews: dict[str, Review] = field(default_factory=dict)
    _preview_text: str | None = None
    _link_revs: tuple | None = None

    def clear_preview(self):
        self.preview = self.analysis = self._preview_text = None

    def invalidate(self):
        self.check = None
        self.review.invalidate()
        self.generation += 1

    def clear_link(self):
        self.link = self._link_revs = None
        self.clear_preview()

    def suspend_link(self):
        # A cancelled operation can leave the Engine's private evidence in place.
        self.invalidate()
        self.clear_link()
        self.link_pending = True

    def select(self, finding):
        # Remember open requests and triage per finding within this run. No
        # previous check or acceptance may survive a change of selection.
        self.invalidate()
        self._reviews[self.selected] = self.review
        version = self.review.version
        self.selected = finding
        self.clear_preview()
        self.provider, self.proposal = "", None
        self.review = self._reviews.pop(finding, Review())
        self.review.version = version


@dataclass
class Operation:
    number: int
    tab: str
    action: str
    run_id: str
    rev: str
    generation: int
    started: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)


class Session:
    def __init__(self, engine, demo=False):
        self.engine, self.demo = engine, demo
        self.lock = threading.RLock()
        self.tabs = {"github": Tab(), "web3": Tab()}
        self.solidity = None
        self.voice = dict(version=0, tab="", text="")
        self.seq = self.number = 0
        self.events = deque(maxlen=500)
        self.active = None
        self.review_mode, self.review_connected = "", False
        self.local_reviewer = None
        self.choose_file = lambda: None
        self.save_patch = lambda patch, still_valid: False
        self.open_reviewer = self.invite = lambda: False
        self.closed = False
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._serve, name="dashboard", daemon=True)
        self.thread.start()

    def _serve(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self.loop)
            for task in pending:
                task.cancel()
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self.loop.close()

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self.stop()
            self.loop.call_soon_threadsafe(self.loop.stop)
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout=2)

    def current(self, op):
        tab = self.tabs[op.tab]
        return (self.active is op and self.number == op.number and not op.cancel.is_set()
                and tab.run_id == op.run_id and tab.generation == op.generation)

    def emit(self, op, event):
        with self.lock:
            if not self.current(op) or not isinstance(event, dict):
                return
            fields = ("agent", "action", "target", "status")
            row = {k: event[k] if isinstance(event.get(k), str) else "" for k in fields}
            if op.action == "load" and row["action"] == "branch":
                self.tabs[op.tab].branch = row["target"]
            row.update({k: event[k] for k in ("done", "total") if type(event.get(k)) is int})
            self.seq += 1
            self.events.append(dict(row, tab=op.tab, rev=op.rev, seq=self.seq, run_id=op.run_id,
                                    operation=op.number,
                                    elapsed_ms=int((time.monotonic() - op.started) * 1000)))

    def stop(self):
        if self.active:
            op, self.active = self.active, None
            op.cancel.set()
            tab = self.tabs[op.tab]
            tab.generation += 1
            tab.code, tab.message = "cancelled", "Stopped."

    def set_voice(self, tab, text=""):
        self.voice = dict(version=self.voice["version"] + 1, tab=tab, text=text)

    def _connection(self, connected):
        with self.lock:
            self.review_connected = connected
            for tab in self.tabs.values():
                tab.review.invalidate()
            if self.active and self.active.action == "export":
                self.stop()

    def release_reviewer(self, reviewer):
        # A late close callback must never revoke a newer window's decision.
        with self.lock:
            if not self.local_reviewer or self.local_reviewer() is not reviewer:
                return
            self.local_reviewer = None
            if self.review_mode == "local":
                if self.active and self.active.action == "share":
                    self.stop()
                self.disconnect_review()

    def connect_review(self):
        self._connection(True)

    def disconnect_review(self):
        self._connection(False)
