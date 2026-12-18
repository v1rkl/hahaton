"""Read-only Fuji RPC and a shared interpreter for live and recorded evidence."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import httpx

from .github import Cancelled
from .source import ScanCancelled

_RPC = "https://api.avax-test.network/ext/bc/C/rpc"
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
# Identity pinned from the checked snapshot. Never use recorded readings in a live run.
_BLOCK = 36102047
_BLOCK_HASH = "0xb989fd423d599bcca35b71785f3d9ff085e46f03f1680a0c2d6b2d857ea5be46"
_LOG_DIGEST = "324b30281b505daf17f6612516b151d3cbaeb2fe3180593b032c11fe59aa7d9f"
_FIRST = "0xd4ac4e63d25383b42911e8bef045882a8eb2d20f"
_SECOND = "0x6ec33534be07d45cc4e02fbd127f8ed2ae919a6b"
_LIMIT = 6

type Triple = tuple[str, str, str]
type Readings = dict[tuple[Triple, int], bool | None]


class InvalidReceipt(ValueError):
    """The evidence cannot be attributed to the requested Fuji transaction."""


class Unavailable(Exception):
    """A public read failed or returned an invalid RPC envelope."""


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


def _chain(value) -> None:
    if _number(value) != 43113:
        raise InvalidReceipt("Expected Fuji chain ID 43113.")


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


@dataclass
class _Rpc:
    client: httpx.Client
    cancel: Cancelled
    sequence: int = 0

    def read(self, method: str, params: list):
        if self.cancel():
            raise ScanCancelled
        self.sequence += 1
        body = {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params}
        try:
            with self.client.stream("POST", _RPC, json=body) as response:
                if response.status_code != 200:
                    raise Unavailable
                data = bytearray()
                for chunk in response.iter_bytes():
                    if self.cancel():
                        raise ScanCancelled
                    if len(data) + len(chunk) > 2 * 1024**2:
                        raise Unavailable
                    data.extend(chunk)
            reply = json.loads(data, object_pairs_hook=_unique)
        except (httpx.HTTPError, ValueError, RecursionError):
            raise Unavailable from None
        if (
            not isinstance(reply, dict)
            or reply.get("jsonrpc") != "2.0"
            or type(reply.get("id")) is not int
            or reply["id"] != self.sequence
            or "error" in reply
            or "result" not in reply
        ):
            raise Unavailable
        return reply["result"]

    def optional(self, method: str, params: list):
        # Preserve the receipt and other observations when one state read fails.
        try:
            return self.read(method, params)
        except Unavailable:
            return None

    def observe(self, triples: list[Triple], block: int, head: int | None) -> Readings:
        readings = {}
        for key in triples:
            emitter, role, account = key
            data = "0x91d14854" + role[2:] + account[2:].zfill(64)
            for height in (block, head):
                if height is not None:
                    result = self.optional("eth_call", [{"to": emitter, "data": data}, hex(height)])
                    readings[key, height] = _BOOL.get(_hex(result))
        return readings


def live(tx: str, cancel: Cancelled, transport: httpx.BaseTransport | None) -> tuple[str, dict]:
    tx = _hex(tx)
    if not tx:
        raise InvalidReceipt("Enter 0x followed by 64 hex digits.")
    with httpx.Client(
        transport=transport, timeout=10, trust_env=False, follow_redirects=False
    ) as client:
        rpc = _Rpc(client, cancel)
        chain = rpc.read("eth_chainId", [])
        _chain(chain)
        receipt = rpc.read("eth_getTransactionReceipt", [tx])
        if receipt is None:
            raise InvalidReceipt("Not found on Fuji.")
        summary = interpret({"chainId": chain, "receipt": receipt}, tx, rpc=rpc)
    return tx, {"source": "Live", **summary}


def recorded() -> dict:
    data = _FIXTURE.read_bytes()
    if hashlib.sha256(data).hexdigest() != _DIGEST:
        raise ValueError
    return {"source": "Recorded", **interpret(json.loads(data), TX)}


def _key(row: dict) -> Triple:
    return row["emitter"], row["role"], row["account"]


def _readings(calls, rows: list[dict]) -> Readings:
    """Bind the snapshot's grant indices to the same triples as a live call."""
    grants = {r["index"]: _key(r) for r in rows if r["event"] == "RoleGranted"}
    readings = {}
    if not isinstance(calls, list):
        return readings
    for call in calls:
        if not isinstance(call, dict):
            continue
        triple = grants.get(_number(call.get("grantLogIndex")))
        height = _number(call.get("block"))
        if triple and _hex(call.get("account"), 20) == triple[2] and height is not None:
            key = triple, height
            readings[key] = None if key in readings else _BOOL.get(_hex(call.get("result")))
    return readings


