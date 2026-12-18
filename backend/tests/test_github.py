import asyncio
import io
import json
import struct
import zlib
from threading import Event
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import httpx
import pytest

from backend.api import Engine

URL = "https://github.com/octo/demo"
API = "https://api.github.com/repos/octo/demo"
SHA = "abc12345" * 5
BRANCH = f"{API}/branches/release%2Fstable"
ZIPBALL = f"{API}/zipball/{SHA}"
DOWNLOAD = f"https://codeload.github.com/octo/demo/legacy.zip/{SHA}"
META = {"full_name": "octo/demo", "private": False, "default_branch": "release/stable"}
HEAD = {"name": "release/stable", "commit": {"sha": SHA}}


def archive(entries):
    buf = io.BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        for name, body in entries:
            z.writestr(name, body)
    return buf.getvalue()


class GitHub:
    """Only these four public GETs should reach the transport."""

    def __init__(self):
        self.requests = []
        self.events = []
        self.cancel = Event()
        self.zip = archive([("project/", b""), ("project/src/app.py", b"secret source")])
        self.responses = {
            API: lambda: httpx.Response(200, json=META),
            BRANCH: lambda: httpx.Response(200, json=HEAD),
            ZIPBALL: lambda: httpx.Response(302, headers={"Location": DOWNLOAD}),
            DOWNLOAD: lambda: httpx.Response(200, content=self.zip),
        }
        self.engine = Engine(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        assert request.method == "GET"
        assert "authorization" not in request.headers
        self.requests.append(str(request.url))
        return self.responses[str(request.url)]()

    def load(self, **fields):
        payload = {"run_id": "r", "tab": "github", "rev": "", "url": URL, "authorized": True}
        payload.update(fields)
        return asyncio.run(self.engine.execute("load", payload, self.events.append, self.cancel))


@pytest.fixture
def hub():
    return GitHub()


def test_fetches_default_branch_then_exact_sha_and_keeps_bytes_in_python(hub):
    result = hub.load()
    assert hub.requests == [API, BRANCH, ZIPBALL, DOWNLOAD]
    assert result == {
        "ok": True,
        "code": "done",
        "rev": SHA,
        "data": {"file_count": 1, "partial": False, "skipped": []},
    }
    project = hub.engine._projects["github"]
    assert project.rev == SHA
    assert project.files == {"src/app.py": b"secret source"}
    assert "secret source" not in json.dumps(hub.events)
    assert [e["action"] for e in hub.events][:4] == [
        "repository",
        "branch",
        "zipball",
        "download",
    ]
    assert any(e["action"] == "read" and e["target"] == "src/app.py" for e in hub.events)
    for event in hub.events:
        assert set(event) == {"agent", "action", "target", "status", "done", "total"}
        assert event["agent"] == "Source"
        assert 0 <= event["done"] <= event["total"]


@pytest.mark.parametrize("authorized", [False, 1, "true", None])
def test_requires_boolean_consent_before_any_io(hub, authorized):
    assert hub.load(authorized=authorized)["code"] == "declined"
    assert hub.requests == hub.events == []


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/octo/demo",
        "https://github.com.evil/octo/demo",
        "https://user@github.com/octo/demo",
        "https://github.com:443/octo/demo",
        "https://github.com/octo/..",
        "https://github.com/-octo/demo",
        "https://github.com/octo%2Fme/demo",
        URL + ".git",
        URL + "/",
        URL + "/tree/main",
        URL + "?token=x",
        URL + "#x",
        URL + "\n",
        None,
    ],
)
def test_rejects_noncanonical_url_without_io(hub, url):
    assert hub.load(url=url)["code"] == "needs_review"
    assert hub.requests == hub.events == []


def test_requested_branch_is_pinned_instead_of_default(hub):
    hub.responses[API] = lambda: httpx.Response(200, json={**META, "default_branch": "main"})
    hub.responses[API + "/branches/main"] = lambda: httpx.Response(404)
    result = hub.load(branch="release/stable")
    assert result["ok"] and result["rev"] == SHA
    assert hub.requests == [API, BRANCH, ZIPBALL, DOWNLOAD]


