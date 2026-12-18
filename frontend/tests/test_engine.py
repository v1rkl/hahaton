"""Offline acceptance checks for a checkout that includes the real Engine and its fixtures."""
import time
from hashlib import sha256

import pytest

from frontend.bridge import Bridge
from frontend.session import Session


@pytest.fixture
def owner():
    # Keep frontend-only checkouts runnable. Missing dependencies in a combined build are errors.
    pytest.importorskip("backend", reason="Combined checkout required")
    from backend.api import Engine

    session = Session(Engine())
    try:
        yield Bridge("owner", session), session
    finally:
        session.close()


def execute(api, action, tab="github", **params):
    state = api.poll(0)["tabs"][tab]
    ack = api.dispatch(action, dict(tab=tab, generation=state["generation"], **params))
    assert ack["ok"], ack
    end = time.monotonic() + 10
    while api.poll(0)["active"]:
        assert time.monotonic() < end, action
        time.sleep(0.005)
    result = api.poll(0)["tabs"][tab]
    assert result["code"] == "done", result["message"]
    return result


def test_local_checks_and_recorded_fuji(owner):
    api, session = owner
    local = execute(api, "run", mode="local_project", text="")
    facts = {fact["rule"]: fact for fact in local["facts"]}
    assert len(local["facts"]) == 4
    log = facts["LOG-DATA"]
    assert log["file"] == "demo_project/alerts.py" and log["line"] == 7
    execute(api, "select", id=log["id"])
    patch = execute(api, "propose", provider="local", text="", id=log["id"])["proposal"]
    checked = execute(api, "recheck")
    assert checked["check"]["passed"] and not checked["review"]["can_export"]
    assert not api.dispatch("export", dict(tab="github", generation=checked["generation"]))["ok"]
    execute(api, "review", op="accept", key=checked["review"]["key"])
    saved = []

    def save(data, valid):
        assert valid()
        saved.append(data)
        return True

    session.save_patch = save
    execute(api, "export")
    assert sha256(saved[0]).hexdigest() == patch["digest"]
    assert b'[REDACTED]' in saved[0]

    alert = facts["ALERT-PATH"]["id"]
    execute(api, "select", id=alert)
    execute(api, "propose", provider="local", text="", id=alert)
    web = execute(api, "run", "web3", mode="recorded", text="")
    assert [row["index"] for row in web["summary"]["rows"]] == [10, 19, 20]
    assert web["summary"]["alerts"] == [19]
    linked = execute(api, "link", web3_generation=web["generation"])
    test = linked["check"]
    assert test["passed"] and test["after"] == test["expected"] == [1, 1, 0, 0, 0, 1, 0]
    assert test["before"] == linked["link"]["actual"] == [1, 0, 0, 0, 0, 0, 0]
    execute(api, "propose", provider="local", text="", id=alert)
    again = execute(api, "recheck")
    assert again["check"] == test and again["link"] == linked["link"]
    approved = execute(api, "review", op="accept", key=again["review"]["key"])
    assert approved["review"]["can_export"]
    execute(api, "run", "web3", mode="recorded", text="")
    cleared = api.poll(0)["tabs"]["github"]
    assert not cleared["check"] and not cleared["review"]["can_export"]
    assert not cleared["link"] and not cleared["link_pending"]


def test_replacement_requires_fresh_preview_and_approval(owner):
    api, _ = owner
    local = execute(api, "run", mode="local_project", text="")
    alert = next(f["id"] for f in local["facts"] if f["rule"] == "ALERT-PATH")
    execute(api, "select", id=alert)
    execute(api, "propose", provider="local", text="", id=alert)
    web = execute(api, "run", "web3", mode="recorded", text="")
    linked = execute(api, "link", web3_generation=web["generation"])
    old_key = linked["review"]["key"]
    assert execute(api, "review", op="accept", key=old_key)["review"]["can_export"]
    preview = execute(api, "preview", id=alert, text="Verify alerts")
    assert preview["preview"]["safe_payload"]["actual"] == [1, 0, 0, 0, 0, 0, 0]

    changed = execute(api, "propose", provider="local", text="", id=alert)
    assert changed["proposal"]["digest"] == old_key["digest"]
    assert changed["preview"] is None and changed["check"] is None
    assert not changed["review"]["can_export"]
    assert not api.dispatch("analyze", dict(tab="github", generation=changed["generation"],
                                            id=alert, consent=True, text="Verify alerts"))["ok"]
    checked = execute(api, "recheck")
    assert checked["check"]["after"] == [1, 1, 0, 0, 0, 1, 0]
    assert not api.dispatch("review", dict(tab="github", op="accept", key=old_key))["ok"]
    assert checked["review"]["can_accept"] and not checked["review"]["can_export"]


def test_parse_error_marks_coverage_until_new_project(owner):
    from backend.tests.test_github import GitHub, URL, archive

    api, session = owner
    github = GitHub()
    github.zip = archive([("project/broken.py", b"def broken(")])
    session.engine = github.engine  # Real Engine, in-memory HTTP responses.
    loaded = execute(api, "load", url=URL, authorized=True)
    assert not loaded["partial"]
    scanned = execute(api, "run", mode="github", url=URL, authorized=True, rev=loaded["rev"], text="")
    assert scanned["summary"]["read"] == 0 and scanned["partial"]
    assert scanned["skipped"] == [{"file": "broken.py", "reason": "Parse error"}]
    local = execute(api, "run", mode="local_project", text="")
    assert not local["partial"]


def test_voice_provider_result_stays_a_draft(owner, monkeypatch):
    from backend import voice

    async def controlled(cancelled):
        return "Check our alerts"

    monkeypatch.setattr(voice, "dictate", controlled)
    api, _ = owner
    execute(api, "dictate")
    state = api.poll(0)
    assert state["voice"]["text"] == "Check our alerts"
    assert not state["active"] and not state["tabs"]["github"]["run_id"]
    assert not state["tabs"]["github"]["analysis"]
    edited = execute(api, "draft", text="Check our alerts please")
    assert not edited["analysis"] and not edited["run_id"] and not api.poll(0)["voice"]["text"]
