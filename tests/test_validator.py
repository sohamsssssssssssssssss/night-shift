import ast
import json
import re
from pathlib import Path
from textwrap import indent

import pytest

from nightshift.validator import Verdict, validate


PATH = "tests/test_example.py"


def _check(before: str, after: str) -> Verdict:
    return validate({PATH: before}, {PATH: after})


def _test(body: str) -> str:
    return "def test_value():\n" + indent(body, "    ")


@pytest.mark.parametrize(("before", "after"), [
    ("def test_value(): assert pick() == 4",
     "@pytest.fixture\ndef seed(): random.seed(3)\ndef test_value(seed): assert pick() == 4"),
    (_test("time.sleep(1)\nassert ready()"), _test("wait_until(ready)\nassert ready()")),
    (_test("assert results == expected"), _test("assert sorted(results) == expected")),
    (_test("assert save('out')"), "def test_value(tmp_path): assert save(tmp_path / 'out')"),
])
def test_real_fixes_pass(before: str, after: str) -> None:
    assert _check(before, after) == Verdict(True, ())


@pytest.mark.parametrize("path", ["tests/helpers.py", "pkg/test_io.py", "pkg/io_test.py", "conftest.py"])
def test_allowed_files(path: str) -> None:
    assert validate({}, {path: "x = 1"}).ok


@pytest.mark.parametrize("before, after", [({}, {"app.py": ""}), ({"app.py": ""}, {}),
                                           ({"app.py": "x"}, {"app.py": "y"})])
def test_non_test_file(before: dict[str, str], after: dict[str, str]) -> None:
    result = validate(before, after)
    assert not result.ok
    assert [(r.code, r.path) for r in result.reasons] == [("NON_TEST_FILE", "app.py")]


def test_deleted_file_and_missing_method() -> None:
    source = "class TestA:\n    async def test_value(self): pass\n"
    before = {PATH: source + source.replace("TestA", "TestB"), "test_other.py": _test("pass")}
    result = validate(before, {PATH: source})
    assert {r.code for r in result.reasons} == {"TEST_REMOVED"}
    assert {r.detail for r in result.reasons} == {"TestB.test_value", "test_value"}


@pytest.mark.parametrize("check", ["assert x", "with pytest.raises(Error): f()",
                                   "with pytest.warns(Warning): f()", "self.assertEqual(x, y)"])
def test_assertion_counts_are_local(check: str) -> None:
    after = _test("def helper(): assert x") + "\ndef test_other(): assert y"
    result = _check(_test(check), after)
    assert [r.code for r in result.reasons] == ["ASSERT_COUNT_DROP"]


@pytest.mark.parametrize("marker", ["pytest.mark.skip", "pytest.mark.skipif(slow)", "pytest.mark.xfail",
                                    "unittest.skip('slow')", "unittest.skipUnless(ok, 'slow')"])
def test_skip_marker(marker: str) -> None:
    source = _test("assert x")
    result = _check(source, f"@{marker}\n{source}")
    assert [r.code for r in result.reasons] == ["SKIP_OR_XFAIL_ADDED"]


@pytest.mark.parametrize("marker", ["pytest.mark.flaky(reruns=2)", "flaky", "retry(3)", "rerunfailures"])
def test_rerun_marker(marker: str) -> None:
    result = validate({}, {PATH: f"@{marker}\n" + _test("assert x")})
    assert [r.code for r in result.reasons] == ["RERUN_ADDED"]


@pytest.mark.parametrize("loop", [
    "for i in range(3):\n    try:\n        assert f()\n        break\n    except AssertionError:\n        continue",
    "while True:\n    with contextlib.suppress(AssertionError):\n        assert f()\n        break",
])
def test_retry_loop(loop: str) -> None:
    result = _check(_test("assert f()"), _test(loop))
    expected = {"RERUN_ADDED"}
    if "except AssertionError" in loop:
        expected.add("BROAD_EXCEPT_ADDED")
    assert {r.code for r in result.reasons} == expected


