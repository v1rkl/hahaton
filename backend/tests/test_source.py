import json

import pytest

from backend.github import Project


def review(files, rev="revision"):
    from backend.source import scan

    project = Project(rev, {p: text.encode() for p, text in files.items()}, False, [])
    return scan(project, lambda event: None, lambda: False)


@pytest.mark.parametrize(
    ("name", "code", "wanted"),
    [
        (
            "access.py",
            (
                'raise RuntimeError("never run")\r\nprint("🔒", email, phone)\r\n'
                "logger.debug(access_token)\nlogger.info(\n    session_id\n)"
            ),
            [(2, "email"), (2, "phone"), (3, "access_token"), (5, "session_id")],
        ),
        (
            "app.js",
            'console.log("😀", email, phone); console.debug(session_id);',
            [(1, "email"), (1, "phone"), (1, "session_id")],
        ),
        ("app.jsx", "const view = <b>{console.debug(access_token)}</b>;", [(1, "access_token")]),
        ("app.ts", "function trace(phone: string) {\n  console.log(phone);\n}", [(2, "phone")]),
        ("app.tsx", "const w: JSX.Element = <b>{console.log(email)}</b>;", [(1, "email")]),
    ],
)
def test_direct_arguments_have_real_lines_and_private_utf8_ranges(name, code, wanted):
    result = review({name: code})
    assert result.summary["rules"] == ["LOG-DATA"]
    assert result.summary["read"] == result.summary["eligible"] == 1
    assert result.summary["fields"] is None and result.summary["actual"] is None
    assert len(result.facts) == len(result.spans) == len(wanted)
    actual = []
    for fact in result.facts:
        assert fact["rule"] == "LOG-DATA" and fact["file"] == name and fact["message"]
        assert not {"start", "end", "span", "body", "source", "snippet"} & fact.keys()
        span = result.spans[fact["id"]]
        assert span.file == name
        actual.append((fact["line"], code.encode()[span.start : span.end].decode()))
    assert sorted(actual) == sorted(wanted)
    assert result.facts == review({name: code}).facts
    other = review({name: code}, rev="other")
    assert set(result.spans).isdisjoint(other.spans)


def test_no_comment_string_or_expression_is_treated_as_an_argument():
    files = {
        "other.py": """
# logger.debug(email)
example = "print(phone)"
print(obj.email, access_token.strip(), email + phone, f"{email}", *session_id)
other.info(phone)
logger.warning(email)
""",
        "app.ts": """
// console.debug(email)
const example = 'console.log(session_id)';
console.log(obj.phone, access_token.trim(), email + phone, email as string, ...phone);
a.console.log(email);
console.warn(phone);
""",
        "plain.js": "const count = 1;",
    }
    scan = review(files)
    assert not scan.facts and not scan.skipped
    assert scan.summary["read"] == 3 and not scan.summary["partial"]


@pytest.mark.parametrize("level", ["debug", "trace"])
def test_config_reports_only_top_level_options_and_real_value_locations(level):
    path = "service/config.production.json"
    code = (
        '{\n "internal": {"debug":true, "logLevel":"trace"}, "x":"🧭not-public",\n'
        ' "debug":true,\n "logLevel":\n "' + level + '"\n}'
    )
    scan = review({path: code})
    assert [(f["rule"], f["file"], f["line"]) for f in scan.facts] == [
        ("CONFIG", path, 3),
        ("CONFIG", path, 4),
    ]
    assert [code.encode()[s.start : s.end] for s in scan.spans.values()] == [
        b"true",
        json.dumps(level).encode(),
    ]
    assert "not-public" not in json.dumps(scan.facts)


def test_config_ignores_nested_options_non_booleans_and_other_files():
    scan = review(
        {
            "config.production.json": '{"debug":1, "logLevel":"info", "nested":{"debug":true}}',
            "config.dev.json": '{"debug":true}',
        }
    )
    assert not scan.facts and scan.summary["read"] == 1
    assert [s["file"] for s in scan.skipped] == ["config.dev.json"]


