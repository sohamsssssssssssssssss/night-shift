"""Compare completed Night Shift cases to historical maintainer fixes offline from the engineer."""

import argparse
import ast
import difflib
import json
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


def _child(root: Path, name: str) -> Path:
    path = root / name
    if path.parent != root or name in {'', '.', '..'} or path.is_symlink():
        raise ValueError(f'Expected a single directory name: {name!r}')
    return path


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


def _ours(case: dict, clone: Path, parent: str) -> tuple[dict, str]:
    job = case.get('revision_job') if case.get('sonar_history') else case.get('job')
    patch = _child(Path('state/crew'), job) / 'engineer/patch' if job else None
    sources = _files(patch) if patch and patch.is_dir() else {}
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


def _replay(directory: Path, plan: dict, before: dict[str, str], after: dict[str, str],
            n: int, executor: FakeExecutor | None) -> dict:
    repo = Path(plan['repo_path']).expanduser().resolve(strict=True)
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
    clone = _child(upstream, target['repo'])
    location = _child(run, 'judge')
    directory = _child(location, target['id'])
    repo = Path(plan['repo_path']).expanduser().resolve(strict=True)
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
    ours, ours_diff = _ours(case, clone, target['parent_sha'])
    maintainer, maintainer_diff = describe(before, after)
    maintainer.update(_replay(directory, plan, before, after, n, executor))
    return {'ours': ours, 'maintainer': maintainer, 'category': target['category'],
            'overlap': overlap(ours['files'], maintainer['files']),
            'diffs': {'ours': ours_diff, 'maintainer': maintainer_diff}}


def _read(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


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
    targets = {row['test_id']: row for row in _read(args.targets)}
    plans = {row['test_id']: row for row in _read(args.plan)['cases']}
    executor = FakeExecutor() if args.executor == 'fake' else None
    cases = {}
    for case in _read(run / 'summary.json')['cases']:
        test = case['test']
        if test in targets:
            cases[test] = _judge_case(run, args.upstream_root.expanduser().resolve(), case,
                                      targets[test], plans[test], args.n, executor)
    output = run / 'judge.json'
    output.write_text(json.dumps({'executor': args.executor, 'cases': cases}, indent=2) + '\n',
                      encoding='utf-8')
    print(output)


if __name__ == '__main__':
    main()
