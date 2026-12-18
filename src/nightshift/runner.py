"""Run isolated pytest trials and checkpoint each completed result."""

import sqlite3
import subprocess
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Protocol

from nightshift.ledger import record_attempt


@dataclass(frozen=True)
class TrialSpec:
    repo_dir: Path
    test_id: str
    image: str
    n: int
    kind: Literal["baseline", "candidate"]
    batch: str
    timeout_s: int = 120
    memory: str = "2g"
    cpus: str = "2"

    def __post_init__(self) -> None:
        if self.kind not in ("baseline", "candidate"):
            raise ValueError("kind must be baseline or candidate")
        if self.n < 0:
            raise ValueError("n must be nonnegative")


@dataclass(frozen=True)
class TrialSummary:
    """Counts for the whole batch, including previously recorded outcomes."""

    passed: int
    failed: int
    errored: int
    skipped_existing: int
    total: int


@dataclass(frozen=True)
class ExecResult:
    returncode: int
    stdout_tail: str
    stderr_tail: str
    timed_out: bool


class Executor(Protocol):
    def run(self, argv: list[str], timeout_s: int) -> ExecResult: ...


def _quiet(argv: list[str]) -> bool:
    try:
        result = subprocess.run(
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def docker_available() -> bool:
    return _quiet(["docker", "version"])


def _tail(output: bytes | None) -> str:
    return (output or b"").decode("utf-8", errors="replace")[-2000:]


class DockerExecutor:
    @staticmethod
    def argv(spec: TrialSpec) -> list[str]:
        return [
            "docker", "run", "--rm", "--network", "none",
            "--memory", spec.memory, "--cpus", spec.cpus,
            "--read-only", "--tmpfs", "/tmp",
            "-v", f"{spec.repo_dir.resolve()}:/work:ro", "-w", "/work",
            spec.image, "python", "-m", "pytest", "-q", "-p", "no:cacheprovider",
            spec.test_id,
        ]

    def run(self, argv: list[str], timeout_s: int) -> ExecResult:
        with TemporaryDirectory() as directory:
            cid = Path(directory) / "cid"
            command = [*argv[:2], "--cidfile", str(cid), *argv[2:]]
            try:
                result = subprocess.run(command, capture_output=True, timeout=timeout_s)
            except subprocess.TimeoutExpired as exc:
                # subprocess.run kills the client, not the daemon's container.
                if cid.exists():
                    _quiet(["docker", "kill", cid.read_text().strip()])
                return ExecResult(-1, _tail(exc.stdout), _tail(exc.stderr), True)
            except OSError as exc:
                return ExecResult(-1, "", str(exc)[-2000:], False)
            return ExecResult(result.returncode, _tail(result.stdout), _tail(result.stderr), False)


def _outcome(result: ExecResult) -> str:
    if result.timed_out:
        return "errored"
    return {0: "passed", 1: "failed"}.get(result.returncode, "errored")


def run_trials(
    ledger: sqlite3.Connection, job_id: int, spec: TrialSpec, executor: Executor | None = None
) -> TrialSummary:
    if executor is None:
        executor = DockerExecutor()
    counts: Counter[str] = Counter()
    skipped = 0
    for i in range(spec.n):
        key = f"{job_id}:{spec.kind}:{spec.batch}:{i}"
        row = ledger.execute(
            "SELECT outcome FROM attempts WHERE idempotency_key = ?", (key,)
        ).fetchone()
        if row is not None:
            skipped += 1
        else:
            started = datetime.now(timezone.utc).isoformat()
            outcome = _outcome(executor.run(DockerExecutor.argv(spec), spec.timeout_s))
            row = record_attempt(
                ledger, job_id, spec.kind, int(outcome == "passed"), int(outcome == "failed"),
                outcome, key, started_at=started,
            )
        counts[row["outcome"]] += 1
    return TrialSummary(counts["passed"], counts["failed"], counts["errored"], skipped, spec.n)
