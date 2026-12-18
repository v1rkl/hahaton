"""Opt-in, data-only board room, independent of voice.

Wire format on reliable topic aegis.v1 is JSON [generation, seq, kind, body].
Owner sends a complete "snapshot" every heartbeat. Reviewer echoes its pair
once with "ack" (null), "review" ([tab, key alias, op, value]), or "resync"
(null) to request a replacement after a gap. A gap in either direction, a
timeout, or a peer change revokes approval. Only a new generation starting
at sequence 1 and acknowledged by the expected peer can restore review.

The SDK's current participant identity and SID bind every packet to the
active room. Per-selection integer aliases are resolved only at the host.
No token, text, file path, raw ID, digest or engine payload goes in board packets.
"""
import asyncio
import json
import os
import re
import secrets
import sys
import time
from copy import deepcopy
from datetime import timedelta
from weakref import WeakKeyDictionary

_TOPIC = "aegis.v1"
_INTERVAL = .5
_TIMEOUT = 5
_URL = re.compile(r"wss://[a-zA-Z0-9-]+\.livekit\.cloud")
_TABS = ("github", "web3")
_VALUES = {
    "assign": ("unassigned", "owner", "reviewer"),
    "priority": ("low", "normal", "high"),
    "changes": (None,), "retest": (None,), "fuji": (None,), "accept": (None,),
}
_STATUSES = ("pending", "changes", "retest", "fuji", "accepted")


def _terminal():
    return sys.stdout is not None and sys.stdout.isatty()


def _review_bridge(session):
    from .bridge import Bridge
    return Bridge("reviewer", session, cloud=True)


def _token(identity, name):
    from livekit import api
    grants = api.VideoGrants(room_join=True, room=name, can_publish_data=True,
                             can_publish=False, can_subscribe=False)
    return (api.AccessToken().with_identity(identity).with_grants(grants)
            .with_ttl(timedelta(minutes=5)).to_jwt())


def _number(value):
    return type(value) is int and 0 < value <= 2**53 - 1


def _valid_command(data):
    if not isinstance(data, list) or len(data) != 4:
        return False
    tab, alias, op, value = data
    return (tab in _TABS and _number(alias) and isinstance(op, str)
            and op in _VALUES and value in _VALUES[op])


class _Aliases:
    """The actual review keys and file names never leave the owner."""

    def __init__(self):
        self.counter = 0
        self.keys = {}
        self.files = {}

    def snapshot(self, state):
        return [bool(state["demo"]), *(self._row(t, state["tabs"][t]) for t in _TABS)]

    def _row(self, tab, data):
        selected = data.get("selected")
        review = data.get("review") or {}
        key = review.get("key")
        fact = next((f for f in data.get("facts", []) if f.get("id") == selected), None)
        if not fact or not key or key.get("id") != selected:
            self.keys.pop(tab, None)
            return None
        if tab not in self.keys or self.keys[tab][1] != key:
            self.counter += 1
            self.keys[tab] = (self.counter, key)
        alias = self.keys[tab][0]
        filename = str(fact.get("file", ""))
        file = self.files.setdefault(filename, len(self.files) + 1)
        passed = (data.get("check") or {}).get("passed")
        # No arbitrary fields even if a future adapter changes its result schema.
        return [alias, file, fact["line"] if _number(fact.get("line")) else 0,
                passed if type(passed) is bool else None,
                review["assignee"] if review.get("assignee") in _VALUES["assign"] else "unassigned",
                review["priority"] if review.get("priority") in _VALUES["priority"] else "normal",
                review["status"] if review.get("status") in _STATUSES else "pending",
                review.get("can_accept") is True, fact.get("fixable") is not False]

    def apply(self, bridge, command):
        tab, alias, op, value = command
        current = self.keys.get(tab)
        if current and alias == current[0]:
            args = dict(tab=tab, key=current[1], op=op)
            if value is not None:
                args["value"] = value
            bridge.dispatch("review", args)


def _tab(row):
    """Expand only validated data into the local board's view model."""
    tab = dict(run_id="", rev="", code="", message="", mode="", file_count=0, partial=False,
               skipped=[], summary={}, facts=[], selected="", preview=None, analysis=None,
               proposal=None, check=None, link=None, filename="", generation=0, review={
                   "key": None, "can_accept": False, "can_export": False, "status": "pending",
                   "priority": "normal", "assignee": "unassigned"})
    if row is None:
        return tab
    if not isinstance(row, list) or len(row) != 9:
        raise ValueError
    alias, file, line, passed, assignee, priority, status, can_accept, fixable = row
    if not (_number(alias) and _number(file) and type(line) is int and 0 <= line < 2**53
            and (passed is None or type(passed) is bool) and type(can_accept) is bool and type(fixable) is bool
            and assignee in _VALUES["assign"] and priority in _VALUES["priority"]
            and status in _STATUSES):
        raise ValueError
    key = dict(id=f"F{alias}", run_id=f"R{alias}", digest=f"D{alias}", evidence_version=alias)
    fact = dict(id=key["id"], rule="Finding", file=f"File {file}", line=line, fixable=fixable)
    tab.update(run_id=key["run_id"], facts=[fact], selected=key["id"], generation=alias,
               check={"passed": passed} if passed is not None else None)
    tab["review"].update(key=key, can_accept=can_accept, status=status,
                         priority=priority, assignee=assignee)
    return tab


