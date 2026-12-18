"""Static Engine v1 samples for tests and the explicit --demo-ui mode only.

No repository, microphone, model, contract or network access. The revision
identifies the demo input. Findings and patch always describe the same sample.
"""

import asyncio
from hashlib import sha256

_SOURCE = '    logger.info("Signed in: %s", user.email)'
_PATCH = f"""--- a/app.py
+++ b/app.py
@@ -6,3 +6,3 @@
 def on_sign_in(user):
-{_SOURCE}
+    logger.info("Signed in")
     return user.id
""".encode()
_DIGEST = sha256(_PATCH).hexdigest()
_RECORDED = "0x" + sha256(b"sample-fuji").hexdigest()


def _skipped():
    return [
        {"file": "assets/mark.png", "reason": "Binary file"},
        {"file": "dist/bundle.js", "reason": "Generated code"},
    ]


def _findings():
    return [
        {
            "id": "f1", "rule": "LOG-DATA", "file": "app.py", "line": 7,
            "message": "Sign-in logs include the user’s email address.",
            "source": _SOURCE, "fixable": True,
        },
        {
            "id": "f2", "rule": "ALERT-PATH", "file": "alerts.py", "line": 1,
            "message": "Alerts forward the full event to the support inbox.",
            "source": "notify_support(event)", "fixable": False,
            "recommendation": "Confirm which fields support needs. Send only the event name and request ID if possible.",
        },
    ]


def _steps(action, mode):
    if action == "run":
        if mode in ("github", "local_project"):
            return [
                ("Source", "Read", "app.py"),
                ("Analyst", "Review", "Sign-in logs"),
                ("Verifier", "Check", "Alert routing"),
            ]
        if mode == "solidity":
            return [("Source", "Read", "Sample.sol"), ("Analyst", "Review", "Event fields")]
        return [("Source", "Read", "Sample Fuji events"), ("Verifier", "Compare", "Access grants")]
    return [{
        "load": ("Source", "Load", "Sample project"),
        "dictate": ("Voice", "Prepare", "Sample draft"),
        "preview": ("Analyst", "Prepare", "Payload preview"),
        "analyze": ("Analyst", "Explain", "LOG-DATA"),
        "propose": ("Analyst", "Draft change", "app.py"),
        "link": ("Verifier", "Match fields", "Sample Fuji events"),
        "recheck": ("Verifier", "Recheck", "app.py"),
        "export": ("Source", "Prepare", "Sample patch"),
    }.get(action, ("Source", "Check", "Demo action"))]


class FakeEngine:
    def __init__(self, delay=0.18):
        self.delay = delay

    async def execute(self, action, payload, emit, cancel):
        rev = payload["rev"]
        mode = payload.get("mode")

        def done(**data):
            return {"ok": True, "code": "done", "rev": rev, "data": data}

        def error(code, message):
            return {"ok": False, "code": code, "rev": rev, "data": {"message": message}}

        for agent, verb, target in _steps(action, mode):
            if cancel.is_set():
                return error("cancelled", "Stopped.")
            event = dict(agent=agent, action=verb, target=target)
            emit({**event, "status": "running"})
            await asyncio.sleep(self.delay)
            if cancel.is_set():
                return error("cancelled", "Stopped.")
            emit({**event, "status": "done"})
        if cancel.is_set():
            return error("cancelled", "Stopped.")

        if action == "load":
            if payload.get("authorized") is not True:
                return error("declined", "Confirm permission first.")
            rev = sha256(("demo:" + payload["url"]).encode()).hexdigest()[:40]
            return done(file_count=10, partial=True, skipped=_skipped())

        if action == "run":
            if mode in ("github", "local_project"):
                summary = {"read": 8, "fields": ["email", "event", "request_id"]}
                return done(facts=_findings(), summary=summary, skipped=_skipped())
            if mode == "solidity":
                rev = sha256(payload["body"]).hexdigest()
                sample = {
                    "id": "s1", "rule": "EVENT-DATA", "file": "Sample.sol", "line": 4,
                    "source": "event ProfileUpdated(string email);", "fixable": False,
                    "message": "The sample event includes an email address.",
                    "recommendation": "Use a public account reference and keep contact details off-chain.",
                }
                return done(facts=[sample], summary={"read": 1, "linkable": False}, skipped=[])
            if mode in ("fuji", "recorded"):
                rev = payload["tx"] if mode == "fuji" else _RECORDED
                summary = {
                    "heights": [38160201, 38160206], "grants": 2, "revocation": True,
                    "result": "Sample access revoked", "linkable": True,
                }
                return done(facts=[], summary=summary, skipped=[])

        if action == "dictate":
            return done(text="[Sample] Review how email addresses appear in sign-in logs.")
        if action == "link":
            if not rev or payload["project_rev"] != rev or not payload["tx_rev"]:
                return error("needs_review", "Select both sample revisions.")
            return done(indices=[1, 2], expected=["f2"], actual=["f2"])

        if action in ("preview", "analyze", "propose", "recheck", "export"):
            if payload.get("id") != "f1":
                return error("unsupported", "This sample provides advice only.")
            if action == "preview":
                return done(safe_payload={"id": "f1", "rule": "LOG-DATA", "text": payload["text"]})
            if action == "analyze" or (action == "propose" and payload.get("provider") == "grok"):
                if payload.get("consent") is not True:
                    return error("declined", "Confirm the sample payload first.")
            if action == "analyze":
                return done(id="f1", reason="The sign-in event is useful for audit logs. The email is unnecessary.")
            if action == "propose":
                source = {"local": "Local rule", "grok": "Grok"}.get(payload.get("provider"))
                if not source:
                    return error("unsupported", "Choose a sample provider.")
                return done(id="f1", digest=_DIGEST, diff_preview=_PATCH.decode(), source=source)
            if payload.get("digest") != _DIGEST:
                return error("needs_review", "Review the current sample patch.")
            if action == "recheck":
                return done(passed=True, before=["f1", "f2"], after=["f2"], expected=["f2"])
            return done(patch_bytes=_PATCH)

        return error("unsupported", "No sample for this action.")
