import json
import subprocess
import sys
from pathlib import Path

import pytest

from nightshift.discover import _xml_outcomes, main
from nightshift.runner import ExecResult


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


def commit(repo, message, **files):
    for path, text in files.items():
        location = repo / path
        location.parent.mkdir(parents=True, exist_ok=True)
        location.write_text(text)
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', message)
    return git(repo, 'rev-parse', 'HEAD')


TEST_PATH = 'tests/test_sample.py'
SELECTOR = f'{TEST_PATH}::TestSample::test_method'
OLD = '''def test_function():
    assert True
    assert False


class TestSample:
    def test_method(self):
        assert False
'''
FIXED = OLD.replace('    assert False\n\n', '\n').replace('assert False', 'assert True')


@pytest.fixture
def history(tmp_path):
    repo = tmp_path / 'clone'
    repo.mkdir()
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.name', 'Fixture')
    git(repo, 'config', 'user.email', 'test@example.com')
    git(repo, 'remote', 'add', 'origin', 'git@github.com:fixture/example.git')
    parent = commit(repo, 'Initial tests', **{TEST_PATH: OLD})
    fix = commit(repo, 'Fix INTERMITTENT tests\nsecond line', **{TEST_PATH: FIXED})
    commit(repo, 'Fix timing in implementation', **{'src/example.py': 'x = 1\n', TEST_PATH: OLD})
    commit(repo, 'Adjust test text', **{TEST_PATH: OLD + '\n'})
    return repo, parent, fix


def test_mine_cli(history, tmp_path, capsys):
    repo, parent, fix = history
    out = tmp_path / 'mined.json'
    main(['mine', str(repo), '--since', '2021-01-01 00:00:00 +0000', '--limit', '1', '--out', str(out)])
    assert capsys.readouterr().out == ''
    assert json.loads(out.read_text()) == [dict(
        fix_sha=fix, parent_sha=parent, files=[TEST_PATH], message='Fix INTERMITTENT tests',
        selectors=[f'{TEST_PATH}::test_function', SELECTOR],
    )]


def test_mine_rejects_option_like_since(tmp_path, capsys):
    with pytest.raises(SystemExit, match='2'):
        main(['mine', str(tmp_path), '--since=--all'])
    assert 'Invalid --since' in capsys.readouterr().err


def result(code, *cases, timeout=False):
    xml = '<testsuites><testsuite>' + ''.join(cases) + '</testsuite></testsuites>'
    return ExecResult(code, xml, '', timeout)


def testcase(name='test_method', outcome=''):
    return (f'<testcase file="{TEST_PATH}" classname="tests.test_sample.TestSample" '
            f'name="{name}">{outcome}</testcase>')


PASS = result(0, testcase())
FAIL = result(1, testcase(outcome='<failure/>'))
SKIP = result(0, testcase(outcome='<skipped/>'))
ERROR = result(1, testcase(outcome='<error/>'))
COLLECTION = result(2, '<testcase><error/></testcase>')
TIMEOUT = result(0, testcase(), timeout=True)
MISSING_DEP = result(4)


class FakeExecutor:
    def __init__(self, results):
        self.results = iter(results)
        self.calls = []

    def run(self, argv, timeout_s):
        self.calls.append((argv, timeout_s))
        return next(self.results)


@pytest.mark.parametrize(('parent_result', 'fix_result', 'trials', 'verdict'), [
    (FAIL, PASS, 40, 'QUALIFIED'),
    (SKIP, PASS, 40, 'NOT QUALIFIED'),
    (FAIL, SKIP, 40, 'NOT QUALIFIED'),
    (FAIL, PASS, 39, 'NOT QUALIFIED'),
])
def test_qualify_cli(history, tmp_path, capsys, parent_result, fix_result, trials, verdict):
    repo, parent, fix = history
    output = tmp_path / 'evidence'
    excluded = [TIMEOUT, COLLECTION, MISSING_DEP, ERROR, SKIP]
    executor = FakeExecutor([result(1), result(0), parent_result, *excluded, *([PASS] * (trials - 6)),
                             fix_result, *([PASS] * (trials - 1))])
    main(['qualify', str(repo), '--fix', fix, '--test', SELECTOR, '--image', 'fixture-replay',
          '--out-dir', str(output), '--trials', str(trials), '--emit'], executor=executor)
    directory, = output.iterdir()
    assert (directory / 'parent' / TEST_PATH).read_text() == OLD
    assert (directory / 'fix' / TEST_PATH).read_text() == FIXED
    assert not list(directory.rglob('.git'))
    evidence = json.loads((directory / 'qualify.json').read_text())
    assert evidence['verdict'] == verdict
    assert evidence['parent']['not_counted'] == 5 + (parent_result == SKIP)
    assert evidence['parent']['failed'] == (parent_result == FAIL)
    assert evidence['fix']['passed'] == trials - (fix_result == SKIP)
    line, _, emitted = capsys.readouterr().out.partition('\n')
    assert line.startswith(verdict + ':')
    if verdict == 'QUALIFIED':
        entries = json.loads(emitted)
        assert entries['targets/cases.json'] == dict(
            id=directory.name, repo='example', upstream_url='https://github.com/fixture/example',
            parent_sha=parent, fix_sha=fix, test_id=SELECTOR, image='fixture-replay',
            baseline_fail_rate_40=1 / 35, fix_fail_rate_40=0.0, category='unknown',
        )
        assert entries['night-plan case'] == dict(
            id=directory.name, repo_path=str(directory / 'parent'), test_id=SELECTOR, image='fixture-replay',
            baseline_trials=150, max_candidate_trials=20000,
            draft_pr=dict(fork_owner='sohamsssssssssssssssss', fork_repo='example', base='main'),
        )
    else:
        assert not emitted

    inspect, build, *runs = [argv for argv, _ in executor.calls]
    assert inspect == ['docker', 'image', 'inspect', 'fixture-replay']
    assert build[:3] == ['docker', 'build', '-f']
    assert Path(build[3]).name == 'generic.Dockerfile'
    assert build[4:] == ['--progress=plain', '--build-context', f'nightshift={Path(build[3]).parent}',
                         '-t', 'fixture-replay', str(directory / 'parent')]
    assert not (directory / 'build.log').exists()
    assert len(runs) == 2 * trials
    for index, argv in enumerate(runs):
        assert_isolated(argv)
        snapshot = 'parent' if index < trials else 'fix'
        assert f'{directory / snapshot}:/work:ro' in argv
        assert argv[-2:] == ['--', SELECTOR]
        assert 'randomly' not in argv


