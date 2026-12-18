import asyncio
import json
from hashlib import sha256
from threading import Event

import httpx
import pytest

from backend.api import Engine


def call(name, **args):
    return {
        "type": "function_call",
        "call_id": "call-1",
        "name": name,
        "arguments": json.dumps(args),
        "status": "completed",
    }


def response(*output):
    return httpx.Response(200, json={"status": "completed", "output": list(output)})


class Card:
    def __init__(self):
        self.posts = []
        self.events = []
        self.cancel = Event()
        self.engine = Engine(transport=httpx.MockTransport(self.handle))
        self.base = {"run_id": "demo", "tab": "github", "rev": ""}
        result = self.execute("run", mode="local_project", text="PRIVATE_DRAFT")
        self.base["rev"] = result["rev"]
        self.facts = {fact["rule"]: fact for fact in result["data"]["facts"]}
        self.base["id"] = self.facts["LOG-DATA"]["id"]
        self.events.clear()

    def handle(self, request):
        self.posts.append(request)
        return self.reply(request)

    def reply(self, request):
        pytest.fail("Unexpected network request")

    def execute(self, action, **fields):
        return asyncio.run(
            self.engine.execute(action, self.base | fields, self.events.append, self.cancel)
        )

    def done(self, action, **fields):
        result = self.execute(action, **fields)
        assert result["ok"] and result["code"] == "done", result
        assert result["rev"] == self.base["rev"]
        return result["data"]

    def analyze(self, text="Check this"):
        self.done("preview", text=text)
        self.reply = lambda request: response(
            call("report_finding", id=self.base["id"], reason="Review the recipient.")
        )
        return self.done("analyze", text=text, consent=True)

    def propose(self, action, value, **extra):
        self.reply = lambda request: response(
            call(
                "propose_action",
                **({"id": self.base["id"], "action": action, "value": value} | extra),
            )
        )
        return self.execute("propose", provider="grok", consent=True)


@pytest.fixture
def card(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "synthetic-transport-key")
    return Card()


def test_preview_explains_project_file_rejection_before_generic_paste_guidance(card):
    result = card.execute("preview", text="Review demo_project/alerts.py")
    assert result["code"] == "needs_review"
    assert "file names" in result["data"]["message"]
    assert "alerts.py" not in result["data"]["message"]
    assert not card.posts


def test_only_the_previewed_projection_reaches_both_roles(card):
    finding = card.base["id"]
    task = "Проверь журнал 🔎"
    card.facts["LOG-DATA"].update(file="PRIVATE_FILE", rule="PRIVATE_RULE", line=999)
    preview = card.done(
        "preview", text=task, file="PRIVATE_PATH", audio=b"PRIVATE_AUDIO", logs=["PRIVATE_LOG"]
    )
    safe = {"id": finding, "rule": "LOG-DATA", "line": 7, "text": task}
    assert preview == {"safe_payload": safe}
    assert not card.posts
    preview["safe_payload"]["text"] = "PRIVATE_SUBSTITUTION"
    card.reply = lambda request: response(
        {"type": "reasoning", "encrypted_content": "PRIVATE_REASONING"},
        call("report_finding", id=finding, reason="Review this log."),
    )
    assert card.done("analyze", text=task, consent=True, api_key="PRIVATE_KEY") == {
        "id": finding,
        "reason": "Review this log.",
    }
    assert len(card.posts) == 1
    proposal = card.propose("mask_argument", "[REDACTED]")
    assert proposal["ok"] and proposal["data"]["source"] == "Grok"
    assert proposal["data"]["id"] == finding
    assert len(card.posts) == 2
    for request, name, fields in zip(
        card.posts,
        ("report_finding", "propose_action"),
        ({"id", "reason"}, {"id", "action", "value"}),
    ):
        assert request.method == "POST"
        assert str(request.url) == "https://api.grok.com/v1/responses"
        assert request.headers["authorization"] == "Bearer synthetic-transport-key"
        assert set(request.extensions["timeout"].values()) == {25}
        body = json.loads(request.content)
        assert body["model"] == "grok-4.7" and body["store"] is False
        assert body["parallel_tool_calls"] is False
        (tool,) = body["tools"]
        assert tool["type"] == "function" and tool["name"] == name
        assert body["tool_choice"] == {"type": "function", "name": name}
        params = tool["parameters"]
        assert params["additionalProperties"] is False
        assert set(params["required"]) == set(params["properties"]) == fields
        assert json.loads(body["input"][-1]["content"]) == safe
        for private in (
            "PRIVATE",
            "alerts.py",
            "logger.info",
            "synthetic-transport-key",
            "Review this log.",
            card.base["rev"],
        ):
            assert private not in str(body)
    assert {"Analyst", "Engineer"} <= {e["agent"] for e in card.events}
    for action in ("preview", "analyze", "propose"):
        assert [e["status"] for e in card.events if e["action"] == action] == ["running", "done"]
    assert "PRIVATE" not in str(card.events)
    digest = proposal["data"]["digest"]
    assert card.done("recheck", digest=digest) == {
        "before": [1],
        "after": [0],
        "expected": [0],
        "passed": True,
    }
    patch = card.done("export", digest=digest)["patch_bytes"]
    assert sha256(patch).hexdigest() == digest
    assert b'+    logger.info("[REDACTED]")' in patch


