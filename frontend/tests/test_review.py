import threading

import pytest

from frontend.bridge import Bridge
from frontend.tests.test_bridge import board, wait_for


def review(b, op, *, who=None, key=None, **args):
    return (who or b.owner).dispatch("review", {
        "tab": "github", "op": op, "key": key or b.state()["review"]["key"], **args,
    })


def proposal(b):
    b.project()
    b.run("propose", id="a", provider="local", consent=False, text="")


def approve(b):
    proposal(b)
    b.run("recheck")
    assert review(b, "accept")["ok"]


def test_keyed_approval_and_failed_retest(board):
    proposal(board)
    assert not board.dispatch("export")["ok"]
    assert not review(board, "accept")["ok"]
    key = board.run("recheck")["review"]["key"]
    assert review(board, "accept")["ok"]
    assert board.state()["review"]["can_export"]
    board.engine.data["recheck"] = {"passed": False}
    board.run("recheck")
    assert not review(board, "accept", key=key)["ok"]
    assert not review(board, "accept")["ok"]
    assert not board.dispatch("export")["ok"]


@pytest.mark.parametrize("action", ["recheck", "link"])
@pytest.mark.parametrize("end", ["cancel", "error"])
def test_invalidated_immediately_on_attempt_even_if_cancelled_or_failed(board, action, end):
    web = board.run("run", "web3", mode="recorded", text="")
    approve(board)
    old = board.state()["review"]["key"]
    call = board.delay(action, web3_generation=web["generation"])
    assert not board.state()["review"]["can_export"]
    if end == "cancel":
        board.run("cancel")
    else:
        board.engine.fail.add(action)
    call.release.set()
    wait_for(lambda: not board.owner.poll(0)["active"])
    assert not review(board, "accept", key=old)["ok"]
    assert not board.dispatch("export")["ok"]


def test_shared_reviewer_only_fresh_evidence_after_changes(board):
    approve(board)
    reviewer = board.reviewer
    assert not review(board, "accept", who=reviewer)["ok"]
    board.session.open_reviewer = lambda: True
    board.run("share")
    assert not board.dispatch("export")["ok"]
    assert not review(board, "accept")["ok"]
    assert not review(board, "accept", who=Bridge("reviewer", board.session, cloud=True))["ok"]
    for action in ("cancel", "run", "load", "export", "select", "invite", "share"):
        assert not reviewer.dispatch(action, {"tab": "github", "role": "owner"})["ok"]
    assert review(board, "assign", who=reviewer, value="reviewer")["ok"]
    assert review(board, "priority", who=reviewer, value="high")["ok"]
    old = board.state()["review"]["key"]
    pending = board.delay("recheck")
    assert review(board, "changes", who=reviewer)["ok"]
    pending.release.set()
    wait_for(pending.done.is_set)
    assert pending.cancel.is_set() and not review(board, "accept", who=reviewer)["ok"]
    board.engine.hold.clear()
    board.run("recheck")
    assert not review(board, "accept", key=old, who=reviewer)["ok"]
    assert review(board, "accept", who=reviewer)["ok"]
    assert board.state()["review"]["can_export"]
    assert not reviewer.poll(0)["tabs"]["github"]["review"]["can_export"]


def test_export_revalidates_after_native_dialog(board):
    approve(board)
    board.session.open_reviewer = lambda: True
    board.run("share")
    assert review(board, "accept", who=board.reviewer)["ok"]
    opened, release, finished = threading.Event(), threading.Event(), threading.Event()
    saved = []

    def save(patch, still_valid):
        opened.set()
        release.wait(2)
        if still_valid():
            saved.append(patch)
        finished.set()
        return bool(saved)

    board.session.save_patch = save
    assert board.dispatch("export")["ok"] and opened.wait(2)
    board.session.disconnect_review()
    release.set()
    assert finished.wait(2) and not saved
    board.session.connect_review()
    assert not board.dispatch("export")["ok"]
    assert review(board, "accept", who=board.reviewer)["ok"]
    board.run("export")
    assert saved == [b"approved"]