def assert_isolated(argv):
    assert argv[:3] == ['docker', 'run', '--rm']
    for flag, expected in (('--network', 'none'), ('--memory', '2g'), ('--cpus', '1'),
                           ('--tmpfs', '/scratch:rw,noexec,nosuid,size=256m')):
        assert argv[argv.index(flag) + 1] == expected
    assert '--read-only' in argv
    assert not any(arg.startswith('PYTHONPATH') for arg in argv)
    assert 0 <= int(next(arg.split('=')[1] for arg in argv if arg.startswith('PYTHONHASHSEED='))) < 2**32
    assert argv[argv.index('-m'):][:5] == ['-m', 'pytest', '-q', '-p', 'no:cacheprovider']
    assert argv[argv.index('--junitxml') + 1] == '/scratch/nightshift.xml'


@pytest.mark.parametrize('randomly', [True, False])
def test_scan_cli(tmp_path, capsys, randomly):
    red = result(1, testcase('test_mixed[x]', '<failure/>'), testcase('test_no_pass', '<failure/>'),
                 testcase('test_always_pass'))
    green = result(0, testcase('test_mixed[x]'), testcase('test_no_pass', '<skipped/>'),
                   testcase('test_always_pass'))
    executor = FakeExecutor([result(0 if randomly else 1), red, green, TIMEOUT, COLLECTION])
    main(['scan', str(tmp_path), '--image', 'fixture-replay', '--select', 'tests', '--runs', '4'],
         executor=executor)
    assert json.loads(capsys.readouterr().out) == [dict(
        test_id=f'{TEST_PATH}::TestSample::test_mixed[x]', failed=1, passed=1,
        runs=4, not_counted=2, fail_rate=0.25,
    )]
    probe, *runs = [argv for argv, _ in executor.calls]
    assert 'pytest_randomly' in probe[-1] and 'none' in probe
    assert len(runs) == 4
    for argv in runs:
        assert_isolated(argv)
        assert ('randomly' in argv) == randomly
        assert argv[-2:] == ['--', 'tests']


@pytest.mark.parametrize(('flag', 'value', 'message'), [
    ('--test', '-x', 'Invalid test selector'),
    ('--fix', 'HEAD', 'Invalid commit SHA'),
    ('--image', 'fixture:replay', 'Invalid image tag'),
])
def test_invalid_qualification_input(tmp_path, capsys, flag, value, message):
    executor = FakeExecutor([])
    options = {'--test': SELECTOR, '--fix': '1234567', '--image': 'fixture-replay'}
    options[flag] = value
    with pytest.raises(SystemExit, match='2'):
        main(['qualify', str(tmp_path), *(f'{key}={val}' for key, val in options.items())],
             executor=executor)
    assert message in capsys.readouterr().err
    assert not executor.calls


@pytest.mark.parametrize('command', ['mine', 'qualify'])
def test_rejects_output_symlink_outside_allowed_roots(tmp_path, monkeypatch, capsys, command):
    allowed = tmp_path / 'temp'
    allowed.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    (allowed / 'link').symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr('nightshift.discover.gettempdir', lambda: str(allowed))
    output = allowed / 'link' / 'report'
    options = ['--out', str(output)] if command == 'mine' else [
        '--out-dir', str(output), '--fix', '1234567', '--test', SELECTOR, '--image', 'fixture-replay',
    ]
    with pytest.raises(SystemExit, match='2'):
        main([command, str(tmp_path), *options], executor=FakeExecutor([]))
    assert 'Output must be inside' in capsys.readouterr().err
    assert not list(outside.iterdir())


