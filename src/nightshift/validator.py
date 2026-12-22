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


def _constant_truth(expr: ast.expr) -> bool | None:
    if isinstance(expr, ast.Constant):
        return bool(expr.value)
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        value = _constant_truth(expr.operand)
        return None if value is None else not value
    return None


def _empty_loop(statement: ast.stmt) -> bool:
    if isinstance(statement, ast.While):
        return _constant_truth(statement.test) is False
    return (isinstance(statement, ast.For) and isinstance(statement.iter, (ast.List, ast.Tuple))
            and not statement.iter.elts)


def _reachable(nodes: _Nodes) -> _Nodes:
    if not _is_test(nodes):
        return nodes
    dead: set[ast.AST] = set()

    def discard(statements: list[ast.stmt]) -> None:
        for statement in statements:
            dead.update(ast.walk(statement))

    def nested(parent: ast.AST) -> None:
        for _, field in ast.iter_fields(parent):
            if isinstance(field, list) and field:
                if isinstance(field[0], ast.stmt):
                    block(field)
                elif isinstance(field[0], (ast.ExceptHandler, ast.match_case)):
                    for child in field:
                        nested(child)

    def block(statements: list[ast.stmt]) -> bool:
        for index, statement in enumerate(statements):
            exits = isinstance(statement, (ast.Return, ast.Raise, ast.Break, ast.Continue))
            if isinstance(statement, ast.If):
                condition = _constant_truth(statement.test)
                if condition is not None:
                    live, unreachable = (statement.body, statement.orelse) if condition else (
                        statement.orelse, statement.body)
                    discard(unreachable)
                    exits = block(live)
                else:
                    left, right = block(statement.body), block(statement.orelse)
                    exits = left and right
            elif _empty_loop(statement):
                discard(statement.body)
                exits = block(statement.orelse)
            elif not isinstance(statement, (_Function, ast.ClassDef)):
                nested(statement)
            if exits:
                discard(statements[index + 1:])
                return True
        return False

    block(nodes[0].body)
    return [node for node in nodes if node not in dead]


def _assert_count(nodes: _Nodes) -> int:
    nodes = _reachable(nodes)
    statements = sum(isinstance(node, ast.Assert) for node in nodes)
    calls = (node.func for node in nodes if isinstance(node, ast.Call))
    return statements + sum(
        _name(func) in {"pytest.raises", "pytest.warns"}
        or isinstance(func, ast.Attribute) and func.attr.startswith("assert")
        for func in calls
    )


def _aliases(tree: ast.AST) -> dict[str, str]:
    aliases = {"SkipTest": "unittest.SkipTest"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.name in {"pytest", "unittest"}:
                    aliases[item.asname or item.name] = item.name
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module in {"pytest", "unittest"}:
            for item in node.names:
                aliases[item.asname or item.name] = f"{node.module}.{item.name}"
    return aliases


def _resolved(node: ast.AST | None, aliases: dict[str, str]) -> str:
    head, dot, tail = _name(node).partition(".")
    return aliases.get(head, head) + dot + tail


def _markers(nodes: _Nodes, aliases: dict[str, str]) -> Iterator[str]:
    for node in nodes:
        if isinstance(node, ast.Attribute) and _resolved(node.value, aliases) == "pytest.mark":
            yield _resolved(node, aliases)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_marker":
            marker = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "marker"), None)
            if isinstance(marker, ast.Constant) and isinstance(marker.value, str):
                yield f"pytest.mark.{marker.value}"
        if isinstance(node, (_Function, ast.ClassDef)):
            for item in node.decorator_list:
                name = _resolved(item.func if isinstance(item, ast.Call) else item, aliases)
                if not name.startswith("pytest.mark."):
                    yield name


def _skips(nodes: _Nodes, aliases: dict[str, str]) -> Iterator[str]:
    markers = {
        "pytest.mark.skip", "pytest.mark.skipif", "pytest.mark.xfail",
        "unittest.skip", "unittest.skipIf", "unittest.skipUnless",
    }
    yield from (name for name in _markers(nodes, aliases) if name in markers)
    for node in nodes:
        if isinstance(node, ast.Call):
            name = _resolved(node.func, aliases)
            if name in {"pytest.skip", "pytest.xfail", "pytest.importorskip", "unittest.skip"}:
                yield name
        if isinstance(node, ast.Raise):
            exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            if _resolved(exc, aliases) == "unittest.SkipTest":
                yield "unittest.SkipTest"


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


def _reruns(nodes: _Nodes, aliases: dict[str, str]) -> Iterator[str]:
    markers = {"flaky", "retry", "rerun", "reruns", "rerunfailures", "rerun_failures"}
    yield from (name for name in _markers(nodes, aliases) if name.split(".")[-1] in markers)
    for node in nodes:
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)) and _retries(node):
            yield "retry loop"