class _View:
    def __init__(self, lock):
        self._lock = lock
        self._state = dict(seq=0, events=[], role="reviewer", cloud=True, demo=False,
                           active=None, voice=dict(version=0, text="", tab="github"))
        self._clear()

    def _clear(self):
        self._pending = None
        self._state.update(review=dict(shared=True, connected=False),
                           tabs={t: _tab(None) for t in _TABS})

    def _snapshot(self, body):
        if not isinstance(body, list) or len(body) != 3 or type(body[0]) is not bool:
            raise ValueError
        tabs = {t: _tab(row) for t, row in zip(_TABS, body[1:])}
        self._state.update(tabs=tabs, demo=body[0], review=dict(shared=True, connected=True))
        self._state["seq"] += 1
        pending, self._pending = self._pending, None
        return ("review", pending) if pending else ("ack", None)


# Keep state and locks off the object exposed to JS, including dotted attribute access.
_VIEWS = WeakKeyDictionary()


class _Reviewer:
    def __init__(self, view):
        _VIEWS[self] = view

    def poll(self, seq):
        view = _VIEWS[self]
        with view._lock:
            return deepcopy(view._state)

    def dispatch(self, action, args):
        view = _VIEWS[self]
        denied = dict(ok=False, code="declined", run_id="")
        with view._lock:
            if action != "review" or not isinstance(args, dict) or args.get("tab") not in _TABS:
                return denied
            tab = view._state["tabs"][args["tab"]]
            key = tab["review"]["key"]
            if not key or key != args.get("key") or view._pending is not None:
                return denied
            command = [args["tab"], key["evidence_version"], args.get("op"), args.get("value")]
            if (not _valid_command(command) or
                    (not tab["facts"][0]["fixable"] and command[2] not in ("assign", "priority")) or
                    (command[2] == "accept" and not tab["review"]["can_accept"])):
                return denied
            view._pending = command
            return dict(ok=True, code="queued", run_id=key["run_id"])