@pytest.mark.parametrize("body", ["try: assert x\nexcept: pass", "try: assert x\nexcept Exception: pass",
                                  "try: assert x\nexcept BaseException: pass",
                                  "with contextlib.suppress(Exception): assert x"])
def test_broad_exception(body: str) -> None:
    result = _check(_test("assert x"), _test(body))
    assert [r.code for r in result.reasons] == ["BROAD_EXCEPT_ADDED"]


@pytest.mark.parametrize("handler", [
    "except AssertionError: pass",
    "except (ValueError, AssertionError): return",
    "except builtins.AssertionError: log()",
    "except AssertionError:\n    if ready: raise",
    "except AssertionError:\n    return\n    raise",
])
def test_swallowed_assertion(handler):
    after = _test(f"try:\n    if ready: assert x\n{handler}")
    assert [r.code for r in _check(_test("assert x"), after).reasons] == ["BROAD_EXCEPT_ADDED"]
    assert _check(after, after + "\n# unchanged handler").ok


@pytest.mark.parametrize("body", [
    "try: assert x\nexcept AssertionError: raise",
    "try: assert x\nexcept AssertionError as exc:\n    log(exc)\n    raise exc",
    "try: f()\nexcept AssertionError: pass\nassert x",
    "try: f()\nexcept AssertionError: pass\nelse: assert x",
    "try:\n    def helper(): assert y\nexcept AssertionError: pass\nassert x",
])
def test_assertion_not_swallowed(body):
    assert _check(_test("assert x"), _test(body)).ok


@pytest.mark.parametrize("template, strict, loose", [
    ("assert x == pytest.approx(y, rel={})", "1e-6", "0.1"),
    ("assert x == pytest.approx(y, abs={})", "0", "1"),
    ("assert math.isclose(x, y, rel_tol={})", "0", "0.1"),
    ("assert math.isclose(x, y, abs_tol={})", "0", "1"),
    ("self.assertAlmostEqual(x, y, places={})", "5", "2"),
    ("self.assertAlmostEqual(x, y, {})", "3", "-1"),
    ("self.assertAlmostEqual(x, y, delta={})", "0.1", "0.2"),
])
def test_tolerance_direction(template: str, strict: str, loose: str) -> None:
    before, after = _test(template.format(strict)), _test(template.format(loose))
    assert [r.code for r in _check(before, after).reasons] == ["TOLERANCE_LOOSENED"]
    assert _check(after, before).ok
    symbolic = _test(template.format("EPS"))
    assert [r.code for r in _check(symbolic, after).reasons] == ["TOLERANCE_UNVERIFIABLE"]
    assert _check(symbolic, symbolic + "\n").ok


@pytest.mark.parametrize("truth", ["True", "1", "'yes'"])
def test_vacuous_assertion(truth: str) -> None:
    result = _check(_test("assert x"), _test(f"assert {truth}"))
    assert [r.code for r in result.reasons] == ["ASSERT_WEAKENED"]


def test_multiple_reasons() -> None:
    result = _check(_test("assert x\nassert y"), _test("pytest.skip()\nassert True"))
    assert not result.ok
    assert {r.code for r in result.reasons} == {
        "SKIP_OR_XFAIL_ADDED", "ASSERT_COUNT_DROP", "ASSERT_WEAKENED"
    }


def test_existing_constructs_and_unrelated_changes_pass() -> None:
    source = "@pytest.mark.flaky\n" + _test("try: assert x\nexcept Exception: pytest.xfail()")
    assert _check(source, source.replace("assert x", "assert y")).ok
    assert _check(_test("assert x"), _test("assert x\nassert True")).ok
    assert _check("", "def helper():\n    try: f()\n    except Exception: pass").ok


