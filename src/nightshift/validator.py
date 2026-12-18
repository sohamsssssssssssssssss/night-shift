"""Deterministic, syntax-only checks for proposed test fixes."""

import ast
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class Reason:
    code: str
    path: str
    detail: str


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reasons: tuple[Reason, ...]


_Function = ast.FunctionDef | ast.AsyncFunctionDef
_Nodes = list[ast.AST]


def _is_test_file(path: str) -> bool:
    file = PurePosixPath(path)
    return not file.is_absolute() and ".." not in file.parts and (
        file.parts[:1] == ("tests",) or file.name == "conftest.py"
        or file.match("test_*.py") or file.match("*_test.py")
    )


def _name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_name(node.value)}.{node.attr}"
    return ""


def _scopes(tree: ast.Module) -> dict[str, _Nodes]:
    """Keep nested definitions out of the enclosing test's assertion count."""
    scopes: dict[str, _Nodes] = {"": []}

    def visit(node: ast.AST, scope: str, collect: bool) -> None:
        if isinstance(node, (_Function, ast.ClassDef)):
            qualified = f"{scope}.{node.name}" if scope else node.name
            if collect and isinstance(node, _Function) and node.name.startswith("test"):
                scope = qualified
                scopes[scope] = []
            elif isinstance(node, ast.ClassDef) and collect:
                scope = qualified
                scopes.setdefault(scope, [])
            else:
                scope = ""
            collect = collect and isinstance(node, ast.ClassDef)
        scopes[scope].append(node)
        for child in ast.iter_child_nodes(node):
            visit(child, scope, collect)

    visit(tree, "", True)
    return scopes


def _is_test(nodes: _Nodes) -> bool:
    return bool(nodes) and isinstance(nodes[0], _Function)


def _assert_count(nodes: _Nodes) -> int:
    statements = sum(isinstance(node, ast.Assert) for node in nodes)
    calls = (node.func for node in nodes if isinstance(node, ast.Call))
    return statements + sum(
        _name(func) in {"pytest.raises", "pytest.warns"}
        or isinstance(func, ast.Attribute) and func.attr.startswith("assert")
        for func in calls
    )


def _markers(nodes: _Nodes) -> Iterator[str]:
    for node in nodes:
        if isinstance(node, ast.Attribute) and _name(node.value) == "pytest.mark":
            yield _name(node)
        if isinstance(node, (_Function, ast.ClassDef)):
            for item in node.decorator_list:
                name = _name(item.func if isinstance(item, ast.Call) else item)
                if not name.startswith("pytest.mark."):
                    yield name


def _skips(nodes: _Nodes) -> Iterator[str]:
    markers = {
        "pytest.mark.skip", "pytest.mark.skipif", "pytest.mark.xfail",
        "unittest.skip", "unittest.skipIf", "unittest.skipUnless",
    }
    yield from (name for name in _markers(nodes) if name in markers)
    for node in nodes:
        if isinstance(node, ast.Call) and _name(node.func) in {"pytest.skip", "pytest.xfail"}:
            yield _name(node.func)


def _retries(loop: ast.For | ast.AsyncFor | ast.While) -> bool:
    exits = any(isinstance(child, (ast.Break, ast.Return)) for child in ast.walk(loop))
    for item in ast.walk(loop):
        if exits and isinstance(item, ast.Call) and _name(item.func) == "contextlib.suppress":
            return True
        if not isinstance(item, ast.ExceptHandler):
            continue
        last = item.body[-1]
        if isinstance(last, (ast.Raise, ast.Return, ast.Break)):
            continue
        if exits or _name(item.type) == "AssertionError":
            return True
    return False


def _reruns(nodes: _Nodes) -> Iterator[str]:
    markers = {"flaky", "retry", "rerun", "reruns", "rerunfailures", "rerun_failures"}
    yield from (name for name in _markers(nodes) if name.split(".")[-1] in markers)
    for node in nodes:
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)) and _retries(node):
            yield "retry loop"


def _broad_exceptions(nodes: _Nodes) -> Iterator[str]:
    for node in nodes:
        if isinstance(node, ast.ExceptHandler):
            if node.type is None:
                yield "bare except"
                continue
            types = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
        elif isinstance(node, ast.Call) and _name(node.func) == "contextlib.suppress":
            types = node.args
        else:
            continue
        for kind in types:
            if _name(kind) in {"Exception", "BaseException", "builtins.Exception", "builtins.BaseException"}:
                yield _name(kind)


def _assert_weakened(old: _Nodes, new: _Nodes) -> bool:
    def truthy(nodes: _Nodes) -> int:
        return sum(
            isinstance(node, ast.Assert) and isinstance(node.test, ast.Constant) and bool(node.test.value)
            for node in nodes
        )

    added = truthy(new) - truthy(old)
    return added > 0 and added > _assert_count(new) - _assert_count(old)


_Value = int | float | str
_DEFAULTS = {
    "pytest.approx": {"rel": 1e-6, "abs": 1e-12},
    "math.isclose": {"rel_tol": 1e-9, "abs_tol": 0.0},
    "assertAlmostEqual": {"places": 7},
}


