import json
from contextlib import closing
from pathlib import Path

import pytest

from nightshift.case import StageConfig, StageRecord, _load_stage, main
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
    db.parent.mkdir()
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


def test_cli_case_creates_missing_ledger_parent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "state" / "demo" / "ledger.sqlite3"
    assert not db.parent.exists()
    main(_args(db, "sort"), executor=FakeExecutor(db.parent, 1, *([0] * 60)))
    assert json.loads(capsys.readouterr().out)["decision"] == "verified"
    assert db.is_file()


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


@pytest.mark.parametrize(("patch", "expected"), [("sort", "verified"), ("skip", "rejected")])
def test_stages(tmp_path: Path, capsys: pytest.CaptureFixture[str], patch: str, expected: str) -> None:
    db = tmp_path / "case.sqlite3"
    common = ["--db", str(db), "--job", "demo"]
    baseline = ["baseline", *common, "--repo", str(DEMO), "--test", TARGET,
                "--image", "img", "--baseline-n", "2", "--hashseed-random"]
    candidate = ["candidate", *common, "--patch", str(DEMO / "patches" / patch), "--candidate-n", "59"]
    decide = ["decide", *common]
    with pytest.raises(ValueError, match="baseline not complete"):
        main(candidate)
    fake = FakeExecutor(tmp_path, 1, 0, *([0] * 59))
    results = []
    for stage in (baseline, candidate, decide):
        main(stage, executor=fake)
        results.append(json.loads(capsys.readouterr().out))
        main(stage, executor=FakeExecutor(tmp_path))
        assert json.loads(capsys.readouterr().out) == results[-1]
    assert results[0]["failed"] == 1
    assert results[1]["summary"]["passed"] == (59 if patch == "sort" else 0)
    assert results[2]["decision"] == expected
    with closing(open_ledger(db)) as conn:
        assert [job["status"] for job in list_jobs(conn)] == [expected]
    with pytest.raises(ValueError, match="inputs changed"):
        main([*candidate[:-1], "60"], executor=fake)


def test_engineer_evidence_and_escalation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "case.sqlite3"
    common = ["--db", str(db), "--job", "demo"]
    baseline = ["baseline", *common, "--repo", str(DEMO), "--test", TARGET, "--image", "img",
                "--baseline-n", "3", "--hashseed-random", "--include-failure-tail"]

    class Failures(FakeExecutor):
        def run(self, argv: list[str], timeout_s: int) -> ExecResult:
            code = super().run(argv, timeout_s).returncode
            return ExecResult(code, "x" * 2500, f"trial {len(self.calls)}", False)

    for worker in (Failures(tmp_path, 1, 1, 0), FakeExecutor(tmp_path)):
        main(baseline, executor=worker)
        tail = json.loads(capsys.readouterr().out)["failure_tail"]
        assert len(tail) == 2000 and tail.endswith("trial 2")
    main(["decide", *common, "--engineer-failed", "timeout"])
    assert json.loads(capsys.readouterr().out)["decision"] == "needs_human"
    with closing(open_ledger(db)) as conn:
        assert list_jobs(conn)[0]["status"] == "needs_human"


def test_stage_record_round_trip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "case.sqlite3"
    main(["baseline", "--db", str(db), "--job", "demo", "--repo", str(DEMO),
          "--test", TARGET, "--image", "img", "--baseline-n", "2", "--hashseed-random"],
         executor=FakeExecutor(tmp_path, 1, 0))
    baseline = capsys.readouterr().out.strip()
    with closing(open_ledger(db)) as conn:
        job, encoded = conn.execute("SELECT job, config FROM stages").fetchone()
        digest = json.loads(encoded)[5]
        config = StageConfig(str(DEMO), TARGET, "img", 2, True, digest, False)
        expected = StageRecord(job, "demo", config, baseline, None, None)
        assert _load_stage(conn, job) == expected
        assert _load_stage(conn, "demo") == expected


def test_interrupted_stages(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "case.sqlite3"
    common = ["--db", str(db), "--job", "interrupted"]
    baseline = ["baseline", *common, "--repo", str(DEMO), "--test", TARGET,
                "--image", "img", "--baseline-n", "2", "--hashseed-random"]
    candidate = ["candidate", *common, "--patch", str(DEMO / "patches/sort"), "--candidate-n", "2"]
    for stage, kind in ((baseline, "baseline"), (candidate, "candidate")):
        with pytest.raises(KeyboardInterrupt):
            main(stage, executor=FakeExecutor(tmp_path, 1 if kind == "baseline" else 0))
        with pytest.raises(ValueError, match="not complete"):
            main(["decide", *common])
        resumed = FakeExecutor(tmp_path, 0)
        main(stage, executor=resumed)
        assert resumed.calls == [(kind, 1)]
        capsys.readouterr()
    main(["decide", *common])
    assert json.loads(capsys.readouterr().out)["decision"] == "unproven"


@pytest.mark.parametrize("seed", [-1, 2**32, True, "1 --help"])
def test_invalid_seed(tmp_path: Path, seed: int | str) -> None:
    with pytest.raises(ValueError, match="hashseed"):
        TrialSpec(tmp_path, TARGET, "img", 1, "baseline", "case", hashseed=seed)