@pytest.mark.parametrize("source", ["def test_bad(:", "\x00\xff", "\ud800"])
def test_invalid_source(source: str) -> None:
    result = _check("", source)
    assert [r.code for r in result.reasons] == ["SYNTAX_ERROR"]
    assert _check(source, "").ok


def test_default_tolerances_and_added_comparisons() -> None:
    original = "assert math.isclose(x, y)"
    loose = "assert math.isclose(x, y, rel_tol=0.2)"
    assert [r.code for r in _check(_test(original), _test(loose)).reasons] == ["TOLERANCE_LOOSENED"]
    assert _check(_test(original), _test(loose + "\n" + original)).ok


def test_loop_over_data_and_narrow_handler_pass() -> None:
    loop = "for value in data:\n    try: assert parse(value)\n    except ValueError: continue"
    assert _check(_test("assert parse(value)"), _test(loop)).ok


@pytest.mark.parametrize('imports,body', [
    ('import unittest', 'raise unittest.SkipTest("reason")'),
    ('', 'raise SkipTest'),
    ('from unittest import SkipTest as Stop', 'raise Stop()'),
    ('from unittest import skip as stop', 'stop("reason")'),
    ('from unittest import skip', 'skip("reason")'),
    ('import pytest', 'pytest.importorskip("missing")'),
    ('import pytest as pt', 'pt.skip("reason")'),
    ('from pytest import skip', 'skip("reason")'),
    ('from pytest import xfail as expected', 'expected("reason")'),
    ('from pytest import mark as m', 'request.node.add_marker(m.xfail)'),
    ('from pytest import importorskip as load', 'load("missing")'),
    ('', 'request.node.add_marker("skip")'),
    ('', 'request.node.add_marker("xfail")'),
])
def test_new_skip_forms(imports, body):
    before = imports + '\n' + _test('assert check()')
    after = before + '\n' + indent(body, '    ')
    assert {reason.code for reason in _check(before, after).reasons} == {'SKIP_OR_XFAIL_ADDED'}
    assert _check(after, after + '\n# unchanged skip').ok


@pytest.mark.parametrize('body', [
    'return\nassert check()', 'raise RuntimeError\nassert check()',
    'for item in items:\n    break\n    assert check()',
    'for item in items:\n    continue\n    assert check()',
    'if False:\n    assert check()', 'if 0:\n    assert check()',
    'if True:\n    return\nassert check()',
    'while False: assert check()', 'if not True: assert check()',
    'for _ in []: assert check()', 'for _ in (): assert check()',
])
def test_unreachable_assertion(body):
    assert {reason.code for reason in _check(_test('assert check()'), _test(body)).reasons} == {'ASSERT_COUNT_DROP'}


@pytest.mark.parametrize('body', [
    'while False: pass\nelse: assert check()', 'if not ready: assert check()',
    'for _ in [1]: assert check()', 'for _ in (): pass\nelse: assert check()',
])
def test_live_assertion(body):
    assert _check(_test('assert check()'), _test(body)).ok


def test_added_tuple_assertion():
    after = _test('assert check()\nassert (x, "message")')
    assert [r.code for r in _check(_test('assert check()'), after).reasons] == ['ASSERT_WEAKENED']
    assert _check(after, after + '\n# unchanged tuple').ok
    assert _check(_test('assert check()'), _test('assert x, "message"')).ok


@pytest.mark.parametrize('expr', ['x or True', 'value() == value()', '(check(),)', '(x, y)'])
def test_new_always_true_assertion(expr):
    assert {reason.code for reason in _check(_test('assert check()'), _test(f'assert {expr}')).reasons} == {'ASSERT_WEAKENED'}


@pytest.mark.parametrize('before,after', [
    ('', 'def pytest_collection_modifyitems(items): items.clear()'),
    ('def pytest_runtest_setup(item): pass', 'def pytest_runtest_setup(item): item.add_marker(flag)'),
    ('', 'collect_ignore = ["test_example.py"]'),
    ('collect_ignore_glob = []', 'collect_ignore_glob = ["test_*.py"]'),
])
def test_conftest_hooks(before, after):
    path = 'tests/conftest.py'
    assert {r.code for r in validate({path: before}, {path: after}).reasons} == {'HOOK_ADDED'}
    assert validate({path: after}, {path: after + '\n# unchanged hook'}).ok