def test_reports_first_not_counted_on_both_sides(history, tmp_path):
    repo, _, fix = history
    parent_result = ExecResult(4, '', 'prefix' + 'x' * 600, False)
    fix_result = ExecResult(-1, '', 'timed out', True)
    executor = FakeExecutor([result(0), parent_result, TIMEOUT, fix_result, COLLECTION])
    main(['qualify', str(repo), '--fix', fix[:7], '--test', SELECTOR, '--image', 'fixture-replay',
          '--trials', '2', '--out-dir', str(tmp_path / 'evidence')], executor=executor)
    report, = (tmp_path / 'evidence').glob('*/qualify.json')
    evidence = json.loads(report.read_text())
    assert evidence['fix_sha'] == fix
    assert evidence['parent']['first_not_counted'] == dict(returncode=4, timed_out=False, stderr_tail='x' * 600)
    assert evidence['fix']['first_not_counted'] == dict(returncode=-1, timed_out=True, stderr_tail='timed out')


def test_failed_build_saves_full_log_and_reports_last_40_lines(history, tmp_path, capsys):
    repo, _, fix = history
    output = tmp_path / 'evidence'
    lines = [f'build line {i:02}: ' + 'x' * 80 for i in range(60)]
    log = '\n'.join(lines) + '\n'
    executor = FakeExecutor([result(1), ExecResult(1, log, '', False)])
    with pytest.raises(SystemExit, match='2'):
        main(['qualify', str(repo), '--fix', fix, '--test', SELECTOR, '--image', 'fixture-replay',
              '--out-dir', str(output)], executor=executor)
    log_path, = output.glob('*/build.log')
    assert log_path.read_text() == log
    error = capsys.readouterr().err
    assert str(log_path) in error
    assert error.endswith('\n'.join(lines[-40:]) + '\n')
    assert lines[-41] not in error
    assert len(executor.calls) == 2


def test_generic_dockerfile_uses_install_script_and_snapshot_version():
    build_dir = Path(__file__).resolve().parents[1] / 'targets/build'
    dockerfile = (build_dir / 'generic.Dockerfile').read_text()
    assert (build_dir / 'generic-install.sh').is_file()
    assert 'PYTHONPATH=/work' in dockerfile.split()
    assert '/work/src' not in dockerfile
    assert not any(line.lstrip().startswith('COPY ') for line in dockerfile.splitlines())
    assert '--mount=type=bind,source=.,target=/src,rw' in dockerfile
    assert '--mount=type=bind,from=nightshift,source=generic-install.sh,target=/opt/generic-install.sh' in dockerfile
    assert dockerfile.index('SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0') < dockerfile.index('&& sh /opt/generic-install.sh')


def test_generic_install_reads_optional_requirements_from_snapshot(tmp_path):
    script = Path(__file__).resolve().parents[1] / 'targets/build/generic-install.sh'
    python = tmp_path / 'fake-python'
    python.write_text('''#!/bin/sh
if [ "$1" = "-m" ] && [ "$5" = "-r" ]; then
    printf '%s\\n' "$6"
    cat "$6"
fi
''')
    python.chmod(0o755)
    (tmp_path / 'requirements').mkdir()
    files = ['dev-requirements.txt', 'requirements-dev.txt', 'test-requirements.txt',
             'requirements/test-unit.txt', 'requirements/tests.txt', 'requirements/dev.txt']
    for name in files:
        (tmp_path / name).write_text('-e .\n-r common.txt\n')
    (tmp_path / 'requirements/common.txt').touch()
    completed = subprocess.run(['sh', str(script), str(python)], cwd=tmp_path, check=True,
                               capture_output=True, text=True, timeout=30)
    assert completed.stdout.splitlines() == [line for name in files for line in (name, '-e .', '-r common.txt')]


def test_reads_real_pytest_xml(tmp_path):
    test_file = tmp_path / 'test_actual.py'
    test_file.write_text('''import pytest

class TestActual:
    @pytest.mark.parametrize("value", [0, 1])
    def test_parameter(self, value):
        assert value

    @pytest.mark.skip
    def test_skip(self):
        pass
''')
    report = tmp_path / 'results.xml'
    completed = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
                                '-o', 'junit_family=xunit1', '--junitxml', str(report), '--', test_file.name],
                               cwd=tmp_path, capture_output=True, timeout=30)
    assert completed.returncode == 1, completed.stderr.decode()
    assert _xml_outcomes(ExecResult(completed.returncode, report.read_text(), '', False)) == {
        'test_actual.py::TestActual::test_parameter[0]': 'fail',
        'test_actual.py::TestActual::test_parameter[1]': 'pass',
        'test_actual.py::TestActual::test_skip': 'not_counted',
    }