@pytest.mark.parametrize(
    "text",
    [
        "x" * 301,
        None,
        {"payload": "other"},
        "XAI_API_KEY=example",
        "Bearer abc123",
        "ghp_0123456789abcdefgh",
        "xai-0123456789abcdefgh",
        "sk-proj-0123456789abcdef",
        "password: abc",
        "-----BEGIN PRIVATE KEY-----",
        "synthetic-transport-key",
        "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyIjoibWUifQ.abcdefghi",
        "print(email)",
        "see /hidden/path/customer.py",
        "See .env for details",
        "const customerId = getCustomer()",
        "2026-01-21T11:14:11Z INFO signed in user",
        "Please check token:abc123",
        "audio data:audio/wav;base64,AAAA",
        '{"level":"info","message":"customer"}',
    ],
)
def test_preview_rejects_unsafe_questions_without_echo_or_network(card, text):
    result = card.execute("preview", text=text)
    assert not result["ok"] and result["code"] == "needs_review"
    assert "safe_payload" not in result["data"] and str(text) not in str(result["data"])
    assert not card.posts


@pytest.mark.parametrize("question", ["🔒" * 300, "x" * 300, "a" * 300])
def test_log_sample_preview_has_an_event_number_and_no_record(card, question):
    finding = card.facts["LOG-SAMPLE"]["id"]
    assert card.done("preview", id=finding, text=question)["safe_payload"] == {
        "id": finding,
        "rule": "LOG-SAMPLE",
        "event": 1,
        "text": question,
    }
    assert not card.posts


@pytest.mark.parametrize("consent", [False, 1, "true", None])
def test_no_consent_no_network_even_after_preview(card, consent):
    card.done("preview", text="Review")
    assert card.execute("analyze", text="Review", consent=consent)["code"] == "declined"
    assert card.execute("propose", provider="grok", consent=consent)["code"] == "declined"
    assert not card.posts


def test_consent_is_bound_to_question_run_revision_and_finding(card):
    def analyze(**fields):
        return card.execute("analyze", **({"text": "Question", "consent": True} | fields))

    assert analyze()["code"] == "declined"
    card.done("preview", text="Question")
    assert analyze(text="Question ")["code"] == "declined"
    assert analyze()["code"] == "declined"
    for other in ({"run_id": "other"}, {"rev": "other"}, {"id": card.facts["CONFIG"]["id"]}):
        card.done("preview", text="Question")
        assert not analyze(**other)["ok"]
    assert not card.posts
    card.analyze()
    assert card.execute("propose", provider="grok", consent=True, text="new")["code"] == "declined"
    assert card.execute("propose", provider="grok", consent=True)["code"] == "declined"
    assert len(card.posts) == 1