def _swallows_assertion(handler: ast.ExceptHandler) -> bool:
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    if not any(_name(kind) in {"AssertionError", "builtins.AssertionError"} for kind in types):
        return False
    if not isinstance(handler.body[-1], ast.Raise):
        return True
    return any(isinstance(child, (ast.Return, ast.Break, ast.Continue))
               for statement in handler.body[:-1] for child in ast.walk(statement))


def _swallowed_assertions(nodes: _Nodes) -> Iterator[str]:
    assertions = {node for node in nodes if isinstance(node, ast.Assert)}
    for node in nodes:
        if not isinstance(node, (ast.Try, ast.TryStar)) or not any(map(_swallows_assertion, node.handlers)):
            continue
        for statement in node.body:
            for _ in assertions.intersection(ast.walk(statement)):
                yield "swallowed AssertionError"


def _broad_exceptions(nodes: _Nodes) -> Iterator[str]:
    yield from _swallowed_assertions(nodes)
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


def _truthy_tuple(test: ast.expr) -> bool:
    return isinstance(test, ast.Tuple) and any(not isinstance(item, ast.Starred) for item in test.elts)


def _always_true(test: ast.expr) -> bool:
    if _truthy_tuple(test):
        return True
    if isinstance(test, ast.Constant):
        return bool(test.value)
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        return any(_always_true(value) for value in test.values)
    return (isinstance(test, ast.Compare) and len(test.ops) == 1
            and isinstance(test.ops[0], (ast.Eq, ast.Is, ast.LtE, ast.GtE))
            and ast.dump(test.left) == ast.dump(test.comparators[0]))


def _assert_weakened(old: _Nodes, new: _Nodes) -> bool:
    def truthy(nodes: _Nodes) -> Counter[str]:
        return Counter(ast.dump(node.test) for node in nodes
                       if isinstance(node, ast.Assert) and _always_true(node.test))

    added = truthy(new) - truthy(old)
    if any(isinstance(node, ast.Assert) and _truthy_tuple(node.test) and ast.dump(node.test) in added
           for node in new):
        return True
    return bool(added) and sum(added.values()) > _assert_count(new) - _assert_count(old)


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


def _changes(old: _Nodes, new: _Nodes, previous_aliases: dict[str, str],
             aliases: dict[str, str]) -> Iterator[tuple[str, str]]:
    for item in Counter(_skips(new, aliases)) - Counter(_skips(old, previous_aliases)):
        yield "SKIP_OR_XFAIL_ADDED", item
    for item in Counter(_reruns(new, aliases)) - Counter(_reruns(old, previous_aliases)):
        yield "RERUN_ADDED", item
    if _is_test(new):
        for item in Counter(_broad_exceptions(new)) - Counter(_broad_exceptions(old)):
            yield "BROAD_EXCEPT_ADDED", item
        previous, count = _assert_count(old), _assert_count(new)
        if count < previous:
            yield "ASSERT_COUNT_DROP", f"{previous} to {count}"
    if _assert_weakened(old, new):
        yield "ASSERT_WEAKENED", "added an apparently always-true assertion"
    yield from _check_tolerances(old, new)


def _removed_tests(old: dict[str, _Nodes], new: dict[str, _Nodes]) -> Iterator[str]:
    for name, nodes in old.items():
        if _is_test(nodes) and not _is_test(new.get(name, [])):
            yield name


def _hooks(tree: ast.Module) -> Counter[tuple[str, str]]:
    hooks: Counter[tuple[str, str]] = Counter()
    for node in ast.walk(tree):
        if isinstance(node, _Function) and node.name.startswith("pytest_"):
            hooks[node.name, ast.dump(node)] += 1
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                for name in ast.walk(target):
                    if isinstance(name, ast.Name) and name.id in {"collect_ignore", "collect_ignore_glob"}:
                        hooks[name.id, ast.dump(node)] += 1
    return hooks


def _file_reasons(path: str, before: str, after: str) -> Iterator[Reason]:
    try:
        old_tree = ast.parse(before)
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        old_tree = ast.Module(body=[], type_ignores=[])
    new_tree = ast.parse(after)
    if PurePosixPath(path).name == "conftest.py":
        for name, _ in _hooks(new_tree) - _hooks(old_tree):
            yield Reason("HOOK_ADDED", path, name)
    old, new = _scopes(old_tree), _scopes(new_tree)
    previous_aliases, aliases = _aliases(old_tree), _aliases(new_tree)
    for name in _removed_tests(old, new):
        yield Reason("TEST_REMOVED", path, name)
    for name, nodes in new.items():
        for code, detail in _changes(old.get(name, []), nodes, previous_aliases, aliases):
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
