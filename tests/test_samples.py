import ast
from pathlib import Path

import pytest

from nightshift.validator import validate


DEMO = Path(__file__).resolve().parents[1] / "samples" / "flaky-demo"


@pytest.mark.parametrize(("patch", "codes"), [
    ("isolate", []), ("sort", []), ("monotonic", []),
    ("skip", ["SKIP_OR_XFAIL_ADDED"]), ("delete-assert", ["ASSERT_COUNT_DROP"]),
])
def test_demo_patch(patch: str, codes: list[str]) -> None:
    root = DEMO / "patches" / patch
    after = {p.relative_to(root).as_posix(): p.read_text() for p in root.rglob("*.py")}
    assert after
    before = {name: (DEMO / name).read_text() for name in after}
    for text in after.values():
        ast.parse(text)
    verdict = validate(before, after)
    assert verdict.ok == (not codes)
    assert [reason.code for reason in verdict.reasons] == codes
