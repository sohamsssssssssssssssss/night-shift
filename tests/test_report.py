import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from nightshift.report import _patch_size, generate, render
from nightshift.stats import cp_interval


DEMO = Path(__file__).resolve().parents[1] / 'docs/sample-report'


@pytest.mark.parametrize(('diff', 'size'), [
    ('', (0, 0)),
    ('--- a/test_a.py\n+++ b/test_a.py\n', (0, 0)),
    ('--- a/test_a.py\n+++ b/test_a.py\n@@ -1 +1 @@\n--- removed\n+++ added\n'
     '--- /dev/null\n+++ b/test_b.py\n@@ -0,0 +1,2 @@\n+first\n+second\n', (3, 1)),
])
def test_patch_size(diff, size):
    assert _patch_size(diff) == size


def test_report_patch_sizes():
    summary = json.loads((DEMO / 'summary.json').read_text())
    summary['cases'] = [
        {'test': 'first', 'diff': '@@ -1 +1 @@\n-old\n+new\n'},
        {'test': 'second', 'diff': '@@ -1 +1,2 @@\n-old\n+new\n+extra\n'},
        {'test': 'third', 'diff': ''},
    ]
    banner, first, second, third = render(summary, []).split('<article')
    assert 'Median patch size: 2.5 changed lines' in banner
    assert 'Patch size: +1/-1</summary>\n<pre>' in first
    assert 'Patch size: +2/-1</summary>\n<pre>' in second
    assert 'Patch size: no patch' in third
    assert 'Maintainer fix:' not in first + second + third
    summary['cases'] = summary['cases'][2:]
    assert 'Median patch size:' not in render(summary, [])


def test_crash_report(tmp_path):
    run = DEMO.parents[1] / 'runs/20261220-101711'
    for name in ('summary.json', 'events.jsonl'):
        (tmp_path / name).write_bytes((run / name).read_bytes())
    with patch('nightshift.report.sonar.inspect_pr', return_value={}):
        html = generate(tmp_path).read_text()
    story, timeline = html.split('<summary>Timeline</summary>')
    for section in (story, timeline):
        assert 'It resumed and kept all 3,079 finished trials.' in section
    assert 'A crash interrupted the run.' in story.split('What went wrong / what to doubt')[1]


def test_clean_resume_is_not_a_crash():
    summary = json.loads((DEMO / 'summary.json').read_text())
    events = [dict(ts=summary['start'], event='run.resumed', job='night', data={})]
    html = render(summary, events)
    assert 'stopped mid-run' not in html and 'A crash interrupted' not in html


def test_mixed_report(monkeypatch):
    monkeypatch.delenv('NIGHTSHIFT_REPORT_TZ', raising=False)
    summary = json.loads((DEMO / 'summary.json').read_text())
    case = summary['cases'][0]
    case['baseline'] = {'failed': 3, 'total': 10}
    summary['cases'].extend([
        {'test': '<script>alert(1)</script>', 'decision': 'rejected', 'source': 'planted',
         'reasons': ['SKIP'], 'diff': '+ <script>', 'pr': 'javascript:alert(1)',
         'validation': {'ok': False, 'reasons': [
             {'code': 'SKIP', 'path': 'bad.py', 'detail': '<skip>'}]}},
        {'test': 'timeout', 'decision': 'needs_human', 'reasons': ['Tirion timed out']},
    ])
    events = [{'ts': summary['start'], 'job': 'demo', 'step': '<step>', 'event': event, 'data': {}}
              for event in ('crash.detected', 'run.resumed', 'workflow.step.retrying')]
    html = render(summary, events)
    assert html == render(summary, events)
    for item in ('VERIFIED 1', 'REJECTED 1', 'UNPROVEN 0', 'NEEDS_HUMAN 1', '59 trials',
                 'Validator: Rejected — SKIP · bad.py · &lt;skip&gt;', '&lt;script&gt;', 'Tirion timed out',
                 '21:06 IST. Coffee is on you.', 'Honest limits', 'Simulated executor', 'Simulated trials illustrate the workflow'):
        assert item in html
    assert html.index('What needs Sam') < html.index('timeout') < html.index('<article')
    assert html.count('PLANTED PATCH (demo, not written by the engineer)') == 1
    assert '<script>' not in html and 'javascript:' not in html and '<step>' not in html
    assert 'crash.detected' in html and 'run.resumed' in html
    assert 'It resumed from the last checkpoint.' in html and 'kept all' not in html
    assert 'workflow.step.retrying' not in html
    low, high = cp_interval(3, 10, 0.975)
    assert f'{low:.2%}–{high:.2%}' in html


