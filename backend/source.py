"""Static checks over one immutable set of project bytes."""

import ast
import hashlib
import io
import json
import re
import warnings
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from . import replay
from .github import (
    CONFIG_NAME,
    MAX_FILE_BYTES,
    SAMPLE_NAME,
    Cancelled,
    Project,
    content_filter,
)

DEMO_DIR = Path(__file__).resolve().parents[1] / "demo_project"
_JS = Language(tree_sitter_javascript.language())
_TS = Language(tree_sitter_typescript.language_typescript())
_TSX = Language(tree_sitter_typescript.language_tsx())
_LANGUAGES = {
    "js": _JS,
    "jsx": _JS,
    "mjs": _JS,
    "cjs": _JS,
    "ts": _TS,
    "tsx": _TSX,
    "mts": _TS,
    "cts": _TS,
}
_JSON_KEY = re.compile(r"[\s,]*")
_JSON_VALUE = re.compile(r"[\s:]*")
_IDENTIFIERS = {"email", "phone", "access_token", "session_id"}
_METHODS = {("logger", "info"), ("logger", "debug"), ("console", "log"), ("console", "debug")}
_ADVICE = {
    "LOG-DATA": "Review each argument and remove sensitive values before logging.",
    "ALERT-PATH": "Check the v1 recipient path manually. Only v2 can be edited here.",
    "CONFIG": "Review production debug settings and choose a suitable log level.",
    "LOG-SAMPLE": "Check the recorded decision against the recipient. Keep the audit log intact.",
    "SOL-AUDIT": "Check modifiers and inheritance for events before adding an audit event.",
}


@dataclass(frozen=True)
class Span:
    """Half-open offsets in the original UTF-8 bytes, never sent to JS."""

    file: str
    line: int
    start: int
    end: int


type Binding = dict[str, tuple[str, Span]]


@dataclass
class Scan:
    summary: dict
    skipped: list[dict]
    facts: list[dict] = field(default_factory=list)
    spans: dict[str, Span] = field(default_factory=dict)

    def report(self, rev: str, rule: str, span: Span, message: str, *, fixable=True) -> None:
        key = json.dumps([rev, rule, span.file, span.start, span.end]).encode()
        fact_id = hashlib.sha256(key).hexdigest()[:24]
        self.spans[fact_id] = span
        self.facts.append(
            {
                "id": fact_id,
                "rule": rule,
                "file": span.file,
                "line": span.line,
                "message": message,
                "fixable": fixable,
            }
        )
        if not fixable:
            self.facts[-1]["recommendation"] = _ADVICE[rule]


class ScanCancelled(Exception):
    """The owner cancelled this operation or replaced it with a new one."""


def _check_cancel(cancel: Cancelled) -> None:
    if cancel():
        raise ScanCancelled


def demo_project(cancel: Cancelled) -> Project:
    """Read only the bundled teaching inputs. The caller cannot supply a path."""
    if DEMO_DIR.is_symlink():
        raise OSError
    files = {}
    digest = hashlib.sha256()
    for name in ("alerts.py", CONFIG_NAME, SAMPLE_NAME):
        _check_cancel(cancel)
        path = DEMO_DIR / name
        if path.is_symlink():
            raise OSError
        if not path.exists():
            continue
        if not path.is_file():
            raise OSError
        with path.open("rb") as stream:
            body = stream.read(MAX_FILE_BYTES + 1)
        if len(body) > MAX_FILE_BYTES or content_filter(body):
            raise OSError
        relative = f"demo_project/{name}"
        files[relative] = body
        digest.update(relative.encode())
        digest.update(len(body).to_bytes(8, "big"))
        digest.update(body)
    return Project(digest.hexdigest(), files, False, [])


def _python_sink(fn: ast.expr) -> bool:
    if isinstance(fn, ast.Name):
        return fn.id == "print"
    return (
        isinstance(fn, ast.Attribute)
        and isinstance(fn.value, ast.Name)
        and (fn.value.id, fn.attr) in _METHODS
    )


