import asyncio
import hashlib

import pytest

from backend.tests.test_github import GitHub, archive, run_project


class Review:
    """Load a synthetic GitHub ZIP through the same Engine as the dashboard."""

    def __init__(self, path, body):
        self.hub = GitHub()
        self.hub.zip = archive([("project/" + path, body)])
        assert self.hub.load()["ok"]
        result = run_project(self.hub)
        self.facts = result["data"]["facts"]
        self.payload = {
            "tab": "github",
            "rev": result["rev"],
            "run_id": "new-run",
            "id": self.facts[0]["id"],
        }

    def execute(self, action, **kwargs):
        return asyncio.run(
            self.hub.engine.execute(
                action, self.payload | kwargs, self.hub.events.append, self.hub.cancel
            )
        )

    def done(self, action, **kwargs):
        result = self.execute(action, **kwargs)
        assert result["ok"] and result["code"] == "done", result
        return result["data"]

    def propose(self):
        data = self.done("propose", provider="local", consent=False, value="UNTRUSTED")
        assert set(data) == {"id", "digest", "diff_preview", "source"}
        assert data["id"] == self.payload["id"]
        self.payload["digest"] = data["digest"]
        return data


@pytest.mark.parametrize(
    "filename,sink",
    [("src/service.py", "print"), ("src/app.ts", "console.log"), ("src/trace.js", "console.debug")],
)
def test_unified_diff_uses_byte_offsets_and_preserves_surrounding_signals(filename, sink):
    first = f'title = "🧭 PRIVATE"; {sink}(email); {sink}(phone)'
    changed = f'title = "🧭 PRIVATE"; {sink}("[REDACTED]"); {sink}(phone)'
    original = (first + "\r\n" + sink + "(session_id)").encode()
    review = Review(filename, original)
    proposal = review.propose()
    preview = proposal["diff_preview"]
    assert "[REDACTED]" in preview and "+" in preview and "-" in preview
    for private in (filename, "PRIVATE", "email", "phone", "session_id", sink, "UNTRUSTED"):
        assert private not in preview
    assert not review.execute("export")["ok"]
    assert review.done("recheck") == {"passed": True, "before": [1], "after": [0], "expected": [0]}
    result = review.done("export")
    assert set(result) == {"patch_bytes"}
    expected = (
        f"--- a/{filename}\n+++ b/{filename}\n@@ -1,2 +1,2 @@\n"
        f"-{first}\r\n+{changed}\r\n {sink}(session_id)\n\\ No newline at end of file\n"
    ).encode()
    assert result["patch_bytes"] == expected
    assert proposal["digest"] == hashlib.sha256(expected).hexdigest()
    assert review.hub.engine._projects["github"].files[filename] == original
    assert run_project(review.hub)["data"]["facts"] == review.facts


def test_only_the_second_of_two_identical_arguments_on_a_line_is_changed():
    review = Review("repeat.py", "print(email); print(email)  # print(email)")
    review.payload["id"] = review.facts[1]["id"]
    review.propose()
    assert review.done("recheck")["passed"]
    assert review.done("export")["patch_bytes"].endswith(
        b"-print(email); print(email)  # print(email)\n\\ No newline at end of file\n"
        b'+print(email); print("[REDACTED]")  # print(email)\n\\ No newline at end of file\n'
    )


def test_local_role_edit_changes_v2_only_and_ignores_submitted_events():
    before = 'label="🔑"; ROLE_FIELDS = {"v2":"new_role","v1":"new_role"}\n'
    review = Review("alerts.py", before)
    review.propose()
    assert review.done("recheck", extra=[{"expected": 0}]) == {
        "passed": True,
        "before": [1, 0, 0, 0],
        "after": [1, 1, 0, 0],
        "expected": [1, 1, 0, 0],
    }
    patch = review.done("export")["patch_bytes"]
    assert patch.endswith(
        '+label="🔑"; ROLE_FIELDS = {"v2":"subject.role","v1":"new_role"}\n'.encode()
    )


@pytest.mark.parametrize(
    "path,body",
    [
        ("log.py", 'print("🔒", email)'),
        ("log.py", 'print(email, end="")'),
        ("log.js", "console.log(email, other)"),
        ("log.ts", "console.debug(phone, ...rest)"),
        ("alerts.py", 'ROLE_FIELDS = {"v1":"actor.role","v2":"subject.role"}'),
        ("config.production.json", '{"debug":true}'),
        ("audit.sample.jsonl", '{"version":"v1","new_role":"admin","alerted":false}'),
    ],
)
def test_manual_findings_show_advice_without_a_fake_diff(path, body):
    review = Review(path, body)
    assert review.facts[0]["fixable"] is False
    assert review.facts[0]["recommendation"]
    result = review.execute("propose", provider="local")
    assert not result["ok"] and result["code"] == "needs_review"
    assert result["data"]["message"] and "digest" not in result["data"]


def test_comment_does_not_count_as_a_second_argument():
    review = Review("log.ts", "console.log(/* keep */ (email));")
    review.propose()
    assert review.done("recheck")["passed"]
    assert b'+console.log(/* keep */ ("[REDACTED]"));' in review.done("export")["patch_bytes"]


def test_incorrect_v1_prevents_export_even_if_v2_is_fixed():
    review = Review("alerts.py", 'ROLE_FIELDS = {"v1":"actor.role","v2":"new_role"}')
    review.payload["id"] = review.facts[1]["id"]
    review.propose()
    assert review.done("recheck") == {
        "passed": False,
        "before": [0, 0, 1, 0],
        "after": [0, 1, 1, 0],
        "expected": [1, 1, 0, 0],
    }
    assert not review.execute("export")["ok"]


