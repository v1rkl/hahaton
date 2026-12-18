import asyncio
from threading import Event

import pytest

from backend.api import Engine


def execute(engine, action, *, tab="github", rev="", cancel=None):
    payload = {"run_id": "run-1", "tab": tab, "rev": rev}
    return asyncio.run(engine.execute(action, payload, pytest.fail, cancel or Event()))


def check_failure(result, code, rev):
    assert set(result) == {"ok", "code", "rev", "data"}
    assert result["ok"] is False
    assert result["code"] == code
    assert result["rev"] == rev
    assert set(result["data"]) == {"message"}
    assert isinstance(result["data"]["message"], str) and result["data"]["message"]


@pytest.mark.parametrize(
    "action",
    [
        "run",
        "dictate",
        "preview",
        "analyze",
        "propose",
        "link",
        "recheck",
        "export",
    ],
)
def test_pending_actions_report_unavailable(action):
    check_failure(execute(Engine(), action, rev="abc"), "unavailable", "abc")


@pytest.mark.parametrize("action", ["unknown", "cancel", "poll", "share", "join", "review"])
def test_unknown_and_dashboard_actions_are_unsupported(action):
    check_failure(execute(Engine(), action), "unsupported", "")


def test_precancelled_operation_has_no_side_effects():
    cancel = Event()
    cancel.set()
    check_failure(execute(Engine(), "load", rev="old", cancel=cancel), "cancelled", "old")


def test_tabs_keep_their_own_revisions():
    engine = Engine()
    for tab, rev in [("github", "abc"), ("web3", "tx"), ("github", "abc")]:
        check_failure(execute(engine, "run", tab=tab, rev=rev), "unavailable", rev)
