import asyncio
import hashlib
import json
from pathlib import Path
from threading import Event

import httpx
import pytest

from backend.api import Engine


def run(body, name="Input.sol", *, tab="web3", emit=lambda e: None):
    engine = Engine(transport=httpx.MockTransport(pytest.fail))
    payload = {
        "run_id": "sol",
        "tab": tab,
        "rev": "",
        "mode": "solidity",
        "name": name,
        "body": body,
        "text": "",
    }
    return asyncio.run(engine.execute("run", payload, emit, Event()))


def test_standalone_file_uses_its_original_bytes_and_direct_emits():
    body = """// 🔎
pragma solidity ^0.8.20;
import "./Missing.sol";
contract Box {
    event Changed(uint256 value);
    modifier watched() { emit Changed(0); _; }
    function set(uint256 x) public {
        if (x != 0) { emit Changed(x); }
        emit Changed(0);
    }
    function silent() external payable watched {
        // emit Changed(3);
        string memory note = "emit Changed(4); private-note";
    }
    function read() public view returns (uint256) { return 1; }
    function sum() external pure returns (uint256) { return 2; }
    function helper() internal {}
    function hidden() private {}
}
""".replace("\n", "\r\n").encode()
    events = []
    result = run(body, emit=events.append)
    assert result["ok"] and result["code"] == "done"
    assert result["rev"] == hashlib.sha256(body).hexdigest()
    data = result["data"]
    info = data["summary"]
    assert info["read"] == 1 and info["linkable"] is False
    assert info["pragma"] == ["pragma solidity ^0.8.20;"]
    assert info["contracts"] == ["Box"]
    assert info["events"] == ["event Changed(uint256 value);"]
    assert info["functions"] == ["set", "silent", "read", "sum", "helper", "hidden"]
    assert info["emit_lines"] == [8, 9]
    assert not data["skipped"] and events[-1]["status"] == "done"
    assert "private-note" not in json.dumps([result, events])
    (fact,) = data["facts"]
    assert (fact["file"], fact["rule"], fact["line"]) == ("Input.sol", "SOL-AUDIT", 11)
    assert fact["fixable"] is False and "silent" in fact["message"]
    assert "modifier" in fact["recommendation"] and "inheritance" in fact["recommendation"]
    assert run(body)["data"]["facts"] == [fact]


def test_only_concrete_visible_functions_count_and_each_overload_is_separate():
    result = run(b"""interface I { function set() external; }
abstract contract Parent { function update() public virtual; }
contract Child is Parent {
    function update() public override { /* emit Changed(); */ }
    function update(uint x) external { helper(); }
    function helper() internal { emit Changed(); }
    function update(bytes memory data) public { emit Changed(); }
    function higher(function () external pure callback) external {}
    fallback() external {}
    receive() external payable { emit Changed(); }
}
""")
    assert result["ok"]
    facts = result["data"]["facts"]
    assert [f["line"] for f in facts] == [4, 5, 8, 9]
    assert len({f["id"] for f in facts}) == 4
    assert result["data"]["summary"]["emit_lines"] == [6, 7, 10]


@pytest.mark.parametrize(
    "name, body",
    [
        ("bad.sol", b"contract Broken { function x() public {"),
        ("bad.sol", b"contract C { function x() public { emit Changed() } }"),
        ("bad.sol", b"// \xff\ncontract C {}"),
        ("bad.sol", b"// \0\ncontract C {}"),
        ("bad.sol", b"contract C {}".ljust(256 * 1024 + 1)),
        ("bad.sol", "contract C {}"),
        ("bad.sol", [b"contract A {}", b"contract B {}"]),
        (["A.sol", "B.sol"], b"contract A {}"),
        ("bad.txt", b"contract C {}"),
        ("../bad.sol", b"contract C {}"),
        (r"folder\bad.sol", b"contract C {}"),
        (".sol", b"contract C {}"),
    ],
)
def test_invalid_or_multiple_inputs_produce_no_partial_findings(name, body):
    result = run(body, name)
    assert not result["ok"] and result["code"] == "needs_review"
    assert set(result["data"]) == {"message"} and result["data"]["message"]


def test_inclusive_byte_limit_and_case_insensitive_extension():
    result = run(b"contract Small {}".ljust(256 * 1024), "Small.SOL")
    assert result["ok"] and not result["data"]["facts"]


def test_solidity_cannot_run_in_the_github_tab():
    assert run(b"contract C {}", tab="github", emit=pytest.fail)["code"] == "needs_review"


def test_teaching_contract_has_one_observability_finding():
    path = Path(__file__).resolve().parents[2] / "demo_project" / "AuditExample.sol"
    result = run(path.read_bytes(), path.name)
    assert result["ok"]
    (fact,) = result["data"]["facts"]
    assert fact["rule"] == "SOL-AUDIT"
    assert "setSilently" in path.read_text().splitlines()[fact["line"] - 1]
    assert result["data"]["summary"]["functions"] == ["set", "setSilently", "double"]