def test_linked_check_is_bound_to_both_revisions(board):
    web = board.run("run", "web3", mode="recorded", text="")
    proposal(board)
    assert not board.dispatch("link", web3_generation=web["generation"] - 1)["ok"]
    github = board.run("link", web3_generation=web["generation"])
    link, check = board.engine.calls[-2:]
    assert (link.action, check.action) == ("link", "recheck")
    assert link.payload["project_rev"] == github["rev"] and link.payload["tx_rev"] == web["rev"]
    assert github["link"] and github["check"]["passed"]
    assert review(board, "accept")["ok"]
    assert review(board, "fuji")["ok"] and not board.state()["review"]["can_export"]
    assert board.run("recheck")["review"]["can_accept"]
    assert review(board, "accept")["ok"]
    board.run("run", "web3", mode="recorded", text="")
    assert not board.state()["link"] and board.state()["facts"] == github["facts"]
    assert not board.dispatch("export")["ok"]


@pytest.mark.parametrize("role", ["owner", "local", "cloud"])
def test_log_data_denies_fuji_without_changing_review(board, role):
    board.engine.data["run"]["facts"][0]["rule"] = "LOG-DATA"
    web = board.run("run", "web3", mode="recorded", text="")
    proposal(board)
    if role != "owner":
        board.session.review_mode = role
        board.session.connect_review()
    actor = {"owner": board.owner, "local": board.reviewer,
             "cloud": Bridge("reviewer", board.session, cloud=True)}[role]
    board.run("recheck")
    assert review(board, "accept", who=actor)["ok"]
    before = board.state()
    assert before["review"]["can_export"]
    assert not actor.poll(0)["tabs"]["github"]["review"]["can_request_fuji"]
    assert review(board, "fuji", who=actor)["code"] == "unsupported"
    assert board.dispatch("link", web3_generation=web["generation"])["code"] == "unsupported"
    assert board.state() == before and board.engine.calls[-1].action == "recheck"


@pytest.mark.parametrize("fields", [None, ["field"], {"v1": "new_role"},
                                    {"v1": "role", "v2": "actor.role"},
                                    {"v1": "new_role", "v2": "role"}])
def test_unsupported_project_fields_do_not_invalidate_approval(board, fields):
    board.engine.data["run"]["summary"]["fields"] = fields
    web = board.run("run", "web3", mode="recorded", text="")
    approve(board)
    before = board.state()
    assert not before["review"]["can_request_fuji"]
    assert not review(board, "fuji")["ok"]
    assert not board.dispatch("link", web3_generation=web["generation"])["ok"]
    assert board.state() == before


def test_demo_keeps_synthetic_fuji_workflow(board):
    from frontend.tests.fake_engine import FakeEngine

    board.session.demo = True
    board.session.engine = FakeEngine(delay=0)
    assert not board.dispatch("run", mode="local_project", text="")["ok"]
    web = board.run("run", "web3", mode="recorded", text="")
    loaded = board.run("load", authorized=True, url="https://github.com/example/demo")
    tab = board.run("run", mode="github", authorized=True, url=loaded["url"], rev=loaded["rev"], text="")
    assert tab["review"]["can_request_fuji"] and review(board, "fuji")["ok"]
    board.run("propose", provider="local", text="", id="f1")
    assert board.run("link", web3_generation=web["generation"])["check"]["passed"]
    assert review(board, "accept")["ok"]
    assert not board.run("propose", provider="local", text="", id="f1")["link"]
    assert review(board, "fuji")["ok"] and review(board, "retest")["ok"]
    assert not board.run("recheck")["review"]["can_accept"]
    assert board.run("link", web3_generation=web["generation"])["review"]["can_accept"]


