import asyncio
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import jwt
import pytest
from livekit import rtc
from livekit.plugins import mazed

from backend import voice
from backend.api import Engine

ENV = {
    "MAZED_API_KEY": "test-mazed",
    "LIVEKIT_URL": "wss://example.invalid",
    "LIVEKIT_API_KEY": "test-livekit",
    "LIVEKIT_API_SECRET": "x" * 32,
}


async def dictate(engine, *, tab="github", rev="abc", cancel=None):
    payload = {"run_id": "test", "tab": tab, "rev": rev}
    return await engine.execute("dictate", payload, pytest.fail, cancel or Event())


def check_failure(result, code="unavailable"):
    assert result["ok"] is False
    assert result["code"] == code
    assert result["rev"] == "abc"
    assert set(result["data"]) == {"message"}
    assert result["data"]["message"]


def check_audio_released(call):
    call.track.mute.assert_called_once()
    call.speaker.local_participant.unpublish_track.assert_awaited_once_with("mic-sid")
    call.audio.create_audio_source.return_value.close.assert_called_once()
    call.audio.close.assert_called_once()
    call.speaker.disconnect.assert_awaited_once()
    call.controller.disconnect.assert_awaited_once()


@pytest.fixture
def call(monkeypatch):
    """Keep the real JWT signer, PerceptSession, schema and tool dispatcher offline."""
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(voice, "_CONFIRM_SECONDS", 0.05)
    controller, speaker = Mock(spec=rtc.Room), Mock(spec=rtc.Room)
    speaker.local_participant = Mock(spec=rtc.LocalParticipant)
    speaker.local_participant.publish_track.return_value = SimpleNamespace(sid="mic-sid")
    rooms = Mock(side_effect=[controller, speaker])
    audio = Mock(spec=rtc.PlatformAudio)
    audio.recording_devices.return_value = [object()]
    platform = Mock(return_value=audio)
    track = Mock(spec=rtc.LocalAudioTrack)
    create_track = Mock(return_value=track)
    monkeypatch.setattr(rtc, "Room", rooms)
    monkeypatch.setattr(rtc, "PlatformAudio", platform)
    monkeypatch.setattr(rtc.LocalAudioTrack, "create_audio_track", create_track)

    connection = Mock(spec=mazed.session.PerceptConnection)
    connect = Mock(return_value=connection)
    monkeypatch.setattr(mazed.session, "PerceptConnection", connect)
    ready = asyncio.Event()

    async def wait_closed():
        ready.set()
        await asyncio.Future()

    async def draft(text):
        return await connection.on_tool(
            {"name": "draft_task", "arguments": json.dumps({"text": text})}
        )

    connection.wait_closed.side_effect = wait_closed
    return SimpleNamespace(
        rooms=rooms,
        controller=controller,
        speaker=speaker,
        platform=platform,
        audio=audio,
        create_track=create_track,
        track=track,
        connect=connect,
        connection=connection,
        ready=ready,
        draft=draft,
    )


@pytest.mark.parametrize("missing", ENV)
def test_missing_setting_keeps_keyboard_without_opening_audio_or_rooms(call, monkeypatch, missing):
    monkeypatch.delenv(missing)
    result = asyncio.run(dictate(Engine()))
    check_failure(result)
    assert "type" in result["data"]["message"].lower()
    call.rooms.assert_not_called()
    call.platform.assert_not_called()


def test_dictation_only_returns_the_first_editable_draft(call):
    async def scenario():
        request = asyncio.create_task(dictate(Engine(), tab="web3", rev=""))
        await asyncio.wait_for(call.ready.wait(), 1)
        await call.draft("  Check our alerts  ")
        await call.draft("Do something else")
        # Allow Percept to process the tool reply and speak before teardown.
        await asyncio.sleep(0.01)
        assert not request.done()
        call.audio.close.assert_not_called()
        call.connection.aclose.assert_not_awaited()
        return await request

    result = asyncio.run(scenario())
    assert result == {"ok": True, "code": "done", "rev": "", "data": {"text": "Check our alerts"}}
    assert call.connect.call_args.args == (call.controller,)
    config = call.connection.start.await_args.args[0]
    assert config["participant_identity"] == "speaker"
    assert config["greet"] is False
    (tool,) = config["tools"]
    assert tool["name"] == "draft_task"
    assert tool["parameters"]["required"] == ["text"]
    assert set(tool["parameters"]["properties"]) == {"text"}
    call.connection.aclose.assert_awaited_once()
    check_audio_released(call)