def _indexed_logs(receipt: dict, logs: list) -> dict[int, dict]:
    """Only use consecutive positions from a single transaction in one block."""
    tx = _hex(receipt["transactionHash"])
    block = _number(receipt["blockNumber"])
    block_hash = _hex(receipt["blockHash"])
    position = _number(receipt["transactionIndex"])
    indexed = {}
    for log in logs:
        if not isinstance(log, dict):
            return {}
        index = _number(log.get("logIndex"))
        topics = log.get("topics")
        data = log.get("data")
        if (
            index is None
            or index in indexed
            or _number(log.get("transactionIndex")) != position
            or _hex(log.get("transactionHash")) != tx
            or _number(log.get("blockNumber")) != block
            or _hex(log.get("blockHash")) != block_hash
            or log.get("removed") is not False
            or not _hex(log.get("address"), 20)
            or not isinstance(topics, list)
            or len(topics) > 4
            or not all(_hex(t) for t in topics)
            or not isinstance(data, str)
            or not re.fullmatch("0x(?:[0-9a-fA-F]{2})*", data)
        ):
            return {}
        indexed[index] = log
    if indexed and max(indexed) - min(indexed) + 1 != len(indexed):
        return {}
    return indexed


def _events(indexed: dict[int, dict]) -> list[dict] | None:
    rows = []
    for index, log in sorted(indexed.items()):
        topics = log["topics"]
        if not topics or not (event := _EVENTS.get(topics[0].lower())):
            continue
        if (
            len(topics) != 4
            or log["data"] != "0x"
            or not all(t.startswith("0x" + "0" * 24) for t in topics[2:])
        ):
            return None
        rows.append(
            {
                "index": index,
                "emitter": log["address"].lower(),
                "role": topics[1].lower(),
                "account": "0x" + topics[2][-40:].lower(),
                "sender": "0x" + topics[3][-40:].lower(),
                "event": event,
                "revoked_by": None,
                "notify": False,
            }
        )
    return rows


def _resolve(rows: list[dict], readings: Readings, block: int, head: int | None) -> None:
    active = {}
    for row in rows:
        key = _key(row)
        row["at_block"] = readings.get((key, block))
        row["at_head"] = readings.get((key, head))
        if row["event"] == "RoleGranted":
            active[key] = row
        elif grant := active.pop(key, None):
            grant["revoked_by"] = row["index"]

    # Only the last action on a recipient's admin role can trigger a historical alert.
    for grant in active.values():
        grant["notify"] = grant["role"] == DEFAULT_ADMIN_ROLE and grant["at_block"] is True


def _label(row: dict) -> str:
    """The v1 dashboard displays the id for each object in a summary list."""
    state = {True: "yes", False: "no", None: "unknown"}
    account = row["account"]
    revoked = f" revoked #{row['revoked_by']}" if row["revoked_by"] is not None else ""
    return (
        f"#{row['index']} {row['event']} {account[:6]}…{account[-4:]}{revoked}"
        f" · block {state[row['at_block']]} · head {state[row['at_head']]}"
    )


def _log_digest(indexed: dict[int, dict]) -> str:
    """Pin all log bodies, independent of list order, hex case or provider metadata."""
    bodies = [
        (log["address"].lower(), [t.lower() for t in log["topics"]], log["data"].lower())
        for _, log in sorted(indexed.items())
    ]
    return hashlib.sha256(json.dumps(bodies, separators=(",", ":")).encode()).hexdigest()