def link_project(b):
    web = b.run("run", "web3", mode="recorded", text="")
    proposal(b)
    b.run("preview", id="a", text="before")
    b.run("analyze", id="a", text="before", consent=True)
    linked = b.run("link", web3_generation=web["generation"])
    assert linked["link"] and not linked["preview"] and not linked["analysis"]
    assert review(b, "accept")["ok"]
    b.run("preview", id="a", text="linked")
    b.run("analyze", id="a", text="linked", consent=True)
    return b.state()


@pytest.mark.parametrize("switch", [True, False])
def test_reproposal_preserves_pair_until_web3_replacement(board, switch):
    linked = link_project(board)
    if switch:
        assert not board.run("select", id="b")["link"]
        assert not board.run("select", id="a")["link"]
    current = board.run("propose", id="a", provider="local", text="")
    assert current["link"] == linked["link"] and not current["check"]
    assert not current["review"]["can_export"]
    board.run("recheck")
    assert review(board, "accept")["ok"]
    board.run("run", "web3", mode="recorded", text="")
    cleared = board.state()
    assert not (cleared["preview"] or cleared["analysis"] or cleared["link"] or cleared["check"])
    assert not cleared["review"]["can_export"] and not board.dispatch("export")["ok"]


@pytest.mark.parametrize("end", ["error", "cancel"])
def test_interrupted_renewal_cannot_approve(board, end):
    original = link_project(board)
    if end == "error":
        board.engine.fail.add("link")
        board.run("propose", id="a", provider="local", text="")
    else:
        board.engine.hold.add("link")
        assert board.dispatch("propose", id="a", provider="local", text="")["ok"]
        wait_for(lambda: not board.owner.poll(0)["active"] or board.engine.calls[-1].action == "link")
        assert board.state()["link_pending"]
        pending = board.engine.calls[-1]
        board.run("cancel")
    tab = board.state()
    assert not (tab["link"] or tab["check"] or tab["review"]["can_accept"])
    assert not review(board, "accept", key=original["review"]["key"])["ok"]
    assert not board.dispatch("recheck")["ok"]
    assert not board.dispatch("export")["ok"]
    board.run("run", "web3", mode="recorded", text="")
    if end == "cancel":
        pending.release.set()
        wait_for(pending.done.is_set)
    fresh = board.state()
    assert not (fresh["link_pending"] or fresh["link"] or fresh["check"])
    assert not fresh["review"]["can_export"]


def test_rejected_replacement_clears_consent(board):
    link_project(board)
    board.engine.fail.add("propose")
    tab = board.run("propose", id="a", provider="grok", text="linked", consent=True)
    assert not (tab["preview"] or tab["analysis"] or tab["link"])
    assert not board.dispatch("analyze", id="a", text="linked", consent=True)["ok"]
    assert not board.dispatch("export")["ok"]


def test_successful_other_rule_proposal_retires_link(board):
    board.engine.data["run"]["facts"].append(dict(id="c", rule="LOG-DATA", fixable=True))
    link_project(board)
    board.run("select", id="c")
    board.engine.data["propose"]["id"] = "c"
    assert not board.run("propose", id="c", provider="local", text="")["link"]
    board.run("recheck")
    assert review(board, "accept")["ok"]
    board.run("run", "web3", mode="recorded", text="")
    assert board.state()["review"]["can_export"]


@pytest.mark.parametrize("cancel", [True, False])
def test_unfinished_other_rule_proposal_does_not_claim_linked_evidence(board, cancel):
    board.engine.data["run"]["facts"].append(dict(id="c", rule="LOG-DATA", fixable=True))
    linked = link_project(board)
    board.run("select", id="c")
    if cancel:
        pending = board.delay("propose", id="c", provider="local", text="")
        board.run("cancel")
        pending.release.set()
        wait_for(pending.done.is_set)
        board.engine.hold.clear()
    else:
        board.engine.fail.add("propose")
        board.run("propose", id="c", provider="local", text="")
        board.engine.fail.clear()
    board.run("select", id="a")
    if cancel:
        assert board.state()["link_pending"]
        assert not board.dispatch("propose", id="a", provider="local", text="")["ok"]
    else:
        assert board.run("propose", id="a", provider="local", text="")["link"] == linked["link"]


