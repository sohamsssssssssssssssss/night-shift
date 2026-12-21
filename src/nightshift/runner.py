"""Run isolated pytest trials and checkpoint each completed result."""

import os
import re
import shutil
import sqlite3
import subprocess
import time
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal, Protocol
from uuid import uuid4

from nightshift.ledger import record_attempt


_SAFE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
_IMAGE_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_IMAGE_REF = re.compile(
    rf"(?:[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]+)?/)?"
    rf"(?:{_IMAGE_COMPONENT}/)*{_IMAGE_COMPONENT}"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}|@sha256:[a-f0-9]{64})?"
)
_TEST_ID = re.compile(r"[A-Za-z0-9_./-]+(?:::[A-Za-z0-9_.-]+)*(?:\[[A-Za-z0-9_./,+@=-]+\])?")
_CPUS = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_MEMORY = re.compile(rf"{_CPUS.pattern}[kmg]?")


def _resolve_repo(repo_dir: Path) -> Path:
    try:
        resolved = repo_dir.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("repo_dir must resolve to an existing directory") from exc
    if not resolved.is_dir():
        raise ValueError("repo_dir must resolve to an existing directory")
    if re.search(r"[:\x00-\x1f\x7f]", str(resolved)):
        raise ValueError("repo_dir contains characters unsafe in a Docker volume")
    return resolved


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
    hashseed: int | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("baseline", "candidate"):
            raise ValueError("kind must be baseline or candidate")
        if self.hashseed is not None and (
            type(self.hashseed) is not int or not 0 <= self.hashseed < 2**32
        ):
            raise ValueError("hashseed must be an unsigned 32-bit integer")
        if self.n < 0:
            raise ValueError("n must be nonnegative")
        if self.image.startswith("-") or not _IMAGE_REF.fullmatch(self.image):
            raise ValueError("image must be a Docker image reference")
        if self.test_id.startswith("-") or not _TEST_ID.fullmatch(self.test_id):
            raise ValueError("test_id must be a safe pytest node ID")
        if not _MEMORY.fullmatch(self.memory):
            raise ValueError("memory must be a number with an optional k, m, or g suffix")
        if not _CPUS.fullmatch(self.cpus):
            raise ValueError("cpus must be a number")
        object.__setattr__(self, "repo_dir", _resolve_repo(self.repo_dir))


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
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
            env={**os.environ, "PATH": _SAFE_PATH},
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


@lru_cache(maxsize=1)
def _docker_binary() -> str:
    binary = shutil.which("docker")
    if binary is None and os.environ.get("PATH") == _SAFE_PATH:
        # Docker Desktop is outside the fixed child PATH on macOS.
        binary = shutil.which("/Applications/Docker.app/Contents/Resources/bin/docker")
    if binary is None:
        raise FileNotFoundError("Docker executable not found on PATH")
    return str(Path(binary).resolve(strict=True))


def docker_available() -> bool:
    try:
        binary = _docker_binary()
    except OSError:
        return False
    return _quiet([binary, "version"])


def _tail(output: bytes | None) -> str:
    return (output or b"").decode("utf-8", errors="replace")[-2000:]


class DockerExecutor:
    def __init__(self, spec: TrialSpec) -> None:
        self._spec = spec
        self._binary = _docker_binary()

    @staticmethod
    def argv(spec: TrialSpec) -> list[str]:
        return [
            "docker", "run", "--rm", "--network", "none",
            "--memory", spec.memory, "--cpus", spec.cpus,
            "--read-only", "--tmpfs", "/scratch:rw,noexec,nosuid,size=256m",
            "-e", "TMPDIR=/scratch", "-e", "PYTHONDONTWRITEBYTECODE=1",
            *(["-e", f"PYTHONHASHSEED={spec.hashseed}"] if spec.hashseed is not None else []),
            "-v", f"{spec.repo_dir}:/work:ro", "-w", "/work",
            spec.image, "python", "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "--", spec.test_id,
        ]

    def run(self, argv: list[str], timeout_s: int) -> ExecResult:
        expected = self.argv(self._spec)
        if argv != expected:
            raise ValueError("argv does not match the validated trial spec")
        name = f"nightshift-{uuid4().hex}"
        command = [self._binary, "run", "--name", name, *expected[2:]]
        try:
            result = subprocess.run(
                command, capture_output=True, timeout=timeout_s, env={**os.environ, "PATH": _SAFE_PATH}
            )
        except subprocess.TimeoutExpired as exc:
            # subprocess.run kills the client, not the daemon's container.
            _quiet([self._binary, "kill", "--", name])
            return ExecResult(-1, _tail(exc.stdout), _tail(exc.stderr), True)
        except OSError as exc:
            return ExecResult(-1, "", str(exc)[-2000:], False)
        return ExecResult(result.returncode, _tail(result.stdout), _tail(result.stderr), False)


def _outcome(result: ExecResult) -> str:
    if result.timed_out:
        return "errored"
    if result.returncode == 1:
        return "failed"
    if result.returncode != 0:
        return "errored"
    stdout = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", result.stdout_tail)
    for line in reversed(stdout.splitlines()):
        summary = re.fullmatch(
            r"(?:[0-9]+ (?:passed|failed|errors?|skipped|xfailed|xpassed|deselected|reruns?|warnings?), )*"
            r"(?:[0-9]+ (?:passed|failed|errors?|skipped|xfailed|xpassed|deselected|reruns?|warnings?)|no tests ran)"
            r" in [0-9]+(?:\.[0-9]+)?s(?: \([^\n]*\))?",
            line.strip("= \t"),
        )
        if summary:
            counts = re.findall(r"([0-9]+) ([a-z]+)", summary[0].split(" in ", 1)[0])
            if any(int(n) and kind not in {"passed", "warning", "warnings"} for n, kind in counts):
                break
            if any(int(n) and kind == "passed" for n, kind in counts):
                return "passed"
            break
    return "errored"


def run_trials(
    ledger: sqlite3.Connection, job_id: int, spec: TrialSpec, executor: Executor | None = None,
    *, hashseed_random: bool = False,
) -> TrialSummary:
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
            trial = replace(spec, hashseed=i) if hashseed_random else spec
            worker = executor if executor is not None else DockerExecutor(trial)
            started = datetime.now(timezone.utc).isoformat()
            timeout = trial.timeout_s
            if deadline := os.environ.get('NIGHTSHIFT_DEADLINE_MS'):
                remaining = int(deadline) - time.time_ns() // 1_000_000
                if remaining <= 0:
                    raise TimeoutError('Night deadline reached')
                timeout = min(timeout, (remaining + 999) // 1000)
            result = worker.run(DockerExecutor.argv(trial), timeout)
            outcome = _outcome(result)
            row = record_attempt(
                ledger, job_id, spec.kind, int(outcome == "passed"), int(outcome == "failed"),
                outcome, key, started_at=started,
                failure_tail="\n".join(filter(None, (result.stdout_tail, result.stderr_tail))),
            )
        counts[row["outcome"]] += 1
    return TrialSummary(counts["passed"], counts["failed"], counts["errored"], skipped, spec.n)