def _python(
    name: str, body: bytes, cancel: Cancelled, bindings: list[Binding | None]
) -> Iterator[tuple[Span, str, bool]]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse(body.decode("utf-8-sig"))
    _check_cancel(cancel)
    # CPython columns already count UTF-8 bytes. Preserve BOM and CRLF offsets.
    starts = [3 if body.startswith(b"\xef\xbb\xbf") else 0]
    starts.extend(m.end() for m in re.finditer(rb"\r\n?|\n", body))

    def locate(node):
        return Span(
            name,
            node.lineno,
            starts[node.lineno - 1] + node.col_offset,
            starts[node.end_lineno - 1] + node.end_col_offset,
        )

    for declaration in replay.declarations(tree):
        _check_cancel(cancel)
        bindings.append(
            {v: (path.value, locate(path)) for v, path in declaration.items()}
            if declaration is not None
            else None
        )
        if len(bindings) > 1:
            break

    for node in ast.walk(tree):
        _check_cancel(cancel)
        if isinstance(node, ast.Call) and _python_sink(node.func):
            single = len(node.args) + len(node.keywords) == 1
            named = (kw.value for kw in node.keywords if kw.arg is not None)
            for arg in chain(node.args, named):
                _check_cancel(cancel)
                if isinstance(arg, ast.Name) and arg.id in _IDENTIFIERS:
                    yield locate(arg), arg.id, single


def _js_sink(fn: Node) -> bool:
    if fn.type == "identifier":
        return fn.text == b"print"
    if fn.type != "member_expression":
        return False
    obj = fn.child_by_field_name("object")
    prop = fn.child_by_field_name("property")
    return (
        obj.type == "identifier"
        and prop.type == "property_identifier"
        and (obj.text.decode(), prop.text.decode()) in _METHODS
    )


def _javascript(
    name: str, body: bytes, language: Language, cancel: Cancelled
) -> Iterator[tuple[Span, str, bool]]:
    # The progress callback is supported only with a reader, not a byte buffer.
    tree = Parser(language).parse(
        lambda offset, point: body[offset : offset + 4096],
        progress_callback=lambda offset, error: cancel(),
    )
    if tree.root_node.has_error:
        raise ValueError
    stack = [tree.root_node]
    while stack:
        _check_cancel(cancel)
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type != "call_expression" or not _js_sink(node.child_by_field_name("function")):
            continue
        args = node.child_by_field_name("arguments")
        if args.type != "arguments":
            continue
        arguments = [arg for arg in args.named_children if not arg.is_extra]
        for arg in arguments:
            _check_cancel(cancel)
            while arg.type == "parenthesized_expression" and arg.named_child_count == 1:
                arg = arg.named_child(0)
            if arg.type == "identifier" and arg.text.decode() in _IDENTIFIERS:
                span = Span(name, arg.start_point.row + 1, arg.start_byte, arg.end_byte)
                yield span, arg.text.decode(), len(arguments) == 1