class BoardRoom:
    def __init__(self, session):
        self._session = session
        self._link = None

    def invite(self):
        """Start the owner asynchronously. Never print bearer tokens to redirected output."""
        url = os.getenv("LIVEKIT_URL", "").removesuffix("/")
        if not (_URL.fullmatch(url) and os.getenv("LIVEKIT_API_KEY")
                and os.getenv("LIVEKIT_API_SECRET") and _terminal()):
            return False
        with self._session.lock:
            if self._session.review_mode != "cloud" or self._session.review_connected:
                return False
            self.close()
            self._link = _Link(self._session, secrets.token_hex(16))
            self._link.start(url)
        return True

    def join(self, invitation):
        parts = invitation.split()
        if (len(parts) != 3 or not _URL.fullmatch(parts[0])
                or not re.fullmatch("[0-9a-f]{32}", parts[1])
                or not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", parts[2], re.ASCII)):
            raise ValueError("Invalid board invitation")
        url, nonce, token = parts
        with self._session.lock:
            self.close()
            peer = _View(self._session.lock)
            self._link = _Link(self._session, nonce, peer)
            self._link.start(url, token)
            return _Reviewer(peer)

    def close(self):
        with self._session.lock:
            if self._link:
                self._link.stop()
                self._link = None


class _Link:
    def __init__(self, session, nonce, peer=None):
        self.session = session
        self.peer = peer
        self.bridge = None if peer else _review_bridge(session)
        self.aliases = _Aliases()
        self.room_name = "aegis-board-" + nonce
        self.local = ("reviewer-" if peer else "owner-") + nonce
        self.remote = ("owner-" if peer else "reviewer-") + nonce
        self.sid = None
        self.closed = False
        self.awaiting_new = True
        self.epoch = self.sent = self.received = 0
        self.last = time.monotonic()
        self.replies = asyncio.Queue(maxsize=8)

    def start(self, url, token=None):
        self.task = asyncio.run_coroutine_threadsafe(self._run(url, token), self.session.loop)

    def stop(self):
        with self.session.lock:
            if not self.closed:
                self._drop()
                self.closed = True
                self.task.cancel()

    def _active(self):
        return not self.closed and (self.peer is not None or self.session.review_mode == "cloud")

    def _drop(self):
        if self.peer:
            self.awaiting_new = True
            self.peer._clear()
        elif self._active() and self.session.review_connected:
            self.session.disconnect_review()
        self.sid = None

    def _reset(self, participant):
        self._drop()
        self.sid = participant.sid
        self.sent = self.received = 0
        self.last = time.monotonic()
        if not self.peer:
            self.epoch += 1
            self.aliases.keys.clear()

    def _connected(self, participant):
        with self.session.lock:
            if self._active() and participant.identity == self.remote:
                self._reset(participant)

    def _lost(self, participant=None):
        with self.session.lock:
            if participant is None or participant.sid == self.sid:
                self._drop()

    def _receive(self, packet):
        with self.session.lock:
            sender = packet.participant
            if (not self._active() or not self.sid or not sender or packet.topic != _TOPIC
                    or packet.kind != self.reliable or sender.identity != self.remote
                    or sender.sid != self.sid or len(packet.data) > 4096):
                return
            if time.monotonic() - self.last > _TIMEOUT:
                self._reset(sender)
            try:
                raw = json.loads(packet.data)
                if not isinstance(raw, list) or len(raw) != 4:
                    return
                epoch, seq, kind, body = raw
                if not _number(epoch) or not _number(seq) or epoch < self.epoch:
                    return
                if self.peer and kind == "snapshot":
                    self._snapshot(sender, epoch, seq, body)
                elif not self.peer and epoch == self.epoch and self.received < seq <= self.sent:
                    self._reply(sender, seq, kind, body)
            except (ValueError, RecursionError):
                return

    def _reply(self, sender, seq, kind, body):
        if (kind == "resync" and body is None) or seq != self.received + 1:
            self._reset(sender)
            return
        if kind == "ack" and body is None:
            if not self.session.review_connected:
                self.session.connect_review()
        elif kind == "review" and self.session.review_connected and _valid_command(body):
            self.aliases.apply(self.bridge, body)
        else:
            return
        self.received = seq
        self.last = time.monotonic()

    def _snapshot(self, sender, epoch, seq, body):
        fresh = epoch > self.epoch
        if fresh:
            self._reset(sender)
            self.epoch = epoch
        if seq <= self.received or self.replies.full():
            return
        if seq != self.received + 1 or (self.awaiting_new and not fresh):
            self.awaiting_new = True
            self.peer._clear()
            response = ("resync", None)
        else:
            response = self.peer._snapshot(body)
            self.awaiting_new = False
            self.received = seq
            self.last = time.monotonic()
        self.replies.put_nowait([epoch, seq, *response])

    async def _pump(self, room):
        while self._active():
            with self.session.lock:
                participant = room.remote_participants.get(self.remote)
                if self.sid and (not participant or self.sid != participant.sid):
                    self._drop()
                if self.sid and time.monotonic() - self.last > _TIMEOUT:
                    self._reset(participant)
                packet = None
                if self.sid and not self.peer:
                    self.sent += 1
                    state = self.aliases.snapshot(self.bridge.poll(0))
                    packet = [self.epoch, self.sent, "snapshot", state]
            if self.peer:
                try:
                    packet = await asyncio.wait_for(self.replies.get(), _INTERVAL)
                except TimeoutError:
                    continue
            if self.peer and self.awaiting_new and packet[2] != "resync":
                continue
            if packet and self.sid and packet[0] == self.epoch and self._active():
                await asyncio.wait_for(room.local_participant.publish_data(
                    json.dumps(packet), reliable=True, topic=_TOPIC,
                    destination_identities=[self.remote]), _TIMEOUT)
            if not self.peer:
                await asyncio.sleep(_INTERVAL)

    async def _run(self, url, token):
        room = None
        try:
            from livekit import rtc
            self.reliable = rtc.DataPacketKind.KIND_RELIABLE
            room = rtc.Room()
            room.on("participant_connected", self._connected)
            room.on("participant_disconnected", self._lost)
            room.on("reconnecting", self._lost)
            room.on("reconnected", lambda: self._restore(room))
            room.on("disconnected", lambda *_: self.stop())
            room.on("data_received", self._receive)
            token = token or _token(self.local, self.room_name)
            await room.connect(url, token, rtc.RoomOptions(auto_subscribe=False))
            if room.name != self.room_name or room.local_participant.identity != self.local:
                return
            self._restore(room)
            if not self.peer and self._active() and _terminal():
                nonce = self.room_name.removeprefix("aegis-board-")
                invite = _token(self.remote, self.room_name)
                print("Private AEGIS invitation (valid for five minutes):", flush=True)
                print(url, nonce, invite, flush=True)
            await self._pump(room)
        except Exception:
            # SDK exception text may contain connection details.
            print("AEGIS board unavailable. Check your connection and invitation.", file=sys.stderr)
        finally:
            self._lost()
            self.closed = True
            if room is not None:
                await room.disconnect()

    def _restore(self, room):
        if participant := room.remote_participants.get(self.remote):
            self._connected(participant)
