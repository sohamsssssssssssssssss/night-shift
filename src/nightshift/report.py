"""Render a crew run as a standalone morning report."""

import argparse
import json
import os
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


def _draft(url: str, snapshot: dict) -> str:
    coordinates = sonar.pr_coordinates(url)
    if not coordinates:
        return 'Invalid draft PR URL'
    link = f'<a href="{escape(url)}">Draft PR #{coordinates[1]}</a>'
    status = snapshot.get('status', 'UNAVAILABLE')
    label = _status(snapshot.get('gate', {'status': status}))
    issues = snapshot.get('issues', [])
    if isinstance(issues, dict):  # Older run summaries
        issues = issues.get('issues', [])
    messages = '; '.join(escape(str(issue.get('message', 'No message'))) for issue in issues)
    note = ' · Sonar not confirmed' if label.upper() not in {'OK', 'ERROR'} else ''
    return f'{link} · Sonar gate: {label}{note} · Open issues: {messages or "None recorded"}'


def _pr(case: dict) -> str:
    url = case.get('pr') or ''
    previous = case.get('sonar_history', [])
    drafts = [_draft(row['pr'], row) for row in previous]
    if url:
        drafts.append(_draft(url, case.get('sonar') or {}))
    if not drafts:
        return 'No draft PR · Sonar not applicable'
    revision = case.get('revision_outcome') or {}
    details = 'attempted' if case.get('sonar_revisions') else 'not attempted'
    if revision.get('decision'):
        details += ' · ' + escape(revision['decision'].upper())
        if revision.get('reasons'):
            details += ' · ' + escape('; '.join(revision['reasons']))
    drafts.append('Sonar revision: ' + details)
    return '<br>'.join(drafts)


def _decision(case: dict) -> str:
    return case.get('decision', 'incomplete').lower()


def _judge_side(side: dict) -> str:
    upper = side['upper']
    bound = f'{upper:.2%}' if upper is not None else 'not available'
    files = ', '.join(side['files']) or 'none'
    tests = '; '.join(f'{path}: {", ".join(names)}' for path, names in side['tests'].items()) or 'none'
    errors = f" · {side['errors']} errors" if side.get('errors') else ''
    return (f"{side['trials']} trials · {side['failures']} failures{errors} · 95% upper bound: {bound}<br>"
            f"Files: {escape(files)} (+{side['added']}/−{side['removed']})<br>"
            f"Tests touched: {escape(tests)}")


def _comparison(row: dict | None, executor: str) -> str:
    if row is None:
        return ''
    ours, theirs = row['ours'], row['maintainer']
    mode = ' · Simulated maintainer trials' if executor == 'fake' else ''
    status = ' (no patch)' if ours['status'] == 'no patch' else ''
    check = _validator(theirs['validator'])
    if not theirs['validator']['ok']:
        check = f'Rejected — {check}'
    diffs = ''.join(
        f'<details><summary>{label}</summary><pre>{escape(row["diffs"][key] or "No diff")}</pre></details>'
        for key, label in (('ours', 'Parent → ours'), ('maintainer', 'Parent → maintainer'))
    )
    return f"""<section><h3>Maintainer comparison</h3>
<p>Category: {escape(row['category'])} · File overlap: {escape(row['overlap'])}{mode}</p>
<p>Ours{status}: {_judge_side(ours)}</p>
<p>Maintainer: {_judge_side(theirs)}<br>Validator: {check}</p>
{diffs}</section>"""


def _case(case: dict, index: int, comparison: str) -> str:
    decision = _decision(case)
    default = ('Zero failures; 95% upper bound below 5%' if decision == 'verified'
               else 'No decision recorded')
    rule = '; '.join(case.get('reasons', [])) or default
    if case.get('trials_needed'):
        rule += f" · target: {case['trials_needed']} passing trials"
    diff = escape(case.get('diff') or 'No patch recorded').replace('\n', '&#10;')
    model = case.get('engineer_model')
    model_line = (f"<p>Engineer model: {escape(model['provider_profile'])}/{escape(model['base_model'])}</p>"
                  if model else '')
    badge = ('<p><strong>PLANTED PATCH (demo, not written by the engineer)</strong></p>'
             if case.get('source') == 'planted' else '')
    return f"""<article id="case-{index}"><h2>{escape(case['test'])}</h2>
{badge}{model_line}
<p><strong>{escape(decision.upper())}</strong>Rule: {escape(rule)}</p>
<p>Baseline: {_baseline(case.get('baseline', {}))}<br>
Candidate: {_candidate(case.get('candidate'))}<br>
Validator: {_validator(case.get('validation'))}</p>
<pre>{diff}</pre>
<p>{_pr(case)}</p>{comparison}</article>"""


def _timeline(events: list[dict]) -> str:
    items = []
    for row in events:
        if any(word in row['event'] for word in ('crash', 'resum', 'retry', 'failed', 'tirion.exit')):
            label = '{ts} · {job} · {step} · {event}'.format(**row)
            items.append(f"<li>{escape(label)} {escape(json.dumps(row['data'], sort_keys=True))}</li>")
    return '<ol>' + ''.join(items) + '</ol>' if items else '<p>No interruptions or retries.</p>'


def render(summary: dict, events: list[dict], judge: dict | None = None) -> str:
    judge = judge or {}
    comparisons = judge.get('cases', {})
    executor = judge.get('executor', '')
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
{''.join(_case(case, i, _comparison(comparisons.get(case['test']), executor)) for i, case in enumerate(cases))}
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
        url = case.get('pr') or ''
        recorded = case.get('sonar')
        coordinates = sonar.pr_coordinates(url)
        if summary['simulated'] or not coordinates or (recorded and recorded.get('status') != 'UNAVAILABLE'):
            continue
        live = sonar.inspect_pr(url)
        if live.get('status') in {'OK', 'ERROR'}:
            case['sonar'] = live
        if live.get('status') == 'ERROR':
            case['decision'] = 'needs_human'
            case['reasons'] = [f'Sonar gate failed on draft PR #{coordinates[1]}']
    output = directory / 'morning-report.html'
    judge_path = directory / 'judge.json'
    judge = json.loads(judge_path.read_text(encoding='utf-8')) if judge_path.exists() else None
    output.write_text(render(summary, [json.loads(line) for line in events], judge), encoding='utf-8')
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    print(generate(parser.parse_args().run))


if __name__ == '__main__':
    main()
