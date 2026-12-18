"""Role-change checks. Neither the submitted module nor its expressions are run."""

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass

_RECIPIENT = {"v1": "new_role", "v2": "subject.role"}
_CASES = (
    {"version": "v1", "actor": {"role": "owner"}, "new_role": "admin"},
    {"version": "v2", "actor": {"role": "owner"}, "subject": {"role": "admin"}},
    {"version": "v1", "actor": {"role": "admin"}, "new_role": "editor"},
    {"version": "v2", "actor": {"role": "admin"}, "subject": {"role": "editor"}},
)
_PATH = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


def _role_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "ROLE_FIELDS"


def _literal(value: ast.expr | None) -> dict[str, ast.Constant] | None:
    if not isinstance(value, ast.Dict) or len(value.keys) != 2:
        return None
    paths = {}
    for key, path in zip(value.keys, value.values):
        if not (
            isinstance(key, ast.Constant)
            and key.value in ("v1", "v2")
            and isinstance(path, ast.Constant)
            and isinstance(path.value, str)
            and _PATH.fullmatch(path.value)
        ):
            return None
        paths[key.value] = path
    return paths if len(paths) == 2 else None


def _other_write(statement: ast.stmt) -> bool:
    """Reject conditional assignments, mutations and shadowing at module scope."""
    stack = [(statement, True)]
    while stack:
        node, module_scope = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if module_scope and node.name == "ROLE_FIELDS":
                return True
            module_scope = False
        if isinstance(node, ast.Global) and "ROLE_FIELDS" in node.names:
            return True
        if module_scope:
            if isinstance(node, ast.alias) and (node.asname or node.name) == "ROLE_FIELDS":
                return True
            if _role_name(node) and isinstance(node.ctx, (ast.Store, ast.Del)):
                return True
        # A function can mutate a global dictionary without a global declaration.
        if (
            isinstance(node, ast.Subscript)
            and _role_name(node.value)
            and not isinstance(node.ctx, ast.Load)
        ):
            return True
        if (
            isinstance(node, ast.Attribute)
            and _role_name(node.value)
            and node.attr
            in {"update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__"}
        ):
            return True
        stack.extend((child, module_scope) for child in ast.iter_child_nodes(node))
    return False


def declarations(tree: ast.Module) -> Iterator[dict[str, ast.Constant] | None]:
    """Each ambiguous binding counts too, including a nonliteral next to a valid one."""
    for stmt in tree.body:
        match stmt:
            case (
                ast.Assign(targets=[ast.Name(id="ROLE_FIELDS")], value=value)
                | ast.AnnAssign(target=ast.Name(id="ROLE_FIELDS"), value=value)
            ):
                yield _literal(value)
            case _ if _other_write(stmt):
                yield None


def _role(event: dict, path: str):
    value = event
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def simulate(fields: dict[str, str], extra: tuple[dict, ...] = ()) -> list[int]:
    return [int(_role(event, fields[event["version"]]) == "admin") for event in _CASES + extra]


# Hand-labelled recipient outcomes in _CASES order, independent of the path evaluator.
EXPECTED = [1, 1, 0, 0]

type Cases = tuple[tuple[dict, int], ...]
type LinkKey = tuple[str, str, str]


@dataclass(frozen=True)
class Link:
    """Private evidence for one project, transaction and receipt block."""

    key: LinkKey
    extra: Cases
    explanation: str

    @classmethod
    def from_fuji(cls, project_rev: str, summary: dict) -> "Link":
        # Only interpret() can establish the identities and order of E, F and G.
        rows = summary["rows"]
        key = project_rev, summary["tx"], summary["block_hash"]
        cases = []
        for row in rows:
            # Model the recipient at block close. A revoke is never a promotion.
            active = row["event"] == "RoleGranted" and row["at_block"] and row["revoked_by"] is None
            event = {
                "version": "v2",
                "index": row["index"],
                "subject": {"role": "admin" if active else "none"},
            }
            cases.append((event, int(row["notify"])))
        first, second, revoke = rows
        explanation = (
            f"{summary['source']} Fuji. E (#{first['index']}) was revoked by G (#{revoke['index']}) "
            f"in the same transaction. Only F (#{second['index']}) kept the admin role at block "
            "close. Only F requires an alert. Check the v2 recipient."
        )
        return cls(key, tuple(cases), explanation)

    def report(self, fields: dict[str, str]) -> dict:
        return {
            "indices": [event["index"] for event, _ in self.extra],
            "expected": list(targets(self.extra).values()),
            "actual": list(decisions(fields, self.extra).values()),
        }


def targets(extra: Cases) -> dict[str, int]:
    """A-D are hand-labelled. E-G come only from the contract observations."""
    expected = dict(zip("ABCD", EXPECTED, strict=True))
    expected.update((label, want) for label, (_, want) in zip("EFG", extra))
    return expected


def decisions(fields: dict[str, str], extra: Cases) -> dict[str, int]:
    events = tuple(event for event, _ in extra)
    labels = "ABCDEFG"[: len(_CASES) + len(events)]
    return dict(zip(labels, simulate(fields, events), strict=True))


def mismatches(actual: list[int]) -> set[str]:
    return {event["version"] for event, got, want in zip(_CASES, actual, EXPECTED) if got != want}


def sample_mismatch(event: dict) -> bool:
    """Check the recorded decision against the recipient, independently of the code."""
    if not isinstance(event, dict) or type(event.get("alerted")) is not bool:
        raise ValueError
    version = event.get("version")
    if version not in ("v1", "v2"):
        raise ValueError
    role = _role(event, _RECIPIENT[version])
    if not isinstance(role, str) or not role:
        raise ValueError
    return event["alerted"] != (role == "admin")