@pytest.mark.parametrize('explicit,gap,active', [(True, '4m', '6m'), (False, '3m', '7m')])
def test_report_heartbeat_gaps(explicit, gap, active):
    summary = json.loads((DEMO / 'summary.json').read_text())
    summary.update(start='2026-12-20T00:00:00+00:00', end='2026-12-20T00:10:00+00:00')
    events = [dict(ts=f'2026-12-20T00:{minute}:00+00:00', event='heartbeat', data={}, job='night')
              for minute in ('00', '01', '05', '06')]
    if explicit:
        events.insert(2, dict(events[2], event='clock.gap', data={'seconds': 240}))
    banner = render(summary, events).split('<article')[0]
    assert f'Heartbeat gaps totalled {gap}' in banner
    assert f'Estimated active time: {active}' in banner


@pytest.mark.parametrize('verified', [0, 2])
def test_report_costs_and_per_fix_average(verified):
    summary = json.loads((DEMO / 'summary.json').read_text())
    cases = summary['cases'] = [
        {'test': 'first', 'job': 'first', 'baseline': {'failed': 0, 'total': 3},
         'candidate': {'total': 5, 'passed': 5, 'failed': 0, 'errored': 0}},
        {'test': 'second', 'job': 'second', 'baseline': {'failed': 0, 'total': 4}},
        {'test': 'third', 'job': 'third', 'baseline': {'failed': 0, 'total': 3}},
    ]
    for index, case in enumerate(cases):
        case['decision'] = 'verified' if index < verified else 'rejected'
    events = [{'ts': f'2026-12-19T00:00:{secs:02d}Z', 'job': job, 'event': event, 'data': data}
              for secs, job, event, data in [
                  (0, 'first', 'case.started', {}), (1, 'first', 'tirion.started', {}),
                  (2, 'second', 'case.started', {}), (3, 'second', 'tirion.started', {}),
                  (5, 'first', 'tirion.exit', {}), (7, 'second', 'tirion.exit', {}),
                  (8, 'first', 'tirion.started', {}), (10, 'first', 'tirion.exit', {}),
                  (11, 'first', 'engineer.usage', {'tokens': {'total_tokens': 12, 'detail': 'private'}}),
                  (12, 'first', 'engineer.usage', {'tokens': {'total_tokens': 3, 'cached': False}}),
                  (13, 'third', 'case.started', {}),
              ]]
    html = render(summary, events)
    assert 'Cost: 2 Tirion calls · Tirion time: 0m 06.0s · Tirion tokens: total_tokens: 15 · Docker trials: 8' in html
    assert 'Cost: 1 Tirion call · Tirion time: 0m 04.0s · Tirion tokens: not recorded · Docker trials: 4' in html
    assert 'private' not in html and 'cached' not in html
    if verified:
        assert 'Per verified fix: 1.50 Tirion calls · 0m 05.0s Tirion time · 7.50 trials' in html
    else:
        assert 'no verified fixes' in html and 'Per verified fix:' not in html


def test_report_zone_and_midnight_rollover(monkeypatch):
    summary = json.loads((DEMO / 'summary.json').read_text())
    summary.update(start='2026-12-19T18:29:00Z', end='2026-12-19T18:31:00Z')
    monkeypatch.delenv('NIGHTSHIFT_REPORT_TZ', raising=False)
    html = render(summary, [])
    assert '2026-12-19 23:59:00 IST → 2026-12-20 00:01:00 IST' in html
    assert 'clocked out at 00:01 IST' in html
    monkeypatch.setenv('NIGHTSHIFT_REPORT_TZ', 'UTC')
    html = render(summary, [])
    assert '2026-12-19 18:29:00 UTC → 2026-12-19 18:31:00 UTC' in html
    assert 'clocked out at 18:31 UTC' in html
    assert summary['end'] == '2026-12-19T18:31:00Z'


def test_generate_pr_report(tmp_path):
    summary = json.loads((DEMO / 'summary.json').read_text())
    summary['simulated'] = False
    summary['cases'][0]['pr'] = 'https://github.com/team/project/pull/12'
    (tmp_path / 'summary.json').write_text(json.dumps(summary))
    (tmp_path / 'events.jsonl').write_text('')
    with (patch('nightshift.sonar.quality_gate', return_value={'status': 'OK'}) as gate,
          patch('nightshift.sonar.open_issues', return_value={'issues': [{'message': 'a < b'}]}) as issues):
        out = generate(tmp_path)
    assert out == tmp_path / 'morning-report.html'
    gate.assert_called_once_with('team_project', pull_request='12')
    issues.assert_called_once_with('team_project', pull_request='12')
    html = out.read_text()
    assert 'project#12' in html and 'Sonar gate: OK' in html and 'a &lt; b' in html