@pytest.mark.parametrize("branch", ["", "../main", "a//b", "x?token=1", "x%2Fy", "main.lock", 5])
def test_bad_branch_never_falls_back_to_default(hub, branch):
    assert hub.load(branch=branch)["code"] == "needs_review"
    assert hub.requests == []


def test_cannot_load_github_into_web3(hub):
    assert hub.load(tab="web3", rev="tx")["code"] == "needs_review"
    assert hub.requests == []


@pytest.mark.parametrize(
    ("endpoint", "data"),
    [
        (API, {**META, "private": True}),
        (API, {**META, "full_name": "other/demo"}),
        (API, {**META, "default_branch": ".."}),
        (BRANCH, {"name": "release/stable", "commit": {"sha": "main"}}),
        (BRANCH, {**HEAD, "name": "wrong"}),
    ],
)
def test_rejects_untrusted_repository_or_ref(hub, endpoint, data):
    hub.responses[endpoint] = lambda: httpx.Response(200, json=data)
    assert hub.load()["ok"] is False
    assert hub.requests[-1] == endpoint


@pytest.mark.parametrize(
    "location",
    [
        DOWNLOAD.replace("codeload.github.com", "codeload.github.com.evil"),
        DOWNLOAD.replace("github.com", "github.com@evil.example"),
        DOWNLOAD.replace("https:", "http:"),
        DOWNLOAD.replace("/octo/", "/other/"),
        DOWNLOAD.replace(SHA, "f" * 40),
        DOWNLOAD + "?token=bad",
        DOWNLOAD + "/../HEAD",
    ],
)
def test_redirect_must_pin_host_project_and_commit(hub, location):
    hub.responses[ZIPBALL] = lambda: httpx.Response(302, headers={"location": location})
    assert hub.load()["ok"] is False
    assert hub.requests == [API, BRANCH, ZIPBALL]


@pytest.mark.parametrize("endpoint", [API, BRANCH, DOWNLOAD])
def test_no_other_redirects(hub, endpoint):
    hub.responses[endpoint] = lambda: httpx.Response(302, headers={"Location": DOWNLOAD})
    assert hub.load()["ok"] is False
    assert hub.requests[-1] == endpoint


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (404, "needs_review"),
        (403, "unavailable"),
        (429, "unavailable"),
        (500, "error"),
    ],
)
def test_rest_errors_preserve_rev_without_exposing_response(hub, status, code):
    hub.responses[API] = lambda: httpx.Response(status, content=b"server-private")
    result = hub.load(rev="old")
    assert result["ok"] is False and result["code"] == code
    assert result["rev"] == "old"
    assert "server-private" not in str(result)
    assert hub.requests == [API]


def test_empty_source_set_stays_empty(hub):
    hub.zip = archive([("project/README.md", b"Hello")])
    result = hub.load()
    assert result["ok"] and result["rev"] == SHA
    assert result["data"]["file_count"] == 0
    assert not hub.engine._projects["github"].files
    assert not any(e["action"] == "read" for e in hub.events)


def test_cancellation_between_requests_stops_the_load(hub):
    def branch():
        hub.cancel.set()
        return httpx.Response(200, json=HEAD)

    hub.responses[BRANCH] = branch
    assert hub.load()["code"] == "cancelled"
    assert hub.requests == [API, BRANCH]
    assert not hub.engine._projects