def _value(expr: ast.expr) -> _Value:
    if isinstance(expr, ast.Constant) and type(expr.value) in (int, float):
        return expr.value
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, (ast.UAdd, ast.USub)):
        operand = _value(expr.operand)
        if not isinstance(operand, str):
            return -operand if isinstance(expr.op, ast.USub) else operand
    return ast.dump(expr)


def _settings(kind: str, call: ast.Call) -> dict[str, _Value]:
    values: dict[str, _Value] = dict(_DEFAULTS[kind])
    positions = {"pytest.approx": {1: "rel", 2: "abs"}, "assertAlmostEqual": {2: "places", 4: "delta"}}
    for index, key in positions.get(kind, {}).items():
        if index < len(call.args):
            values[key] = _value(call.args[index])
    allowed = set(values)
    if kind == "assertAlmostEqual":
        allowed.add("delta")
    for keyword in call.keywords:
        if keyword.arg is not None and keyword.arg in allowed:
            values[keyword.arg] = _value(keyword.value)
    if "delta" in values:
        del values["places"]
    if kind == "pytest.approx" and len(call.args) == 1:
        keys = {keyword.arg for keyword in call.keywords}
        if "abs" in keys and "rel" not in keys:
            values["rel"] = 0
    return values


def _tolerances(nodes: _Nodes) -> dict[str, list[dict[str, _Value]]]:
    result: dict[str, list[dict[str, _Value]]] = {kind: [] for kind in _DEFAULTS}
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        kind = _name(node.func)
        if kind.endswith(".assertAlmostEqual"):
            kind = "assertAlmostEqual"
        if kind in result:
            result[kind].append(_settings(kind, node))
    return result


def _tolerance_change(key: str, old: _Value, new: _Value) -> str | None:
    if old == new:
        return None
    if isinstance(old, str) or isinstance(new, str):
        return "TOLERANCE_UNVERIFIABLE"
    looser = new < old if key == "places" else new > old
    if looser:
        return "TOLERANCE_LOOSENED"
    return None


def _check_tolerances(old: _Nodes, new: _Nodes) -> Iterator[tuple[str, str]]:
    before, after = _tolerances(old), _tolerances(new)
    for kind, calls in before.items():
        for left, right in _paired_settings(calls, after[kind]):
            yield from _setting_changes(kind, left, right)


def _paired_settings(
    old: list[dict[str, _Value]], new: list[dict[str, _Value]]
) -> Iterator[tuple[dict[str, _Value], dict[str, _Value]]]:
    # An inserted or removed assertion should not shift every later comparison.
    if len(old) != len(new):
        for settings in old.copy():
            if settings in new:
                old.remove(settings)
                new.remove(settings)
    yield from zip(old, new)


def _setting_changes(
    kind: str, left: dict[str, _Value], right: dict[str, _Value]
) -> Iterator[tuple[str, str]]:
    for key, value in left.items():
        if key in right and (code := _tolerance_change(key, value, right[key])):
            yield code, f"{kind} {key}"


def _changes(old: _Nodes, new: _Nodes) -> Iterator[tuple[str, str]]:
    for item in Counter(_skips(new)) - Counter(_skips(old)):
        yield "SKIP_OR_XFAIL_ADDED", item
    for item in Counter(_reruns(new)) - Counter(_reruns(old)):
        yield "RERUN_ADDED", item
    if _is_test(new):
        for item in Counter(_broad_exceptions(new)) - Counter(_broad_exceptions(old)):
            yield "BROAD_EXCEPT_ADDED", item
        previous, count = _assert_count(old), _assert_count(new)
        if count < previous:
            yield "ASSERT_COUNT_DROP", f"{previous} to {count}"
    if _assert_weakened(old, new):
        yield "ASSERT_WEAKENED", "replaced assertion with a truthy constant"
    yield from _check_tolerances(old, new)


def _removed_tests(old: dict[str, _Nodes], new: dict[str, _Nodes]) -> Iterator[str]:
    for name, nodes in old.items():
        if _is_test(nodes) and not _is_test(new.get(name, [])):
            yield name


def _file_reasons(path: str, before: str, after: str) -> Iterator[Reason]:
    try:
        old = _scopes(ast.parse(before))
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        old = {}
    new = _scopes(ast.parse(after))
    for name in _removed_tests(old, new):
        yield Reason("TEST_REMOVED", path, name)
    for name, nodes in new.items():
        for code, detail in _changes(old.get(name, []), nodes):
            yield Reason(code, path, f"{name or 'module'}: {detail}")


def validate(before: dict[str, str], after: dict[str, str]) -> Verdict:
    """Check changed files without importing or executing proposed code."""
    reasons: list[Reason] = []
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) == after.get(path):
            continue
        if not _is_test_file(path):
            reasons.append(Reason("NON_TEST_FILE", path, "outside test files"))
            continue
        try:
            reasons.extend(_file_reasons(path, before.get(path, ""), after.get(path, "")))
        except (SyntaxError, ValueError, RecursionError, OverflowError) as error:
            reasons.append(Reason("SYNTAX_ERROR", path, str(error)))
    return Verdict(not reasons, tuple(reasons))
