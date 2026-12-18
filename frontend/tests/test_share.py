"""Simulate two SDK participants. These tests never open a socket."""
import asyncio
import json
import threading
from types import SimpleNamespace

import jwt
import pytest
from livekit import rtc

from frontend import share


class Session:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.lock = threading.RLock()
        self.review_mode = "cloud"
        self.review_connected = False
        self.commands = []
        self.version = 0

    def disconnect_review(self):
        self.review_connected = False
        self.version += 1

    def connect_review(self):
        self.review_connected = True
        self.version += 1

    def poll(self, seq):
        key = dict(id="raw-id", run_id="raw-run", digest="raw-digest",
                   evidence_version=self.version)
        fact = dict(id="raw-id", file="/private/name.sol", line=10, message="secret")
        note = dict(key=key, can_accept=self.review_connected, priority="high",
                    status="pending", assignee="owner")
        tab = dict(selected="raw-id", review=note, facts=[fact], check={"passed": True},
                   proposal={"diff_preview": "secret"}, analysis={"reason": "secret"})
        return dict(demo=True, tabs=dict(github=tab, web3={}), events=["secret"])

    def dispatch(self, action, args):
        self.commands.append((action, args))


class Room:
    """Mock the SDK's callbacks, participant identity, and directed data."""
    def __init__(self):
        self.handlers = {}
        self.remote_participants = {}
        self.sent = []
        self.closed = False

    def on(self, name, fn):
        self.handlers[name] = fn

    async def connect(self, url, token, options):
        assert url == "wss://example.livekit.cloud"
        assert not options.auto_subscribe
        self.claims = jwt.decode(token, "x" * 40, algorithms=["HS256"])
        self.name = self.claims["video"]["room"]
        self.local_participant = SimpleNamespace(
            sid="sid-" + self.claims["sub"], identity=self.claims["sub"],
            publish_data=self.publish_data)

    async def publish_data(self, payload, *, reliable, destination_identities, topic):
        assert reliable and topic == "aegis.v1"
        assert destination_identities == list(self.remote_participants)
        self.sent.append(json.loads(payload))

    async def disconnect(self):
        self.closed = True

    def add(self, peer):
        self.remote_participants[peer.identity] = peer
        self.handlers["participant_connected"](peer)

    def receive(self, peer, packet, topic="aegis.v1"):
        data = json.dumps(packet).encode()
        self.handlers["data_received"](rtc.DataPacket(data, 1, peer, topic))


async def until(check):
    async with asyncio.timeout(2):
        while not check():
            await asyncio.sleep(.001)


@pytest.fixture
def rooms(capsys, monkeypatch):
    host, client = Room(), Room()
    sdk = iter([host, client])
    monkeypatch.setattr(rtc, "Room", lambda: next(sdk))
    monkeypatch.setattr(share, "_review_bridge", lambda session: session)
    monkeypatch.setattr(share, "_INTERVAL", .02)
    monkeypatch.setattr(share, "_terminal", lambda: True)
    monkeypatch.setenv("LIVEKIT_URL", "wss://example.livekit.cloud/")
    monkeypatch.setenv("LIVEKIT_API_KEY", "example")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "x" * 40)
    return host, client


def test_explicit_invite_needs_configuration_and_terminal(rooms, monkeypatch):
    async def scenario():
        board = share.BoardRoom(Session())
        assert not any(room.handlers for room in rooms)
        for bad in ("", "evil", "ws://foo.livekit.cloud", "wss://example.livekit.cloud.evil"):
            with pytest.raises(ValueError):
                board.join(bad)
        monkeypatch.setattr(share, "_terminal", lambda: False)
        assert not board.invite()
        monkeypatch.setattr(share, "_terminal", lambda: True)
        monkeypatch.delenv("LIVEKIT_API_SECRET")
        assert not board.invite()
        assert not any(room.handlers for room in rooms)
        board.close()

    asyncio.run(scenario())


async def pair(rooms, capsys):
    host, client = rooms
    session = Session()
    board = share.BoardRoom(session)
    reviewer = share.BoardRoom(Session())
    assert board.invite()
    await until(lambda: hasattr(host, "claims"))
    invitation = capsys.readouterr().out.strip().splitlines()[-1]
    api = reviewer.join(invitation)
    await until(lambda: hasattr(client, "claims"))
    assert host.name == client.name and host.name.startswith("aegis-board-")
    for room in rooms:
        claims = room.claims
        assert claims["exp"] - claims["nbf"] == 300
        assert claims["video"] == {
            "room": host.name, "roomJoin": True, "canPublish": False,
            "canSubscribe": False, "canPublishData": True,
        }
    assert not api.poll(0)["review"]["connected"]
    host.add(client.local_participant)
    client.add(host.local_participant)
    await until(lambda: host.sent)
    return session, board, reviewer, api


async def deliver(rooms, index):
    host, client = rooms
    await until(lambda: len(host.sent) > index)
    before = len(client.sent)
    client.receive(host.local_participant, host.sent[index])
    await until(lambda: len(client.sent) > before)
    host.receive(client.local_participant, client.sent[-1])


