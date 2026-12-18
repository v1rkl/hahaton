"""Single-file observability checks. No compiler, imports or external calls."""

import hashlib
import warnings
from collections.abc import Iterator
from pathlib import Path

import tree_sitter_solidity
from tree_sitter import Language, Node, Parser

from .github import MAX_FILE_BYTES, Cancelled
from .source import Scan, ScanCancelled, Span

# The 1.2.13 binding still returns an integer pointer instead of a PyCapsule.
with warnings.catch_warnings():
    warnings.filterwarnings("ignore", "int argument support is deprecated", DeprecationWarning)
    _SOLIDITY = Language(tree_sitter_solidity.language())


def _walk(root: Node, cancelled: Cancelled) -> Iterator[Node]:
    stack = [root]
    while stack:
        if cancelled():
            raise ScanCancelled
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))


def _function(node: Node, scan: Scan, rev: str, file: str, cancelled: Cancelled) -> None:
    identifier = node.child_by_field_name("name")
    # receive(), fallback() and the legacy unnamed fallback have no identifier.
    name = identifier.text.decode() if identifier else node.child(0).type
    if name == "function":
        name = "fallback"
    scan.summary["functions"].append(name)
    body = node.child_by_field_name("body")
    if body is None:
        return
    lines = [n.start_point.row + 1 for n in _walk(body, cancelled) if n.type == "emit_statement"]
    scan.summary["emit_lines"].extend(lines)
    # Only direct children describe this function. Callback parameters can have
    # visibility and mutability of their own.
    attributes = {
        child.text
        for child in node.named_children
        if child.type in ("visibility", "state_mutability")
    }
    if lines or not attributes & {b"public", b"external"} or attributes & {b"view", b"pure"}:
        return
    span = Span(file, node.start_point.row + 1, node.start_byte, node.end_byte)
    scan.report(rev, "SOL-AUDIT", span, f"Function {name} has no direct emit.", fixable=False)


def scan(name: str, body: bytes, cancelled: Cancelled) -> tuple[str, Scan]:
    if (
        not isinstance(name, str)
        or not name.isprintable()
        or Path(name).name != name
        or "\\" in name
        or Path(name).suffix.lower() != ".sol"
        or not isinstance(body, bytes)
        or len(body) > MAX_FILE_BYTES
        or b"\0" in body
    ):
        raise ValueError
    body.decode("utf-8")
    rev = hashlib.sha256(body).hexdigest()
    tree = Parser(_SOLIDITY).parse(
        lambda offset, point: body[offset : offset + 4096],
        progress_callback=lambda offset, error: cancelled(),
    )
    if tree.root_node.has_error:
        raise ValueError
    summary = {
        "source": name,
        "read": 1,
        "pragma": [],
        "contracts": [],
        "events": [],
        "functions": [],
        "emit_lines": [],
        "linkable": False,
    }
    result = Scan(summary, [])
    for node in tree.root_node.named_children:
        if cancelled():
            raise ScanCancelled
        if node.type == "pragma_directive":
            summary["pragma"].append(node.text.decode())
        if node.type in ("contract_declaration", "interface_declaration", "library_declaration"):
            summary["contracts"].append(node.child_by_field_name("name").text.decode())
            members = node.child_by_field_name("body").named_children
        else:
            members = [node]
        for member in members:
            if member.type == "event_definition":
                summary["events"].append(member.text.decode())
            elif member.type in ("function_definition", "fallback_receive_definition"):
                _function(member, result, rev, name, cancelled)
    return rev, result