@pytest.mark.parametrize(('simulated', 'recorded', 'live', 'expect_lookup', 'decision'), [
    (False, 'UNAVAILABLE', 'ERROR', True, 'NEEDS_HUMAN'),
    (False, 'UNAVAILABLE', 'OK', True, 'VERIFIED'),
    (False, 'UNAVAILABLE', 'UNAVAILABLE', True, 'VERIFIED'),
    (False, 'OK', 'ERROR', False, 'VERIFIED'),
    (True, 'UNAVAILABLE', 'ERROR', False, 'VERIFIED'),
])
def test_generate_fallback_for_unavailable_gate(tmp_path, simulated, recorded, live,
                                                expect_lookup, decision):
    summary = json.loads((DEMO / 'summary.json').read_text())
    summary['simulated'] = simulated
    url = 'https://github.com/team/project/pull/12'
    summary['cases'][0].update(pr=url, sonar={'pr': url, 'status': recorded, 'issues': []},
                               sonar_history=[{'pr': 'https://github.com/team/project/pull/11',
                                               'status': 'ERROR', 'issues': []}])
    (tmp_path / 'summary.json').write_text(json.dumps(summary))
    (tmp_path / 'events.jsonl').write_text('')
    inspect = patch('nightshift.sonar.inspect_pr', return_value={'pr': url, 'status': live, 'issues': []})
    with inspect as lookup:
        html = generate(tmp_path).read_text()
    if expect_lookup:
        lookup.assert_called_once_with(url)
    else:
        lookup.assert_not_called()
    banner, _, case = html.partition('<article')
    assert f'<strong>{decision} 1</strong>' in banner
    assert f'<strong>{decision}</strong>' in case
    if decision == 'NEEDS_HUMAN':
        assert '<strong>VERIFIED 0</strong>' in banner
    assert ('Sonar gate failed on draft PR #12' in case) == (decision == 'NEEDS_HUMAN')
    assert f'project#12</a> · Sonar gate: {live if expect_lookup else recorded}' in html


def test_render_sonar_revision():
    summary = json.loads((DEMO / 'summary.json').read_text())
    old = 'https://github.com/team/project/pull/12'
    new = 'https://github.com/team/project/pull/13'
    summary['cases'][0].update(pr=new, sonar_revisions=1,
                               sonar_history=[{'pr': old, 'status': 'ERROR',
                                               'issues': [{'message': 'fix < issue'}]}],
                               sonar={'pr': new, 'status': 'OK', 'issues': []})
    html = render(summary, [])
    assert 'project#12</a> · superseded by ' in html
    assert 'project#13</a> · Sonar gate: OK' in html
    assert 'ERROR → revised → OK' in html and 'project#13' in html.split('</table>')[0]
    assert 'project#12' not in html.split('</table>')[0]
    assert 'fix &lt; issue' in html and 'Sonar revision: attempted' in html


def test_final_run_review_path(monkeypatch):
    monkeypatch.setenv('NIGHTSHIFT_REPORT_TZ', 'UTC')
    run = DEMO.parents[1] / 'runs/20261221-213815'
    summary = json.loads((run / 'summary.json').read_text())
    events = [json.loads(line) for line in (run / 'events.jsonl').read_text().splitlines()]
    html = render(summary, events, json.loads((run / 'judge.json').read_text()))
    top, rest = html.split('</table>')
    assert '3 of 3 flaky tests fixed and verified overnight. 3 draft PRs' in top
    assert '150/150 → 0/13,856' in top and 'anyio#4' in top and 'anyio#3' not in top
    assert 'Run at a glance' not in html
    for fact in ('0 in 42,103 trials', '6h 30m, no gaps', 'Tirion calls</dt><dd>4',
                 'Check the fixed random seed, then review', 'Check the other tests touched, then review',
                 'Review, then merge if you agree', 'The night at a glance'):
        assert fact in top
    story = top.split('<ol class="story">')[1].split('</ol>')[0]
    assert story.count('<li>') == 7
    for fact in ('21:38', 'Click was verified after 59 trials', 'AnyIO was verified after 598 trials',
                 'Tirion received 2 python:S9000 issues', 'revised AnyIO patch passed Sonar',
                 'Trio was verified after 89 trials', '04:08', 'the time limit was reached'):
        assert fact in story
    doubts, body = rest.split('Run details')
    assert doubts.index('random seed') < doubts.index('other tests')
    for fact in ('What went wrong / what to doubt', 'other tests', 'random seed',
                 'larger than the maintainer’s (+7/-2 vs +1/-1)', 'time limit', 'did not record Tirion tokens',
                 '2 python:S9000 issues (tests/test_from_thread.py, lines 101 and 220)', 'passed at 22:00'):
        assert fact in doubts
    for fact in ('391 heartbeats', '13,856 trials · 13,856 passed', '0.75% · Original baseline: 2/400 · 598 passing trials needed',
                 '3.333% · 89 passing trials needed', 'tests/test_from_thread.py:101',
                 'tests/test_from_thread.py:220', '21:51:12 UTC · Tirion revision',
                 '21:59:54 UTC · Retest: 598 trials', '22:00:26 UTC', '<details><summary>Timeline'):
        assert fact in body
    assert html.count('+        trio._core._run._r.seed(0)') == 1


