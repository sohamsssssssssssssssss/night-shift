"""Find and replay candidate flaky pytest tests without changing run plans."""

import argparse
import ast
import json
import os
import re
import secrets
import subprocess
import tarfile
from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile, gettempdir
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4
from xml.etree import ElementTree

from nightshift.runner import DockerExecutor, ExecResult, Executor, TrialSpec, _docker_binary, _quiet
from nightshift.validator import _is_test_file

_KEYWORDS = 'flaky|flake|intermittent|race|nondetermin|non-determin|sporadic|timing|order-dependent'
_HUNK = re.compile(rb'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', re.M)


def _existing_directory(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f'Not an existing directory: {path}')
    return resolved


def _commit_id(value: str) -> str:
    if not re.fullmatch(r'[0-9a-fA-F]{7,40}', value):
        raise ValueError('Invalid commit SHA: expected 7–40 hexadecimal characters')
    return value


def _trial_inputs(test: str, image: str) -> None:
    if test.startswith('-') or not re.fullmatch(r'[\w./-]+(?:::[\w\[\].-]+)*', test):
        raise ValueError('Invalid test selector')
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,127}', image):
        raise ValueError('Invalid image tag')


def _output_path(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    work = Path.home().resolve() / 'ns-work'
    if resolved.is_relative_to(work):
        work.mkdir(exist_ok=True)
    elif not resolved.is_relative_to(Path(gettempdir()).resolve()):
        raise ValueError(f'Output must be inside {work} or the system temp directory')
    return resolved


def _git(repo: Path, *args: str) -> bytes:
    repo = _existing_directory(repo)
    return subprocess.run(
        ['git', '-C', str(repo), *args], check=True, capture_output=True,
        env={**os.environ, 'GIT_NO_LAZY_FETCH': '1'},
    ).stdout


def _full_history(repo: Path) -> None:
    if _git(repo, 'rev-parse', '--is-shallow-repository').strip() != b'false':
        raise ValueError(f'Full upstream history required: {repo}')


def _test_spans(source: bytes) -> dict[str, tuple[int, int]]:
    try:
        module = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    spans = {}
    for scope in [module, *(node for node in module.body if isinstance(node, ast.ClassDef))]:
        prefix = f'{scope.name}::' if isinstance(scope, ast.ClassDef) else ''
        for node in scope.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith('test'):
                start = min([node.lineno, *(item.lineno for item in node.decorator_list)])
                spans[prefix + node.name] = (start, node.end_lineno)
    return spans


def _overlaps(span: tuple[int, int], ranges: list[tuple[int, int]]) -> bool:
    first, last = span
    return any(size and start <= last and start + size > first for start, size in ranges)


def _changed_tests(repo: Path, parent: str, fix: str, path: str) -> list[str]:
    if not path.endswith('.py'):
        return []
    diff = _git(repo, '--literal-pathspecs', 'diff', '--no-renames', '--no-ext-diff', '--no-textconv',
                '--unified=0', parent, fix, '--', path)
    hunks = [(int(a), int(b or b'1'), int(c), int(d or b'1')) for a, b, c, d in _HUNK.findall(diff)]
    if not hunks:
        return []
    before = [(a, b) for a, b, _, _ in hunks if b]
    after = [(c, d) for _, _, c, d in hunks if d]
    old = _test_spans(_git(repo, 'show', f'{parent}:{path}')) if before else {}
    fixed = _test_spans(_git(repo, 'show', f'{fix}:{path}'))
    return [f'{path}::{name}' for name, span in fixed.items()
            if _overlaps(span, after) or (name in old and _overlaps(old[name], before))]


def _candidate(repo: Path, fix: str, parent: str) -> dict | None:
    diff = ['diff', '--no-renames', '--name-only', '-z']
    paths = [os.fsdecode(path) for path in _git(repo, *diff, parent, fix).split(b'\0') if path]
    if not paths or not all(map(_is_test_file, paths)):
        return None
    remaining = set(_git(repo, *diff, '--diff-filter=AMT', parent, fix).split(b'\0'))
    selectors = [test for path in paths if os.fsencode(path) in remaining
                 for test in _changed_tests(repo, parent, fix, path)]
    message = _git(repo, 'show', '-s', '--format=%B', fix).decode(errors='replace').partition('\n')[0]
    return dict(fix_sha=fix, parent_sha=parent, files=paths, selectors=selectors, message=message)


def mine(repo: Path, since: str, limit: int) -> list[dict]:
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9 .,:/+\-]*', since):
        raise ValueError('Invalid --since date or relative date expression')
    _full_history(repo)
    commits = _git(repo, 'log', '--all', '--no-merges', '--min-parents=1', f'--since={since}',
                   '-i', '-E', f'--grep={_KEYWORDS}', '--format=%H %P')
    candidates = []
    for line in commits.decode('ascii').splitlines():
        fix, parent = line.split()
        if candidate := _candidate(repo, fix, parent):
            candidates.append(candidate)
            if len(candidates) == limit:
                break
    return candidates


