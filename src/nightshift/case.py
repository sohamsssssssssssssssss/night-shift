"""Run or resume a baseline and a validated test-only patch."""

import argparse
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from nightshift.ledger import create_job, open_ledger, set_status
from nightshift.runner import Executor, TrialSpec, TrialSummary, run_trials
from nightshift.validator import validate
from nightshift.verdict import Outcome, decide


@dataclass(frozen=True)
class Case:
    repo: Path
    test: str
    image: str
    patch: Path
    baseline_n: int
    candidate_n: int
    hashseed_random: bool = False


def _snapshot(repo: Path, work: Path, db_path: Path) -> Path:
    excluded = {work, db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")}

    def ignore(directory: str, names: list[str]) -> set[str]:
        return {
            name for name in names if name in {".git", ".pytest_cache", "__pycache__", ".venv"}
            or Path(directory) / name in excluded
        }

    return shutil.copytree(repo, work / "baseline", symlinks=True, ignore=ignore)


def _files(root: Path) -> dict[str, Path]:
    if not root.is_dir():
        raise ValueError(f"Not a directory: {root}")
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Symlinks are not supported: {path}")
        if path.is_file() and "__pycache__" not in path.relative_to(root).parts:
            files[path.relative_to(root).as_posix()] = path
    return files


def _case_key(case: Case, sources: dict[str, Path], patch: dict[str, str]) -> str:
    # Include counts because terminal jobs cannot change status on a later run.
    contents = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in sources.items()}
    payload = json.dumps([asdict(case), contents, patch], default=str, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _job(db: sqlite3.Connection, case: Case, key: str) -> int:
    db.execute("""CREATE TABLE IF NOT EXISTS case_jobs (
        case_key TEXT PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id)
    )""")
    row = db.execute("SELECT job_id FROM case_jobs WHERE case_key = ?", (key,)).fetchone()
    if row is not None:
        return row["job_id"]
    job = create_job(db, str(case.repo), case.test)
    with db:
        db.execute("INSERT INTO case_jobs VALUES (?, ?)", (key, job))
    set_status(db, job, "running")
    return job


def _apply(baseline: Path, patch: dict[str, str]) -> Path:
    candidate = shutil.copytree(baseline, baseline.parent / "candidate")
    for name, text in patch.items():
        target = candidate / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return candidate


def run_case(db_path: Path, case: Case, executor: Executor | None = None) -> Outcome:
    case = replace(case, repo=case.repo.resolve(strict=True), patch=case.patch.resolve(strict=True))
    db_path = db_path.resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if case.candidate_n < 0:
        raise ValueError("candidate_n must be nonnegative")
    with TemporaryDirectory(dir=db_path.parent) as temp, closing(open_ledger(db_path)) as db:
        root = _snapshot(case.repo, Path(temp), db_path)
        spec = TrialSpec(root, case.test, case.image, case.baseline_n, "baseline", "case")
        sources = _files(root)
        after = {name: path.read_text(encoding="utf-8") for name, path in _files(case.patch).items()}
        if not after:
            raise ValueError("patch directory has no files")
        job = _job(db, case, _case_key(case, sources, after))
        baseline = run_trials(db, job, spec, executor, hashseed_random=case.hashseed_random)
        before = {name: sources[name].read_text(encoding="utf-8") for name in after if name in sources}
        validation = validate(before, after)
        candidate = TrialSummary(0, 0, 0, 0, 0)
        if validation.ok:
            patched = _apply(root, after)
            spec = TrialSpec(patched, case.test, case.image, case.candidate_n, "candidate", "case")
            candidate = run_trials(db, job, spec, executor, hashseed_random=case.hashseed_random)
        outcome = decide(validation, baseline, candidate)
        set_status(db, job, outcome.decision.value)
        return outcome


def main(argv: list[str] | None = None, *, executor: Executor | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    run = parser.add_subparsers(required=True).add_parser("run")
    run.add_argument("--db", type=Path, required=True)
    run.add_argument("--repo", type=Path, required=True)
    run.add_argument("--test", required=True)
    run.add_argument("--image", required=True)
    run.add_argument("--patch", type=Path, required=True)
    run.add_argument("--baseline-n", type=int, required=True)
    run.add_argument("--candidate-n", type=int, required=True)
    run.add_argument("--hashseed-random", action="store_true")
    args = vars(parser.parse_args(argv))
    db_path = args.pop("db")
    outcome = run_case(db_path, Case(**args), executor)
    print(json.dumps(asdict(outcome)))


if __name__ == "__main__":
    main()