def test_room_tokens_and_microphone_are_isolated_from_the_board(call):
    call.connection.wait_closed.side_effect = None
    result = asyncio.run(dictate(Engine()))
    check_failure(result)  # Percept left without a draft.
    rooms = set()
    for role, room in [("controller", call.controller), ("speaker", call.speaker)]:
        (url, token), kwargs = room.connect.await_args
        assert url == ENV["LIVEKIT_URL"]
        assert kwargs["options"].auto_subscribe is (role == "speaker")
        claims = jwt.decode(token, ENV["LIVEKIT_API_SECRET"], algorithms=["HS256"])
        assert claims["sub"] == role and claims["iss"] == ENV["LIVEKIT_API_KEY"]
        assert 0 < claims["exp"] - claims["nbf"] <= 120
        grants = claims["video"]
        assert grants["roomJoin"] and grants["room"].startswith("aegis-voice-")
        assert grants["canPublish"] is (role == "speaker")
        assert grants["canPublishData"] is (role == "controller")
        if role == "speaker":
            assert grants["canPublishSources"] == ["microphone"]
            assert grants["canSubscribe"]
        rooms.add(grants["room"])
    assert len(rooms) == 1
    assert call.create_track.call_args.args[1] is call.audio.create_audio_source.return_value
    track, options = call.speaker.local_participant.publish_track.await_args.args
    assert track is call.track
    assert options.source == rtc.TrackSource.SOURCE_MICROPHONE
    call.connection.aclose.assert_awaited_once()
    check_audio_released(call)


@pytest.mark.parametrize("reason", ["no devices", "permission denied"])
def test_unavailable_microphone_releases_both_rooms_and_hides_sdk_errors(call, reason):
    if reason == "no devices":
        call.audio.recording_devices.return_value = []
    else:
        call.audio.create_audio_source.side_effect = PermissionError("private-device-name")
    result = asyncio.run(dictate(Engine()))
    check_failure(result)
    assert "private-device-name" not in str(result)
    call.speaker.local_participant.publish_track.assert_not_awaited()
    call.audio.close.assert_called_once()
    call.controller.disconnect.assert_awaited_once()
    call.speaker.disconnect.assert_awaited_once()
    call.connect.assert_not_called()


def test_draft_is_limited_to_300_characters_and_keeps_revision(call):
    async def scenario():
        request = asyncio.create_task(dictate(Engine()))
        await asyncio.wait_for(call.ready.wait(), 1)
        await call.draft(" " + "A" * 299 + "🌍extra")
        return await asyncio.wait_for(request, 1)

    result = asyncio.run(scenario())
    assert result == {"ok": True, "code": "done", "rev": "abc", "data": {"text": "A" * 299 + "🌍"}}


def test_cancel_before_dictation_has_no_side_effects(call):
    cancel = Event()
    cancel.set()
    check_failure(asyncio.run(dictate(Engine(), cancel=cancel)), "cancelled")
    call.rooms.assert_not_called()
    call.platform.assert_not_called()


def test_cancel_during_join_never_opens_microphone(call):
    cancel = Event()

    async def join(*args, **kwargs):
        cancel.set()
        await asyncio.Future()

    call.speaker.connect.side_effect = join
    result = asyncio.run(asyncio.wait_for(dictate(Engine(), cancel=cancel), 1))
    check_failure(result, "cancelled")
    call.platform.assert_not_called()
    call.controller.disconnect.assert_awaited_once()
    call.speaker.disconnect.assert_awaited_once()


@pytest.mark.parametrize("when", ["listening", "confirming", "superseded", "shutdown"])
def test_stop_discards_drafts_and_releases_resources(call, monkeypatch, when):
    monkeypatch.setattr(voice, "_CONFIRM_SECONDS", 2)

    async def scenario():
        engine, cancel = Engine(), Event()
        request = asyncio.create_task(dictate(engine, cancel=cancel))
        await asyncio.wait_for(call.ready.wait(), 1)
        if when == "confirming":
            await call.draft("Check our alerts")
        if when == "shutdown":
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            return
        if when == "superseded":
            payload = {
                "run_id": "new",
                "tab": "github",
                "rev": "",
                "mode": "local_project",
                "text": "typed",
            }
            result = await engine.execute("run", payload, lambda _: None, Event())
            assert result["code"] == "done"
        else:
            cancel.set()
        check_failure(await asyncio.wait_for(request, 1), "cancelled")
        await call.draft("Late result")

    asyncio.run(scenario())
    call.connection.aclose.assert_awaited_once()
    check_audio_released(call)