def test_content_length_limit_prevents_reading_body(hub):
    class UnexpectedBody(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("oversized response was read")

    hub.responses[DOWNLOAD] = lambda: httpx.Response(
        200, headers={"Content-Length": str(15 * 1024**2 + 1)}, stream=UnexpectedBody()
    )
    assert hub.load()["code"] == "needs_review"


def test_stream_limit_without_content_length(hub):
    def chunks():
        for _ in range(15):
            yield bytes(1024**2)
        yield bytes(64 * 1024)
        pytest.fail("continued past the download budget")

    hub.responses[DOWNLOAD] = lambda: httpx.Response(200, content=chunks())
    assert hub.load()["code"] == "needs_review"


@pytest.mark.parametrize(
    "name",
    [
        "project/../evil.py",
        "/root/path.py",
        "project//app.py",
        "project/./app.py",
        "project/..\\escape.py",
        "C:/file.py",
        "project/node_modules/../../skip.txt",
    ],
)
def test_bad_entry_rejects_entire_archive_even_if_filtered(hub, name):
    hub.zip = archive([("project/app.py", b"safe"), (name, b"bad")])
    assert hub.load()["code"] == "needs_review"
    assert not hub.engine._projects
    assert not any(e["action"] == "read" for e in hub.events)


def test_duplicate_entry_rejected(hub):
    with pytest.warns(UserWarning, match="Duplicate name"):
        hub.zip = archive([("p/a.py", b"first"), ("p/a.py", b"second")])
    assert hub.load()["code"] == "needs_review"


def test_symlink_rejected(hub):
    link = ZipInfo("p/ignore.txt")
    link.create_system = 3
    link.external_attr = 0o120777 << 16
    hub.zip = archive([(link, b"/etc/passwd")])
    assert hub.load()["code"] == "needs_review"


def test_encrypted_entry_rejected(hub):
    data = bytearray(archive([("p/readme.txt", b"hidden")]))
    data[6] |= 1
    data[data.index(b"PK\x01\x02") + 8] |= 1
    hub.zip = bytes(data)
    assert hub.load()["code"] == "needs_review"


def test_entry_limit_includes_directories(hub):
    hub.zip = archive((f"p/dir{i}/", b"") for i in range(2001))
    assert hub.load()["code"] == "needs_review"


def test_declared_budget_includes_ignored_files(hub):
    hub.zip = archive([("p/vendor/large.bin", bytes(40 * 1024**2)), ("p/a.js", b"x")])
    assert hub.load()["code"] == "needs_review"


def test_filters_dependencies_secrets_builds_and_non_text(hub):
    paths = [
        "node_modules/mod/a.js",
        "lib/vendor/code.py",
        ".venv/script.py",
        "dist/app.js",
        "build/app.py",
        "sub/.env.js",
        ".env",
        ".ssh/key.py",
        "private.key",
        "keys.js",
        "id_rsa.py",
        "secrets.ts",
        "app.min.js",
        "README.md",
        ".envrc.js",
        "lib/site-packages/pkg/app.py",
        ".tox/python/test.py",
        ".pnpm/hash/index.js",
    ]
    hub.zip = archive(
        [(f"p/{name}", b"hidden") for name in paths]
        + [
            ("p/binary.ts", b"foo\0bar"),
            ("p/bad.py", b"\xff"),
            ("p/ok.sol", b"contract OK {}"),
        ]
    )
    result = hub.load()
    assert result["ok"] and result["data"]["file_count"] == 1
    assert hub.engine._projects["github"].files == {"ok.sol": b"contract OK {}"}
    skips = result["data"]["skipped"]
    assert len(skips) == len(paths) + 2
    assert {s["file"] for s in skips} == set(paths) | {"binary.ts", "bad.py"}
    assert all(s["reason"] for s in skips)
    assert "hidden" not in json.dumps(result)
    assert all(name not in str(hub.events) for name in paths)


@pytest.mark.parametrize(
    ("count", "size", "expected"),
    [
        (201, 1, 200),
        (21, 256 * 1024, 20),
        (1, 256 * 1024 + 1, 0),
    ],
)
def test_source_limits_report_partial_coverage(hub, count, size, expected):
    hub.zip = archive((f"p/{i}.js", b"x" * size) for i in range(count))
    result = hub.load()
    assert result["ok"] and result["data"]["partial"] is True
    assert result["data"]["file_count"] == expected
    assert len(hub.engine._projects["github"].files) == expected
    assert len(result["data"]["skipped"]) == count - expected


def test_cancellation_during_read_keeps_previous_revision(hub):
    assert hub.load()["ok"]
    hub.zip = archive([("p/other.py", b"uncommitted")])

    def stop(event):
        if event["action"] == "read":
            hub.cancel.set()

    payload = {"run_id": "r2", "tab": "github", "rev": SHA, "url": URL, "authorized": True}
    result = asyncio.run(hub.engine.execute("load", payload, stop, hub.cancel))
    assert result["code"] == "cancelled" and result["rev"] == SHA
    assert hub.engine._projects["github"].files == {"src/app.py": b"secret source"}


def test_malformed_archive_does_not_replace_project(hub):
    assert hub.load()["ok"]
    hub.zip = b"invalid"
    result = hub.load(rev=SHA)
    assert result["code"] == "needs_review" and result["rev"] == SHA
    assert hub.engine._projects["github"].files == {"src/app.py": b"secret source"}


def test_unborn_default_branch_has_no_invented_revision(hub):
    hub.responses[API] = lambda: httpx.Response(200, json={**META, "size": 0})
    hub.responses[BRANCH] = lambda: httpx.Response(404)
    hub.responses[f"{API}/branches?per_page=1"] = lambda: httpx.Response(200, json=[])
    result = hub.load()
    # The dashboard cannot accept a successful load without a revision.
    assert result["ok"] is False and result["code"] == "needs_review"
    assert result["rev"] == "" and "0" in result["data"]["message"]
    assert not hub.engine._projects
    assert ZIPBALL not in hub.requests


def test_no_false_empty_result_on_missing_branch(hub):
    hub.responses[API] = lambda: httpx.Response(200, json={**META, "size": 0})
    hub.responses[BRANCH] = lambda: httpx.Response(404)
    hub.responses[f"{API}/branches?per_page=1"] = lambda: httpx.Response(200, json=[HEAD])
    assert hub.load()["code"] == "needs_review"


def test_cancellation_between_short_chunks(hub):
    def chunks():
        yield b"first"
        hub.cancel.set()
        yield b"second"
        pytest.fail("stream consumed after cancellation")

    hub.responses[DOWNLOAD] = lambda: httpx.Response(200, content=chunks())
    assert hub.load()["code"] == "cancelled"


def test_late_load_cannot_overwrite_a_newer_operation(hub):
    async def concurrent_loads():
        loop = asyncio.get_running_loop()
        downloading = asyncio.Event()
        release = Event()

        def slow_download():
            loop.call_soon_threadsafe(downloading.set)
            release.wait()
            return httpx.Response(200, content=hub.zip)

        hub.responses[DOWNLOAD] = slow_download
        payload = {"run_id": "r", "tab": "github", "rev": "", "url": URL, "authorized": True}
        old = asyncio.create_task(hub.engine.execute("load", payload, hub.events.append, Event()))
        old.add_done_callback(lambda task: downloading.set())
        try:
            await downloading.wait()
            assert not old.done(), "load ended before requesting the archive"
            hub.responses[DOWNLOAD] = lambda: httpx.Response(
                200, content=archive([("p/new.py", b"new")])
            )
            result = await hub.engine.execute("load", payload, hub.events.append, Event())
            assert result["ok"]
        finally:
            release.set()
        assert (await old)["code"] == "cancelled"

    asyncio.run(concurrent_loads())
    assert hub.engine._projects["github"].files == {"new.py": b"new"}


def test_zip_unicode_path_override_cannot_hide_traversal(hub):
    info = ZipInfo("p/ordinary.py")
    extra = struct.pack("<BI", 1, zlib.crc32(b"p/ordinary.py")) + b"p/../outside.py"
    info.extra = struct.pack("<HH", 0x7075, len(extra)) + extra
    hub.zip = archive([(info, b"example")])
    assert hub.load()["code"] == "needs_review"
    assert not hub.engine._projects


def test_inconsistent_local_encryption_flag_is_rejected(hub):
    data = bytearray(hub.zip)
    data[data.index(b"PK\x03\x04", 4) + 6] |= 1
    hub.zip = bytes(data)
    assert hub.load()["code"] == "needs_review"


def test_does_not_read_private_key_disguised_as_source(hub):
    hub.zip = archive([("p/config.py", b"-----BEGIN OPENSSH PRIVATE KEY-----\n")])
    assert hub.load()["data"]["file_count"] == 0


def test_project_name_is_not_a_source_directory_filter(hub):
    hub.zip = archive(
        [("octo-secret-tools-abc1234/", b""), ("octo-secret-tools-abc1234/module.py", b"content")]
    )
    assert hub.load()["data"]["file_count"] == 1


def test_timeout_does_not_expose_exception_details(hub):
    def timeout():
        raise httpx.ReadTimeout("internal details")

    hub.responses[BRANCH] = timeout
    result = hub.load()
    assert result["code"] == "error"
    assert "internal details" not in str(result)


def test_archive_rejected_if_multiple_root_directories(hub):
    hub.zip = archive([("a/src/test.py", b"ok"), ("b/other.py", b"unexpected")])
    assert hub.load()["code"] == "needs_review"


def run_project(hub, rev=SHA, *, emit=None, mode="github", tab="github"):
    payload = {"run_id": "new-run", "tab": tab, "rev": rev, "mode": mode, "text": ""}
    return asyncio.run(hub.engine.execute("run", payload, emit or hub.events.append, hub.cancel))


def test_load_keeps_only_the_two_review_inputs_among_json_files(hub):
    hub.zip = archive(
        [
            ("p/app/config.production.json", b'{"debug":true}'),
            ("p/logs/audit.sample.jsonl", b'{"alerted":false}'),
            ("p/config.development.json", b"private"),
            ("p/logs/audit.jsonl", b"private"),
            ("p/vendor/config.production.json", b"private"),
            ("p/secrets/audit.sample.jsonl", b"private"),
        ]
    )
    assert hub.load()["data"]["file_count"] == 2
    assert set(hub.engine._projects["github"].files) == {
        "app/config.production.json",
        "logs/audit.sample.jsonl",
    }


def test_run_uses_the_loaded_revision_and_preserves_coverage(hub):
    hub.zip = archive(
        [
            ("p/src/app.py", 'print("🔐", email)\n'),
            ("p/src/ok.ts", b"const count: number = 1;"),
            ("p/lib/config.production.json", b'{"debug":true,"other":"not-public"}'),
            ("p/large.ts", bytes(256 * 1024 + 1)),
            ("p/README.md", b"ignored"),
        ]
    )
    loaded = hub.load()
    assert loaded["ok"]
    hub.events.clear()
    result = run_project(hub)
    assert result["ok"] and result["code"] == "done" and result["rev"] == SHA
    assert hub.requests == [API, BRANCH, ZIPBALL, DOWNLOAD]
    data = result["data"]
    assert set(data) == {"facts", "skipped", "summary"}
    assert data["skipped"] == loaded["data"]["skipped"]
    assert data["summary"]["partial"] is True
    assert data["summary"]["read"] == 3
    assert {(f["rule"], f["file"], f["line"]) for f in data["facts"]} == {
        ("LOG-DATA", "src/app.py", 1),
        ("CONFIG", "lib/config.production.json", 1),
    }
    assert [e["done"] for e in hub.events] == [1, 2, 3]
    assert [e["target"] for e in hub.events] == [
        "src/app.py",
        "src/ok.ts",
        "lib/config.production.json",
    ]
    for e in hub.events:
        assert set(e) == {"agent", "action", "target", "status", "done", "total"}
        assert e["total"] == 3
    assert "not-public" not in json.dumps([result, hub.events])
    assert run_project(hub)["data"] == data
    assert run_project(hub, "other")["code"] == "needs_review"
    assert run_project(hub, tab="web3")["code"] == "needs_review"


def test_github_never_substitutes_local_files(hub):
    assert run_project(hub, "")["code"] == "needs_review"
    for entries in [[("p/README.md", "ok")], [("p/app.go", "package main")]]:
        hub.zip = archive(entries)
        assert hub.load()["ok"]
        result = run_project(hub)
        assert not result["ok"] and result["code"] == "unsupported"
        assert result["rev"] == SHA


def test_run_stops_immediately_on_cancel_and_does_not_publish_spans(hub):
    hub.zip = archive([("p/a.py", "print(email)"), ("p/b.py", "print(phone)")])
    assert hub.load()["ok"]
    hub.events.clear()

    def stop(event):
        hub.events.append(event)
        hub.cancel.set()

    result = run_project(hub, emit=stop)
    assert result["code"] == "cancelled" and result["rev"] == SHA
    assert [e["target"] for e in hub.events] == ["a.py"]
    assert not hub.engine._spans


def test_local_demo_is_independent_and_has_no_github_fallback(hub, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    local = run_project(hub, "", mode="local_project")
    assert local["ok"] and local["code"] == "done" and len(local["rev"]) == 64
    assert not hub.requests
    data = local["data"]
    assert data["summary"]["read"] == data["summary"]["eligible"] == 3
    assert data["summary"]["source"] == "demo_project/"
    assert data["summary"]["actual"] == [1, 0, 0, 0]
    assert not data["summary"]["partial"] and not data["skipped"]
    assert {(f["rule"], f["file"]) for f in data["facts"]} == {
        ("LOG-DATA", "demo_project/alerts.py"),
        ("ALERT-PATH", "demo_project/alerts.py"),
        ("CONFIG", "demo_project/config.production.json"),
        ("LOG-SAMPLE", "demo_project/audit.sample.jsonl"),
    }
    assert all(f["line"] > 0 for f in data["facts"])
    assert "logger.info(" not in json.dumps([local, hub.events])
    assert run_project(hub, local["rev"])["code"] == "needs_review"
    hub.zip = archive([("p/real.py", b"print(1)")])
    assert hub.load()["ok"]
    assert run_project(hub, SHA, mode="local_project") == local
    real = run_project(hub)
    assert real["rev"] == SHA and not real["data"]["facts"]
    assert real["data"]["summary"]["read"] == 1


def test_github_replays_role_fields_and_checks_an_optional_nested_audit_file(hub):
    hub.zip = archive(
        [
            ("p/checks/alerts.py", 'ROLE_FIELDS = {"v1":"new_role","v2":"new_role"}'),
            ("p/sample/audit.sample.jsonl", '{"version":"v1","new_role":"admin","alerted":false}'),
        ]
    )
    assert hub.load()["ok"]
    data = run_project(hub)["data"]
    assert data["summary"]["actual"] == [1, 0, 0, 0]
    assert {f["rule"] for f in data["facts"]} == {"ALERT-PATH", "LOG-SAMPLE"}


def test_local_copy_without_log_has_its_own_revision_and_replays_the_fix(
    hub, tmp_path, monkeypatch
):
    from backend import source

    example = tmp_path / "demo_project"
    example.mkdir()
    monkeypatch.setattr(source, "DEMO_DIR", example)
    path = example / "alerts.py"
    path.write_text('ROLE_FIELDS = {"v1":"new_role","v2":"new_role"}')
    before = run_project(hub, "", mode="local_project")
    assert before["data"]["summary"]["actual"] == [1, 0, 0, 0]
    (fact,) = before["data"]["facts"]
    span = hub.engine._spans["local_project"][fact["id"]]
    body = path.read_bytes()
    path.write_bytes(body[: span.start] + b'"subject.role"' + body[span.end :])
    after = run_project(hub, before["rev"], mode="local_project")
    assert after["rev"] != before["rev"]
    assert after["data"]["summary"]["actual"] == [1, 1, 0, 0]
    assert not after["data"]["facts"] and not after["data"]["skipped"]
    assert not hub.engine._spans["local_project"]


def test_local_project_does_not_follow_links_outside_demo(hub, tmp_path, monkeypatch):
    from backend import source

    example = tmp_path / "demo_project"
    example.mkdir()
    monkeypatch.setattr(source, "DEMO_DIR", example)
    private = tmp_path / "outside.py"
    private.write_text("print(email)")
    (example / "alerts.py").symlink_to(private)
    result = run_project(hub, "", mode="local_project")
    assert not result["ok"] and result["code"] == "needs_review"
    assert str(tmp_path) not in str(result) and not hub.engine._projects


def test_superseded_scan_cannot_publish_old_spans(hub):
    hub.zip = archive([("p/before.py", "print(email)"), ("p/other.py", "print(phone)")])
    assert hub.load()["ok"]

    def reload_project(event):
        assert event["target"] == "before.py"
        hub.zip = archive([("p/after.py", "print(1)")])
        assert hub.load()["ok"]

    result = run_project(hub, emit=reload_project)
    assert result["code"] == "cancelled"
    assert not hub.engine._spans
    assert run_project(hub)["data"]["facts"] == []
