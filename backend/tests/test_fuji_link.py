"""The GitHub review consumes only verified, private Web3 evidence."""

import asyncio
import json
from threading import Event

import pytest

from backend.tests.test_fuji import EMITTER, FIRST, SECOND, TX, run
from backend.tests.test_fuji_live import OTHER, Node
from backend.tests.test_github import SHA, archive, run_project
from backend.tests.test_grok import Card
from backend.tests.test_verify import Review

RULE = 'ROLE_FIELDS = {"v1":"new_role","v2":"new_role"}'
BEFORE = [1, 0, 0, 0, 0, 0, 0]
EXPECTED = [1, 1, 0, 0, 0, 1, 0]
PAIR = {"project_rev": SHA, "tx_rev": TX}


def checked_project():
    review = Review("alerts.py", RULE)
    review.propose()
    assert run(review.hub.engine)["ok"]
    return review


def local(node, action, **kwargs):
    payload = {"tab": "github", "rev": "", "run_id": "project", "text": ""}
    return asyncio.run(node.engine.execute(action, payload | kwargs, lambda e: None, Event()))


def test_recorded_link_uses_engine_evidence_and_checks_all_seven_positions():
    review = checked_project()
    assert review.done("recheck")["passed"] and review.done("export")["patch_bytes"]
    # v1 sends both revs and no finding or digest for link.
    linked = review.done("link", **PAIR, id=None, digest=None, rows=[], expected=[0], actual=[1])
    assert linked == {"indices": [10, 19, 20], "expected": EXPECTED, "actual": BEFORE}
    linked["expected"].clear()
    assert not review.execute("export")["ok"]
    assert review.done("recheck", extra=[], expected=[0], passed=False) == {
        "passed": True,
        "before": BEFORE,
        "after": EXPECTED,
        "expected": EXPECTED,
    }
    assert b"subject.role" in review.done("export")["patch_bytes"]
    review.done("link", **PAIR)
    assert not review.execute("export")["ok"]


def test_live_link_uses_original_private_snapshot_and_works_before_proposing():
    node = Node()
    project = local(node, "run", mode="local_project")
    finding = next(f for f in project["data"]["facts"] if f["rule"] == "ALERT-PATH")
    rev = project["rev"]
    info = node.summary()
    info["rows"].clear()
    info["alerts"].append(10)
    info["block_hash"] = OTHER
    pair = {"rev": rev, "project_rev": rev, "tx_rev": TX}
    assert local(node, "link", **pair)["data"] == {
        "indices": [10, 19, 20],
        "expected": EXPECTED,
        "actual": BEFORE,
    }
    patch = local(node, "propose", rev=rev, id=finding["id"], provider="local")
    params = {"rev": rev, "id": finding["id"], "digest": patch["data"]["digest"]}
    assert local(node, "recheck", **params)["data"]["after"] == EXPECTED
    assert local(node, "export", **params)["ok"]


@pytest.mark.parametrize(
    "changes",
    [
        {"project_rev": "old"},
        {"tx_rev": OTHER},
        {"tx_rev": None},
        {"rev": "old"},
        {"run_id": "old"},
        {"tab": "web3"},
    ],
)
def test_link_requires_both_revisions_and_current_run(changes):
    review = checked_project()
    result = review.execute("link", **(PAIR | changes))
    assert result["code"] == "needs_review"
    assert review.done("recheck")["expected"] == [1, 1, 0, 0]


@pytest.mark.parametrize(
    "body",
    [
        "print(email)",
        RULE + "\n" + RULE + "\nprint(email)",
        RULE.replace('new_role"}', 'unknown.path"}'),
        RULE.replace("new_role", "actor.role", 1),
    ],
)
def test_unsupported_or_ambiguous_role_fields_cannot_get_seven_cases(body):
    review = Review("example.py", body)
    assert run(review.hub.engine)["ok"]
    result = review.execute("link", **PAIR, fields={"v1": "new_role", "v2": "new_role"})
    assert not result["ok"] and result["code"] == "unsupported"


def test_an_unrelated_patch_cannot_pass_as_a_linked_recheck():
    review = Review("example.py", RULE + "\nprint(email)")
    review.propose()
    assert run(review.hub.engine)["ok"]
    assert review.execute("link", **PAIR)["code"] == "unsupported"
    assert review.done("recheck")["expected"] == [0]


def test_another_project_even_with_same_git_sha_has_no_old_link_or_permissions():
    review = checked_project()
    review.done("link", **PAIR)
    assert review.done("recheck")["after"] == EXPECTED
    review.hub.zip = archive([("another/roles.py", RULE)])
    assert review.hub.load()["ok"]
    assert not review.execute("export")["ok"]
    assert not review.execute("link", **PAIR)["ok"]
    project = run_project(review.hub)
    review.payload["id"] = project["data"]["facts"][0]["id"]
    review.propose()
    assert review.done("recheck")["after"] == [1, 1, 0, 0]


