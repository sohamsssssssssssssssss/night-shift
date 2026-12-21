import json
import os
import subprocess
import sys
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

import pytest

from nightshift.ledger import create_job, open_ledger
from nightshift.runner import (
    DockerExecutor,
    ExecResult,
    TrialSpec,
    TrialSummary,
    _docker_binary,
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


PASS = ExecResult(0, "1 passed in 0.01s", "", False)
FAIL = ExecResult(1, "", "", False)
TIMEOUT = ExecResult(0, "", "", True)


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ([PASS, PASS], TrialSummary(2, 0, 0, 0, 2)),
        ([ExecResult(0, 'bringing up nodes...\n\x1b[32m. [100%]\x1b[0m\n'
                        '\x1b[32m1 passed, 2 warnings in 60.01s (0:01:00)\x1b[0m', '', False)],
         TrialSummary(1, 0, 0, 0, 1)),
        ([ExecResult(0, '=== 1 passed in 0.01s ===\n', '', False)], TrialSummary(1, 0, 0, 0, 1)),
        *[([ExecResult(0, stdout, '1 passed in 0.01s', False)], TrialSummary(0, 0, 1, 0, 1))
          for stdout in ['', 'no tests ran in 0.01s', '1 passed in 0.01s\n1 skipped in 0.01s',
                         *(f'1 passed, 1 {kind} in 0.01s' for kind in
                           ('skipped', 'xfailed', 'xpassed', 'deselected', 'rerun', 'reruns'))]],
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


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("image", "--help"),
        ("image", "Invalid/name:latest"),
        ("image", "img@sha256:1234"),
        ("image", "img\n"),
        ("test_id", "-version.py"),
        ("test_id", "test file.py"),
        ("test_id", "test_file.py\x00"),
        ("test_id", "test_file.py::test_case[x;y]"),
        ("test_id", "test_file.py:test_case"),
        ("memory", "--privileged"),
        ("memory", "2gb"),
        ("memory", "٢g"),
        ("cpus", "-1"),
        ("cpus", "1e3"),
        ("cpus", "2\n"),
    ],
)
def test_invalid_spec(tmp_path: Path, field: str, value: str) -> None:
    spec = TrialSpec(tmp_path, "test_a.py", "img", 1, "baseline", "b1")
    with pytest.raises(ValueError, match=field):
        replace(spec, **{field: value})


def test_invalid_repo_dirs(tmp_path: Path) -> None:
    spec = TrialSpec(tmp_path, "test_a.py", "img", 1, "baseline", "b1")
    file = tmp_path / "file"
    file.touch()
    unsafe = tmp_path / "repo:extra"
    unsafe.mkdir()
    for path in (tmp_path / "missing", file, unsafe, tmp_path / "bad\x00name"):
        with pytest.raises(ValueError, match="repo_dir"):
            replace(spec, repo_dir=path)


@pytest.mark.parametrize("suffix", [":Build-42", "@sha256:" + "a1" * 32, ""])
def test_valid_spec(tmp_path: Path, suffix: str) -> None:
    target = tmp_path / "repo with spaces"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    spec = TrialSpec(
        link, "tests/test_a.py::TestClass::test_case[a-1,b=2]",
        f"registry.example:5000/team/my_image{suffix}", 1, "baseline", "b1",
        memory="1.5g", cpus="0.5",
    )
    assert spec.repo_dir == target.resolve()
    assert f"{target.resolve()}:/work:ro" in DockerExecutor.argv(spec)


@pytest.fixture
def docker_path(tmp_path: Path) -> str:
    binary = tmp_path / "docker"
    binary.touch()
    return str(binary.resolve())


def test_docker_binary_resolution(docker_path: str) -> None:
    _docker_binary.cache_clear()
    try:
        with patch("shutil.which", return_value=None), patch("subprocess.run") as run:
            assert not docker_available()
            with pytest.raises(FileNotFoundError, match="Docker executable not found"):
                _docker_binary()
            run.assert_not_called()
        with patch("shutil.which", return_value=docker_path) as which:
            assert _docker_binary() == _docker_binary() == docker_path
            which.assert_called_once_with("docker")
    finally:
        _docker_binary.cache_clear()