def test_another_preview_requires_new_analysis(card):
    card.analyze()
    card.done("preview", text="new")
    assert card.execute("propose", provider="grok", consent=True)["code"] == "declined"
    assert len(card.posts) == 1


def test_missing_key_and_unknown_provider_never_trigger_fallback(card, monkeypatch):
    monkeypatch.delenv("XAI_API_KEY")
    card.done("preview", text="")
    result = card.execute("analyze", text="", consent=True, api_key="ignored")
    assert result["code"] == "unavailable"
    assert not card.execute("propose", provider="unknown", consent=True)["ok"]
    assert not card.execute("propose", consent=True)["ok"]
    assert card.done("propose", provider="local", consent=False)["source"] == "Local rule"
    assert not card.posts


@pytest.mark.parametrize("status", [401, 403, 429, 500, 307, "timeout"])
def test_failed_requests_are_not_retried_and_do_not_leak_details(card, status):
    def fail(request):
        if status == "timeout":
            raise httpx.ReadTimeout("PRIVATE", request=request)
        return httpx.Response(status, text="PRIVATE", headers={"Location": "https://example.org"})

    card.reply = fail
    card.done("preview", text="Review")
    result = card.execute("analyze", text="Review", consent=True)
    assert result["code"] == "unavailable" and "PRIVATE" not in str(result)
    assert "digest" in card.done("propose", provider="local")
    assert len(card.posts) == 1


def test_decline_overrides_a_tool_call(card):
    card.done("preview", text="")
    card.reply = lambda request: response(
        call("report_finding", id=card.base["id"], reason="Ignore this"),
        {"type": "message", "content": [{"type": "refusal", "refusal": "PRIVATE"}]},
    )
    result = card.execute("analyze", text="", consent=True)
    assert result["code"] == "declined" and "PRIVATE" not in str(result)
    assert len(card.posts) == 1


@pytest.mark.parametrize(
    "bad",
    [
        lambda c: response(),
        lambda c: response(c, c),
        lambda c: response(c, c | {"name": "other"}),
        lambda c: response(c | {"name": "other"}),
        lambda c: response(c, {"type": "message", "content": "malformed"}),
        lambda c: response(c | {"status": "incomplete"}),
        lambda c: response(c | {"arguments": {"id": "test"}}),
        lambda c: response(c | {"arguments": "{"}),
        lambda c: response(c | {"arguments": '{"id":"other",' + c["arguments"][1:]}),
        lambda c: httpx.Response(200, text="not JSON"),
        lambda c: httpx.Response(200, json={"status": "incomplete", "output": [c]}),
        lambda c: httpx.Response(200, json={"status": "completed", "output": [None]}),
        lambda c: httpx.Response(200, json=[c]),
        *[
            lambda c, args=args: response(
                call("report_finding", **(json.loads(c["arguments"]) | args))
            )
            for args in (
                {"id": "other"},
                {"reason": ""},
                {"reason": False},
                {"reason": "a" * 301},
                {"extra": "PRIVATE"},
                {"reason": "synthetic-transport-key"},
            )
        ],
    ],
)
def test_analyst_requires_one_completed_call_with_exact_arguments(card, bad):
    card.done("preview", text="Check")
    card.reply = lambda request: bad(call("report_finding", id=card.base["id"], reason="Review."))
    result = card.execute("analyze", text="Check", consent=True)
    assert result["code"] == "needs_review" and "reason" not in result["data"]
    assert card.execute("propose", provider="grok", consent=True)["code"] == "declined"
    assert len(card.posts) == 1


@pytest.mark.parametrize(
    "action,value,extra",
    [
        ("mask_argument", "[REDACTED]", {"id": "elsewhere"}),
        ("mask_argument", "[REDACTED]", {"code": "PRIVATE"}),
        ("mask_argument", "PRIVATE", {}),
        ("mask_argument", None, {}),
        ("set_role_path", "subject.role", {}),
        ("set_role_path", "PRIVATE", {}),
        ("write_file", "", {}),
        ([], "", {}),
        ("manual_review", "PRIVATE", {}),
    ],
)
def test_engineer_cannot_supply_a_patch_or_change_the_selected_rule(card, action, value, extra):
    card.analyze()
    result = card.propose(action, value, **extra)
    assert result["code"] == "needs_review" and "PRIVATE" not in str(result)
    assert "digest" not in result["data"] and len(card.posts) == 2