def test_data_only_invite_redacted_snapshot_and_scoped_review(rooms, capsys):
    async def scenario():
        session, board, reviewer, api = await pair(rooms, capsys)
        host, client = rooms
        await deliver(rooms, 0)
        assert session.review_connected
        await deliver(rooms, 1)
        state = api.poll(0)
        assert state["demo"] and state["cloud"] and state["role"] == "reviewer"
        assert state["review"]["connected"]
        tab = state["tabs"]["github"]
        assert tab["facts"][0]["line"] == 10 and tab["review"]["can_accept"]
        request = dict(tab="github", key=tab["review"]["key"], op="assign", value="owner")
        assert not api.dispatch("export", request)["ok"]
        assert not api.dispatch("review", dict(request, value="secret"))["ok"]
        assert not api.dispatch("review", dict(request, key={}))["ok"]
        assert api.dispatch("review", request)["ok"]
        await deliver(rooms, 2)
        assert session.commands == [("review", dict(
            request, key=session.poll(0)["tabs"]["github"]["review"]["key"]))]
        wire = json.dumps([host.sent, client.sent, state])
        for private in ("secret", "private", "name.sol", "raw-", "digest-value", "example"):
            assert private not in wire
        # A duplicate, wrong topic, server packet, or a stale SDK participant is inert.
        peer = client.local_participant
        packet = client.sent[-1]
        host.receive(peer, packet)
        forged = [packet[0], packet[1] + 1, *packet[2:]]
        host.receive(peer, forged, "voice")
        host.receive(None, forged)
        host.receive(SimpleNamespace(identity=peer.identity, sid="stale"), forged)
        host.receive(SimpleNamespace(identity="other", sid=peer.sid), forged)
        assert len(session.commands) == 1
        await deliver(rooms, 3)
        assert session.review_connected
        host.handlers["participant_disconnected"](peer)
        assert not session.review_connected
        host.receive(peer, forged)
        assert len(session.commands) == 1
        board.close()
        reviewer.close()
        await until(lambda: all(room.closed for room in rooms))

    asyncio.run(scenario())


def test_gap_requires_fresh_snapshot_and_new_ack(rooms, capsys):
    async def scenario():
        session, board, reviewer, api = await pair(rooms, capsys)
        host, client = rooms
        await deliver(rooms, 0)
        await deliver(rooms, 1)
        stale = api.poll(0)["tabs"]["github"]["review"]["key"]
        await deliver(rooms, 3)  # discard host snapshot 3
        assert client.sent[-1][2] == "resync"
        assert not api.poll(0)["review"]["connected"] and not session.review_connected
        first = host.sent[0][0]
        await until(lambda: host.sent[-1][0] > first)
        restart = next(i for i, p in enumerate(host.sent) if p[0] > first)
        assert host.sent[restart][1:3] == [1, "snapshot"]
        host.receive(client.local_participant, client.sent[0])
        assert not session.review_connected
        await deliver(rooms, restart)
        await deliver(rooms, restart + 1)
        assert session.review_connected
        assert not api.dispatch("review", dict(tab="github", op="accept", key=stale))["ok"]
        # Also lose a packet in the reverse direction, without client-side gap.
        await until(lambda: len(host.sent) > restart + 3)
        client.receive(host.local_participant, host.sent[restart + 2])
        await until(lambda: client.sent[-1][1] == 3)
        await deliver(rooms, restart + 3)
        assert not session.review_connected
        board.close()
        reviewer.close()

    asyncio.run(scenario())


def test_real_review_gate_revokes_accepted_alias_on_disconnect():
    from frontend.bridge import Bridge
    from frontend.session import Session as RealSession

    session = RealSession(None)
    try:
        session.review_mode = "cloud"
        session.connect_review()
        owner = Bridge("owner", session)
        remote = share._review_bridge(session)
        local = Bridge("reviewer", session)
        tab = session.tabs["github"]
        tab.run_id, tab.selected = "raw-run", "raw-id"
        tab.facts = [dict(id="raw-id", file="private", line=5)]
        tab.proposal, tab.check = {"digest": "raw-digest"}, {"passed": True}
        aliases = share._Aliases()
        key = aliases.snapshot(remote.poll(0))[1][0]
        assert not local.dispatch("review", dict(
            tab="github", key=tab.review.key(tab), op="accept"))["ok"]
        aliases.apply(remote, ["github", key, "accept", None])
        assert owner.poll(0)["tabs"]["github"]["review"]["can_export"]
        session.disconnect_review()
        assert not owner.poll(0)["tabs"]["github"]["review"]["can_export"]
        session.connect_review()
        aliases.apply(remote, ["github", key, "accept", None])
        assert not owner.poll(0)["tabs"]["github"]["review"]["can_export"]
    finally:
        session.close()


def test_timeout_and_reconnect_need_a_new_generation(rooms, capsys, monkeypatch):
    async def scenario():
        session, board, reviewer, api = await pair(rooms, capsys)
        host, client = rooms
        await deliver(rooms, 0)
        await deliver(rooms, 1)
        assert session.review_connected
        client.handlers["reconnecting"]()
        assert not api.poll(0)["review"]["connected"]
        client.handlers["reconnected"]()
        client.receive(host.local_participant, host.sent[0])
        assert not api.poll(0)["review"]["connected"]
        monkeypatch.setattr(share, "_TIMEOUT", .1)
        await until(lambda: not session.review_connected)
        before = len(session.commands)
        host.receive(client.local_participant, [1, 3, "review", ["github", 2, "accept", None]])
        assert not session.review_connected and len(session.commands) == before
        board.close()
        reviewer.close()

    asyncio.run(scenario())


def test_untrusted_fields_never_become_wire_text_or_commands():
    state = {"demo": True, "tabs": {"github": {
        "selected": "private", "facts": [dict(id="private", file="private", line="private")],
        "review": dict(key={"id": "private"}, assignee="private", priority="private",
                       status="private", can_accept="private"),
        "check": {"passed": "private"},
    }, "web3": {}}}
    assert share._Aliases().snapshot(state) == [
        True, [1, 1, 0, None, "unassigned", "normal", "pending", False, True], None]
    for command in (["github", True, "accept", None], ["other", 1, "accept", None],
                    ["github", 1, "priority", "private"], ["github", 1, "export", None]):
        assert not share._valid_command(command)
