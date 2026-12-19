"""Render a crew run as a standalone morning report."""

import argparse
import json
import os
import re
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from nightshift import sonar
from nightshift.stats import cp_interval
from nightshift.verdict import Decision


_HEADER = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Night Shift · Morning report</title>
<style>
:root {color-scheme: light dark; font: 105%/1.6 system-ui, sans-serif}
body {max-width: 56rem; margin: auto; padding: 2rem 5%; overflow-wrap: anywhere}
article, section {border-top: 1px solid #8888; margin-top: 2rem}
pre {padding: 1rem; overflow: auto; background: #8882; font-size: .9rem}
a {color: #1460a4} @media (prefers-color-scheme: dark) {a {color: #8ed5ff}}
strong {display: inline-block; margin-right: 1rem}
</style></head><body><h1>Night Shift · Morning report</h1>"""
_PR = re.compile(r'https://github\.com/[\w.-]+/[\w.-]+/pull/(\d+)')
_ACTIONS = {
    'needs_human': 'Investigate', 'verified': 'Review before merging',
    'unproven': 'Review trial budget', 'rejected': 'Revise or discard',
}


def _baseline(batch: dict) -> str:
    if not batch.get('total'):
        return 'No baseline trials'
    k, n = batch['failed'], batch['total']
    # stats.py takes one-sided confidence: put 2.5% in each tail.
    low, high = cp_interval(k, n, 0.975)
    return escape(f'{k}/{n} failed · Clopper–Pearson 95% interval: {low:.2%}–{high:.2%}')


def _candidate(batch: dict | None) -> str:
    if not batch:
        return 'Not run'
    return escape('{total} trials · {passed} passed · {failed} failed · {errored} errors'.format(**batch))


def _validator(check: dict | None) -> str:
    if not check:
        return 'Not run'
    if check['ok']:
        return 'Passed'
    return escape('; '.join('{code} · {path}: {detail}'.format(**r) for r in check['reasons']))


def _status(data: dict) -> str:
    return escape(str(data['status']) + (f": {data['reason']}" if data.get('reason') else ''))


def _pr(case: dict) -> str:
    url = case.get('pr') or ''
    match = _PR.fullmatch(url)
    if not match:
        return 'No draft PR · Sonar not applicable'
    snapshot = case.get('sonar')
    link = f'<a href="{escape(url)}">Draft PR #{escape(match[1])}</a>'
    if not snapshot:
        return link + ' · Sonar unavailable'
    gate, issues = snapshot['gate'], snapshot['issues']
    if 'issues' in issues:
        messages = [escape(str(item.get('message', 'No message'))) for item in issues['issues']]
        details = '; '.join(messages) or 'None'
    else:
        details = _status(issues)
    return f'{link} · Sonar gate: {_status(gate)} · Open issues: {details}'


def _decision(case: dict) -> str:
    return case.get('decision', 'incomplete').lower()


def _case(case: dict, index: int) -> str:
    decision = _decision(case)
    default = ('Zero failures; 95% upper bound below 5%' if decision == 'verified'
               else 'No decision recorded')
    rule = '; '.join(case.get('reasons', [])) or default
    if case.get('trials_needed'):
        rule += f" · target: {case['trials_needed']} passing trials"
    diff = escape(case.get('diff') or 'No patch recorded').replace('\n', '&#10;')
    return f"""<article id="case-{index}"><h2>{escape(case['test'])}</h2>
<p><strong>{escape(decision.upper())}</strong>Rule: {escape(rule)}</p>
<p>Baseline: {_baseline(case.get('baseline', {}))}<br>
Candidate: {_candidate(case.get('candidate'))}<br>
Validator: {_validator(case.get('validation'))}</p>
<pre>{diff}</pre>
<p>{_pr(case)}</p></article>"""


def _timeline(events: list[dict]) -> str:
    items = []
    for row in events:
        if any(word in row['event'] for word in ('crash', 'resum', 'retry', 'failed', 'tirion.exit')):
            label = '{ts} · {job} · {step} · {event}'.format(**row)
            items.append(f"<li>{escape(label)} {escape(json.dumps(row['data'], sort_keys=True))}</li>")
    return '<ol>' + ''.join(items) + '</ol>' if items else '<p>No interruptions or retries.</p>'


def render(summary: dict, events: list[dict]) -> str:
    zone = ZoneInfo(os.environ.get('NIGHTSHIFT_REPORT_TZ', 'Asia/Kolkata'))
    start = datetime.fromisoformat(summary['start']).astimezone(zone)
    end = datetime.fromisoformat(summary['end']).astimezone(zone)
    window = f'{start:%Y-%m-%d %H:%M:%S %Z} → {end:%Y-%m-%d %H:%M:%S %Z}'
    cases = summary['cases']
    counts = Counter(map(_decision, cases))
    totals = ''.join(f'<strong>{d.name} {counts[d]}</strong>' for d in Decision)
    ordered = sorted(enumerate(cases), key=lambda pair: _decision(pair[1]) != 'needs_human')
    actions = ''.join(
        f'<li>{_ACTIONS.get(_decision(case), "Resume")} · <a href="#case-{i}">{escape(case["test"])}</a></li>'
        for i, case in ordered
    )
    mode = 'Simulated executor' if summary['simulated'] else 'Real Docker executor'
    return f"""{_HEADER}
<p>{escape(window)} · {mode} · Cases: {len(cases)}</p>
<p>{totals}</p><h2>What needs Sam</h2><ul>{actions}</ul>
{''.join(_case(case, i) for i, case in enumerate(cases))}
<section><h2>Timeline</h2>{_timeline(events)}</section>
<section><h2>Honest limits</h2>
<p>Simulated trials illustrate the workflow; only a real executor tests the patch.
The validator can miss dynamic aliases, indirect retries and semantic weakening.
Statistics assume independent trials. Nothing auto-merged. Only Sam can merge.</p></section>
<footer>Night shift clocked out at {escape(end.strftime('%H:%M %Z'))}. Coffee is on you.</footer>
</body></html>
"""


def generate(directory: Path) -> Path:
    summary = json.loads((directory / 'summary.json').read_text(encoding='utf-8'))
    events = (directory / 'events.jsonl').read_text(encoding='utf-8').splitlines()
    for case in summary['cases']:
        match = _PR.fullmatch(case.get('pr') or '')
        if match and 'sonar' not in case and (key := sonar.project_key()):
            case['sonar'] = {
                'gate': sonar.quality_gate(key, pull_request=match[1]),
                'issues': sonar.open_issues(key, pull_request=match[1]),
            }
    output = directory / 'morning-report.html'
    output.write_text(render(summary, [json.loads(line) for line in events]), encoding='utf-8')
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    print(generate(parser.parse_args().run))


if __name__ == '__main__':
    main()