def test_export_requires_the_exact_verified_tuple_and_latest_run():
    review = Review("log.py", "print(email)\nprint(phone)\n")
    review.propose()
    wrong = [
        {"rev": "other"},
        {"run_id": "old"},
        {"digest": "0" * 64},
        {"id": review.facts[1]["id"]},
        {"id": []},
        {"digest": {}},
    ]
    for fields in wrong:
        assert not review.execute("recheck", **fields)["ok"]
    assert not review.execute("export", passed=True)["ok"]
    assert review.done("recheck")["passed"]
    for fields in wrong:
        result = review.execute("export", **fields)
        assert not result["ok"] and "patch_bytes" not in result["data"]
    assert review.done("export")["patch_bytes"]
    review.propose()
    assert not review.execute("export")["ok"]
    assert review.done("recheck")["passed"]
    assert review.hub.load()["ok"]
    assert not review.execute("export")["ok"]


def test_switch_to_new_revision_revokes_patch_and_consent_even_with_old_payload():
    review = Review("log.py", "print(email)\n")
    review.done("preview", text="Review")
    review.propose()
    assert review.done("recheck")["passed"]
    new = run_project(review.hub, "", mode="local_project")
    assert new["rev"] != review.payload["rev"]
    assert not review.execute("export", rev=new["rev"])["ok"]
    assert not review.execute("export")["ok"]
    assert not review.execute("analyze", text="Review", consent=True)["ok"]


def test_cancellation_during_recheck_cannot_unlock_export():
    review = Review("log.py", "print(email)\n")
    review.propose()
    assert review.done("recheck")["passed"]
    hub = review.hub

    def stop(event):
        hub.cancel.set()

    result = asyncio.run(hub.engine.execute("recheck", review.payload, stop, hub.cancel))
    assert result["code"] == "cancelled"
    hub.cancel.clear()
    assert not review.execute("export")["ok"]


def test_extra_events_have_independent_expected_results_for_each_position():
    from backend import source, verify
    from backend.github import Project

    project = Project(
        "rev", {"alerts.py": b'ROLE_FIELDS={"v1":"new_role","v2":"new_role"}'}, False, []
    )
    scan = source.scan(project, lambda event: None, lambda: False)
    (fact,) = scan.facts
    patch = verify.propose(project, fact, scan.spans[fact["id"]], "set_role_path", "subject.role")
    events = (
        ({"version": "v2", "subject": {"role": "editor"}}, 0),
        ({"version": "v2", "subject": {"role": "admin"}}, 1),
        ({"version": "v2", "subject": {"role": "editor"}}, 0),
    )
    verdict = verify.recheck(project, scan, patch, lambda: False, extra=events)
    assert verdict == {
        "passed": True,
        "before": [1, 0, 0, 0, 0, 0, 0],
        "after": [1, 1, 0, 0, 0, 1, 0],
        "expected": [1, 1, 0, 0, 0, 1, 0],
    }
    mismatched = ((events[0][0], 1), (events[1][0], 0), events[2])
    assert not verify.recheck(project, scan, patch, lambda: False, extra=mismatched)["passed"]


@pytest.mark.parametrize(
    "bad_edit",
    [
        b'print("[REDACTED]")\nprint(phone)\nprint(session_id)\n',
        b'print("[REDACTED]")\nprint(\n',
        b'print("[REDACTED]")\nprint(1)\n',
    ],
)
def test_recheck_rejects_new_signals_parse_errors_and_disappearing_neighbors(bad_edit):
    from dataclasses import replace

    from backend import source, verify
    from backend.github import Project

    project = Project("rev", {"log.py": b"print(email)\nprint(phone)\n"}, False, [])
    scan = source.scan(project, lambda event: None, lambda: False)
    fact = scan.facts[0]
    patch = verify.propose(project, fact, scan.spans[fact["id"]], "mask_argument", "[REDACTED]")
    verdict = verify.recheck(project, scan, replace(patch, edited=bad_edit), lambda: False)
    assert not verdict["passed"]


def test_repeated_lines_keep_one_hunk_at_the_selected_byte_range():
    review = Review("repeat.py", "print(email)\n" * 500)
    review.payload["id"] = review.facts[250]["id"]
    review.propose()
    assert review.done("recheck")["passed"]
    assert review.done("export")["patch_bytes"] == (
        b"--- a/repeat.py\n+++ b/repeat.py\n@@ -248,7 +248,7 @@\n"
        + b" print(email)\n" * 3
        + b'-print(email)\n+print("[REDACTED]")\n'
        + b" print(email)\n" * 3
    )


def test_multiline_v2_literal_keeps_the_correct_old_and_new_hunk_sizes():
    review = Review("roles.py", 'ROLE_FIELDS = {"v1":"new_role","v2":"new_"\n "role"}\n')
    review.propose()
    assert review.done("recheck")["passed"]
    assert review.done("export")["patch_bytes"] == (
        b"--- a/roles.py\n+++ b/roles.py\n@@ -1,2 +1 @@\n"
        b'-ROLE_FIELDS = {"v1":"new_role","v2":"new_"\n- "role"}\n'
        b'+ROLE_FIELDS = {"v1":"new_role","v2":"subject.role"}\n'
    )


def test_preview_blocks_file_names_even_from_other_languages_in_the_question():
    hub = GitHub()
    hub.zip = archive([("p/log.py", "print(email)"), ("p/src/customer.rs", "fn audit() {}")])
    assert hub.load()["ok"]
    report = run_project(hub)
    payload = {
        "tab": "github",
        "rev": report["rev"],
        "run_id": "new-run",
        "id": report["data"]["facts"][0]["id"],
        "text": "Check customer.rs too",
    }
    result = asyncio.run(hub.engine.execute("preview", payload, hub.events.append, hub.cancel))
    assert result["code"] == "needs_review"
    assert "customer.rs" not in str(result["data"])
