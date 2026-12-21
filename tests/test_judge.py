import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from nightshift.judge import _check_target, _fix, _job, _read, _upper, describe, main, overlap
from nightshift.report import generate, render
from nightshift.runner import TrialSummary
from nightshift.stats import cp_interval, zero_failure_upper


FILE = 'tests/test_example.py'
TEST = f'{FILE}::test_example'
PARENT = 'def test_example():\n    assert list({"a", "b"}) == ["a", "b"]\n'


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


@pytest.mark.parametrize(('ours', 'theirs', 'kind'), [
    (['a.py'], ['a.py'], 'same'), (['a.py', 'b.py'], ['a.py'], 'overlap'),
    (['a.py'], ['b.py'], 'disjoint'), ([], ['a.py'], 'disjoint'),
])
def test_file_overlap(ours, theirs, kind):
    assert overlap(ours, theirs) == kind


def test_ast_diff():
    before = 'class TestClass:\n    async def test_a(self):\n        assert 1\n'
    after = before.replace('assert 1', 'assert 2') + '\ndef test_new():\n    assert True\n'
    info, diff = describe({FILE: before, 'deleted': 'last line'}, {FILE: after})
    assert info == {'files': ['deleted', FILE], 'tests': {FILE: ['TestClass.test_a', 'test_new']},
                    'added': 4, 'removed': 2}
    assert '+++ /dev/null' in diff and '\\ No newline at end of file' in diff
    assert describe({FILE: before}, {FILE: before + '\n# comment\n'})[0]['tests'] == {}


def test_upper_ignores_errored_trials():
    assert _upper(TrialSummary(7, 1, 2, 0, 10)) == cp_interval(1, 8, .95)[1]
    assert _upper(TrialSummary(0, 0, 2, 0, 2)) is None


@pytest.mark.parametrize(('field', 'value'), [
    ('parent_sha', '--help'), ('fix_sha', 'f' * 39), ('fix_sha', 'F' * 40),
    ('upstream_url', 'https://example.com/org/repo'), ('upstream_url', 'https://github.com/org/repo?x=y'),
    ('upstream_url', None), ('id', '../case'), ('repo', '-repo'),
])
def test_reject_invalid_target(field, value):
    target = {'id': 'case', 'repo': 'example', 'upstream_url': 'https://github.com/org/repo.git',
              'parent_sha': 'a' * 40, 'fix_sha': 'f' * 40}
    target[field] = value
    with pytest.raises(ValueError, match=f'Invalid {field}'):
        _check_target(target)


@pytest.mark.parametrize(('field', 'value'), [
    ('job', '../job'), ('revision_job', 'job/sonar'), ('job', ''), ('job', 123),
])
def test_reject_invalid_job(field, value):
    with pytest.raises(ValueError, match=f'Invalid {field}'):
        _job({field: value, 'sonar_history': [True]})


@pytest.mark.parametrize('name', ['tests/../outside.py', '/abs.py', 'nested/.Git/config'])
def test_reject_unsafe_git_file(tmp_path, monkeypatch, name):
    def git_output(_repo, command, *args):
        if command == 'rev-parse':
            return 'false\n'
        assert command == 'diff'  # Never read the blob for a rejected file name.
        return f'M\0{name}\0'

    monkeypatch.setattr('nightshift.judge._git', git_output)
    with pytest.raises(ValueError, match='Invalid patch file name'):
        _fix(tmp_path, {'parent_sha': 'a' * 40, 'fix_sha': 'f' * 40})


def test_reject_json_outside_checkout(tmp_path):
    root = tmp_path / 'checkout'
    root.mkdir()
    outside = write(tmp_path, 'outside.json', '{}')
    (root / 'linked.json').symlink_to(outside)
    for path in (outside, Path('linked.json'), Path('../outside.json')):
        with pytest.raises(ValueError, match='Expected a JSON file inside'):
            _read(root, path)


@pytest.mark.parametrize('saved', [
    None, [], {}, {'plan': []}, {'plan': {'cases': []}},
    {'plan': {'cases': {}}, 'cases': []},
    {'plan': {'cases': []}, 'cases': {}},
    {'plan': {'cases': [None]}, 'cases': [{}]},
    {'plan': {'cases': [{'test_id': 'test_public'}]}, 'cases': [None]},
    {'plan': {'cases': [{'test_id': 'test_public'}]}, 'cases': [{'job': []}]},
    {'plan': {'cases': [{'test_id': 'test_public'}]}, 'cases': [{'validation': {'ok': False}}]},
    {'plan': {'cases': [{}]}, 'cases': [{}]},
    {'plan': {'cases': [{'test_id': 3}]}, 'cases': [{}]},
])
def test_malformed_checkpoint_for_report_and_judge(tmp_path, capsys, saved):
    run = tmp_path / 'runs/fixture'
    write(run, 'summary.json', json.dumps({
        'start': '2026-12-19T18:00:00Z', 'end': '2026-12-19T19:00:00Z',
        'simulated': True, 'cases': [{'test': '[redacted]'}],
    }))
    write(run, 'events.jsonl', '')
    write(tmp_path, 'state/night/fixture/checkpoint.json', json.dumps(saved))
    write(tmp_path, 'targets.json', '[]')
    write(tmp_path, 'plan.json', '{"cases": []}')
    assert '<h2>[redacted]</h2>' in generate(run).read_text()
    assert capsys.readouterr().err == 'note: checkpoint unreadable, test names stay redacted\n'
    with pytest.raises(SystemExit) as error:
        main([str(run), '--upstream-root', str(tmp_path), '--targets', 'targets.json', '--plan', 'plan.json'])
    assert error.value.code == 1
    message = capsys.readouterr().err
    assert message.startswith('checkpoint unreadable:') and len(message.splitlines()) == 1
    assert not (run / 'judge.json').exists()