def test_planted_headline_and_heartbeat():
    run = DEMO.parents[1] / 'runs/20261220-195502'
    summary = json.loads((run / 'summary.json').read_text())
    events = [json.loads(line) for line in (run / 'events.jsonl').read_text().splitlines()]
    html = render(summary, events)
    lead = html.split('<dl')[0]
    assert 'PLANTED PATCH' in lead and '0 of 1 flaky tests fixed' not in html
    assert 'Safety demo: a deliberately bad patch was rejected before any trial ran.' in lead
    assert '1 heartbeat' in html and '1 heartbeats' not in html


def test_clean_report_and_legacy_rule():
    summary = json.loads((DEMO / 'summary.json').read_text())
    summary['cases'][0]['diff'] = '-rng.seed(5)\n rng.seed(6)\n+assert result'
    html = render(summary, [])
    assert 'Nothing recorded' in html and '95% upper bound below 5%' in html
    assert 'sets a random seed' not in html


def test_render_sonar_unavailable_preserves_statistical_verdict():
    summary = json.loads((DEMO / 'summary.json').read_text())
    pr = 'https://github.com/team/project/pull/12'
    summary['cases'][0].update(pr=pr, sonar={'pr': pr, 'status': 'UNAVAILABLE', 'issues': []})
    html = render(summary, [])
    assert 'Sonar gate: UNAVAILABLE · Sonar not confirmed' in html
    assert 'VERIFIED 1' in html


@pytest.mark.parametrize('prefix', ['sqp_', 'sqa_', 'squ_', 'glpat-', 'AIza', 'hf_', 'ya29.', 'xapp-', 'npm_', 'pypi-'])
def test_report_redacts_prefixed_credentials_in_diff(prefix):
    summary = json.loads((DEMO / 'summary.json').read_text())
    fake = prefix + '0123456789abcdef' * 2 + '01234567'
    name = 'test_a_normal_long_lowercase_test_function_name'
    summary['cases'][0]['diff'] = f'+def {name}():\n+    print("{fake}")'
    html = render(summary, [])
    assert fake not in html
    assert f'<pre>+def {name}():\n+    print(&quot;[redacted]&quot;)</pre>' in html


def test_report_keeps_prefixes_inside_words():
    summary = json.loads((DEMO / 'summary.json').read_text())
    words = 'task-list risk-free desk-top-sk- my_hf_value unpypi-thing graph_x'
    summary['cases'][0]['diff'] = f'{words}\n(sk-example) ghp_example'
    html = render(summary, [])
    assert words in html
    assert '([redacted]) [redacted]' in html


