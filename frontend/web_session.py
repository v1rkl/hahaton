"""One private browser owner. Native dialogs and sharing are unavailable here."""
import base64
import hashlib
import os
import time
from pathlib import Path

from .bridge import Bridge, _can_export
from .session import Session, SOL_LIMIT, Tab


EXPORT_TIMEOUT = 10
_FIELDS = {
    "switch": (), "draft": ("text",), "cancel": ("operation",),
    "choose": ("name", "body"), "discard": (), "load": ("url", "authorized"),
    "run": ("mode", "text", "url", "rev", "authorized", "tx"),
    "select": ("id",), "preview": ("id", "text"), "analyze": ("id", "text", "consent"),
    "propose": ("id", "text", "provider", "consent"),
    "link": ("web3_generation",), "recheck": (), "export": (),
    "review": ("key", "op", "value"),
}


def _error(code):
    return {"ok": False, "code": code}


def _upload(args):
    name, body = args.get("name"), args.get("body")
    if (not isinstance(name, str) or not name.isprintable() or len(name) > 255
            or Path(name).name != name or "\\" in name or ":" in name
            or Path(name).suffix.lower() != ".sol" or not isinstance(body, str)):
        return None
    try:
        data = base64.b64decode(body, validate=True)
    except ValueError:
        return None
    return (name, data) if 0 < len(data) <= SOL_LIMIT else None


class WebSession:
    def __init__(self, engine):
        self.session = Session(engine)
        self.bridge = Bridge("owner", self.session)
        key = os.getenv("XAI_API_KEY", "")
        self.grok = bool(key.strip() and key.isascii() and key.isprintable())
        self.last_dispatch = time.monotonic()

    def poll(self, seq):
        return self.bridge.poll(seq) | {"grok": self.grok}

    def dispatch(self, action, args):
        s = self.session
        name, generation = args.get("tab"), args.get("generation")
        if action not in _FIELDS:
            return _error("unsupported")
        if (name not in ("github", "web3") or type(generation) is not int
                or args.keys() - {"tab", "generation", *_FIELDS[action]}):
            return _error("invalid")
        if ("text" in args or action == "draft") and (
                not isinstance(args.get("text"), str) or len(args["text"]) > 2000):
            return _error("invalid")
        if not self.grok and (action in ("preview", "analyze") or args.get("provider") == "grok"):
            return _error("unavailable")
        with s.lock:
            tab, active = s.tabs[name], s.active
            if s.closed:
                return _error("unavailable")
            if generation != tab.generation:
                return _error("stale")
            if action == "cancel":
                number = args.get("operation")
                if not active or active.tab != name or type(number) is not int or number != active.number:
                    return _error("stale")
                if active.action == "export":
                    return _error("busy")
            if action in ("choose", "discard"):
                if name != "web3":
                    return _error("invalid")
                if active:
                    return _error("busy")
                file = _upload(args) if action == "choose" else None
                if not file:
                    if s.solidity is not None:
                        s.solidity = None
                        s.tabs[name] = Tab(generation=generation + 1, mode="solidity")
                    if action == "discard":
                        return {"ok": True, "code": "done"}
                    return _error("invalid")
                # Bridge captures the callback for this operation under the same lock.
                previous = s.choose_file
                s.choose_file = lambda: file
                try:
                    return self.bridge.dispatch(action, args)
                finally:
                    s.choose_file = previous
            result = self.bridge.dispatch(action, args)
            if action != "export" or not result["ok"]:
                return result
            # The worker cannot enter the bridge until this lock is released.
            op, key = s.active, tab.review.key(tab)
            patch = None

            def stage(data, valid):
                nonlocal patch
                with s.lock:
                    if not s.current(op) or not valid() or hashlib.sha256(data).hexdigest() != key["digest"]:
                        return False
                    patch = data
                    return True

            s.save_patch = stage

        # No session lock while waiting for the worker. Poll and review may
        # observe or invalidate this operation before the download commits.
        deadline = op.started + EXPORT_TIMEOUT
        try:
            while True:
                with s.lock:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if s.active is op:
                            s.stop()
                        return _error("timeout")
                    if s.active is not op:
                        if (not patch or s.closed or op.cancel.is_set() or s.number != op.number
                                or s.tabs[name] is not tab or tab.run_id != op.run_id
                                or tab.generation != generation + 1 or tab.code != "done"
                                or tab.review.key(tab) != key or not _can_export(s, tab)):
                            return _error("stale")
                        tab.message = "Download prepared."
                        return patch
                op.cancel.wait(min(remaining, .01))
        finally:
            with s.lock:
                patch = None
                if s.save_patch is stage:
                    s.save_patch = lambda data, valid: False
