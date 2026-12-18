import asyncio
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import httpx
import pytest

from backend import fuji
from backend.api import Engine
from backend.tests.test_verify import Review

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "fuji.json"
TX = "0x05e009efe77566da19e98a2edc7d58e89d9f58c6ac864207f3ddd1794b01732a"
EMITTER = "0xa411accec7000c52fee9bfedadc53e1cef72d6d4"
FIRST = "0xd4ac4e63d25383b42911e8bef045882a8eb2d20f"
SECOND = "0x6ec33534be07d45cc4e02fbd127f8ed2ae919a6b"
ZERO = "0x" + "0" * 64


def run(engine=None, *, emit=lambda e: None, cancel=None, **extra):
    engine = engine or Engine(transport=httpx.MockTransport(pytest.fail))
    payload = {"run_id": "web", "tab": "web3", "rev": "", "mode": "recorded", "text": ""}
    return asyncio.run(engine.execute("run", payload | extra, emit, cancel or Event()))


def test_recorded_uses_only_the_pinned_bytes_and_exposes_three_admin_events():
    digest = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert digest == "5a52abd7b97ac47af47000aa810115c55c4fe811848fe24a00ea2dd7dcd50fc3"
    events = []
    result = run(emit=events.append, tx=ZERO, raw={"chainId": 1})
    assert result["ok"] and result["code"] == "done" and result["rev"] == TX
    data = result["data"]
    assert data["facts"] == data["skipped"] == []
    summary = data["summary"]
    assert summary["source"] == "Recorded" and summary["linkable"] is True
    assert (summary["block"], summary["head"], summary["log_count"]) == (36102047, 62880187, 22)
    assert summary["alerts"] == [19]
    rows = summary["rows"]
    assert [(r["index"], r["event"], r["account"]) for r in rows] == [
        (10, "RoleGranted", FIRST),
        (19, "RoleGranted", SECOND),
        (20, "RoleRevoked", FIRST),
    ]
    assert all(r["emitter"] == EMITTER and r["role"] == ZERO for r in rows)
    assert [(r["at_block"], r["at_head"], r["notify"]) for r in rows] == [
        (False, False, False),
        (True, True, True),
        (False, False, False),
    ]
    assert rows[0]["revoked_by"] == 20 and rows[1]["revoked_by"] is None
    # The dashboard renders arrays of objects via each object's id.
    assert all(r["event"] in r["id"] and str(r["index"]) in r["id"] for r in rows)
    assert events[-1]["status"] == "done"
    assert "logsBloom" not in json.dumps([result, events])


def test_web3_modes_leave_an_existing_github_review_and_patch_intact():
    review = Review("log.py", "print(email)")
    review.propose()
    engine = review.hub.engine
    assert run(engine)["ok"]
    assert run(engine, mode="solidity", name="X.sol", body=b"contract X {}")["ok"]
    assert review.done("recheck")["passed"] is True
    assert b"REDACTED" in review.done("export")["patch_bytes"]
    assert run(engine, tab="github", emit=pytest.fail)["code"] == "needs_review"


def test_returned_rows_cannot_rewrite_evidence_and_cancelled_run_cannot_replace_it():
    engine = Engine()
    recorded = run(engine)
    assert recorded["ok"]
    recorded["data"]["summary"]["rows"].clear()
    stop = Event()
    result = run(
        engine,
        mode="solidity",
        name="X.sol",
        body=b"contract X {}",
        rev=TX,
        cancel=stop,
        emit=lambda e: stop.set() if e["status"] == "done" else None,
    )
    assert result["code"] == "cancelled" and result["rev"] == TX
    assert engine._web3.rev == TX
    assert [r["index"] for r in engine._web3.summary["rows"]] == [10, 19, 20]


def test_superseded_recording_cannot_overwrite_a_newer_file():
    engine = Engine()
    body = b"contract Newer {}"

    def replace(event):
        if event["status"] == "done":
            with ThreadPoolExecutor(max_workers=1) as pool:
                new = pool.submit(run, engine, mode="solidity", name="Newer.sol", body=body)
                assert new.result()["ok"]

    assert run(engine, emit=replace)["code"] == "cancelled"
    assert engine._web3.rev == hashlib.sha256(body).hexdigest()
    assert engine._web3.summary["linkable"] is False


