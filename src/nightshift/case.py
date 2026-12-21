"""Run or resume a baseline and a validated test-only patch."""

import argparse
import difflib
import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import closing
from dataclasses import asdict, astuple, dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from nightshift.ledger import create_job, open_ledger, resolve_ledger_path, set_status
from nightshift.runner import ExecResult, Executor, TrialSpec, TrialSummary, run_trials
from nightshift.stats import zero_failure_upper
from nightshift.validator import Reason, Verdict, validate
from nightshift.verdict import Decision, Outcome, decide, minimum_passes


@dataclass(frozen=True)
class Case:
    repo: Path
    test: str
    image: str
    patch: Path
    baseline_n: int
    candidate_n: int
    hashseed_random: bool = False


@dataclass(frozen=True)
class StageConfig:
    """Field order matches the JSON array stored in existing ledgers."""

    repo: str
    test: str
    image: str
    baseline_n: int
    hashseed_random: bool
    digest: str
    fake: bool


@dataclass(frozen=True)
class StageRecord:
    job: int
    name: str
    config: StageConfig
    baseline: str | None
    patch_key: str | None
    candidate: str | None


def _load_stage(db: sqlite3.Connection, job: int | str) -> StageRecord:
    query = "SELECT * FROM stages WHERE job = ?" if isinstance(job, int) else (
        "SELECT * FROM stages WHERE name = ?"
    )
    row = db.execute(query, (job,)).fetchone()
    if row is None:
        raise ValueError("baseline not complete")
    fields = dict(row)
    fields["config"] = StageConfig(*json.loads(fields["config"]))
    return StageRecord(**fields)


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


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, default=str, sort_keys=True).encode()).hexdigest()


def _contents(sources: dict[str, Path]) -> dict[str, str]:
    return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in sources.items()}


def _patch(path: Path) -> dict[str, str]:
    after = {name: file.read_text(encoding="utf-8") for name, file in _files(path).items()}
    if not after:
        raise ValueError("patch directory has no files")
    return after


def _candidate(db: sqlite3.Connection, job: int, spec: TrialSpec, sources: dict[str, Path],
               after: dict[str, str], executor: Executor | None, randomize: bool) -> tuple[Verdict, TrialSummary]:
    before = {name: sources[name].read_text(encoding="utf-8") for name in after if name in sources}
    validation = validate(before, after)
    if not validation.ok:
        return validation, TrialSummary(0, 0, 0, 0, 0)
    patched = replace(spec, repo_dir=_apply(spec.repo_dir, after), kind="candidate")
    return validation, run_trials(db, job, patched, executor, hashseed_random=randomize)


def _job(db: sqlite3.Connection, repo: Path, test: str, key: str) -> int:
    db.execute("""CREATE TABLE IF NOT EXISTS case_jobs (
        case_key TEXT PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id)
    )""")
    row = db.execute("SELECT job_id FROM case_jobs WHERE case_key = ?", (key,)).fetchone()
    if row is not None:
        job_id, = row
        return job_id
    job = create_job(db, str(repo), test)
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
        after = _patch(case.patch)
        key = [asdict(case), _contents(sources), after]
        if isinstance(executor, FakeExecutor):
            key.append("fake")
        job = _job(db, case.repo, case.test, _digest(key))
        baseline = run_trials(db, job, spec, executor, hashseed_random=case.hashseed_random)
        validation, candidate = _candidate(
            db, job, replace(spec, n=case.candidate_n), sources, after, executor, case.hashseed_random
        )
        outcome = decide(validation, baseline, candidate)
        set_status(db, job, outcome.decision.value)
        return outcome


class FakeExecutor:
    """Opt-in offline fixture: reproduce the failure, then pass the patch."""

    def run(self, argv: list[str], timeout_s: int) -> ExecResult:
        mount = argv[argv.index("-v") + 1]
        if mount.endswith("/baseline:/work:ro"):
            return ExecResult(1, "Simulated baseline failure (no Docker output)", "", False)
        return ExecResult(0, "1 passed in 0.01s", "", False)


def _baseline(db: sqlite3.Connection, args: argparse.Namespace, executor: Executor | None) -> dict:
    repo = args.repo.resolve(strict=True)
    with TemporaryDirectory(dir=args.db.parent) as temp:
        root = _snapshot(repo, Path(temp), args.db)
        spec = TrialSpec(root, args.test, args.image, args.baseline_n, "baseline", "case")
        config = StageConfig(
            str(repo), args.test, args.image, args.baseline_n, args.hashseed_random,
            _digest(_contents(_files(root))), isinstance(executor, FakeExecutor),
        )
        job = _job(db, repo, args.test, "crew:" + args.job)
        with db:
            db.execute("INSERT OR IGNORE INTO stages(job, name, config) VALUES (?, ?, ?)",
                       (job, args.job, json.dumps(astuple(config))))
        stage = _load_stage(db, job)
        if stage.config != config:
            raise ValueError("baseline inputs changed; use a new job")
        if stage.baseline is not None:
            return json.loads(stage.baseline)
        summary = run_trials(db, job, spec, executor, hashseed_random=args.hashseed_random)
        result = asdict(summary)
        with db:
            db.execute("UPDATE stages SET baseline = ? WHERE job = ?", (json.dumps(result), job))
        return result