def _unique_object(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _invalid_constant(token: str):
    # The standard decoder otherwise accepts NaN and Infinity outside JSON.
    raise ValueError


def _decoder() -> json.JSONDecoder:
    return json.JSONDecoder(object_pairs_hook=_unique_object, parse_constant=_invalid_constant)


def _config(name: str, body: bytes, cancel: Cancelled) -> Iterator[tuple[Span, str]]:
    text = body.decode("utf-8-sig")
    decoder = _decoder()
    # Validate the entire object before locating values. raw_decode skips nested
    # structures as a unit, so a key inside another field can never supply a line.
    if not isinstance(decoder.decode(text), dict):
        raise json.JSONDecodeError("Expected object", text, 0)
    pos = text.index("{") + 1
    while True:
        _check_cancel(cancel)
        pos = _JSON_KEY.match(text, pos).end()
        if text[pos] == "}":
            return
        key, end = decoder.raw_decode(text, pos)
        start = _JSON_VALUE.match(text, end).end()
        value, end = decoder.raw_decode(text, start)
        if (key == "debug" and value is True) or (
            key == "logLevel" and value in ("debug", "trace")
        ):
            offset = len(body) - len(text[start:].encode())
            line = text.count("\n", 0, pos) + 1
            yield Span(name, line, offset, offset + len(text[start:end].encode())), key
        pos = end


def _replay(result: Scan, rev: str, binding: Binding) -> None:
    fields = {v: path for v, (path, _) in binding.items()}
    actual = replay.simulate(fields)
    result.summary.update(fields=fields, actual=actual)
    result.summary["rules"].append("ALERT-PATH")
    for version in sorted(replay.mismatches(actual)):
        _, span = binding[version]
        result.report(
            rev,
            "ALERT-PATH",
            span,
            f"Check the {version} recipient path. Expected {replay.EXPECTED}, got {actual}.",
            fixable=version == "v2",
        )


def _sample(
    result: Scan, rev: str, name: str, body: bytes, limit: int, cancel: Cancelled
) -> tuple[int, bool]:
    stream = io.BytesIO(body)
    lines = invalid = 0
    decoder = _decoder()
    while lines < limit and stream.tell() < len(body):
        _check_cancel(cancel)
        start = stream.tell()
        raw = stream.readline().rstrip(b"\r\n")
        lines += 1
        try:
            missed = replay.sample_mismatch(decoder.decode(raw.decode("utf-8-sig")))
        except (ValueError, RecursionError):
            invalid += 1
            continue
        if missed:
            span = Span(name, lines, start, start + len(raw))
            result.report(
                rev,
                "LOG-SAMPLE",
                span,
                "Recorded alert disagrees with the recipient role.",
                fixable=False,
            )
    if invalid or stream.tell() < len(body):
        result.summary["partial"] = True
        reason = "100 line limit" if stream.tell() < len(body) else "Invalid audit record"
        result.skipped.append({"file": name, "reason": reason})
    return lines, not body or lines > invalid


def scan(project: Project, emit: Callable[[dict], None], cancel: Cancelled) -> Scan:
    _check_cancel(cancel)
    summary = {
        "read": 0,
        "eligible": 0,
        "partial": project.partial,
        "rules": [],
        "fields": None,
        "actual": None,
    }
    result = Scan(summary, list(project.skipped))
    bindings: list[Binding | None] = []
    remaining = 100
    for index, (name, body) in enumerate(project.files.items(), 1):
        _check_cancel(cancel)
        base = name.rsplit("/", 1)[-1].lower()
        ext = base.rpartition(".")[2]
        read = True
        try:
            if base == CONFIG_NAME:
                rule = "CONFIG"
                for span, key in _config(name, body, cancel):
                    result.report(
                        project.rev, rule, span, f"Review production setting {key}.", fixable=False
                    )
            elif base == SAMPLE_NAME:
                rule = "LOG-SAMPLE"
                lines, read = _sample(result, project.rev, name, body, remaining, cancel)
                remaining -= lines
            elif ext in ("py", "pyi") or ext in _LANGUAGES:
                rule = "LOG-DATA"
                logs = (
                    _python(name, body, cancel, bindings)
                    if ext in ("py", "pyi")
                    else _javascript(name, body, _LANGUAGES[ext], cancel)
                )
                for span, identifier, single in logs:
                    result.report(
                        project.rev, rule, span, f"Review {identifier} logging.", fixable=single
                    )
            else:
                rule = None
                read = False
                result.skipped.append({"file": name, "reason": "Unsupported file type"})
        except (SyntaxError, ValueError, RecursionError, OverflowError):
            read = False
            summary["partial"] = True
            result.skipped.append({"file": name, "reason": "Parse error"})
        if rule is not None:
            summary["eligible"] += 1
        if read:
            summary["read"] += 1
            if rule not in summary["rules"]:
                summary["rules"].append(rule)
        _check_cancel(cancel)
        emit(
            {
                "agent": "Source",
                "action": "read" if read else "skip",
                "target": name,
                "status": "running",
                "done": index,
                "total": len(project.files),
            }
        )
        _check_cancel(cancel)

    # Defer the replay until every module has been checked for a second binding.
    if len(bindings) == 1 and bindings[0] is not None:
        _replay(result, project.rev, bindings[0])
    return result