_TEMPLATE = Path(__file__).resolve().parents[2] / 'targets/build/generic.Dockerfile'
_REPORT = '/scratch/nightshift.xml'
# Stream the report before Docker removes the container and its scratch tmpfs.
_PYTEST_XML = 'python "$@" >&2; status=$?; if test -f "$0"; then cat "$0"; fi; exit "$status"'


class DockerDiscoveryExecutor:
    def run(self, argv: list[str], timeout_s: int) -> ExecResult:
        binary = _docker_binary()
        command = [binary, *argv[1:]]
        name = f'nightshift-discover-{uuid4().hex}'
        if argv[1] == 'run':
            command[2:2] = ['--name', name]
        build = argv[1] == 'build'
        try:
            result = subprocess.run(command, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT if build else subprocess.PIPE,
                                    timeout=timeout_s, errors='replace')
        except subprocess.TimeoutExpired as exc:
            if argv[1] == 'run':
                _quiet([binary, 'kill', '--', name])
            output = (exc.stdout or b'').decode(errors='replace') if build else ''
            return ExecResult(-1, output, 'Docker command timed out', True)
        # The build log and XML can be much larger than the runner's diagnostic tail.
        return ExecResult(result.returncode, result.stdout, (result.stderr or '')[-2000:], False)


def _pytest_argv(spec: TrialSpec, randomly: bool) -> list[str]:
    argv = DockerExecutor.argv(spec)
    python = argv.index('python', argv.index('-w') + 3)
    pytest = argv[python + 1:-2]
    plugins = ['-p', 'randomly'] if randomly else []
    return [*argv[:python], 'sh', '-c', _PYTEST_XML, _REPORT, *pytest, *plugins,
            '-o', 'junit_family=xunit1', '--junitxml', _REPORT, *argv[-2:]]


def _node_id(case: ElementTree.Element) -> str | None:
    path, name = case.get('file'), case.get('name')
    if not path or not name:
        return None  # Collection errors aren't test outcomes.
    module = path.removesuffix('.py').replace('/', '.').lstrip('.')
    classname = case.get('classname', '')
    cls = classname.removeprefix(module + '.') if classname.startswith(module + '.') else ''
    return '::'.join([path, *(cls.split('.') if cls else []), name])


def _xml_outcomes(result: ExecResult) -> dict[str, str]:
    if result.timed_out or result.returncode not in (0, 1):
        return {}
    try:
        report = ElementTree.fromstring(result.stdout_tail)
    except ElementTree.ParseError:
        return {}
    outcomes = {}
    for case in report.iter('testcase'):
        node_id = _node_id(case)
        if node_id is not None:
            outcomes[node_id] = _test_outcome(case, outcomes.get(node_id))
    return outcomes


def _test_outcome(case: ElementTree.Element, prior: str | None) -> str:
    if prior == 'not_counted' or any(case.find(tag) is not None for tag in ('error', 'skipped')):
        return 'not_counted'
    if prior == 'fail' or case.find('failure') is not None:
        return 'fail'
    return 'pass'


def _runs(spec: TrialSpec, executor: Executor, randomly: bool = False):
    for _ in range(spec.n):
        trial = replace(spec, hashseed=secrets.randbits(32))
        result = executor.run(_pytest_argv(trial, randomly), trial.timeout_s)
        yield _xml_outcomes(result), result


def _qualification_result(outcomes: dict[str, str]) -> str:
    if 'fail' in outcomes.values():
        return 'fail'
    return 'pass' if outcomes and all(value == 'pass' for value in outcomes.values()) else 'not_counted'


