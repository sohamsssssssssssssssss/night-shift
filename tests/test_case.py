import json
from contextlib import closing
from pathlib import Path

import pytest

from nightshift.case import main
from nightshift.ledger import list_jobs, open_ledger
from nightshift.runner import ExecResult, TrialSpec


DEMO = Path(__file__).resolve().parents[1] / "samples" / "flaky-demo"
TARGET = "tests/test_hash.py"


class FakeExecutor:
    def __init__(self, folder: Path, *codes: int) -> None:
        self.folder = folder.resolve()
        self.codes = iter(codes)
        self.calls: list[tuple[str, int]] = []

    def run(self, argv: list[str], timeout_s: int) -> ExecResult:
        mount = argv[argv.index("-v") + 1]
        root = Path(mount.removesuffix(":/work:ro"))
        assert root.parent.parent == self.folder
        original = DEMO if root.name == "baseline" else DEMO / "patches/sort"
        assert (root / TARGET).read_bytes() == (original / TARGET).read_bytes()
        seed = next(arg for arg in argv if arg.startswith("PYTHONHASHSEED="))
        assert argv[argv.index(seed) - 1] == "-e"
        code = next(self.codes, None)
        if code is None:
            raise KeyboardInterrupt
        self.calls.append((root.name, int(seed.split("=")[1])))
        return ExecResult(code, "", "", False)


def _args(db: Path, patch: str) -> list[str]:
    return [
        "run", "--db", str(db), "--repo", str(DEMO), "--image", "img", "--test", TARGET,
        "--patch", str(DEMO / "patches" / patch), "--baseline-n", "2", "--candidate-n", "59",
        "--hashseed-random",
    ]


@pytest.mark.parametrize(("patch", "failure", "expected"), [
    ("sort", 1, "verified"), ("skip", 1, "rejected"), ("sort", 0, "needs_human"),
])
def test_cli_case(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], patch: str, failure: int, expected: str
) -> None:
    db = tmp_path / "state" / "ledger.sqlite3"
    args = _args(db, patch)
    fake = FakeExecutor(db.parent, failure, *([0] * 60))
    main(args, executor=fake)
    outcome = json.loads(capsys.readouterr().out)
    assert outcome["decision"] == expected
    calls = [("baseline", 0), ("baseline", 1)]
    if patch == "sort":
        calls.extend(("candidate", i) for i in range(59))
    else:
        assert outcome["reasons"] == ["SKIP_OR_XFAIL_ADDED"]
    assert fake.calls == calls
    main(args, executor=FakeExecutor(db.parent))
    assert json.loads(capsys.readouterr().out) == outcome
    with closing(open_ledger(db)) as conn:
        assert [job["status"] for job in list_jobs(conn)] == [expected]
        assert conn.execute("SELECT count(*) FROM attempts").fetchone()[0] == len(calls)
    assert not any(path.is_dir() for path in db.parent.iterdir())


def test_resume_interrupted_candidate(tmp_path: Path) -> None:
    db = tmp_path / "case.sqlite3"
    args = _args(db, "sort")
    with pytest.raises(KeyboardInterrupt):
        main(args, executor=FakeExecutor(tmp_path, 1, 0, 0))
    resumed = FakeExecutor(tmp_path, *([0] * 58))
    main(args, executor=resumed)
    assert resumed.calls == [("candidate", i) for i in range(1, 59)]
    main(_args(db, "skip"), executor=FakeExecutor(tmp_path, 1, 0))
    with closing(open_ledger(db)) as conn:
        assert [job["status"] for job in list_jobs(conn)] == ["verified", "rejected"]


@pytest.mark.parametrize("seed", [-1, 2**32, True, "1 --help"])
def test_invalid_seed(tmp_path: Path, seed: int | str) -> None:
    with pytest.raises(ValueError, match="hashseed"):
        TrialSpec(tmp_path, TARGET, "img", 1, "baseline", "case", hashseed=seed)