def _patch_diff(sources: dict[str, Path], after: dict[str, str]) -> str:
    lines = []
    for name, text in after.items():
        path = Path(name)
        if path.suffix != '.py' or {'auth', '.ssh', '.tirion', '.aws'} & set(path.parts):
            lines.append(f'Content omitted: {name}')
            continue
        before = sources[name].read_text(encoding='utf-8') if name in sources else ''
        lines.extend(difflib.unified_diff(before.splitlines(), text.splitlines(),
                                          f'a/{name}', f'b/{name}', lineterm=''))
    return '\n'.join(lines)


def _candidate_stage(db: sqlite3.Connection, args: argparse.Namespace, stage: StageRecord,
                     executor: Executor | None) -> dict:
    config = stage.config
    if config.fake != isinstance(executor, FakeExecutor):
        raise ValueError("executor changed; use a new job")
    after = _patch(args.patch.resolve(strict=True))
    key = _digest([after, 'cumulative' if args.cumulative else args.candidate_n])
    job = stage.job
    with TemporaryDirectory(dir=args.db.parent) as temp:
        root = _snapshot(Path(config.repo), Path(temp), args.db)
        sources = _files(root)
        if _digest(_contents(sources)) != config.digest or stage.patch_key not in (None, key):
            raise ValueError("candidate inputs changed; use a new job")
        if stage.candidate is not None:
            previous = json.loads(stage.candidate)
            if not args.cumulative or previous['summary']['total'] >= args.candidate_n:
                return previous
        spec = TrialSpec(root, config.test, config.image, args.candidate_n, "candidate", "case")
        with db:
            db.execute("UPDATE stages SET patch_key = ? WHERE job = ?", (key, job))
        validation, summary = _candidate(
            db, job, spec, sources, after, executor, config.hashseed_random
        )
        result = {"validation": asdict(validation), "summary": asdict(summary),
                  "diff": _patch_diff(sources, after)}
        if args.cumulative and summary.passed and not summary.failed:
            result['upper'] = zero_failure_upper(summary.passed, 0.95)
        with db:
            db.execute("UPDATE stages SET candidate = ? WHERE job = ?", (json.dumps(result), job))
        return result


def _last_failure(db: sqlite3.Connection, job: str) -> str:
    event = db.execute("""SELECT payload_json FROM events JOIN stages ON job_id = job
                          WHERE name = ? AND type = 'baseline_failure'
                          ORDER BY events.id DESC LIMIT 1""", (job,)).fetchone()
    return json.loads(event[0])["tail"] if event else ""


def _stage(args: argparse.Namespace, executor: Executor | None) -> dict:
    with closing(open_ledger(args.db)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS stages (
            job INTEGER PRIMARY KEY REFERENCES jobs(id), name TEXT UNIQUE NOT NULL, config TEXT NOT NULL,
            baseline TEXT, patch_key TEXT, candidate TEXT
        )""")
        if args.command == "baseline":
            result = _baseline(db, args, executor)
            result["trials_needed"] = minimum_passes(TrialSummary(**result))
            if args.include_failure_tail:
                result["failure_tail"] = _last_failure(db, args.job)
            return result
        stage = _load_stage(db, args.job)
        if stage.baseline is None:
            raise ValueError("baseline not complete")
        if args.command == "candidate":
            return _candidate_stage(db, args, stage, executor)
        if args.engineer_failed:
            set_status(db, stage.job, Decision.NEEDS_HUMAN.value)
            return asdict(Outcome(Decision.NEEDS_HUMAN, (args.engineer_failed,)))
        if stage.candidate is None:
            raise ValueError("candidate not complete")
        candidate = json.loads(stage.candidate)
        check = candidate["validation"]
        validation = Verdict(check["ok"], tuple(Reason(**r) for r in check["reasons"]))
        outcome = decide(validation, TrialSummary(**json.loads(stage.baseline)),
                         TrialSummary(**candidate["summary"]))
        set_status(db, stage.job, outcome.decision.value)
        return asdict(outcome)


def main(argv: list[str] | None = None, *, executor: Executor | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "baseline", "candidate", "decide"):
        command = commands.add_parser(name)
        command.add_argument("--db", required=True)
        if name != "run":
            command.add_argument("--job", required=True)
        if name == "baseline":
            command.add_argument("--include-failure-tail", action="store_true")
        if name == 'candidate':
            command.add_argument('--cumulative', action='store_true')
        if name == "decide":
            command.add_argument("--engineer-failed")
        if name in ("run", "baseline"):
            command.add_argument("--repo", type=Path, required=True)
            command.add_argument("--test", required=True)
            command.add_argument("--image", required=True)
            command.add_argument("--baseline-n", type=int, required=True)
            command.add_argument("--hashseed-random", action="store_true")
        if name in ("run", "candidate"):
            command.add_argument("--patch", type=Path, required=True)
            command.add_argument("--candidate-n", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        if args.db != ":memory:" and not args.db.startswith("file:") and "?" not in args.db:
            Path(args.db).expanduser().parent.mkdir(parents=True, exist_ok=True)
        db_path = resolve_ledger_path(args.db)
        if db_path == ":memory:":
            raise ValueError("case commands require an on-disk ledger")
        args.db = Path(db_path)
    except (ValueError, OSError, RuntimeError) as exc:
        parser.error(f"--db: {exc}")
    if executor is None and os.environ.get("NIGHTSHIFT_FAKE_EXECUTOR") == "1":
        executor = FakeExecutor()
    if args.command == "run":
        fields = vars(args)
        fields.pop("command")
        result = asdict(run_case(fields.pop("db"), Case(**fields), executor))
    else:
        result = _stage(args, executor)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