def test_parse_errors_reduce_coverage_without_leaking_code_or_discarding_clean_files():
    bad = {
        "bad.py": "def private_text(",
        "bad.jsx": "console.log(email); <private_text",
        "bad.ts": "const private_text: = console.log(phone);",
        "config.production.json": '{"debug":true, "private_text":',
    }
    scan = review({**bad, "ok.py": "print(2)"})
    assert scan.summary["eligible"] == 5 and scan.summary["read"] == 1
    assert scan.summary["partial"] is True
    assert not scan.facts and {s["file"] for s in scan.skipped} == set(bad)
    assert "private_text" not in json.dumps(scan.skipped)


def test_replay_needs_no_log_and_uses_the_second_literal_for_v2():
    code = (
        '# ROLE_FIELDS = {}\r\n"🧭"\r\nROLE_FIELDS = {\r\n'
        '  "v1": "new_role",\r\n  "v2": "new_role"\r\n}\r\n'
    )
    scan = review({"src/alerts.py": code})
    assert scan.summary["fields"] == {"v1": "new_role", "v2": "new_role"}
    assert scan.summary["actual"] == [1, 0, 0, 0]
    assert set(scan.summary["rules"]) == {"LOG-DATA", "ALERT-PATH"}
    assert not scan.summary["partial"] and not scan.skipped
    (fact,) = scan.facts
    assert (fact["rule"], fact["file"], fact["line"]) == ("ALERT-PATH", "src/alerts.py", 5)
    span = scan.spans[fact["id"]]
    body = code.encode()
    assert body[span.start : span.end] == b'"new_role"'
    fixed = body[: span.start] + b'"subject.role"' + body[span.end :]
    after = review({"src/alerts.py": fixed.decode()}, rev="fixed")
    assert after.summary["actual"] == [1, 1, 0, 0]
    assert not after.facts


def test_replay_follows_the_configured_path_but_expects_the_recipient():
    scan = review({"x.py": 'ROLE_FIELDS = {"v1":"actor.role","v2":"actor.role"}'})
    assert scan.summary["actual"] == [0, 0, 1, 1]
    assert {f["rule"] for f in scan.facts} == {"ALERT-PATH"}


_FIELDS = 'ROLE_FIELDS = {"v1":"new_role","v2":"new_role"}'


@pytest.mark.parametrize(
    "files",
    [
        {"a.py": _FIELDS, "b.py": _FIELDS},
        {"a.py": _FIELDS + "\n" + _FIELDS},
        {"a.py": _FIELDS + '\nROLE_FIELDS["v2"] = "subject.role"'},
        {"a.py": _FIELDS + "\nif flag:\n    ROLE_FIELDS = other"},
        {"a.py": _FIELDS + "\nROLE_FIELDS.update(extra)"},
        {"a.py": "def f():\n    " + _FIELDS},
        {"a.py": 'ROLE_FIELDS = {"v1":"new_role","v2":lookup()}'},
        {"a.py": 'ROLE_FIELDS = {"v1":"new_role","v2":2}'},
        {"a.py": 'ROLE_FIELDS = {"v1":"new_role","v2":"x","v2":"new_role"}'},
        {"a.py": 'ROLE_FIELDS = {"v1":"new_role","v2":"new_role","extra":"hidden"}'},
        {"a.py": 'ROLE_FIELDS = {"v1":"new_role",**other}'},
        {"a.py": 'ROLE_FIELDS = {"v1":"new_role","v2":"new_" + "role"}'},
        {"a.py": 'ROLE_FIELDS = {"v1":"new_role","v2":"not a path!"}'},
    ],
)
def test_no_patch_or_link_for_ambiguous_or_dynamic_role_fields(files):
    scan = review(files)
    assert scan.summary["fields"] is None and scan.summary["actual"] is None
    assert not scan.facts and not scan.spans


def test_optional_sample_uses_version_and_boolean_without_echoing_log_content():
    rows = [
        {"version": "v1", "new_role": "admin", "alerted": True},
        {"version": "v2", "subject": {"role": "admin"}, "alerted": False, "name": "not-public"},
        {"version": "v1", "new_role": "editor", "actor": {"role": "admin"}, "alerted": True},
        {"version": "v2", "subject": {"role": "editor"}, "alerted": False},
        {"version": "v2", "subject": {"role": "admin"}, "alerted": 0},
        {"version": "v3", "new_role": "admin", "alerted": False},
        {"version": "v1", "actor": {"role": "admin"}, "alerted": False},
        {"version": "v2", "subject": {"role": "admin"}, "alerted": "false"},
    ]
    body = "\n".join(map(json.dumps, rows)) + "\n{not-public"
    path = "service/audit.sample.jsonl"
    scan = review({path: body})
    assert [(f["rule"], f["line"]) for f in scan.facts] == [("LOG-SAMPLE", 2), ("LOG-SAMPLE", 3)]
    assert all(f["fixable"] is False for f in scan.facts)
    assert scan.summary["partial"] and scan.summary["read"] == 1
    assert scan.skipped[0]["file"] == path
    assert "not-public" not in json.dumps([scan.summary, scan.facts, scan.skipped])


