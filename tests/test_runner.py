import json
import os
import subprocess
import sys
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

import pytest

from nightshift.ledger import create_job, open_ledger
from nightshift.runner import (
    DockerExecutor,
    ExecResult,
    TrialSpec,
    TrialSummary,
    docker_available,
    run_trials,
)
from nightshift.runner_cli import main


class FakeExecutor:
    def __init__(self, *results: ExecResult) -> None:
        self.results = iter(results)
        self.calls: list[tuple[list[str], int]] = []

    def run(self, argv: list[str], timeout_s: int) -> ExecResult:
        self.calls.append((argv, timeout_s))
        result = next(self.results, None)
        if result is None:
            raise KeyboardInterrupt
        return result


PASS = ExecResult(0, "", "", False)
FAIL = ExecResult(1, "", "", False)
TIMEOUT = ExecResult(0, "", "", True)


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ([PASS, PASS], TrialSummary(2, 0, 0, 0, 2)),
        ([FAIL, PASS, FAIL], TrialSummary(1, 2, 0, 0, 3)),
        ([TIMEOUT], TrialSummary(0, 0, 1, 0, 1)),
        ([ExecResult(5, "", "", False)], TrialSummary(0, 0, 1, 0, 1)),
        ([ExecResult(125, "", "", False)], TrialSummary(0, 0, 1, 0, 1)),
    ],
)
def test_outcomes(tmp_path: Path, results: list[ExecResult], expected: TrialSummary) -> None:
    spec = TrialSpec(tmp_path, "test_a.py", "img", len(results), "candidate", "b1")
    with closing(open_ledger(":memory:")) as db:
        job = create_job(db, str(tmp_path), spec.test_id)
        assert run_trials(db, job, spec, FakeExecutor(*results)) == expected
        rows = db.execute("SELECT passed, failed, outcome FROM attempts").fetchall()
        assert len(rows) == expected.total
        assert sum(row["passed"] for row in rows) == expected.passed
        assert sum(row["failed"] for row in rows) == expected.failed
        assert sum(row["outcome"] == "errored" for row in rows) == expected.errored


def test_resume_after_interrupt(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite3"
    spec = TrialSpec(tmp_path, "test_a.py", "img", 10, "baseline", "b1")
    with closing(open_ledger(path)) as db:
        job = create_job(db, str(tmp_path), spec.test_id)
        with pytest.raises(KeyboardInterrupt):
            run_trials(db, job, spec, FakeExecutor(PASS, FAIL, TIMEOUT, PASS, PASS, PASS))
    with closing(open_ledger(path)) as db:
        resumed = FakeExecutor(PASS, PASS, FAIL, PASS)
        assert run_trials(db, job, spec, resumed) == TrialSummary(7, 2, 1, 6, 10)
        assert len(resumed.calls) == 4
        keys = db.execute("SELECT idempotency_key FROM attempts ORDER BY id")
        assert [row[0] for row in keys] == [f"{job}:baseline:b1:{i}" for i in range(10)]
        assert run_trials(db, job, spec, FakeExecutor()) == TrialSummary(7, 2, 1, 10, 10)


def test_isolation(tmp_path: Path) -> None:
    spec = TrialSpec(tmp_path, "test_a.py::test_a", "img", 1, "baseline", "b1", 30, "1g", "1")
    fake = FakeExecutor(PASS)
    with closing(open_ledger(":memory:")) as db:
        run_trials(db, create_job(db, str(tmp_path), spec.test_id), spec, fake)
    argv = [
        "docker", "run", "--rm", "--network", "none", "--memory", "1g", "--cpus", "1",
        "--read-only", "--tmpfs", "/tmp", "-v", f"{tmp_path}:/work:ro", "-w", "/work",
        "img", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", spec.test_id,
    ]
    assert fake.calls == [(argv, 30)]
    with patch("subprocess.run", return_value=subprocess.CompletedProcess(argv, 0, b'a' * 2001, b'err')) as run:
        assert DockerExecutor().run(argv, 30) == ExecResult(0, "a" * 2000, "err", False)
        assert isinstance(run.call_args.args[0], list)
        assert not run.call_args.kwargs.get("shell", False)
        assert run.call_args.kwargs["timeout"] == 30


def test_timeout_kills_container() -> None:
    def simulate(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if argv[1] == "run":
            Path(argv[argv.index("--cidfile") + 1]).write_text("abc")
            raise subprocess.TimeoutExpired(argv, 1, output=b"partial")
        return subprocess.CompletedProcess(argv, 0)

    with patch("subprocess.run", side_effect=simulate) as run:
        result = DockerExecutor().run(["docker", "run", "img"], 1)
        assert result.timed_out and result.stdout_tail == "partial"
        assert run.call_args.args[0] == ["docker", "kill", "abc"]


def test_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "ledger.sqlite3"
    with closing(open_ledger(path)) as db:
        job = create_job(db, str(tmp_path), "test_a.py")
    monkeypatch.setattr(sys, "argv", [
        "runner_cli", "--db", str(path), "--job", str(job), "--repo", str(tmp_path),
        "--test", "test_a.py", "--image", "img", "-n", "1", "--kind", "baseline", "--batch", "b1",
    ])
    with patch.object(DockerExecutor, "run", return_value=PASS):
        main()
    assert json.loads(capsys.readouterr().out) == asdict(TrialSummary(1, 0, 0, 0, 1))


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason="Docker unavailable")
def test_docker_trial(tmp_path: Path) -> None:
    image = os.environ.get("NIGHTSHIFT_TEST_IMAGE", "nightshift-pytest:latest")
    inspect = subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=10)
    if inspect.returncode:
        pytest.skip("Set NIGHTSHIFT_TEST_IMAGE to a local image containing Python and pytest")
    (tmp_path / "test_a.py").write_text("def test_a():\n    assert 1 + 1 == 2\n")
    spec = TrialSpec(tmp_path, "test_a.py::test_a", image, 1, "baseline", "b1")
    with closing(open_ledger(":memory:")) as db:
        job = create_job(db, str(tmp_path), spec.test_id)
        assert run_trials(db, job, spec) == TrialSummary(1, 0, 0, 0, 1)
