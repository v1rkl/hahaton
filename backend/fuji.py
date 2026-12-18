"""Interpret supplied Fuji receipt and hasRole evidence without network access."""

import hashlib
import json
import re
from pathlib import Path

TX = "0x05e009efe77566da19e98a2edc7d58e89d9f58c6ac864207f3ddd1794b01732a"
CONTRACT = "0xa411accec7000c52fee9bfedadc53e1cef72d6d4"
DEFAULT_ADMIN_ROLE = "0x" + "0" * 64
_EVENTS = {
    "0x2f8788117e7eff1d82e926ec794901d17c78024a50270940304540a733656f0d": "RoleGranted",
    "0xf6391f5c32d9c69d2a47ea670b442974b53935d1edc7fd64eb21e047a839171b": "RoleRevoked",
}
_BOOL = {"0x" + "0" * 64: False, "0x" + "0" * 63 + "1": True}
_FIXTURE = Path(__file__).with_name("fixtures") / "fuji.json"
_DIGEST = "5a52abd7b97ac47af47000aa810115c55c4fe811848fe24a00ea2dd7dcd50fc3"


class InvalidReceipt(ValueError):
    """The evidence cannot be attributed to the requested Fuji transaction."""


def recorded() -> dict:
    data = _FIXTURE.read_bytes()
    if hashlib.sha256(data).hexdigest() != _DIGEST:
        raise ValueError
    summary = interpret(json.loads(data), TX)
    for row in summary["rows"]:
        row["id"] = _label(row)
    return {"source": "Recorded", **summary}


def _number(value) -> int | None:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"0x(0|[1-9a-fA-F][0-9a-fA-F]{0,63})", value):
        return int(value, 16)
    return None


def _hex(value, size=32) -> str | None:
    if (
        isinstance(value, str)
        and len(value) == 2 + size * 2
        and re.fullmatch("0x[0-9a-fA-F]+", value)
    ):
        return value.lower()
    return None


def _readings(calls) -> dict:
    """Keep unknown or ambiguous observations distinct from an ABI false."""
    readings = {}
    if not isinstance(calls, list):
        return readings
    for call in calls:
        if not isinstance(call, dict):
            continue
        key = (
            _number(call.get("grantLogIndex")),
            _hex(call.get("account"), 20),
            _number(call.get("block")),
        )
        if None not in key:
            readings[key] = None if key in readings else _BOOL.get(_hex(call.get("result")))
    return readings


def _indexed_logs(receipt: dict, logs: list) -> dict[int, dict]:
    """Only use positions from a single transaction in one block."""
    tx = _hex(receipt["transactionHash"])
    block = _number(receipt["blockNumber"])
    block_hash = _hex(receipt["blockHash"])
    position = _number(receipt.get("transactionIndex"))
    indexed = {}
    for log in logs:
        if not isinstance(log, dict):
            return {}
        index = _number(log.get("logIndex"))
        topics = log.get("topics")
        if (
            index is None
            or index in indexed
            or position is None
            or _number(log.get("transactionIndex")) != position
            or _hex(log.get("transactionHash")) != tx
            or _number(log.get("blockNumber")) != block
            or _hex(log.get("blockHash")) != block_hash
            or log.get("removed") is not False
            or not _hex(log.get("address"), 20)
            or not isinstance(topics, list)
            or len(topics) > 4
            or not all(_hex(t) for t in topics)
        ):
            return {}
        indexed[index] = log
    return indexed


def _admin_events(indexed: dict[int, dict]) -> list[dict]:
    rows = []
    for index, log in sorted(indexed.items()):
        emitter, topics = log["address"].lower(), log["topics"]
        if emitter != CONTRACT or len(topics) != 4:
            continue
        event = _EVENTS.get(topics[0].lower())
        role = topics[1].lower()
        if not event or role != DEFAULT_ADMIN_ROLE:
            continue
        # Both indexed addresses are left-padded. All arguments are indexed.
        if log.get("data") != "0x" or not all(t.startswith("0x" + "0" * 24) for t in topics[2:]):
            continue
        rows.append(
            {
                "index": index,
                "emitter": emitter,
                "role": role,
                "account": "0x" + topics[2][-40:].lower(),
                "event": event,
                "revoked_by": None,
                "at_block": None,
                "at_head": None,
                "notify": False,
            }
        )
    return rows


def _resolve(rows: list[dict], readings: dict, block: int, head: int | None) -> None:
    active = {}
    for row in rows:
        key = row["emitter"], row["role"], row["account"]
        if row["event"] == "RoleGranted":
            active[key] = row
            row["at_block"] = readings.get((row["index"], row["account"], block))
            row["at_head"] = readings.get((row["index"], row["account"], head))
        elif grant := active.pop(key, None):
            grant["revoked_by"] = row["index"]
            # Both rows describe the same account. Only the grant has a call key.
            row["at_block"], row["at_head"] = grant["at_block"], grant["at_head"]

    # The later observation is context only. It cannot change a historical alert.
    for grant in active.values():
        grant["notify"] = grant["at_block"] is True


def _label(row: dict) -> str:
    """The v1 dashboard displays the id for each object in a summary list."""
    state = {True: "yes", False: "no", None: "unknown"}
    account = row["account"]
    revoked = f" revoked #{row['revoked_by']}" if row["revoked_by"] is not None else ""
    return (
        f"#{row['index']} {row['event']} {account[:6]}…{account[-4:]}{revoked}"
        f" · block {state[row['at_block']]} · head {state[row['at_head']]}"
    )


def interpret(raw: dict, expected_tx: str) -> dict:
    """Reject the wrong receipt. Incomplete evidence can be viewed but never linked."""
    receipt = raw.get("receipt") if isinstance(raw, dict) else None
    if not isinstance(receipt, dict):
        raise InvalidReceipt
    tx = _hex(expected_tx)
    block = _number(receipt.get("blockNumber"))
    if (
        _number(raw.get("chainId")) != 43113
        or _hex(raw.get("contract"), 20) != CONTRACT
        or _number(receipt.get("status")) != 1
        or not tx
        or _hex(receipt.get("transactionHash")) != tx
        or not block
        or (tx == TX and block != 36102047)
        or not _hex(receipt.get("blockHash"))
    ):
        raise InvalidReceipt
    head = _number(raw.get("observedHead"))
    if head is None or head <= block:
        head = None
    logs = receipt.get("logs")
    if not isinstance(logs, list):
        logs = []
    indexed = _indexed_logs(receipt, logs)
    rows = _admin_events(indexed)
    _resolve(rows, _readings(raw.get("hasRole")), block, head)
    alerts = [r["index"] for r in rows if r["notify"]]
    linkable = (
        tx == TX
        and indexed.keys() == set(range(22))
        and [r["index"] for r in rows] == [10, 19, 20]
        and rows[0]["revoked_by"] == 20
        and rows[0]["at_block"] is False
        and alerts == [19]
        and all(r["at_head"] is not None for r in rows)
    )
    return {
        "block": block,
        "head": head,
        "log_count": len(logs),
        "rows": rows,
        "alerts": alerts,
        "linkable": linkable,
    }