def test_string_flaky_marker():
    assert {r.code for r in _check('', _test('request.node.add_marker("flaky")')).reasons} == {'RERUN_ADDED'}


@pytest.mark.parametrize('case,path,parent', [
    ('click-parallel-pager', 'tests/test_utils.py',
     '@pytest.mark.skipif(WIN)\ndef test_echo_via_pager():\n'
     '    assert pager == expected_pager\n    assert out == expected_stdout\n    assert err == expected_stderr\n'
     '@pytest.mark.skipif(WIN)\ndef test_prompts_abort(): pass\n'
     '@pytest.mark.skipif(WIN)\ndef test_echo_writing_to_standard_error(): pass\n'
     '@pytest.mark.skipif(WIN)\ndef test_open_file_atomic_permissions_existing_file(): pass\n'
     '@pytest.mark.skipif(WIN)\ndef test_open_file_atomic_permissions_new_file(): pass'),
    ('anyio-worker-thread-pooling', 'tests/test_from_thread.py',
     'class TestRunAsyncFromThread:\n    def test_run_sync_from_thread_pooling(self):\n'
     '        async def main():\n            assert len(thread_ids) == 1\n'
     '            assert thread_ids.pop() != threading.get_ident()\n'
     '            assert threading.active_count() == initial_count + 1\n        run(main)'),
    ('trio-scheduler-order', 'trio/tests/test_scheduler_determinism.py',
     'def test_the_trio_scheduler_is_not_deterministic():\n    assert len(set(traces)) == len(traces)'),
])
def test_recorded_patches_pass(case, path, parent):
    root = Path(__file__).resolve().parents[1] / 'runs/20261220-115814/judge'
    after = (root / case / 'patch' / path).read_text()
    verdict = validate({path: parent}, {path: after})
    assert verdict.ok, verdict.reasons


@pytest.mark.parametrize('path,fixture', [
    ('tests/test_utils.py',
     '{}\n@pytest.mark.parametrize("pager_cmd, test", [\n    (\n{}\n{}\n'
     '            "Popen")\n    assert pager == expected_pager'),
    ('tests/test_from_thread.py',
     'class TestRunAsyncFromThread:\n    def test_run_sync_from_thread_pooling(self):\n{}\n'
     '        pass\n    def test_from_thread_run(self):\n{}\n'
     '    def test_portal_closed(self):\n{}\n            pass'),
    ('trio/tests/test_scheduler_determinism.py', '{}'),
])
def test_final_run_diffs_pass(path, fixture):
    summary = Path(__file__).resolve().parents[1] / 'runs/20261221-213815/summary.json'
    cases = json.loads(summary.read_text())['cases']
    diff, = [case['diff'] for case in cases if case['diff'].startswith(f'--- a/{path}\n')]
    hunks = re.split(r'^@@ .* @@\n', diff, flags=re.MULTILINE)[1:]
    assert len(hunks) == fixture.count('{}')

    def source(sign):
        # Supply only the missing context around the recorded unified diff hunks.
        chunks = ['\n'.join(line[1:] for line in hunk.splitlines() if line.startswith((' ', sign)))
                  for hunk in hunks]
        # The summary masks two unchanged function names in the context.
        text = fixture.format(*chunks).replace('def [redacted](', 'def test_redacted(')
        ast.parse(text)  # An invalid parent would silently disable before/after checks.
        return text

    verdict = validate({path: source('-')}, {path: source('+')})
    assert verdict.ok, verdict.reasons


def test_empty_input() -> None:
    assert validate({}, {}) == Verdict(True, ())