def _matches_snapshot(summary: dict, indexed: dict[int, dict]) -> bool:
    rows = summary["rows"]
    return (
        summary["tx"] == TX
        and summary["block"] == _BLOCK
        and summary["block_hash"] == _BLOCK_HASH
        and summary["transaction_index"] == 1
        and summary["from"] == _SECOND
        and summary["to"] == _FIRST
        and indexed.keys() == set(range(22))
        and all(r["emitter"] == CONTRACT and r["sender"] == _FIRST for r in rows)
        and [(r["index"], r["event"], r["account"]) for r in rows]
        == [
            (10, "RoleGranted", _FIRST),
            (19, "RoleGranted", _SECOND),
            (20, "RoleRevoked", _FIRST),
        ]
        and rows[0]["revoked_by"] == 20
        and rows[0]["at_block"] is False
        and summary["alerts"] == [19]
        and _log_digest(indexed) == _LOG_DIGEST
    )


def _link_issue(summary: dict, indexed: dict[int, dict], rows: list[dict], count: int) -> str:
    if summary["tx"] == TX and len(indexed) != 22:
        return "Incomplete logs for the Fuji example."
    if not rows:
        return "Role checks not applicable."
    if count > _LIMIT:
        return f"Only the first {_LIMIT} distinct role checks were read."
    if summary["head"] is None:
        return "No newer Fuji head available."
    for row in rows:
        for height in ("block", "head"):
            if row[f"at_{height}"] is None:
                return f"Missing or invalid hasRole result for #{row['index']} at {height}."
    if not _matches_snapshot(summary, indexed):
        return "Evidence does not match the recorded Fuji example."
    return ""


def interpret(raw: dict, expected_tx: str, *, rpc: _Rpc | None = None) -> dict:
    """Validate first, then resolve the same log keys against one source of state."""
    receipt = raw.get("receipt") if isinstance(raw, dict) else None
    if not isinstance(receipt, dict):
        raise InvalidReceipt("Missing Fuji receipt.")
    _chain(raw.get("chainId"))
    tx = _hex(expected_tx)
    block = _number(receipt.get("blockNumber"))
    if (
        (rpc is None and _hex(raw.get("contract"), 20) != CONTRACT)
        or _number(receipt.get("status")) != 1
        or not tx
        or _hex(receipt.get("transactionHash")) != tx
        or not block
        or (tx == TX and block != _BLOCK)
        or not _hex(receipt.get("blockHash"))
        or _number(receipt.get("transactionIndex")) is None
    ):
        raise InvalidReceipt("Check the transaction hash, receipt status and Fuji block.")

    logs = receipt.get("logs")
    indexed = _indexed_logs(receipt, logs) if isinstance(logs, list) else {}
    decoded = _events(indexed)
    reason = ""
    if not isinstance(logs, list) or len(indexed) != len(logs) or decoded is None:
        reason = "Incomplete or inconsistent Fuji logs."
    rows = decoded or []
    # The recording contains only admin observations. Live reads cover all roles.
    admins = [r for r in rows if r["role"] == DEFAULT_ADMIN_ROLE]
    if rpc is None:
        admins = [r for r in admins if r["emitter"] == CONTRACT]
        rows = admins
    triples = list(dict.fromkeys(_key(row) for row in rows))
    head = _number(rpc.optional("eth_blockNumber", []) if rpc else raw.get("observedHead"))
    if head is None or head <= block:
        head = None
    readings = (
        rpc.observe(triples[:_LIMIT], block, head) if rpc else _readings(raw.get("hasRole"), rows)
    )
    _resolve(rows, readings, block, head)
    for row in rows:
        row["id"] = _label(row)
    summary = {
        "chain_id": 43113,
        "tx": tx,
        "status": 1,
        "block": block,
        "block_hash": _hex(receipt["blockHash"]),
        "transaction_index": _number(receipt["transactionIndex"]),
        "from": _hex(receipt.get("from"), 20),
        "to": _hex(receipt.get("to"), 20),
        "gas_used": _number(receipt.get("gasUsed")),
        "head": head,
        "log_count": len(logs) if isinstance(logs, list) else 0,
        "rows": admins,
        "alerts": [r["index"] for r in admins if r["notify"]],
        "linkable": False,
    }
    if len(rows) > len(admins):
        summary["other_roles"] = [r for r in rows if r["role"] != DEFAULT_ADMIN_ROLE]
    reason = reason or _link_issue(summary, indexed, rows, len(triples))
    if reason:
        summary["message"] = reason
    else:
        summary["linkable"] = True
    return summary