def test_local_project_starts_without_remote_approval_or_link(board):
    previous = link_project(board)
    local = board.run("run", mode="local_project", text="")
    assert previous["review"]["can_export"] and local["run_id"] != previous["run_id"]
    assert not (local["link"] or local["proposal"] or local["check"] or local["preview"])
    assert not local["review"]["can_export"] and not board.dispatch("export")["ok"]


@pytest.mark.parametrize("replacement", ["choose", "cancel", "failed"])
def test_unconfirmed_web3_replacement_cannot_reuse_private_link(board, replacement):
    linked = link_project(board)
    if replacement == "choose":
        board.session.choose_file = lambda: ("Input.sol", b"contract Input {}")
        board.run("choose", "web3")
    elif replacement == "cancel":
        pending = board.delay("run", "web3", mode="recorded", text="")
        assert board.state()["link_pending"] and not board.state()["review"]["can_export"]
        board.run("cancel", "web3")
        pending.release.set()
        wait_for(pending.done.is_set)
        board.engine.hold.clear()
    else:
        board.engine.fail.add("run")
        board.run("run", "web3", mode="recorded", text="")
        board.engine.fail.clear()
    count = len(board.engine.calls)
    assert not review(board, "accept", key=linked["review"]["key"])["ok"]
    for selection in (None, "b", "a"):
        if selection:
            board.run("select", id=selection)
        tab = board.state()
        assert tab["link_pending"] and not tab["review"]["can_request_fuji"]
        assert not (tab["link"] or tab["check"] or tab["preview"] or tab["analysis"])
        assert not tab["review"]["can_accept"] and not tab["review"]["can_export"]
        assert not review(board, "accept")["ok"]
        for action in ("preview", "analyze", "propose", "recheck", "export"):
            assert not board.dispatch(action, id=tab["selected"], text="linked",
                                      provider="local", consent=True)["ok"]
    assert len(board.engine.calls) == count
    if replacement == "failed":
        board.run("run", mode="local_project", text="")
    else:
        board.run("run", "web3", mode="recorded", text="")
    assert not board.state()["link_pending"]
    assert not board.run("propose", id="a", provider="local", text="")["link"]
    board.run("recheck")
    assert review(board, "accept")["ok"]


def test_fuji_request_needs_linked_pass_and_fresh_accept(board):
    web = board.run("run", "web3", mode="recorded", text="")
    approve(board)
    board.session.open_reviewer = lambda: True
    board.run("share")
    assert review(board, "fuji", who=board.reviewer)["ok"]
    board.run("recheck")
    assert not review(board, "accept", who=board.reviewer)["ok"]
    board.run("link", web3_generation=web["generation"])
    assert review(board, "accept", who=board.reviewer)["ok"]
    assert board.state()["review"]["can_export"]
    assert review(board, "retest", who=board.reviewer)["ok"]
    assert not board.dispatch("export")["ok"]


def test_failed_invitation_never_restores_an_approval(board):
    approve(board)
    assert board.run("invite")["code"] == "unavailable"
    assert not board.owner.poll(0)["review"]["shared"]
    assert not board.dispatch("export")["ok"]
    board.session.invite = lambda: True
    board.run("invite")
    board.session.connect_review()
    assert not review(board, "accept", who=board.reviewer)["ok"]
    remote = Bridge("reviewer", board.session, cloud=True)
    assert review(board, "accept", who=remote)["ok"]
    assert not board.dispatch("share")["ok"]
    board.session.disconnect_review()
    board.session.invite = lambda: False
    board.run("invite")
    assert board.owner.poll(0)["review"] == {"shared": True, "connected": False}
    assert not review(board, "accept")["ok"]
    assert not board.dispatch("export")["ok"]


