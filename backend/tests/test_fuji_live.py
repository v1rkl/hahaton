"""Public Fuji reads through the dashboard entry point, with no network access."""

import json
from threading import Event

import httpx
import pytest

from backend import fuji
from backend.api import Engine
from backend.tests.test_fuji import EMITTER, FIRST, FIXTURE, SECOND, TX, ZERO, run

RPC = "https://api.avax-test.network/ext/bc/C/rpc"
OTHER = "0x" + "ab" * 32
ONE = ZERO[:-1] + "1"
BLOCK = "0x226df9f"
HEAD = "0x4000000"
BLOCK_HASH = "0xb989fd423d599bcca35b71785f3d9ff085e46f03f1680a0c2d6b2d857ea5be46"
ROLE_B = "0x12ad05bde78c5ab75238ce885307f96ecd482bb402ef831f99e7018a0f169b7b"
ROLE_C = "0x5c91514091af31f62f596a314af7d5be40146b2f2355969392f055e12e0982fb"


def calldata(role, account):
    return "0x91d14854" + role[2:] + "0" * 24 + account[2:]


class Node:
    def __init__(self):
        self.receipt = json.loads(FIXTURE.read_bytes())["receipt"]
        self.chain = "0xa869"
        self.head = HEAD
        self.requests = []
        self.read = lambda to, data, height: ONE if data == calldata(ZERO, SECOND) else ZERO
        self.engine = Engine(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        assert request.method == "POST" and str(request.url) == RPC
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["jsonrpc"] == "2.0"
        method, params = body["method"], body["params"]
        self.requests.append((method, params))
        if method == "eth_call":
            message, height = params
            assert set(message) == {"to", "data"}
            value = self.read(message["to"], message["data"], height)
        else:
            value = {
                "eth_chainId": self.chain,
                "eth_getTransactionReceipt": self.receipt,
                "eth_blockNumber": self.head,
            }[method]
        if isinstance(value, httpx.Response):
            return value
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": value})

    def run(self, tx=TX, **kwargs):
        return run(self.engine, mode="fuji", tx=tx, **kwargs)

    def summary(self, **kwargs):
        result = self.run(**kwargs)
        assert result["ok"] and result["code"] == "done", result
        assert result["rev"] == kwargs.get("tx", TX).lower()
        assert result["data"]["summary"]["source"] == "Live"
        return result["data"]["summary"]

    def other_receipt(self, logs):
        self.receipt.update(transactionHash=OTHER, logs=logs)
        for log in logs:
            log["transactionHash"] = OTHER

    @property
    def calls(self):
        return [(p[0]["to"], p[0]["data"], p[1]) for m, p in self.requests if m == "eth_call"]


@pytest.fixture
def node():
    return Node()


def test_reads_each_full_triple_at_two_pinned_heights_without_reading_fixture(
    node, monkeypatch, tmp_path
):
    monkeypatch.setattr(fuji, "_FIXTURE", tmp_path / "missing")
    node.receipt["logs"].reverse()
    info = node.summary(tx="0x" + TX[2:].upper(), rpc="https://example.invalid", raw={})
    assert info["linkable"] and info["alerts"] == [19]
    assert info["block_hash"] == BLOCK_HASH and info["head"] == 67108864
    assert [r["index"] for r in info["rows"]] == [10, 19, 20]
    assert info["rows"][0]["revoked_by"] == 20
    assert [(r["at_block"], r["at_head"]) for r in info["rows"]] == [
        (False, False),
        (True, True),
        (False, False),
    ]
    assert [r for r in node.requests if r[0] != "eth_call"] == [
        ("eth_chainId", []),
        ("eth_getTransactionReceipt", [TX]),
        ("eth_blockNumber", []),
    ]
    assert sorted(node.calls) == sorted(
        (EMITTER, calldata(role, account), height)
        for role, account in (
            (ZERO, FIRST),
            (ROLE_B, FIRST),
            (ROLE_B, SECOND),
            (ROLE_C, SECOND),
            (ZERO, SECOND),
        )
        for height in (BLOCK, HEAD)
    )


@pytest.mark.parametrize("tx", [None, 42, TX[2:], TX + "0", TX + "\n", TX[:-1] + "z", TX.upper()])
def test_rejects_bad_hash_before_io(node, tx):
    assert node.run(tx)["code"] == "needs_review"
    assert not node.requests


def test_wrong_tab_or_network_cannot_read_receipt(node):
    assert node.run(tab="github")["code"] == "needs_review"
    assert not node.requests
    node.chain = "0x1"
    result = node.run()
    assert result["code"] == "needs_review" and "43113" in result["data"]["message"]
    assert node.requests == [("eth_chainId", [])]


def test_unknown_hash_never_falls_back_to_recording(node):
    node.receipt = None
    result = node.run()
    assert not result["ok"] and result["data"]["message"] == "Not found on Fuji."
    assert len(node.requests) == 2


def test_transfer_keeps_receipt_facts_without_role_calls(node):
    node.other_receipt([])
    info = node.summary(tx=OTHER)
    assert info["message"] == "Role checks not applicable."
    assert info["status"] == 1 and info["block"] == 36102047
    assert info["from"] == SECOND and info["to"] == FIRST
    assert info["log_count"] == 0 and not info["rows"] and not info["alerts"]
    assert not info["linkable"] and not node.calls


@pytest.mark.parametrize(
    "key, value",
    [
        ("status", "0x0"),
        ("transactionHash", OTHER),
        ("transactionIndex", None),
        ("blockHash", "bad"),
        ("blockNumber", "0x1"),
        ("status", True),
    ],
)
def test_bad_identity_prevents_contract_reads(node, key, value):
    node.receipt[key] = value
    assert node.run()["code"] == "needs_review"
    assert not node.calls


@pytest.mark.parametrize(
    "fault", ["removed", "bad_index", "wrong_hash", "missing", "extra_topic", "padding", "data"]
)
def test_corrupt_logs_are_explained_and_never_linked(node, fault):
    log = node.receipt["logs"][19]
    if fault == "removed":
        log["removed"] = True
    elif fault == "bad_index":
        log["logIndex"] = "0x14"
    elif fault == "wrong_hash":
        log["blockHash"] = OTHER
    elif fault == "missing":
        node.receipt.pop("logs")
    elif fault == "extra_topic":
        log["topics"].append(ZERO)
    elif fault == "padding":
        log["topics"][3] = "0x1" + "0" * 63
    else:
        log["data"] = "0x01"
    info = node.summary()
    assert not info["linkable"] and info["message"] and not info["alerts"]
    assert info["message"] != "Role checks not applicable."


@pytest.mark.parametrize(
    "fault", ["emitter", "block_hash", "recipient", "sender", "transaction_index", "to", "from"]
)
def test_internally_consistent_substitutions_do_not_match_snapshot(node, fault):
    receipt = node.receipt
    logs = receipt["logs"]
    if fault == "emitter":
        for i in (10, 19, 20):
            logs[i]["address"] = FIRST
    elif fault in ("block_hash", "transaction_index"):
        key, value = ("blockHash", OTHER) if fault == "block_hash" else ("transactionIndex", "0x5")
        for entry in [receipt, *logs]:
            entry[key] = value
    elif fault == "recipient":
        for i in (10, 20):
            logs[i]["topics"][2] = ZERO
    elif fault == "sender":
        logs[10]["topics"][3] = ZERO
    else:
        receipt[fault] = EMITTER
    info = node.summary()
    assert not info["linkable"] and info["message"]


@pytest.mark.parametrize(
    "bad", [None, "0x1", "0x0", ZERO[:-1] + "2", ONE + "00", True, {}, httpx.Response(503)]
)
def test_bad_head_result_is_unknown_never_filled_from_recording(node, bad):
    good = node.read
    node.read = lambda a, d, h: bad if (d, h) == (calldata(ZERO, SECOND), HEAD) else good(a, d, h)
    info = node.summary()
    assert info["rows"][1]["at_head"] is None and info["alerts"] == [19]
    assert not info["linkable"] and "hasRole" in info["message"]


def test_unavailable_historical_state_disables_link_even_for_another_role(node):
    good = node.read
    node.read = lambda a, d, h: (
        None if (d, h) == (calldata(ROLE_B, SECOND), BLOCK) else good(a, d, h)
    )
    info = node.summary()
    assert not info["linkable"] and "hasRole" in info["message"] and info["alerts"] == [19]


def test_later_state_is_context_only(node):
    node.read = lambda a, d, h: ONE if (d, h) == (calldata(ZERO, SECOND), BLOCK) else ZERO
    info = node.summary()
    assert info["linkable"] and info["alerts"] == [19] and info["rows"][1]["at_head"] is False


@pytest.mark.parametrize("head", [None, "latest", BLOCK, "0x1", httpx.Response(429)])
def test_bad_head_keeps_only_historical_observations(node, head):
    node.head = head
    info = node.summary()
    assert not info["linkable"] and info["alerts"] == [19] and info["head"] is None
    assert "head" in info["message"].lower()
    assert len(node.calls) == 5 and all(c[2] == BLOCK for c in node.calls)


def test_checks_six_unique_triples_in_log_order_and_never_alerts_for_non_admin(node):
    grant = node.receipt["logs"][10]
    logs = [grant | {"address": "0x" + f"{i:040x}", "logIndex": hex(41 + i)} for i in range(7)]
    logs[1]["topics"] = [grant["topics"][0], ROLE_B, *grant["topics"][2:]]
    node.other_receipt(logs[::-1])
    node.read = lambda *args: ONE
    info = node.summary(tx=OTHER)
    assert not info["linkable"] and "6" in info["message"]
    assert len(node.calls) == 12 and {a for a, _, _ in node.calls} == {
        l["address"] for l in logs[:6]
    }
    assert info["alerts"] == [41, 43, 44, 45, 46]


def test_last_action_and_revoke_only_are_checked_per_emitter_role_and_recipient(node):
    grant, revoke = (node.receipt["logs"][i] for i in (10, 20))
    node.other_receipt(
        [
            revoke | {"logIndex": "0x5", "address": SECOND},
            grant | {"logIndex": "0x6"},
            revoke | {"logIndex": "0x7"},
            grant | {"logIndex": "0x8"},
            grant | {"logIndex": "0x9"},
        ]
    )
    node.read = lambda *args: ONE
    info = node.summary(tx=OTHER)
    assert len(node.calls) == 4 and info["alerts"] == [9]
    assert info["rows"][0]["at_block"] is True and info["rows"][1]["revoked_by"] == 7
    assert not info["linkable"]


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(302, headers={"location": "https://example.invalid"}),
        httpx.Response(200, content=b"not JSON"),
        httpx.Response(200, json={"jsonrpc": "2.0", "id": 9, "result": "0xa869"}),
        httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "error": {"message": "private"}, "result": "0xa869"},
        ),
    ],
)
def test_rpc_errors_do_not_follow_redirects_or_expose_raw_data(node, reply):
    node.chain = reply
    result = node.run()
    assert result["code"] == "unavailable" and "private" not in str(result)
    assert len(node.requests) == 1