def test_isolation(tmp_path: Path, docker_path: str) -> None:
    spec = TrialSpec(tmp_path, "test_a.py::test_a", "img", 1, "baseline", "b1", 30, "1g", "1")
    fake = FakeExecutor(PASS)
    with closing(open_ledger(":memory:")) as db:
        run_trials(db, create_job(db, str(tmp_path), spec.test_id), spec, fake)
    argv = [
        "docker", "run", "--rm", "--network", "none", "--memory", "1g", "--cpus", "1",
        "--read-only", "--tmpfs", "/scratch:rw,noexec,nosuid,size=256m",
        "-e", "TMPDIR=/scratch", "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-v", f"{tmp_path.resolve()}:/work:ro", "-w", "/work",
        "img", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--", spec.test_id,
    ]
    assert fake.calls == [(argv, 30)]
    completed = subprocess.CompletedProcess(argv, 0, b"a" * 2001, b"err")
    with (
        patch("nightshift.runner._docker_binary", return_value=docker_path),
        patch("subprocess.run", return_value=completed) as run,
    ):
        executor = DockerExecutor(spec)
        with pytest.raises(ValueError, match="validated trial spec"):
            executor.run([*argv, "extra"], 30)
        run.assert_not_called()
        assert executor.run(argv, 30) == ExecResult(0, "a" * 2000, "err", False)
        actual = run.call_args.args[0]
        assert isinstance(actual, list)
        assert actual[:3] == [docker_path, "run", "--name"]
        assert actual[4:] == argv[2:]
        assert not run.call_args.kwargs.get("shell", False)
        assert run.call_args.kwargs["timeout"] == 30


def test_timeout_kills_container(tmp_path: Path, docker_path: str) -> None:
    spec = TrialSpec(tmp_path, "test_a.py", "img", 1, "baseline", "b1")
    argv = DockerExecutor.argv(spec)
    with (
        patch("nightshift.runner._docker_binary", return_value=docker_path),
        patch("subprocess.run", side_effect=[
            subprocess.TimeoutExpired(argv, 1, output=b"partial"),
            subprocess.CompletedProcess([], 0),
        ]) as run,
    ):
        result = DockerExecutor(spec).run(argv, 1)
        assert result.timed_out and result.stdout_tail == "partial"
        launch, cleanup = [call.args[0] for call in run.call_args_list]
        name = launch[launch.index("--name") + 1]
        assert name.startswith("nightshift-")
        assert cleanup == [docker_path, "kill", "--", name]


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], docker_path: str
) -> None:
    path = tmp_path / "ledger.sqlite3"
    with closing(open_ledger(path)) as db:
        job = create_job(db, str(tmp_path), "test_a.py")
    monkeypatch.setattr(sys, "argv", [
        "runner_cli", "--db", str(path), "--job", str(job), "--repo", str(tmp_path),
        "--test", "test_a.py", "--image", "img", "-n", "1", "--kind", "baseline", "--batch", "b1",
    ])
    with (
        patch("nightshift.runner._docker_binary", return_value=docker_path),
        patch.object(DockerExecutor, "run", return_value=PASS),
    ):
        main()
    assert json.loads(capsys.readouterr().out) == asdict(TrialSummary(1, 0, 0, 0, 1))


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason="Docker unavailable")
def test_docker_trial(tmp_path: Path) -> None:
    image = os.environ.get("NIGHTSHIFT_TEST_IMAGE", "nightshift-pytest:latest")
    spec = TrialSpec(tmp_path, "test_a.py::test_a", image, 1, "baseline", "b1")
    inspect = subprocess.run(
        [_docker_binary(), "image", "inspect", "--", spec.image], capture_output=True, timeout=10
    )
    if inspect.returncode:
        pytest.skip("Set NIGHTSHIFT_TEST_IMAGE to a local image containing Python and pytest")
    (tmp_path / "test_a.py").write_text("def test_a():\n    assert 1 + 1 == 2\n")
    with closing(open_ledger(":memory:")) as db:
        job = create_job(db, str(tmp_path), spec.test_id)
        assert run_trials(db, job, spec) == TrialSummary(1, 0, 0, 0, 1)