def test_selection_preserves_requested_checks_and_assignment_without_approval(board):
    proposal(board)
    board.session.open_reviewer = lambda: True
    board.run("share")
    assert review(board, "priority", who=board.reviewer, value="high")["ok"]
    assert review(board, "fuji", who=board.reviewer)["ok"]
    previous = board.state()["review"]["key"]
    assert board.run("select", id="b")["review"]["priority"] == "normal"
    again = board.run("select", id="a")
    assert again["proposal"] is None
    assert again["review"]["priority"] == "high" and again["review"]["status"] == "fuji"
    assert not review(board, "accept", who=board.reviewer, key=previous)["ok"]
    board.run("propose", id="a", provider="local", text="", consent=False)
    board.run("recheck")
    assert not review(board, "accept", who=board.reviewer)["ok"]


def test_share_cannot_spawn_two_reviewers_or_revive_a_closed_window(board):
    proposal(board)
    board.run("recheck")
    opened, release = threading.Event(), threading.Event()
    children = []

    def delayed_open():
        children.append(Bridge("reviewer", board.session))
        opened.set()
        return release.wait(2)

    board.session.open_reviewer = delayed_open
    assert board.dispatch("share")["ok"] and opened.wait(2)
    try:
        assert not board.dispatch("cancel")["ok"]
        assert not board.dispatch("share")["ok"]
    finally:
        release.set()
    wait_for(lambda: not board.owner.poll(0)["active"])
    first, = children
    assert review(board, "accept", who=first)["ok"]
    board.session.release_reviewer(first)
    assert not board.state()["review"]["can_export"]
    board.run("share")
    assert len(children) == 2
    board.session.release_reviewer(first)
    retired = first.poll(0)
    assert not retired["review"]["connected"] and not retired["tabs"]["github"]["facts"]
    assert children[1].poll(0)["tabs"]["github"]["facts"]
    assert not review(board, "accept", who=first)["ok"]
    assert review(board, "accept", who=children[1])["ok"]


def test_advice_only_has_no_actionable_change_request(board):
    board.project()
    board.run("select", id="b")
    board.session.open_reviewer = lambda: True
    board.run("share")
    assert review(board, "priority", value="high", who=board.reviewer)["ok"]
    for action in ("retest", "fuji", "changes", "accept"):
        assert not review(board, action, who=board.reviewer)["ok"]
    assert board.state()["review"]["status"] == "pending"


@pytest.mark.parametrize("action", ["share", "invite"])
def test_edit_invalidates_preview_without_interrupting_reviewer_startup(board, action):
    board.project()
    board.run("preview", id="a", text="before")
    opened, release = threading.Event(), threading.Event()

    def delayed():
        opened.set()
        return release.wait(2)

    board.session.open_reviewer = board.session.invite = delayed
    assert board.dispatch(action)["ok"] and opened.wait(2)
    try:
        assert board.dispatch("draft", text="edited")["ok"]
        assert board.state()["preview"] is None
        assert board.owner.poll(0)["active"]["action"] == action
        assert not board.dispatch("share")["ok"]
    finally:
        release.set()
    wait_for(lambda: not board.owner.poll(0)["active"])
    assert board.owner.poll(0)["review"] == {"shared": True, "connected": action == "share"}


def test_closed_reviewer_cannot_poll_private_data(board):
    proposal(board)
    board.session.open_reviewer = lambda: True
    board.run("share")
    assert board.reviewer.poll(0)["tabs"]["github"]["facts"]
    board.session.release_reviewer(board.reviewer)
    state = board.reviewer.poll(0)
    assert not state["review"]["connected"] and not state["events"]
    assert not state["voice"]["text"] and not state["tabs"]["github"]["facts"]
    assert not state["tabs"]["github"]["proposal"]
