"""Construct a bounded edit and verify its effects on a private copy."""

import hashlib
import io
from dataclasses import dataclass, replace

from . import replay, source
from .github import Cancelled, Project

MASK = "[REDACTED]"
PATHS = ("new_role", "subject.role", "actor.role")
VALUES = {
    "mask_argument": (MASK,),
    "set_role_path": PATHS,
    "review_event": ("",),
    "manual_review": ("",),
}

type Key = tuple[str, str, str]


class NoPatch(ValueError):
    """Public advice when a choice has no applicable edit."""

    code = "needs_review"


@dataclass(frozen=True)
class Patch:
    key: Key
    edited: bytes
    patch_bytes: bytes
    diff_preview: str


def local_choice(fact: dict) -> tuple[str, str]:
    if fact["fixable"]:
        if fact["rule"] == "LOG-DATA":
            return "mask_argument", MASK
        if fact["rule"] == "ALERT-PATH":
            return "set_role_path", "subject.role"
    return ("review_event" if fact["rule"] == "LOG-SAMPLE" else "manual_review"), ""


def _diff(span: source.Span, original: bytes, edited: bytes) -> bytes:
    """Anchor a single unified hunk to the edit, even among identical lines."""
    first = original.count(b"\n", 0, span.start)
    last = original.count(b"\n", 0, span.end)
    start = max(0, first - 3)
    lines = io.BytesIO(original).readlines()
    before, removed, after = lines[start:first], lines[first : last + 1], lines[last + 1 : last + 4]
    # Every permitted replacement is one single-line string literal.
    added = io.BytesIO(edited).readlines()[first]

    def location(count: int) -> str:
        count += len(before) + len(after)
        return str(start + 1) if count == 1 else f"{start + 1},{count}"

    header = (
        f"--- a/{span.file}\n+++ b/{span.file}\n@@ -{location(len(removed))} +{location(1)} @@\n"
    )
    patch = bytearray(header.encode())
    for sign, block in ((b" ", before), (b"-", removed), (b"+", [added]), (b" ", after)):
        for line in block:
            patch.extend(sign + line)
            if not line.endswith(b"\n"):
                patch.extend(b"\n\\ No newline at end of file\n")
    return bytes(patch)


def propose(project: Project, fact: dict, span: source.Span, action: str, value: str) -> Patch:
    """Only scanner-confirmed single arguments and v2 literals are editable."""
    if action in ("manual_review", "review_event"):
        message = (
            "Check the event and recipient against the original record."
            if action == "review_event"
            else "Review this finding manually before editing."
        )
        raise NoPatch(fact.get("recommendation", message))
    if not fact["fixable"] or action != local_choice(fact)[0] or value not in VALUES[action]:
        raise NoPatch("No applicable change for this finding.")
    original = project.files[span.file]
    replacement = f'"{value}"'.encode()
    edited = original[: span.start] + replacement + original[span.end :]
    if edited == original:
        raise NoPatch("The suggested value is already in place.")
    patch = _diff(span, original, edited)
    key = project.rev, fact["id"], hashlib.sha256(patch).hexdigest()
    # Render only the known replacement, with no source context or file name.
    preview = (
        f'--- a/<masked>\n+++ b/<masked>\n@@ -{span.line} +{span.line} @@\n-<masked>\n+"{value}"\n'
    )
    return Patch(key, edited, patch, preview)


def _signals(scan: source.Scan, *, omit: str = "", edit: source.Span | None = None, delta: int = 0):
    """Match unchanged findings by byte range, even when later IDs have shifted."""
    signals = set()
    for fact in scan.facts:
        if fact["id"] == omit:
            continue
        span = scan.spans[fact["id"]]
        shift = delta if edit and span.file == edit.file and span.start >= edit.end else 0
        signals.add((fact["rule"], span.file, span.start + shift, span.end + shift))
    return signals


def recheck(
    project: Project,
    scan: source.Scan,
    patch: Patch,
    cancel: Cancelled,
    *,
    extra: replay.Cases = (),
) -> dict:
    """Extra cases must come from verified Python evidence, never the UI or model."""
    _, finding, _ = patch.key
    span = scan.spans[finding]
    modified = replace(project, files=project.files | {span.file: patch.edited})
    checked = source.scan(modified, lambda event: None, cancel)
    delta = len(patch.edited) - len(project.files[span.file])
    remaining = _signals(checked)
    intact = (
        checked.skipped == scan.skipped
        and checked.summary["read"] == scan.summary["read"]
        and remaining == _signals(scan, omit=finding, edit=span, delta=delta)
    )
    if any(f["id"] == finding and f["rule"] == "LOG-DATA" for f in scan.facts):
        before, expected = [1], [0]
        after = [int(any(s[:3] == ("LOG-DATA", span.file, span.start) for s in remaining))]
        correct = after == expected
    else:
        targets = replay.targets(extra)
        original = replay.decisions(scan.summary["fields"], extra)
        fields = checked.summary["fields"]
        changed = replay.decisions(fields, extra) if fields else None
        correct = changed == targets
        before, expected = list(original.values()), list(targets.values())
        after = list(changed.values()) if changed else None
    return {
        "passed": intact and correct,
        "before": before,
        "after": after,
        "expected": expected,
    }