def test_new_web3_run_unlinks_and_drops_verified_export_but_preserves_the_patch():
    review = checked_project()
    review.done("link", **PAIR)
    review.done("recheck")
    assert run(review.hub.engine, mode="solidity", name="A.sol", body=b"contract A {}")["ok"]
    assert not review.execute("export")["ok"]
    assert not review.execute("link", **PAIR, linkable=True)["ok"]
    assert review.done("recheck")["after"] == [1, 1, 0, 0]


@pytest.mark.parametrize(
    "failure", ["not_found", "partial", "wrong_chain", "different_block", "same_tx"]
)
def test_failed_or_replaced_live_evidence_cannot_reuse_recorded_approval(failure):
    node = Node()
    project = local(node, "run", mode="local_project")
    rev = project["rev"]
    fact = next(f for f in project["data"]["facts"] if f["rule"] == "ALERT-PATH")
    patch = local(node, "propose", rev=rev, id=fact["id"], provider="local")
    params = {"rev": rev, "id": fact["id"], "digest": patch["data"]["digest"]}
    pair = {"rev": rev, "project_rev": rev, "tx_rev": TX}
    assert run(node.engine)["ok"] and local(node, "link", **pair)["ok"]
    assert local(node, "recheck", **params)["data"]["passed"]
    assert local(node, "export", **params)["ok"]
    if failure == "not_found":
        node.receipt = None
    elif failure == "partial":
        node.read = lambda *args: None
    elif failure == "wrong_chain":
        node.chain = "0x1"
    elif failure == "different_block":
        for entry in [node.receipt, *node.receipt["logs"]]:
            entry["blockHash"] = OTHER
    node.run()
    assert not local(node, "export", **params)["ok"]
    assert local(node, "recheck", **params)["data"]["after"] == [1, 1, 0, 0]
    assert local(node, "link", **pair)["ok"] == (failure == "same_tx")


def test_only_anonymized_chain_explanation_is_previewed_and_sent_to_analyst(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "synthetic-transport-key")
    card = Card()
    card.base["id"] = card.facts["ALERT-PATH"]["id"]
    card.done("preview", text="Review")
    assert run(card.engine)["ok"]
    card.done("link", project_rev=card.base["rev"], tx_rev=TX)
    assert card.execute("analyze", text="Review", consent=True)["code"] == "declined"
    safe = card.done("preview", text="Review")["safe_payload"]
    assert safe["actual"] == BEFORE and all(f"#{i}" in safe["fuji"] for i in [10, 19, 20])
    assert "revok" in safe["fuji"].lower() and "F" in safe["fuji"]
    assert not card.posts
    card.analyze("Review")
    sent = json.loads(json.loads(card.posts[0].content)["input"][-1]["content"])
    assert sent == safe
    for private in (EMITTER, FIRST, SECOND, TX, "0x", "alerts.py", card.base["rev"]):
        assert private not in str(sent)
    assert run(card.engine, mode="solidity", name="X.sol", body=b"contract X {}")["ok"]
    assert card.execute("analyze", text="Review", consent=True)["code"] == "declined"
    assert "fuji" not in card.done("preview", text="Review")["safe_payload"]


def test_actor_path_is_rejected_by_id_even_when_alert_count_looks_plausible(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "synthetic-transport-key")
    card = Card()
    card.base["id"] = card.facts["ALERT-PATH"]["id"]
    card.analyze()
    patch = card.propose("set_role_path", "actor.role")
    card.base["digest"] = patch["data"]["digest"]
    assert run(card.engine)["ok"]
    card.done("link", project_rev=card.base["rev"], tx_rev=TX)
    result = card.done("recheck", expected=[1] * 7)
    assert result["before"] == BEFORE and result["expected"] == EXPECTED
    assert len(result["after"]) == 7 and result["after"][:4] == [1, 0, 0, 1]
    assert not result["passed"] and not card.execute("export")["ok"]


@pytest.mark.parametrize(
    "old_path, observed",
    [
        ("subject.role", [1, 1, 0, 0, 0, 1, 0]),
        ("actor.role", [1, 0, 0, 1, 0, 0, 0]),
    ],
)
def test_link_reports_real_results_for_a_different_supported_mapping(old_path, observed):
    mapping = RULE.replace('new_role"}', old_path + '"}')
    review = Review("example.py", mapping + "\nprint(email)")
    assert run(review.hub.engine)["ok"]
    report = review.done("link", **PAIR)
    assert report["expected"] == EXPECTED and report["actual"] == observed


def test_replacing_linked_alert_patch_with_mask_drops_role_checks_and_approval():
    review = Review("example.py", RULE + "\nprint(email)")
    log, role = review.facts
    review.payload["id"] = role["id"]
    review.propose()
    assert run(review.hub.engine)["ok"]
    review.done("link", **PAIR)
    assert review.done("recheck")["after"] == EXPECTED
    review.payload["id"] = log["id"]
    review.propose()
    assert not review.execute("export")["ok"]
    assert review.done("recheck") == {"passed": True, "before": [1], "after": [0], "expected": [0]}
    assert "fuji" not in review.done("preview", id=role["id"], text="Check")["safe_payload"]
