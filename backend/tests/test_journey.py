"""Offline dashboard journeys through Engine.execute, including both Web3 revisions."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Event

import httpx
import pytest

from backend.api import Engine
from backend.tests.test_fuji import TX
from backend.tests.test_fuji_live import OTHER, RPC, Node
from backend.tests.test_github import SHA, archive
from backend.tests.test_grok import call, response

DEMO = Path(__file__).resolve().parents[2] / "demo_project"
GROK = "https://api.grok.com/v1/responses"
QUESTION = "Why do v1/v2 alerts differ?"
GIT = {"tab": "github", "run_id": "scan", "rev": SHA}
WEB = {"tab": "web3", "rev": "", "text": ""}
PAIR = {"project_rev": SHA, "tx_rev": TX}
FOUR = {"passed": True, "before": [1, 0, 0, 0], "after": [1, 1, 0, 0], "expected": [1, 1, 0, 0]}
SEVEN = {
    "passed": True,
    "before": [1, 0, 0, 0, 0, 0, 0],
    "after": [1, 1, 0, 0, 0, 1, 0],
    "expected": [1, 1, 0, 0, 0, 1, 0],
}


def training_files():
    return {
        name: (DEMO / name).read_bytes()
        for name in ("alerts.py", "config.production.json", "audit.sample.jsonl")
    }


class Services:
    """Only the external HTTP boundaries are simulated."""

    def __init__(self):
        self.routes = {}
        self.posts = []
        self.answers = []
        self.transport = httpx.MockTransport(self.handle)

    def repository(self, files, repo="octo/training", rev=SHA):
        api = f"https://api.github.com/repos/{repo}"
        download = f"https://codeload.github.com/{repo}/legacy.zip/{rev}"
        zipball = archive([("project/" + name, body) for name, body in files.items()])
        self.routes.update(
            {
                api: httpx.Response(
                    200, json={"full_name": repo, "private": False, "default_branch": "main"}
                ),
                api + "/branches/main": httpx.Response(
                    200, json={"name": "main", "commit": {"sha": rev}}
                ),
                f"{api}/zipball/{rev}": httpx.Response(302, headers={"Location": download}),
                download: httpx.Response(200, content=zipball),
            }
        )
        return "https://github.com/" + repo

    def handle(self, request):
        url = str(request.url)
        outgoing = url + str(request.headers) + request.content.decode()
        for marker in (
            "PRIVATE_",
            "ROLE_FIELDS",
            "log_contact",
            "logger.info",
            "alerts.py",
            "audit.sample",
            "config.production",
            "alerted",
            "AuditExample",
            "setSilently",
            str(DEMO.parent),
        ):
            assert marker not in outgoing
        if url == GROK:
            assert request.method == "POST"
            assert request.headers["authorization"] == "Bearer synthetic-test-key"
            self.posts.append(json.loads(request.content))
            answer = self.answers.pop(0)
            return answer(request) if callable(answer) else answer
        assert "authorization" not in request.headers
        if url == RPC:
            return self.rpc(request)
        assert request.method == "GET" and not request.content
        return self.routes[url]


@pytest.fixture
def services(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "synthetic-test-key")
    for key in ("MAZED_API_KEY", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "LIVEKIT_URL"):
        monkeypatch.delenv(key, raising=False)
    return Services()


def execute(engine, action, scope, *, cancel=None, **fields):
    return asyncio.run(engine.execute(action, scope | fields, lambda e: None, cancel or Event()))


def done(engine, action, scope, **fields):
    result = execute(engine, action, scope, **fields)
    assert result["ok"] and result["code"] == "done", result
    if scope["rev"]:
        assert result["rev"] == scope["rev"]
    return result["data"]


def load(engine, url, rev=SHA):
    result = execute(
        engine, "load", {"tab": "github", "run_id": "load", "rev": ""}, url=url, authorized=True
    )
    assert result["ok"] and result["code"] == "done" and result["rev"] == rev, result
    return result["data"]


def select(engine, scope=GIT):
    report = done(engine, "run", scope, mode="github", text="PRIVATE_DRAFT")
    assert report["summary"]["actual"] == FOUR["before"]
    (alert,) = [fact for fact in report["facts"] if fact["rule"] == "ALERT-PATH"]
    return scope | {"id": alert["id"]}


@pytest.fixture
def project(services):
    engine = Engine(transport=services.transport)
    files = training_files() | {".env": b"TOKEN=PRIVATE_CREDENTIAL"}
    assert load(engine, services.repository(files))["file_count"] == 3
    return engine, select(engine)


def propose(engine, card, provider="local"):
    data = done(engine, "propose", card, provider=provider, consent=provider == "grok")
    assert data["id"] == card["id"]
    assert data["source"] == ("Grok" if provider == "grok" else "Local rule")
    return card | {"digest": data["digest"]}


def grok_patch(engine, card, services, path):
    safe = done(engine, "preview", card, text=QUESTION)["safe_payload"]
    assert safe == {
        "id": card["id"],
        "rule": "ALERT-PATH",
        "line": 3,
        "text": QUESTION,
        "actual": FOUR["before"],
    }
    assert not services.posts
    reason = "The v2 recipient is nested under subject."
    services.answers = [
        response(call("report_finding", id=card["id"], reason=reason)),
        response(call("propose_action", id=card["id"], action="set_role_path", value=path)),
    ]
    assert done(engine, "analyze", card, text=QUESTION, consent=True) == {
        "id": card["id"],
        "reason": reason,
    }
    patch = propose(engine, card, "grok")
    assert [b["tool_choice"]["name"] for b in services.posts] == [
        "report_finding",
        "propose_action",
    ]
    for body in services.posts:
        assert json.loads(body["input"][-1]["content"]) == safe
        assert body["store"] is False
        for private in (SHA, TX, "synthetic-test-key", reason):
            assert private not in str(body)
    return patch


def recorded(engine):
    result = execute(engine, "run", WEB, run_id="recording", mode="recorded")
    assert result["ok"] and result["rev"] == TX
    summary = result["data"]["summary"]
    assert summary["source"] == "Recorded" and summary["linkable"] is True
    assert summary["alerts"] == [19]


def blocked(engine, patch):
    result = execute(engine, "export", patch)
    assert not result["ok"] and result["code"] in ("needs_review", "unavailable")
    assert "patch_bytes" not in result["data"]


def verified_with_recording(engine, card):
    patch = propose(engine, card)
    recorded(engine)
    done(engine, "link", GIT, **PAIR)
    assert done(engine, "recheck", patch) == SEVEN
    return patch


def test_github_grok_export_then_solidity_recorded_and_recheck_in_same_engine(project, services):
    engine, card = project
    original = training_files()
    patch = grok_patch(engine, card, services, "subject.role")
    blocked(engine, patch)
    assert done(engine, "recheck", patch) == FOUR
    diff = done(engine, "export", patch)["patch_bytes"]
    assert sha256(diff).hexdigest() == patch["digest"]
    assert b"+++ b/alerts.py\n" in diff
    assert b'+ROLE_FIELDS = {"v1":"new_role","v2":"subject.role"}' in diff
    assert engine._projects["github"].files == original

    other = Engine(transport=services.transport)
    assert execute(other, "run", GIT, mode="github", text="")["code"] == "needs_review"
    assert not execute(other, "preview", card, text=QUESTION)["ok"]
    blocked(other, patch)

    name = "AuditExample.sol"
    body = (DEMO / name).read_bytes()
    sol = execute(engine, "run", WEB, run_id="contract", mode="solidity", name=name, body=body)
    assert sol["ok"] and sol["rev"] == sha256(body).hexdigest()
    assert sol["data"]["summary"]["emit_lines"] == [10]
    assert [(f["rule"], f["line"]) for f in sol["data"]["facts"]] == [("SOL-AUDIT", 13)]
    recorded(engine)
    assert done(engine, "export", patch)["patch_bytes"] == diff
    assert (
        execute(engine, "link", GIT, project_rev=SHA, tx_rev=sol["rev"])["code"] == "needs_review"
    )
    assert done(engine, "link", GIT, **PAIR) == {
        "indices": [10, 19, 20],
        "expected": SEVEN["expected"],
        "actual": SEVEN["before"],
    }
    blocked(engine, patch)
    assert done(engine, "recheck", patch) == SEVEN
    assert done(engine, "export", patch)["patch_bytes"] == diff
    assert engine._projects["github"].files == original == training_files()
    # Even matching GitHub revisions grant no access to the first Engine's Web3 state.
    load(other, services.repository(original))
    assert select(other) == card
    assert execute(other, "link", GIT, **PAIR)["code"] == "needs_review"
    blocked(other, patch)
    assert select(engine, GIT | {"run_id": "repeat"})["id"] == card["id"]
    blocked(engine, patch)


def test_wrong_actor_path_is_not_exportable_with_or_without_fuji(project, services):
    engine, card = project
    patch = grok_patch(engine, card, services, "actor.role")
    check = done(engine, "recheck", patch)
    assert check == FOUR | {"after": [1, 0, 0, 1], "passed": False}
    blocked(engine, patch)
    recorded(engine)
    done(engine, "link", GIT, **PAIR)
    check = done(engine, "recheck", patch)
    assert check == SEVEN | {"after": [1, 0, 0, 1, 0, 0, 0], "passed": False}
    blocked(engine, patch)


@pytest.mark.parametrize("change", ["project", "transaction"])
def test_new_revision_invalidates_link_and_export(project, services, change):
    engine, card = project
    patch = verified_with_recording(engine, card)
    assert done(engine, "export", patch)["patch_bytes"]
    if change == "project":
        rev = "b" * 40
        url = services.repository({"roles.py": training_files()["alerts.py"]}, "octo/next", rev)
        load(engine, url, rev)
        blocked(engine, patch)
        scope = {"tab": "github", "run_id": "next", "rev": rev}
        patch = propose(engine, select(engine, scope))
    else:
        node = Node()
        node.other_receipt([])
        services.rpc = node.handle
        result = execute(engine, "run", WEB, run_id="transfer", mode="fuji", tx=OTHER)
        assert result["ok"] and result["rev"] == OTHER
        assert result["data"]["summary"]["linkable"] is False
        scope = GIT
    assert execute(engine, "link", scope, **PAIR)["code"] == "needs_review"
    blocked(engine, patch)
    assert done(engine, "recheck", patch) == FOUR


def test_voice_unavailable_and_grok_refusal_leave_local_check_usable(project, services):
    engine, card = project
    assert execute(engine, "dictate", GIT)["code"] == "unavailable"
    done(engine, "preview", card, text=QUESTION)
    services.answers = [response({"type": "message", "content": [{"type": "refusal"}]})]
    assert execute(engine, "analyze", card, text=QUESTION, consent=True)["code"] == "declined"
    assert execute(engine, "propose", card, provider="grok", consent=True)["code"] == "declined"
    patch = propose(engine, card)
    assert done(engine, "recheck", patch) == FOUR
    assert done(engine, "export", patch)["patch_bytes"]
    assert len(services.posts) == 1


@pytest.mark.parametrize(
    "files, read, rules",
    [
        ({"arithmetic.py": b"total = 1 + 1"}, 1, ["LOG-DATA"]),
        ({"app.js": b"console.log(email)"}, 1, ["LOG-DATA"]),
        ({"broken.py": b"def broken("}, 0, []),
        ({"main.go": b"package main"}, None, []),
        ({}, None, []),
    ],
)
def test_unrelated_projects_never_inherit_demo_scores(project, services, files, read, rules):
    engine, card = project
    patch = verified_with_recording(engine, card)
    rev = "c" * 40
    url = services.repository(files, "octo/ordinary", rev)
    assert load(engine, url, rev)["file_count"] == len(files)
    scope = {"tab": "github", "run_id": "ordinary", "rev": rev}
    result = execute(engine, "run", scope, mode="github", text="")
    blocked(engine, patch)
    assert not execute(engine, "link", scope, project_rev=rev, tx_rev=TX)["ok"]
    if read is None:
        assert result["code"] == "unsupported" and set(result["data"]) == {"message"}
        return
    assert result["ok"]
    data = result["data"]
    summary = data["summary"]
    assert summary["fields"] is None and summary["actual"] is None
    assert summary["read"] == read and summary["rules"] == rules
    if not read:
        assert summary["partial"] is True
        assert data["skipped"] == [{"file": "broken.py", "reason": "Parse error"}]
    if "app.js" in files:
        (fact,) = data["facts"]
        assert fact["rule"] == "LOG-DATA"
        patch = propose(engine, scope | {"id": fact["id"]})
        assert done(engine, "recheck", patch) == {
            "passed": True,
            "before": [1],
            "after": [0],
            "expected": [0],
        }
    else:
        assert not data["facts"]


@pytest.mark.parametrize("cancelled", [True, False], ids=["cancel", "supersede"])
def test_late_grok_answer_cannot_authorize_or_replace_current_run(project, services, cancelled):
    engine, card = project
    done(engine, "preview", card, text=QUESTION)
    started, release, cancel = Event(), Event(), Event()

    def delayed(request):
        started.set()
        assert release.wait(5)
        return response(call("report_finding", id=card["id"], reason="Late analysis"))

    services.answers = [delayed]
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            execute, engine, "analyze", card, text=QUESTION, consent=True, cancel=cancel
        )
        try:
            assert started.wait(5)
            if cancelled:
                cancel.set()
            else:
                current = select(engine, GIT | {"run_id": "new-run"})
                patch = propose(engine, current)
                assert done(engine, "recheck", patch) == FOUR
        finally:
            release.set()
        assert future.result()["code"] == "cancelled"
    if cancelled:
        assert execute(engine, "propose", card, provider="grok", consent=True)["code"] == "declined"
        patch = propose(engine, card)
        assert done(engine, "recheck", patch) == FOUR
    assert done(engine, "export", patch)["patch_bytes"]


@pytest.mark.parametrize(
    "unsafe",
    [
        'Check "/work/PRIVATE_CUSTOMER/repo" please',
        "Check ../work/PRIVATE_CUSTOMER",
        r'Check "C:\work\PRIVATE_CUSTOMER" please',
        "from PRIVATE_MODULE import client",
        "import PRIVATE_MODULE as client",
        "Check PRIVATE_VOICE_CREDENTIAL",
        "Check PRIVATE_ROOM_KEY",
        "Check PRIVATE_ROOM_CREDENTIAL",
    ],
)
def test_sensitive_draft_never_becomes_a_grok_request(project, services, monkeypatch, unsafe):
    monkeypatch.setenv("MAZED_API_KEY", "PRIVATE_VOICE_CREDENTIAL")
    monkeypatch.setenv("LIVEKIT_API_KEY", "PRIVATE_ROOM_KEY")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "PRIVATE_ROOM_CREDENTIAL")
    engine, card = project
    done(engine, "preview", card, text=QUESTION)
    result = execute(engine, "preview", card, text=unsafe)
    assert result["code"] == "needs_review" and unsafe not in str(result["data"])
    assert execute(engine, "analyze", card, text=unsafe, consent=True)["code"] == "declined"
    assert not services.posts


def test_newly_configured_credential_cannot_leave_via_old_preview(project, services, monkeypatch):
    engine, card = project
    text = "Check newly-configured-credential"
    done(engine, "preview", card, text=text)
    monkeypatch.setenv("LIVEKIT_API_SECRET", "newly-configured-credential")
    services.answers = [response(call("report_finding", id=card["id"], reason="Review."))]
    result = execute(engine, "analyze", card, text=text, consent=True)
    assert result["code"] == "needs_review"
    assert not services.posts


@pytest.mark.parametrize("provider", ["local", "grok", "declined"])
def test_replacing_linked_proposal_requires_explicit_relink_even_for_same_diff(
    project, services, provider
):
    engine, card = project
    first = verified_with_recording(engine, card)
    if provider != "local":
        safe = done(engine, "preview", card, text=QUESTION)["safe_payload"]
        assert safe["actual"] == SEVEN["before"]
        services.answers = [
            response(call("report_finding", id=card["id"], reason="Check the recipient.")),
            response({"type": "refusal"})
            if provider == "declined"
            else response(
                call("propose_action", id=card["id"], action="set_role_path", value="subject.role")
            ),
        ]
        done(engine, "analyze", card, text=QUESTION, consent=True)
        if provider == "declined":
            assert (
                execute(engine, "propose", card, provider="grok", consent=True)["code"]
                == "declined"
            )
            blocked(engine, first)
            provider = "local"
    second = propose(engine, card, provider)
    assert second["digest"] == first["digest"]
    blocked(engine, second)
    assert done(engine, "recheck", second) == FOUR
    assert "fuji" not in done(engine, "preview", card, text=QUESTION)["safe_payload"]
    done(engine, "link", GIT, **PAIR)
    assert done(engine, "recheck", second) == SEVEN


@pytest.mark.parametrize("stale", [{"run_id": "old"}, {"rev": "d" * 40}])
def test_stale_review_command_cannot_cancel_current_analysis(project, services, stale):
    engine, card = project
    done(engine, "preview", card, text=QUESTION)

    def during_analysis(request):
        result = execute(engine, "preview", card | stale, text="Obsolete")
        assert result["code"] == "needs_review"
        return response(call("report_finding", id=card["id"], reason="Current analysis"))

    services.answers = [
        during_analysis,
        response(
            call("propose_action", id=card["id"], action="set_role_path", value="subject.role")
        ),
    ]
    assert (
        done(engine, "analyze", card, text=QUESTION, consent=True)["reason"] == "Current analysis"
    )
    patch = propose(engine, card, "grok")
    assert done(engine, "recheck", patch) == FOUR
