"""Contract checks for the explicit, offline --demo-ui fixture."""

import asyncio
from hashlib import sha256
from threading import Event

import pytest

from frontend.tests.fake_engine import FakeEngine


@pytest.fixture
def call():
    engine = FakeEngine(delay=0)

    def invoke(action, *, tab="github", rev="", emit=None, cancel=None, **args):
        payload = dict(run_id="sample", tab=tab, rev=rev, **args)
        return asyncio.run(engine.execute(action, payload, emit or (lambda _: None), cancel or Event()))

    return invoke


def test_project_sample(call):
    url = "https://github.com/example/sample"
    assert call("load", url=url, authorized=False)["code"] == "declined"
    loaded = call("load", url=url, authorized=True)
    assert loaded["data"]["partial"] and len(loaded["rev"]) == 40
    events = []
    result = call("run", mode="github", text="Review logs", rev=loaded["rev"], emit=events.append)
    data = result["data"]
    assert result["ok"] and result["code"] == "done" and result["rev"] == loaded["rev"]
    assert data["summary"]["read"] + len(data["skipped"]) == loaded["data"]["file_count"]
    assert all(item["file"] and item["reason"] for item in data["skipped"])
    assert data["summary"]["fields"]
    assert {e["agent"] for e in events} >= {"Source", "Analyst", "Verifier"}
    assert all(e["status"] and e["target"] and e["action"] for e in events)
    fact, advice = data["facts"]
    assert fact["rule"] == "LOG-DATA" and fact["line"] == 7 and fact["source"]
    assert not advice["fixable"] and advice["recommendation"]
    assert not call("propose", id=advice["id"], provider="local", consent=False)["ok"]
    # Regenerating a sample must be independent of earlier UI snapshots.
    fact["source"] = "changed"
    assert call("run", mode="github", text="")["data"]["facts"][0]["source"] != "changed"


def test_voice_and_consent(call):
    draft = call("dictate")["data"]["text"]
    assert "sample" in draft.lower()
    args = {"id": "f1", "text": draft}
    assert call("preview", **args)["data"]["safe_payload"]["text"] == draft
    assert call("analyze", **args, consent=False)["code"] == "declined"
    assert call("analyze", **args, consent=True)["data"]["reason"]
    denied = call("propose", id="f1", provider="grok", consent=False)
    assert not denied["ok"] and denied["code"] == "declined"


@pytest.mark.parametrize("provider,label", [("local", "Local rule"), ("grok", "Grok")])
def test_export_matches_visible_patch_and_check(call, provider, label):
    proposal = call("propose", id="f1", provider=provider, consent=provider == "grok")["data"]
    assert proposal["source"] == label
    args = dict(id="f1", digest=proposal["digest"])
    check = call("recheck", **args)["data"]
    assert check["passed"] and check["before"] == ["f1", "f2"]
    assert check["after"] == check["expected"] == ["f2"]
    patch = call("export", **args)["data"]["patch_bytes"]
    assert patch.decode() == proposal["diff_preview"]
    assert sha256(patch).hexdigest() == args["digest"]
    assert "--- a/app.py" in patch.decode()
    for action in ("recheck", "export"):
        assert not call(action, id="f1", digest="stale")["ok"]


def test_web3_samples_are_independent(call):
    body = b"// synthetic fixture"
    sol = call("run", tab="web3", mode="solidity", name="Example.sol", body=body, text="")
    assert sol["rev"] == sha256(body).hexdigest()
    assert not sol["data"]["summary"]["linkable"]
    tx = "0x" + "ab" * 32
    live = call("run", tab="web3", mode="fuji", tx=tx, text="")
    assert live["rev"] == tx
    recorded = call("run", tab="web3", mode="recorded", text="")
    assert recorded["rev"] != live["rev"]
    for result in (live, recorded):
        summary = result["data"]["summary"]
        assert summary["linkable"] and len(summary["heights"]) >= 2
        assert summary["grants"] and summary["revocation"] and summary["result"]
        link = call("link", rev="abc", project_rev="abc", tx_rev=result["rev"])
        assert link["data"]["indices"] and link["data"]["expected"] == link["data"]["actual"]


def test_cancellation_prevents_further_events_and_results(call):
    cancel = Event()
    events = []

    def stop_after_first(event):
        events.append(event)
        cancel.set()

    for _ in range(2):
        result = call("run", mode="github", text="", emit=stop_after_first, cancel=cancel)
        assert not result["ok"] and result["code"] == "cancelled"
        assert "facts" not in result["data"]
        assert len(events) == 1
