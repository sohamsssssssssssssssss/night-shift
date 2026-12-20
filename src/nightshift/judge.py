"""Compare completed Night Shift cases to historical maintainer fixes offline from the engineer."""

import argparse
import ast
import difflib
import json
import re
import shutil
import subprocess
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from nightshift.case import FakeExecutor, _apply, _files, _snapshot
from nightshift.ledger import create_job, open_ledger
from nightshift.runner import TrialSpec, TrialSummary, run_trials
from nightshift.stats import cp_interval, zero_failure_upper
from nightshift.validator import validate


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ['git', '-C', str(repo), *args], check=True, stdout=subprocess.PIPE,
    ).stdout.decode('utf-8')


_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
_SHA = re.compile(r'[0-9a-f]{40}')
_URL = re.compile(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(\.git)?')


def _checked(value: object, pattern: re.Pattern[str], field: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f'Invalid {field}: {value!r}')
    return value


def _check_target(target: dict) -> None:
    for field in ('id', 'repo'):
        _checked(target.get(field), _NAME, field)
    for field in ('parent_sha', 'fix_sha'):
        _checked(target.get(field), _SHA, field)
    _checked(target.get('upstream_url'), _URL, 'upstream_url')


def _check_file(name: str) -> None:
    if not name or '\\' in name or '\0' in name or any(
        part.lower() in {'', '.', '..', '.git'} for part in name.split('/')
    ):
        raise ValueError(f'Invalid patch file name: {name!r}')


def _job(case: dict) -> str | None:
    for field in ('job', 'revision_job'):
        if case.get(field) not in (None, '[redacted]'):
            _checked(case[field], _NAME, field)
    job = case.get('revision_job' if case.get('sonar_history') else 'job')
    return None if job == '[redacted]' else job


def _child(root: Path, name: str) -> Path:
    path = root / _checked(name, _NAME, 'directory name')
    if path.parent != root or name in {'', '.', '..'} or path.is_symlink():
        raise ValueError(f'Expected a single directory name: {name!r}')
    return path


class _MissingJob(ValueError):
    pass


class _UnreadableCheckpoint(ValueError):
    pass


def _valid_checkpoint_progress(row: object) -> bool:
    if not isinstance(row, dict):
        return False
    for key in ('job', 'revision_job'):
        job = row.get(key)
        if job not in (None, '[redacted]') and (not isinstance(job, str) or not _NAME.fullmatch(job)):
            return False
    validation = row.get('validation')
    if validation is None:
        return True
    if not isinstance(validation, dict) or not isinstance(validation.get('ok'), bool):
        return False
    reasons = validation.get('reasons')
    return validation['ok'] or (isinstance(reasons, list) and all(
        isinstance(reason, dict) and all(isinstance(reason.get(key), str) for key in ('code', 'path', 'detail'))
        for reason in reasons
    ))


def _checkpoint(run: Path) -> dict:
    try:
        state = _child(run.parent.parent, 'state')
        night = _child(state, 'night')
        checkpoint = _child(_child(night, run.name), 'checkpoint.json')
        saved = json.loads(checkpoint.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise
    except (OSError, ValueError, RecursionError) as error:
        raise _UnreadableCheckpoint('checkpoint unreadable') from error
    if not isinstance(saved, dict) or not isinstance(saved.get('plan'), dict):
        raise _UnreadableCheckpoint('checkpoint unreadable: expected a plan object')
    plans, progress = saved['plan'].get('cases'), saved.get('cases')
    if not isinstance(plans, list) or not isinstance(progress, list) or len(plans) != len(progress):
        raise _UnreadableCheckpoint('checkpoint unreadable: expected aligned case lists')
    if any(not isinstance(plan, dict) or not isinstance(plan.get('test_id'), str)
           or (plan.get('planted_patch') is not None and not isinstance(plan['planted_patch'], str))
           for plan in plans):
        raise _UnreadableCheckpoint('checkpoint unreadable: invalid planned case')
    if not all(map(_valid_checkpoint_progress, progress)):
        raise _UnreadableCheckpoint('checkpoint unreadable: invalid case progress')
    return saved


def _missing_job(run: Path, test: str) -> _MissingJob:
    return _MissingJob(f'No crew job found for case {test!r} in run {run.name!r}')


def _resolve_job(run: Path, case: dict) -> str:
    job = _job(case)
    if job is not None:
        return job

    state = _child(run.parent.parent, 'state')
    crew = _child(state, 'crew')
    test = case['test']
    try:
        saved = _checkpoint(run)
        # The driver stores progress in the same order as the checkpoint's plan.
        for item, progress in zip(saved['plan']['cases'], saved['cases'], strict=True):
            if item['test_id'] != test:
                continue
            job = _job(progress)
            if job is not None:
                directory = _child(crew, job)
                if directory in crew.iterdir() and directory.is_dir():
                    return job
    except FileNotFoundError:
        pass
    raise _missing_job(run, test)


def _summary_cases(run: Path) -> list[tuple[str, dict]]:
    cases = _read(run, Path('summary.json'))['cases']
    redacted = next((case['test'] for case in cases if '[redacted]' in case['test']), None)
    if redacted is None:
        return [(case['test'], case) for case in cases]
    try:
        planned = _checkpoint(run)['plan']['cases']
    except FileNotFoundError:
        raise _missing_job(run, redacted) from None
    if len(cases) != len(planned):
        raise _missing_job(run, redacted)
    # The runner emits summary rows in plan order. Require all visible text to agree.
    restored = []
    for case, item in zip(cases, planned, strict=True):
        test = case['test']
        pattern = '.+'.join(map(re.escape, test.split('[redacted]')))
        if not re.fullmatch(pattern, item['test_id']):
            raise _missing_job(run, test)
        restored.append((test, {**case, 'test': item['test_id']}))
    return restored


def _fix(clone: Path, target: dict) -> tuple[dict[str, str], dict[str, str]]:
    if not clone.exists():
        clone.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', 'clone', '--', target['upstream_url'], str(clone)], check=True)
    if _git(clone, 'rev-parse', '--is-shallow-repository').strip() != 'false':
        raise ValueError(f'Full upstream history required: {clone}')
    parent, fix = target['parent_sha'], target['fix_sha']
    changes = _git(clone, 'diff', '--no-renames', '--name-status', '-z', parent, fix, '--')
    fields = iter(changes.rstrip('\0').split('\0')) if changes else iter(())
    before, after = {}, {}
    for status, name in zip(fields, fields, strict=True):
        _check_file(name)
        if status != 'A':
            before[name] = _git(clone, 'show', f'{parent}:{name}')
        if status != 'D':
            after[name] = _git(clone, 'show', f'{fix}:{name}')
    return before, after


class _Tests(ast.NodeVisitor):
    def __init__(self) -> None:
        self.scope: list[str] = []
        self.tests: dict[str, list[str]] = {}

    def _visit_scope(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_ClassDef = _visit_scope

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if node.name.startswith('test_'):
            name = '.'.join([*self.scope, node.name])
            self.tests.setdefault(name, []).append(ast.dump(node))
        self._visit_scope(node)

    visit_AsyncFunctionDef = visit_FunctionDef


def _tests(text: str) -> dict[str, list[str]]:
    visitor = _Tests()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    visitor.visit(tree)
    return visitor.tests


def _diff(name: str, before: str | None, after: str | None) -> tuple[str, int, int]:
    lines = list(difflib.unified_diff(
        (before or '').splitlines(keepends=True), (after or '').splitlines(keepends=True),
        f'a/{name}' if before is not None else '/dev/null',
        f'b/{name}' if after is not None else '/dev/null',
    ))
    text = ''.join(line if line.endswith('\n') else line + '\n\\ No newline at end of file\n'
                   for line in lines)
    return text, sum(line.startswith('+') for line in lines[2:]), sum(
        line.startswith('-') for line in lines[2:]
    )


def describe(before: dict[str, str], after: dict[str, str]) -> tuple[dict, str]:
    files, tests, diffs = [], {}, []
    added = removed = 0
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        files.append(name)
        diff, plus, minus = _diff(name, old, new)
        diffs.append(diff)
        added += plus
        removed += minus
        if name.endswith('.py'):
            left, right = _tests(old or ''), _tests(new or '')
            names = sorted(key for key in left.keys() | right.keys() if left.get(key) != right.get(key))
            if names:
                tests[name] = names
    return {'files': files, 'tests': tests, 'added': added, 'removed': removed}, ''.join(diffs)


def overlap(ours: list[str], theirs: list[str]) -> str:
    left, right = set(ours), set(theirs)
    if left == right:
        return 'same'
    return 'overlap' if left & right else 'disjoint'


def _ours(run: Path, job: str | None, case: dict, clone: Path, parent: str) -> tuple[dict, str]:
    patch = None
    if job is not None:
        state = _child(run.parent.parent, 'state')
        crew = _child(state, 'crew')
        engineer = _child(_child(crew, job), 'engineer')
        patch = _child(engineer, 'patch')
    sources = _files(patch) if patch and patch.is_dir() else {}
    for name in sources:
        _check_file(name)
    after = {name: path.read_bytes().decode('utf-8') for name, path in sources.items()}
    before = {}
    if after:
        tracked = set(_git(clone, 'ls-tree', '-rz', '--name-only', parent).split('\0'))
        before = {name: _git(clone, 'show', f'{parent}:{name}') for name in after if name in tracked}
    record, diff = describe(before, after)
    candidate = case.get('candidate') or {}
    record.update(status='patch' if after else 'no patch', trials=candidate.get('total', 0),
                  failures=candidate.get('failed', 0), upper=case.get('upper'),
                  decision=case.get('decision'), pr=case.get('pr'))
    return record, diff


def _upper(candidate: TrialSummary) -> float | None:
    completed = candidate.passed + candidate.failed
    if not completed:
        return None
    if not candidate.failed:
        return zero_failure_upper(candidate.passed, 0.95)
    return cp_interval(candidate.failed, completed, 0.95)[1]


def _replay(directory: Path, repo: Path, plan: dict, before: dict[str, str], after: dict[str, str],
            n: int, executor: FakeExecutor | None) -> dict:
    patch = directory / 'patch'
    patch.mkdir()
    for name, text in after.items():
        path = patch / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
    validation = validate(before, after)
    db_path = directory / 'ledger.sqlite3'
    with TemporaryDirectory(dir=directory) as tmp, closing(open_ledger(db_path)) as db:
        baseline = _snapshot(repo, Path(tmp), db_path)
        for name in before.keys() | after.keys():
            relative = Path(name)
            if any((baseline / path).is_symlink() for path in (relative, *relative.parents)):
                raise ValueError(f'Patch path crosses a symlink: {name!r}')
        spec = TrialSpec(baseline, plan['test_id'], plan['image'], 1, 'baseline', 'judge')
        job = create_job(db, str(repo), plan['test_id'])
        run_trials(db, job, spec, executor, hashseed_random=True)
        # Unlike engineer publication, this historical replay measures even rejected fixes.
        patched = _apply(baseline, after)
        for name in before.keys() - after.keys():
            (patched / name).unlink()
        candidate = run_trials(db, job, replace(spec, repo_dir=patched, n=n, kind='candidate'),
                               executor, hashseed_random=True)
    return {'validator': asdict(validation), 'trials': candidate.total, 'failures': candidate.failed,
            'errors': candidate.errored, 'upper': _upper(candidate)}


def _judge_case(run: Path, upstream: Path, case: dict, target: dict, plan: dict,
                n: int, executor: FakeExecutor | None) -> dict:
    _check_target(target)
    job = _resolve_job(run, case)
    clone = _child(upstream, target['repo'])
    location = _child(run, 'judge')
    directory = _child(location, target['id'])
    repo = (run.parent.parent / Path(plan['repo_path']).expanduser()).resolve(strict=True)
    for path in (clone, directory):
        if path.is_relative_to(repo) or repo.is_relative_to(path):
            raise ValueError('Judge artifacts and parent checkout must be separate')
    if clone.is_relative_to(location) or location.is_relative_to(clone):
        raise ValueError('Upstream clones and judge artifacts must be separate')
    if _git(repo, 'rev-parse', 'HEAD').strip() != target['parent_sha']:
        raise ValueError(f"Plan checkout is not at the target parent: {repo}")
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    before, after = _fix(clone, target)
    ours, ours_diff = _ours(run, job, case, clone, target['parent_sha'])
    maintainer, maintainer_diff = describe(before, after)
    maintainer.update(_replay(directory, repo, plan, before, after, n, executor))
    return {'ours': ours, 'maintainer': maintainer, 'category': target['category'],
            'overlap': overlap(ours['files'], maintainer['files']),
            'diffs': {'ours': ours_diff, 'maintainer': maintainer_diff}}


def _read(root: Path, path: Path):
    path = path.expanduser()
    resolved = (root / path).resolve()
    if ('..' in path.parts or resolved.suffix != '.json' or not resolved.is_relative_to(root)
            or '.git' in resolved.relative_to(root).parts):
        raise ValueError(f'Expected a JSON file inside {root}: {path}')
    return json.loads(resolved.read_text(encoding='utf-8'))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir', type=Path)
    parser.add_argument('--upstream-root', required=True, type=Path)
    parser.add_argument('--targets', type=Path, default=Path('targets/cases.json'))
    parser.add_argument('--plan', type=Path, default=Path('night-plan-real.json'))
    parser.add_argument('--n', type=int, default=300)
    parser.add_argument('--executor', choices=('docker', 'fake'), default='docker')
    args = parser.parse_args(argv)
    if args.n < 1:
        parser.error('--n must be positive')
    run = args.run_dir.expanduser().resolve(strict=True)
    checkout = run.parent.parent
    targets = {row['test_id']: row for row in _read(checkout, args.targets)}
    plans = {row['test_id']: row for row in _read(checkout, args.plan)['cases']}
    executor = FakeExecutor() if args.executor == 'fake' else None
    cases = {}
    try:
        for summary_test, case in _summary_cases(run):
            test = case['test']
            if test in targets:
                cases[summary_test] = _judge_case(run, args.upstream_root.expanduser().resolve(), case,
                                          targets[test], plans[test], args.n, executor)
    except (_MissingJob, _UnreadableCheckpoint) as error:
        parser.exit(1, f'{error}\n')
    output = _child(run, 'judge.json')
    output.write_text(json.dumps({'executor': args.executor, 'cases': cases}, indent=2) + '\n',
                      encoding='utf-8')
    print(output)


if __name__ == '__main__':
    main()