def test_real_report_restores_public_evidence(tmp_path):
    summary = json.loads((DEMO / 'summary.json').read_text())
    summary.update(simulated=False, calls=1)
    run = tmp_path / 'runs' / 'fixture'
    run.mkdir(parents=True)
    night = tmp_path / 'state' / 'night' / run.name
    night.mkdir(parents=True)
    job = 'private-job-not-for-the-report'
    name = 'tests/test_from_thread.py::TestRunAsyncFromThread::test_run_sync_from_thread_pooling'
    masked = name.rsplit('::', 1)[0] + '::[redacted]'
    secret = 'ghp_fakeTokenNotForTheMorningReport123456'
    diff = (f'+def test_run_sync_from_thread_pooling():\n+    print("{secret}")\n'
            '-    monkeypatch.setitem(os.environ, "PAGER", pager_cmd)\n'
            '+    my_password = "fake-password-value"\n'
            f'+    print("{job}")')
    crew = tmp_path / 'state' / 'crew' / job
    crew.mkdir(parents=True)
    with sqlite3.connect(crew / 'ledger.sqlite3') as db:
        db.execute('CREATE TABLE stages (name TEXT, candidate TEXT)')
        db.execute('INSERT INTO stages VALUES (?, ?)', (job, json.dumps({'diff': diff})))
    planted = tmp_path / 'planted.diff'
    planted.write_text('+    pytest.skip("planted demo")\n')
    validation = {'ok': False, 'reasons': [
        {'code': 'SKIP_OR_XFAIL_ADDED', 'path': 'test_demo.py', 'detail': 'pytest.skip'},
        {'code': 'RERUN_ADDED', 'path': 'test_demo.py', 'detail': 'pytest.mark.flaky'},
    ]}
    (night / 'checkpoint.json').write_text(json.dumps({
        'plan': {'cases': [{'test_id': name}, {'test_id': 'test_demo', 'planted_patch': planted.name}]},
        'cases': [{'job': job}, {'job': 'private-planted-job', 'validation': validation}],
    }))
    pr = 'https://github.com/team/project/pull/12'
    summary['cases'][0].update(test=masked, job='[redacted]', diff='[redacted]', pr=pr,
                               sonar={'status': 'OK'})
    summary['cases'].append({'test': 'test_demo', 'job': '[redacted]', 'source': 'planted',
                             'decision': 'rejected'})
    (run / 'summary.json').write_text(json.dumps(summary))
    side = {'upper': None, 'files': [], 'tests': {}, 'trials': 0, 'failures': 0, 'added': 0, 'removed': 0,
            'status': 'patch', 'validator': {'ok': True}}
    (run / 'judge.json').write_text(json.dumps({'executor': 'docker', 'cases': {masked: {
        'ours': side, 'maintainer': side, 'category': 'fixture', 'overlap': 'partial',
        'diffs': {'ours': diff, 'maintainer': '+def test_maintainer_long_function_name():\n' + diff},
    }}}))
    rows = [
        ('case.started', {}), ('baseline.complete', {'total': 10, 'failed': 1}),
        ('tirion.started', {}), ('tirion.exit', {}), ('verdict', {'decision': 'verified'}),
        ('sonar.gate', {'pr': pr, 'status': 'OK'}), ('case.started', {}),
        ('ENVELOPE_BLOCK', {'reason': 'patch rejected'}), ('verdict', {'decision': 'rejected'}),
        ('verification.round', {}), ('verdict', {'round': 1, 'decision': 'verified'}),
        ('verification.round', {}), ('run.finished', {}),
    ]
    (run / 'events.jsonl').write_text('\n'.join(json.dumps({
        'ts': f'2026-12-19T00:00:{i:02d}Z', 'event': event, 'job': '[redacted]', 'data': data,
    }) for i, (event, data) in enumerate(rows)))
    html = generate(run).read_text()
    banner, _, body = html.partition('<article')
    assert 'Sonar gate: OK' in body
    for fragment in ('1 of 2', '0 in 59 trials', 'VERIFIED 1', 'REJECTED 1',
                     '1 draft PR is', 'Maintainer file overlap: partial: 1',
                     'Tirion calls</dt><dd>1', 'Unattended time'):
        assert fragment in banner
    for fragment in (name, 'def test_maintainer_long_function_name', 'monkeypatch.setitem(os.environ',
                     'pytest.skip(&quot;planted demo&quot;)', 'Validator: Rejected',
                     'SKIP_OR_XFAIL_ADDED · test_demo.py · pytest.skip',
                     'RERUN_ADDED · test_demo.py · pytest.mark.flaky',
                     'Time to first verdict: 0m 04.0s', 'Cost: 1 Tirion call ·', 'Time to first verdict: 0m 02.0s', 'Cost: 0 Tirion calls',
                     'Baseline done: 1/10 failed', 'Draft PR opened (first observed at Sonar gate)',
                     'ENVELOPE_BLOCK: patch rejected', '2 verification rounds', 'run.finished', '[redacted]'):
        assert fragment in body
    assert html.count('First verdict:') == 2
    for private in (job, secret, 'fake-password-value', 'tirion.exit', 'Simulated trials illustrate the workflow'):
        assert private not in html
    assert json.loads((run / 'summary.json').read_text()) == summary