def test_cancellation_inside_rpc_stops_next_read(node):
    stop = Event()

    def cancel(*args):
        stop.set()
        return ONE

    node.read = cancel
    assert node.run(cancel=stop)["code"] == "cancelled"
    assert len(node.calls) == 1 and node.engine._web3 is None


@pytest.mark.parametrize("index", [0, 13, 16, 17, 18, 21])
def test_substitution_outside_the_three_admin_rows_breaks_receipt_match(node, index):
    node.receipt["logs"][index]["address"] = FIRST
    info = node.summary()
    assert not info["linkable"] and "match" in info["message"]


def test_empty_demo_receipt_is_incomplete_not_a_transfer(node):
    node.receipt["logs"] = []
    info = node.summary()
    assert not info["linkable"] and "incomplete" in info["message"].lower()


def test_rpc_rejects_ambiguous_envelopes_instead_of_using_the_last_result(node):
    node.chain = httpx.Response(
        200, content=b'{"jsonrpc":"2.0","id":1,"result":"0x1","result":"0xa869"}'
    )
    assert node.run()["code"] == "unavailable"
    assert len(node.requests) == 1


def test_missing_historical_read_names_the_log_and_cannot_be_filled_from_a_true_head(node):
    good = node.read

    def read(to, data, height):
        if (data, height) == (calldata(ZERO, SECOND), BLOCK):
            raise httpx.ReadTimeout("PRIVATE")
        return good(to, data, height)

    node.read = read
    info = node.summary()
    assert not info["linkable"] and not info["alerts"] and info["rows"][1]["at_head"] is True
    assert info["rows"][1]["at_block"] is None
    assert "#19" in info["message"] and "block" in info["message"] and "PRIVATE" not in str(info)