@pytest.fixture
def raw():
    return json.loads(FIXTURE.read_bytes())


def test_log_indices_and_has_role_keys_are_independent_of_list_order(raw):
    raw["receipt"]["logs"].reverse()
    raw["hasRole"].reverse()
    info = fuji.interpret(raw, TX)
    assert info["linkable"] and info["alerts"] == [19]
    assert [r["index"] for r in info["rows"]] == [10, 19, 20]


@pytest.mark.parametrize("field", ["emitter", "role", "recipient"])
def test_unrelated_revocation_cannot_cancel_the_grant(raw, field):
    revoke = raw["receipt"]["logs"][20]
    if field == "emitter":
        revoke["address"] = FIRST
    elif field == "role":
        revoke["topics"][1] = TX
    else:
        revoke["topics"][2] = ZERO
    # Make the first account an admin at block end. A mismatched revocation
    # would incorrectly suppress this alert if the grouping key were incomplete.
    raw["hasRole"][0]["result"] = ZERO[:-1] + "1"
    info = fuji.interpret(raw, TX)
    assert info["linkable"] is False
    assert info["rows"][0]["revoked_by"] is None
    assert info["alerts"] == [10, 19]


def test_later_state_can_change_without_rewriting_history(raw):
    raw["hasRole"][1]["result"] = ZERO[:-1] + "1"
    raw["hasRole"][3]["result"] = ZERO
    info = fuji.interpret(raw, TX)
    assert info["linkable"] is True and info["alerts"] == [19]
    first, second, _ = info["rows"]
    assert (first["at_block"], first["at_head"], first["notify"]) == (False, True, False)
    assert (second["at_block"], second["at_head"], second["notify"]) == (True, False, True)


def test_historical_evidence_can_remove_an_alert_even_if_head_is_true(raw):
    raw["hasRole"][2]["result"] = ZERO
    info = fuji.interpret(raw, TX)
    assert info["linkable"] is False and info["alerts"] == []
    assert info["rows"][1]["at_head"] is True and info["rows"][1]["notify"] is False


@pytest.mark.parametrize(
    "field, value",
    [
        ("chainId", "0x1"),
        ("contract", FIRST),
        ("status", "0x0"),
        ("status", True),
        ("transactionHash", ZERO),
        ("blockNumber", "0x1"),
        ("blockHash", "bad"),
    ],
)
def test_invalid_receipt_identity_is_rejected(raw, field, value):
    target = raw if field in ("chainId", "contract") else raw["receipt"]
    target[field] = value
    with pytest.raises(ValueError):
        fuji.interpret(raw, TX)


def test_wrong_expected_hash_is_rejected(raw):
    with pytest.raises(ValueError):
        fuji.interpret(raw, ZERO)


@pytest.mark.parametrize(
    "field, value",
    [
        ("logIndex", "0x13"),
        ("logIndex", "0x21"),
        ("blockNumber", "0x1"),
        ("blockHash", ZERO),
        ("transactionHash", ZERO),
        ("transactionIndex", "0x2"),
        ("removed", True),
        ("topics", []),
    ],
)
def test_unverified_log_positions_or_topics_cannot_link(raw, field, value):
    raw["receipt"]["logs"][20][field] = value
    assert fuji.interpret(raw, TX)["linkable"] is False


@pytest.mark.parametrize("index", ["0x1", "0x1f", True, None])
def test_positions_must_cover_all_logs_even_outside_the_admin_events(raw, index):
    raw["receipt"]["logs"][0]["logIndex"] = index
    assert not fuji.interpret(raw, TX)["linkable"]