def test_audit_line_budget_cannot_be_bypassed_by_invalid_rows_or_subdirectories():
    missed = '{"version":"v1","new_role":"admin","alerted":false}\n'
    scan = review(
        {"audit.sample.jsonl": "broken\n" + missed * 100, "more/audit.sample.jsonl": missed}
    )
    assert [f["line"] for f in scan.facts] == list(range(2, 101))
    assert scan.summary["partial"] and scan.skipped


def test_direct_arguments_include_named_and_parenthesized_identifiers():
    scan = review(
        {
            "message.py": "logger.info(msg=email)\nlogger.info(**access_token)",
            "nested.ts": "console.debug((phone)); console.debug((phone + email));",
        }
    )
    assert [(f["file"], f["line"]) for f in scan.facts] == [("message.py", 1), ("nested.ts", 1)]
    assert [s.end - s.start for s in scan.spans.values()] == [5, 5]


def test_python_parse_does_not_log_details_from_warning_messages(recwarn):
    scan = review({"test.py": r'print("\q", email)'})
    assert len(scan.facts) == 1
    assert not recwarn.list


@pytest.mark.parametrize(
    "extra",
    [
        "def replace():\n    global ROLE_FIELDS\n    ROLE_FIELDS = other",
        'def change():\n    ROLE_FIELDS["v2"] = request.path',
        "def change():\n    ROLE_FIELDS.update(mapping)",
    ],
)
def test_dynamic_changes_inside_functions_prevent_role_patch(extra):
    scan = review({"alerts.py": _FIELDS + "\n" + extra})
    assert scan.summary["fields"] is None and not scan.facts


def test_nested_local_binding_does_not_supply_a_second_module_schema():
    scan = review({"alerts.py": _FIELDS + "\ndef helper():\n    " + _FIELDS})
    assert scan.summary["actual"] == [1, 0, 0, 0]


def test_invalid_or_duplicate_json_values_never_create_evidence():
    scan = review(
        {
            "config.production.json": '{"debug":true,"other":NaN}',
            "extra/config.production.json": '{"debug":true,"debug":false}',
            "audit.sample.jsonl": '{"version":"v1","new_role":"admin","alerted":true,"alerted":false}',
        }
    )
    assert scan.summary["partial"] and scan.summary["read"] == 0
    assert len(scan.skipped) == 3 and not scan.facts


def test_equal_arguments_in_one_call_have_distinct_replaceable_ranges():
    code = 'print("🔎", phone, phone)'
    scan = review({"repeat.py": code})
    first, second = scan.facts
    assert first["id"] != second["id"]
    span = scan.spans[second["id"]]
    body = code.encode()
    fixed = body[: span.start] + b'"hidden"' + body[span.end :]
    assert fixed.decode() == 'print("🔎", phone, "hidden")'
    assert len(review({"repeat.py": fixed.decode()}).facts) == 1


def test_empty_optional_log_is_read_without_inventing_a_record():
    scan = review({"audit.sample.jsonl": "", "entry.py": _FIELDS})
    assert scan.summary["read"] == 2 and not scan.summary["partial"]
    assert not scan.skipped and scan.summary["actual"] == [1, 0, 0, 0]
    assert [f["rule"] for f in scan.facts] == ["ALERT-PATH"]


def test_duplicate_declaration_does_not_hide_unrelated_log_facts():
    scan = review({"a.py": _FIELDS, "b.py": _FIELDS + "\nprint(email)"})
    assert scan.summary["fields"] is None
    assert [(f["rule"], f["file"]) for f in scan.facts] == [("LOG-DATA", "b.py")]


def test_empty_project_still_honors_cancellation():
    from backend.source import ScanCancelled, scan

    with pytest.raises(ScanCancelled):
        scan(Project("old", {}, False, []), pytest.fail, lambda: True)