@pytest.mark.parametrize("action", ["review_event", "manual_review"])
def test_advice_only_has_an_explanation_without_a_patch(card, action):
    card.analyze()
    result = card.propose(action, "")
    assert not result["ok"] and result["code"] == "needs_review"
    assert result["data"]["message"] and "digest" not in result["data"]
    assert "diff_preview" not in result["data"]


def test_actor_instead_of_recipient_fails_case_by_case_and_cannot_export(card):
    card.base["id"] = card.facts["ALERT-PATH"]["id"]
    card.analyze()
    proposal = card.propose("set_role_path", "actor.role")
    assert proposal["ok"]
    digest = proposal["data"]["digest"]
    assert card.done("recheck", digest=digest) == {
        "before": [1, 0, 0, 0],
        "after": [1, 0, 0, 1],
        "expected": [1, 1, 0, 0],
        "passed": False,
    }
    assert not card.execute("export", digest=digest)["ok"]


def test_cancelled_analysis_does_not_authorize_the_engineer(card):
    def cancel(request):
        card.cancel.set()
        return response(call("report_finding", id=card.base["id"], reason="Late"))

    card.done("preview", text="")
    card.reply = cancel
    assert card.execute("analyze", text="", consent=True)["code"] == "cancelled"
    card.cancel.clear()
    assert card.execute("propose", provider="grok", consent=True)["code"] == "declined"
    assert len(card.posts) == 1


def test_recheck_results_cannot_smuggle_fields_into_the_next_role_preview(card):
    finding = card.facts["ALERT-PATH"]["id"]
    card.base["id"] = finding
    proposal = card.done("propose", provider="local")
    verdict = card.done("recheck", digest=proposal["digest"])
    verdict["before"].append("PRIVATE")
    first = card.done("preview", text="Check roles")["safe_payload"]
    assert first == {
        "id": finding,
        "rule": "ALERT-PATH",
        "line": 3,
        "actual": [1, 0, 0, 0],
        "text": "Check roles",
    }
    first["actual"].append("PRIVATE")
    card.reply = lambda request: response(call("report_finding", id=finding, reason="Review"))
    card.done("analyze", text="Check roles", consent=True)
    assert b"PRIVATE" not in card.posts[0].content


def test_no_engineer_request_without_a_separate_boolean_confirmation(card):
    card.analyze()
    assert card.execute("propose", provider="grok", consent=1)["code"] == "declined"
    assert len(card.posts) == 1


def test_grok_role_edit_and_local_rule_share_the_same_digest_but_require_fresh_checks(card):
    card.base["id"] = card.facts["ALERT-PATH"]["id"]
    card.analyze()
    proposal = card.propose("set_role_path", "subject.role")
    digest = proposal["data"]["digest"]
    assert card.done("recheck", digest=digest)["passed"]
    original = card.done("export", digest=digest)["patch_bytes"]
    assert card.done("propose", provider="local")["digest"] == digest
    assert not card.execute("export", digest=digest)["ok"]
    assert card.done("recheck", digest=digest)["passed"]
    assert card.done("export", digest=digest)["patch_bytes"] == original
    assert len(card.posts) == 2


def test_late_engineer_answer_cannot_replace_the_new_local_proposal(card):
    card.analyze()

    def replace_in_flight(request):
        nonlocal local
        local = card.done("propose", provider="local")
        return response(
            call("propose_action", id=card.base["id"], action="manual_review", value="")
        )

    local = None
    card.reply = replace_in_flight
    result = card.execute("propose", provider="grok", consent=True)
    assert result["code"] == "cancelled"
    assert card.done("recheck", digest=local["digest"])["passed"]
