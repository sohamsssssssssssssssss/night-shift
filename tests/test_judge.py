import json
import sqlite3
import subprocess
from contextlib import closing

import pytest

from nightshift.judge import _upper, describe, main, overlap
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


@pytest.mark.parametrize('no_patch', [False, True])
def test_fake_judge_and_report(tmp_path, monkeypatch, no_patch):
    monkeypatch.chdir(tmp_path)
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
         'test_id': TEST, 'category': '<category>'},
    ]))
    plan = write(tmp_path, 'plan.json', json.dumps({'cases': [
        {'test_id': TEST, 'image': 'fixture:latest', 'repo_path': str(repo)},
    ]}))
    run = tmp_path / 'run'
    summary = {'start': '2026-12-19T18:00:00Z', 'end': '2026-12-19T19:00:00Z',
               'simulated': True, 'cases': [
                   {'test': TEST, 'job': 'original', 'revision_job': 'revision',
                    'sonar_history': [{'status': 'ERROR', 'pr': 'https://github.com/team/repo/pull/1'}],
                    'upper': 0.03, 'decision': 'verified',
                    'candidate': {'total': 100, 'failed': 0, 'passed': 100, 'errored': 0}},
                   {'test': 'unmatched'},
               ]}
    write(run, 'summary.json', json.dumps(summary))
    write(run, 'events.jsonl', '')
    write(tmp_path, 'state/crew/original/engineer/patch/tests/unused.py', 'assert False\n')
    if not no_patch:
        write(tmp_path, f'state/crew/revision/engineer/patch/{FILE}', PARENT.replace('list', 'sorted'))
    assert generate(run).read_text() == render(summary, [])
    args = [str(run), '--upstream-root', str(upstream.parent), '--targets', str(targets),
            '--plan', str(plan), '--executor', 'fake']
    main([*args, '--n', '3'])
    stale = write(run, 'judge/case/stale', '')
    main([*args, '--n', '2'])
    assert not stale.exists()
    judge = json.loads((run / 'judge.json').read_text())
    assert list(judge['cases']) == [TEST]
    row = judge['cases'][TEST]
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
                 'Simulated maintainer trials', '<details>', '100 trials', '2 trials'):
        assert text in html
    with closing(sqlite3.connect(ledger)) as db:
        assert db.execute('SELECT COUNT(*) FROM attempts').fetchone() == (3,)