async def stall(*args, **kwargs):
    await asyncio.Future()


@pytest.mark.parametrize("phase", ["joining", "starting", "listening"])
def test_timeouts_close_partial_sessions_and_discard_late_results(call, monkeypatch, phase):
    if phase == "listening":
        monkeypatch.setattr(voice, "_SESSION_SECONDS", 0.1)
    else:
        monkeypatch.setattr(voice, "_CONNECT_SECONDS", 0.05)
    if phase == "joining":
        call.speaker.connect.side_effect = stall
    elif phase == "starting":
        call.connection.start.side_effect = stall

    async def scenario():
        result = await asyncio.wait_for(dictate(Engine()), 1)
        check_failure(result)
        if phase != "joining":
            await call.draft("Too late")

    asyncio.run(scenario())
    if phase == "joining":
        call.platform.assert_not_called()
        call.controller.disconnect.assert_awaited_once()
        call.speaker.disconnect.assert_awaited_once()
    else:
        check_audio_released(call)
    if phase == "listening":
        call.connection.aclose.assert_awaited_once()


def test_confirmation_fits_in_session_without_losing_a_valid_draft(call, monkeypatch):
    monkeypatch.setattr(voice, "_SESSION_SECONDS", 0.1)
    monkeypatch.setattr(voice, "_CONFIRM_SECONDS", 2)

    async def scenario():
        request = asyncio.create_task(dictate(Engine()))
        await asyncio.wait_for(call.ready.wait(), 1)
        await call.draft("Check our alerts")
        return await asyncio.wait_for(request, 1)

    assert asyncio.run(scenario())["data"] == {"text": "Check our alerts"}
    check_audio_released(call)


def test_stalled_teardown_does_not_keep_microphone_open(call, monkeypatch):
    monkeypatch.setattr(voice, "_CLOSE_SECONDS", 0.05)
    call.connection.wait_closed.side_effect = None
    call.connection.aclose.side_effect = stall
    result = asyncio.run(asyncio.wait_for(dictate(Engine()), 1))
    check_failure(result)
    check_audio_released(call)


def test_publish_failure_stops_the_unpublished_track(call):
    speaker = call.speaker.local_participant
    speaker.publish_track.side_effect = RuntimeError("private track detail")
    result = asyncio.run(dictate(Engine()))
    check_failure(result)
    assert "private track detail" not in str(result)
    call.track.mute.assert_called_once()
    speaker.unpublish_track.assert_not_awaited()
    call.audio.create_audio_source.return_value.close.assert_called_once()
    call.audio.close.assert_called_once()
    call.speaker.disconnect.assert_awaited_once()
    call.controller.disconnect.assert_awaited_once()
    call.connect.assert_not_called()


@pytest.mark.parametrize("role", ["controller", "speaker"])
def test_room_loss_stops_the_microphone_without_waiting_for_mazed(call, role):
    async def scenario():
        request = asyncio.create_task(dictate(Engine()))
        await asyncio.wait_for(call.ready.wait(), 1)
        handlers = dict(item.args for item in getattr(call, role).on.call_args_list)
        handlers["disconnected"](rtc.DisconnectReason.UNKNOWN_REASON)
        check_failure(await asyncio.wait_for(request, 1))

    asyncio.run(scenario())
    call.connection.aclose.assert_awaited_once()
    check_audio_released(call)


def test_tool_cannot_win_a_race_with_an_expired_deadline(call, monkeypatch):
    async def scenario():
        request = asyncio.create_task(dictate(Engine()))
        await asyncio.wait_for(call.ready.wait(), 1)
        # Simulate the event loop resuming with the RPC already queued ahead of the timeout.
        loop = asyncio.get_running_loop()
        clock = loop.time
        monkeypatch.setattr(loop, "time", lambda: clock() + 46)
        await call.draft("Too late")
        check_failure(await asyncio.wait_for(request, 1))

    asyncio.run(scenario())
    check_audio_released(call)
