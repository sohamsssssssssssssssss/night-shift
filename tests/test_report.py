import json
from pathlib import Path
from unittest.mock import patch

from nightshift.report import generate, render
from nightshift.stats import cp_interval


DEMO = Path(__file__).resolve().parents[1] / 'runs/20261219-153655'


def test_mixed_report():
    summary = json.loads((DEMO / 'summary.json').read_text())
    case = summary['cases'][0]
    case['baseline'] = {'failed': 3, 'total': 10}
    summary['cases'].extend([
        {'test': '<script>alert(1)</script>', 'decision': 'rejected',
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
                 '15:36. Coffee is on you.', 'Honest limits', 'Simulated executor'):
        assert item in html
    assert html.index('What needs Sam') < html.index('timeout') < html.index('<article')
    assert '<script>' not in html and 'javascript:' not in html and '<step>' not in html
    assert all(row['event'] in html for row in events)
    low, high = cp_interval(3, 10, 0.975)
    assert f'{low:.2%}–{high:.2%}' in html


def test_generate_pr_report(tmp_path):
    summary = json.loads((DEMO / 'summary.json').read_text())
    summary['cases'][0]['pr'] = 'https://github.com/team/project/pull/12'
    (tmp_path / 'summary.json').write_text(json.dumps(summary))
    (tmp_path / 'events.jsonl').write_text('')
    with (patch('nightshift.sonar.project_key', return_value='team_project'),
          patch('nightshift.sonar.quality_gate', return_value={'status': 'unavailable',
                                                               'reason': 'offline'}) as gate,
          patch('nightshift.sonar.open_issues', return_value={'issues': [{'message': 'a < b'}]}) as issues):
        out = generate(tmp_path)
    assert out == tmp_path / 'morning-report.html'
    gate.assert_called_once_with('team_project', pull_request='12')
    issues.assert_called_once_with('team_project', pull_request='12')
    html = out.read_text()
    assert 'Draft PR #12' in html and 'unavailable: offline' in html and 'a &lt; b' in html