@pytest.mark.parametrize(
    "case", ["missing", "no_address", "no_index", "wrong_topic", "padding", "data"]
)
def test_malformed_evidence_cannot_be_used_as_a_grant(raw, case):
    grant = raw["receipt"]["logs"][19]
    if case == "missing":
        del raw["receipt"]["logs"]
    elif case == "no_address":
        del grant["address"]
    elif case == "no_index":
        del grant["logIndex"]
    elif case == "wrong_topic":
        grant["topics"][0] = ZERO
    elif case == "padding":
        grant["topics"][2] = "0x" + "1" * 24 + SECOND[2:]
    else:
        grant["data"] = "0x01"
    info = fuji.interpret(raw, TX)
    assert not info["linkable"] and not info["alerts"]


def test_missing_unrelated_log_or_wrong_emitter_cannot_confirm_the_example(raw):
    raw["receipt"]["logs"][20]["address"] = FIRST
    info = fuji.interpret(raw, TX)
    assert not info["linkable"] and [r["index"] for r in info["rows"]] == [10, 19]
    assert info["rows"][0]["revoked_by"] is None
    raw["receipt"]["logs"][20]["address"] = EMITTER
    raw["receipt"]["logs"].pop(0)
    info = fuji.interpret(raw, TX)
    assert not info["linkable"] and info["log_count"] == 21


@pytest.mark.parametrize(
    "field, value",
    [
        ("grantLogIndex", 10),
        ("account", FIRST),
        ("block", "0x1"),
        ("result", "0x1"),
        ("result", ZERO[:-1] + "2"),
    ],
)
def test_missing_or_unmatched_historical_read_is_unknown(raw, field, value):
    raw["hasRole"][2][field] = value
    info = fuji.interpret(raw, TX)
    assert info["linkable"] is False and info["alerts"] == []
    assert info["rows"][1]["at_block"] is None and info["rows"][1]["at_head"] is True


@pytest.mark.parametrize("case", ["missing", "ambiguous", "same_height", "earlier", "unknown"])
def test_incomplete_later_observation_does_not_change_the_historical_alert(raw, case):
    if case == "missing":
        raw["hasRole"].pop()
    elif case == "ambiguous":
        raw["hasRole"].append(raw["hasRole"][3] | {"result": ZERO})
    elif case == "same_height":
        raw["observedHead"] = raw["receipt"]["blockNumber"]
    elif case == "earlier":
        raw["observedHead"] = "0x1"
    else:
        del raw["observedHead"]
    info = fuji.interpret(raw, TX)
    assert not info["linkable"] and info["alerts"] == [19]
    assert info["rows"][1]["at_block"] is True and info["rows"][1]["at_head"] is None


def test_no_has_role_does_not_infer_membership_from_logs(raw):
    del raw["hasRole"]
    info = fuji.interpret(raw, TX)
    assert not info["linkable"] and not info["alerts"]
    assert all(r["at_block"] is None and r["at_head"] is None for r in info["rows"])


@pytest.mark.parametrize("exists", [False, True])
def test_missing_or_modified_fixture_never_falls_back_to_network(monkeypatch, tmp_path, exists):
    path = tmp_path / "changed.json"
    if exists:
        path.write_bytes(FIXTURE.read_bytes() + b" ")
    monkeypatch.setattr(fuji, "_FIXTURE", path)
    result = run()
    assert not result["ok"] and result["code"] == "needs_review"
    assert str(tmp_path) not in str(result)


@pytest.mark.parametrize("substitution", ["block_hash", "recipient", "sender", "transaction_index"])
def test_snapshot_identity_is_checked_even_when_all_log_and_call_keys_agree(raw, substitution):
    receipt = raw["receipt"]
    logs = receipt["logs"]
    if substitution == "recipient":
        for i in (10, 20):
            logs[i]["topics"][2] = "0x" + "0" * 24 + EMITTER[2:]
        for call in raw["hasRole"][:2]:
            call["account"] = EMITTER
    elif substitution == "sender":
        logs[19]["topics"][3] = ZERO
    else:
        key, value = (
            ("blockHash", ZERO) if substitution == "block_hash" else ("transactionIndex", "0x3")
        )
        for entry in [receipt, *logs]:
            entry[key] = value
    info = fuji.interpret(raw, TX)
    assert not info["linkable"] and info["message"]