def _counts(spec: TrialSpec, executor: Executor) -> dict:
    outcomes = Counter()
    first_not_counted = None
    for tests, result in _runs(spec, executor):
        outcome = _qualification_result(tests)
        outcomes[outcome] += 1
        if outcome == 'not_counted' and first_not_counted is None:
            first_not_counted = dict(returncode=result.returncode, timed_out=result.timed_out,
                                     stderr_tail=result.stderr_tail[-600:])
    passed, failed = outcomes['pass'], outcomes['fail']
    counts = dict(passed=passed, failed=failed, not_counted=outcomes['not_counted'], trials=spec.n,
                  fail_rate=failed / (passed + failed) if passed + failed else None)
    if first_not_counted is not None:
        counts['first_not_counted'] = first_not_counted
    return counts


def _image(spec: TrialSpec, executor: Executor, log_path: Path) -> None:
    inspected = executor.run(['docker', 'image', 'inspect', spec.image], 30)
    if not inspected.timed_out and inspected.returncode == 0:
        return
    command = ['docker', 'build', '-f', str(_TEMPLATE),
               '--progress=plain', '--build-context', f'nightshift={_TEMPLATE.parent}',
               '-t', spec.image, str(spec.repo_dir)]
    built = executor.run(command, 1800)
    if built.timed_out or built.returncode:
        output = built.stdout_tail
        if built.stderr_tail:
            output += ('\n' if output and not output.endswith('\n') else '') + built.stderr_tail
        log_path.write_text(output, encoding='utf-8')
        tail = '\n'.join(output.splitlines()[-40:])
        raise ValueError(f'Docker build failed for {spec.image} (log: {log_path}):\n{tail}')


def _archive(repo: Path, commit: str, destination: Path) -> None:
    repo = _existing_directory(repo)
    commit = _commit_id(commit)
    destination.mkdir()
    with TemporaryFile() as stream:
        subprocess.run(['git', '-C', str(repo), 'archive', commit, '--'], check=True, stdout=stream,
                       env={**os.environ, 'GIT_NO_LAZY_FETCH': '1'})
        stream.seek(0)
        with tarfile.open(fileobj=stream) as archive:
            archive.extractall(destination, filter='data')


def _origin(repo: Path) -> tuple[str, str]:
    remote = _git(repo, 'remote', 'get-url', 'origin').decode().strip().removesuffix('/').removesuffix('.git')
    if scp := re.fullmatch(r'[\w.-]+@([^:/]+):(.+)', remote):
        remote = f'https://{scp[1]}/{scp[2]}'
    parsed = urlsplit(remote)
    if parsed.hostname:
        scheme = 'https' if parsed.scheme == 'ssh' else parsed.scheme
        remote = urlunsplit((scheme, parsed.netloc.rsplit('@', 1)[-1], parsed.path, '', ''))
    name = Path(parsed.path).name
    if not name:
        raise ValueError('Origin does not identify an upstream repository')
    return name, remote


def qualify(repo: Path, revision: str, test: str, image: str, trials: int, out_dir: Path,
            executor: Executor) -> tuple[Path, dict]:
    repo = _existing_directory(repo)
    revision = _commit_id(revision)
    _trial_inputs(test, image)
    out_dir = _output_path(out_dir)
    _full_history(repo)
    fix = _commit_id(_git(repo, 'rev-parse', '--verify', '--end-of-options',
                          revision + '^{commit}').decode().strip())
    parent = _git(repo, 'rev-parse', '--verify', '--end-of-options', fix + '^').decode().strip()
    repo_name = re.sub(r'[^a-zA-Z0-9_.-]', '-', repo.name)
    suffix = sha256(test.encode()).hexdigest()[:12]
    case_id = f'{repo_name}-{fix[:12]}-{suffix}'
    spec = TrialSpec(repo, test, image, trials, 'baseline', 'discover', cpus='1')
    directory = out_dir / case_id
    directory.mkdir(parents=True, exist_ok=False)
    _archive(repo, parent, directory / 'parent')
    _archive(repo, fix, directory / 'fix')
    before = replace(spec, repo_dir=directory / 'parent')
    after = replace(spec, repo_dir=directory / 'fix', kind='candidate')
    _image(before, executor, directory / 'build.log')
    baseline, fixed = _counts(before, executor), _counts(after, executor)
    qualified = baseline['failed'] > 0 and trials == fixed['passed'] == 40
    result = dict(id=case_id, test_id=test, image=image, parent_sha=parent, fix_sha=fix,
                  parent=baseline, fix=fixed, verdict='QUALIFIED' if qualified else 'NOT QUALIFIED')
    _write_json(result, directory / 'qualify.json')
    return directory, result