@pytest.mark.parametrize('mode', ['patch', 'no_patch', 'redacted', 'missing'])
def test_fake_judge_and_report(tmp_path, monkeypatch, capsys, mode):
    upstream = tmp_path / 'upstream/example'
    repo = tmp_path / 'parent'
    write(upstream, FILE, PARENT)
    git(upstream, 'init')
    git(upstream, 'add', '.')
    git(upstream, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.com',
        'commit', '-m', 'parent')
    parent = git(upstream, 'rev-parse', 'HEAD')
    git(tmp_path, 'clone', str(upstream), str(repo))
    fix_text = 'import pytest\n\n@pytest.mark.skip(reason="<fixture>")\n' + PARENT
    write(upstream, FILE, fix_text)
    git(upstream, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.com',
        'commit', '-am', 'fix')
    fix = git(upstream, 'rev-parse', 'HEAD')
    targets = write(tmp_path, 'targets.json', json.dumps([
        {'id': 'case', 'repo': 'example', 'parent_sha': parent, 'fix_sha': fix,
         'upstream_url': 'https://github.com/org/example',
         'test_id': TEST, 'category': '<category>'},
    ]))
    plan = write(tmp_path, 'plan.json', json.dumps({'cases': [
        {'test_id': TEST, 'image': 'fixture:latest', 'repo_path': 'parent'},
    ]}))
    run = tmp_path / 'runs' / 'fixture'
    summary = {'start': '2026-12-19T18:00:00Z', 'end': '2026-12-19T19:00:00Z',
               'simulated': True, 'cases': [
                   {'test': TEST, 'job': 'original', 'revision_job': 'revision',
                    'sonar_history': [{'status': 'ERROR', 'pr': 'https://github.com/team/repo/pull/1'}],
                    'upper': 0.03, 'decision': 'verified',
                    'candidate': {'total': 100, 'failed': 0, 'passed': 100, 'errored': 0}},
                   {'test': 'unmatched'},
               ]}
    if mode == 'redacted':
        write(tmp_path, 'state/night/fixture/checkpoint.json', json.dumps({
            'plan': {'cases': [{'test_id': TEST}, {'test_id': 'unmatched'}]},
            'cases': [summary['cases'][0].copy(), {'job': 'other'}],
        }))
        summary['cases'][0]['test'] = f'{FILE}::[redacted]'
    if mode in {'redacted', 'missing'}:
        summary['cases'][0].update(job='[redacted]', revision_job='[redacted]')
    write(run, 'summary.json', json.dumps(summary))
    write(run, 'events.jsonl', '')
    if mode != 'missing':
        write(tmp_path, 'state/crew/original/engineer/patch/tests/unused.py', 'assert False\n')
    no_patch = mode == 'no_patch'
    if mode in {'patch', 'redacted'}:
        write(tmp_path, f'state/crew/revision/engineer/patch/{FILE}', PARENT.replace('list', 'sorted'))
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    expected = summary.copy()
    if mode == 'redacted':
        expected['cases'] = [{**summary['cases'][0], 'test': TEST}, summary['cases'][1]]
    assert generate(run).read_text() == render(expected, [])
    args = [str(run), '--upstream-root', str(upstream.parent), '--targets', targets.name,
            '--plan', plan.name, '--executor', 'fake']
    if mode == 'missing':
        with pytest.raises(SystemExit) as error:
            main([*args, '--n', '3'])
        assert error.value.code == 1
        assert capsys.readouterr().err == f'No crew job found for case {TEST!r} in run \'fixture\'\n'
        assert not (run / 'judge').exists()
        return
    main([*args, '--n', '3'])
    stale = write(run, 'judge/case/stale', '')
    main([*args, '--n', '2'])
    assert not stale.exists()
    judge = json.loads((run / 'judge.json').read_text())
    summary_test = summary['cases'][0]['test']
    assert list(judge['cases']) == [summary_test]
    row = judge['cases'][summary_test]
    assert row['overlap'] == ('disjoint' if no_patch else 'same')
    assert row['ours']['status'] == ('no patch' if no_patch else 'patch')
    assert row['ours']['trials'] == 100 and row['ours']['upper'] == 0.03
    maintainer = row['maintainer']
    assert maintainer['tests'] == {FILE: ['test_example']}
    assert not maintainer['validator']['ok']
    assert maintainer['trials'] == 2 and maintainer['failures'] == 0
    assert maintainer['upper'] == zero_failure_upper(2, .95)
    assert (run / 'judge/case/patch' / FILE).read_text() == fix_text
    assert (repo / FILE).read_text() == PARENT
    ledger = run / 'judge/case/ledger.sqlite3'
    html = generate(run).read_text()
    for text in ('Maintainer comparison', 'Rejected', '&lt;category&gt;', '&lt;fixture&gt;',
                 'Simulated maintainer trials', '<details>', '100 trials', '2 trials',
                 'Parent → maintainer · Maintainer fix: +3/-0'):
        assert text in html
    with closing(sqlite3.connect(ledger)) as db:
        assert db.execute('SELECT COUNT(*) FROM attempts').fetchone() == (3,)
