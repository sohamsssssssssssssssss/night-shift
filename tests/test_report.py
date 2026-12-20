import json
from pathlib import Path
from unittest.mock import patch

import pytest

from nightshift.report import generate, render
from nightshift.stats import cp_interval


DEMO = Path(__file__).resolve().parents[1] / 'docs/sample-report'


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
                 'SKIP · bad.py: &lt;skip&gt;', '&lt;script&gt;', 'Tirion timed out',
                 '21:06 IST. Coffee is on you.', 'Honest limits', 'Simulated executor'):
        assert item in html
    assert html.index('What needs Sam') < html.index('timeout') < html.index('<article')
    assert html.count('PLANTED PATCH (demo, not written by the engineer)') == 1
    assert '<script>' not in html and 'javascript:' not in html and '<step>' not in html
    assert all(row['event'] in html for row in events)
    low, high = cp_interval(3, 10, 0.975)
    assert f'{low:.2%}–{high:.2%}' in html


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
    assert 'Draft PR #12' in html and 'Sonar gate: OK' in html and 'a &lt; b' in html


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
    assert f'{decision} 1' in html
    assert ('Sonar gate failed on draft PR #12' in html) == (decision == 'NEEDS_HUMAN')
    assert f'Draft PR #12</a> · Sonar gate: {live if expect_lookup else recorded}' in html


def test_render_sonar_revision():
    summary = json.loads((DEMO / 'summary.json').read_text())
    old = 'https://github.com/team/project/pull/12'
    new = 'https://github.com/team/project/pull/13'
    summary['cases'][0].update(pr=new, sonar_revisions=1,
                               sonar_history=[{'pr': old, 'status': 'ERROR',
                                               'issues': [{'message': 'fix < issue'}]}],
                               sonar={'pr': new, 'status': 'OK', 'issues': []})
    html = render(summary, [])
    assert 'Draft PR #12</a> · Sonar gate: ERROR' in html
    assert 'Draft PR #13</a> · Sonar gate: OK' in html
    assert 'fix &lt; issue' in html and 'Sonar revision: attempted' in html


def test_render_sonar_unavailable_preserves_statistical_verdict():
    summary = json.loads((DEMO / 'summary.json').read_text())
    pr = 'https://github.com/team/project/pull/12'
    summary['cases'][0].update(pr=pr, sonar={'pr': pr, 'status': 'UNAVAILABLE', 'issues': []})
    html = render(summary, [])
    assert 'Sonar gate: UNAVAILABLE · Sonar not confirmed' in html
    assert 'VERIFIED 1' in html