def _entries(repo: Path, directory: Path, result: dict) -> tuple[dict, dict]:
    name, url = _origin(repo)
    target = {key: result[key] for key in ('id', 'parent_sha', 'fix_sha', 'test_id', 'image')}
    target.update(repo=name, upstream_url=url, baseline_fail_rate_40=result['parent']['fail_rate'],
                  fix_fail_rate_40=result['fix']['fail_rate'], category='unknown')
    plan = dict(id=result['id'], repo_path=str(directory / 'parent'), test_id=result['test_id'], image=result['image'],
                baseline_trials=150, max_candidate_trials=20000,
                draft_pr=dict(fork_owner='sohamsssssssssssssssss', fork_repo=name, base='main'))
    return target, plan


def _has_randomly(spec: TrialSpec, executor: Executor) -> bool:
    argv = DockerExecutor.argv(spec)
    probe = 'import importlib.util; raise SystemExit(0 if importlib.util.find_spec("pytest_randomly") else 1)'
    result = executor.run([*argv[:argv.index('-w') + 3], 'python', '-c', probe], 30)
    if result.timed_out or result.returncode not in (0, 1):
        raise ValueError(f'Could not inspect image {spec.image}: {result.stderr_tail}')
    return result.returncode == 0


def scan(repo: Path, image: str, select: str, runs: int, executor: Executor) -> list[dict]:
    repo = _existing_directory(repo)
    _trial_inputs(select, image)
    spec = TrialSpec(repo, select, image, runs, 'baseline', 'scan', cpus='1')
    counts: dict[str, Counter] = defaultdict(Counter)
    for outcomes, _ in _runs(spec, executor, _has_randomly(spec, executor)):
        for test_id, outcome in outcomes.items():
            counts[test_id][outcome] += 1
    return [dict(test_id=test_id, passed=row['pass'], failed=row['fail'], runs=runs,
                 not_counted=runs - row['pass'] - row['fail'], fail_rate=row['fail'] / runs)
            for test_id, row in sorted(counts.items()) if row['pass'] and row['fail']]


def _write_json(value: object, path: Path | None = None) -> None:
    text = json.dumps(value, indent=2)
    if path is None:
        print(text)
    else:
        _output_path(path).write_text(text + '\n', encoding='utf-8')


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('must be positive')
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    mining = commands.add_parser('mine', help='find test-only fixes in local Git history')
    mining.add_argument('clone', type=Path)
    mining.add_argument('--since', default='2021-01-01')
    mining.add_argument('--limit', type=_positive, default=50)
    mining.add_argument('--out', type=Path)
    qualification = commands.add_parser('qualify', help='replay a selector at the parent and fix')
    qualification.add_argument('clone', type=Path)
    for flag in ('--fix', '--test', '--image'):
        qualification.add_argument(flag, required=True)
    qualification.add_argument('--trials', type=_positive, default=40)
    qualification.add_argument('--out-dir', type=Path, default=Path.home() / 'ns-work/discover')
    qualification.add_argument('--emit', action='store_true')
    scanning = commands.add_parser('scan', help='find mixed outcomes in a checkout')
    scanning.add_argument('checkout', type=Path)
    scanning.add_argument('--image', required=True)
    scanning.add_argument('--select', required=True)
    scanning.add_argument('--runs', type=_positive, default=20)
    return parser


def _run(args: argparse.Namespace, executor: Executor) -> None:
    if args.command == 'mine':
        out = _output_path(args.out) if args.out is not None else None
        _write_json(mine(args.clone, args.since, args.limit), out)
    elif args.command == 'scan':
        _write_json(scan(args.checkout, args.image, args.select, args.runs, executor))
    else:
        directory, result = qualify(args.clone, args.fix, args.test, args.image, args.trials,
                                    args.out_dir.expanduser(), executor)
        print(f"{result['verdict']}: {result['test_id']} ({directory / 'qualify.json'})")
        if args.emit and result['verdict'] == 'QUALIFIED':
            target, plan = _entries(args.clone, directory, result)
            _write_json({'targets/cases.json': target, 'night-plan case': plan})


def main(argv: list[str] | None = None, *, executor: Executor | None = None) -> None:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        _run(args, executor if executor is not None else DockerDiscoveryExecutor())
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        detail = exc.stderr.decode(errors='replace').strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
        parser.error(detail)


if __name__ == '__main__':
    main()
