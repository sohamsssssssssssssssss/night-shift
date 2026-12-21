"""Render a crew run as a standalone morning report."""

import argparse
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime
from html import escape
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from nightshift import sonar
from nightshift.judge import _UnreadableCheckpoint, _checkpoint, _child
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


_MASK = '[redacted]'
_TOKEN = re.compile(
    r'(?<![A-Za-z0-9_-])(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-|AKIA|eyJ|sq[pau]_'
    r'|glpat-|AIza|hf_|ya29\.|xapp-|npm_|pypi-)[\w.+/=-]+'
)
_OPAQUE = re.compile(r'[A-Za-z0-9+/=_-]{32,}')
_CREDENTIAL = re.compile(
    r'\bbearer\s+\S|(?:authorization|password|secret|token|api[_-]?key)\b[\s\"\x27]*[:=]'
    r'|(?-i:\b[A-Z_]+\s*=[^=])|://[^\s/@]+:[^\s/@]+@', re.I
)


def _mask_opaque(match: re.Match[str]) -> str:
    value = match[0]
    if any(c.isdigit() for c in value) and any(c.isupper() for c in value) and any(c.islower() for c in value):
        return _MASK
    return value


def _public(text: str, jobs: set[str]) -> str:
    """Restore public identifiers, not credential values or private job references."""
    for job in sorted(jobs, key=len, reverse=True):
        text = text.replace(job, _MASK)
    if 'PRIVATE KEY-----' in text.upper():
        return _MASK
    return '\n'.join(_MASK if _CREDENTIAL.search(line) else _OPAQUE.sub(_mask_opaque, _TOKEN.sub(_MASK, line))
                     for line in text.split('\n'))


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


def _validator(check: dict | None, jobs: set[str]) -> str:
    if not check:
        return 'Not run'
    if check['ok']:
        return 'Passed'
    reasons = '; '.join('{code} · {path} · {detail}'.format(**r) for r in check['reasons'])
    return 'Rejected' + (f' — {escape(_public(reasons, jobs))}' if reasons else '')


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


def _drafts(case: dict):
    for row in case.get('sonar_history', []):
        yield row['pr'], row
    if case.get('pr'):
        yield case['pr'], case.get('sonar') or {}


def _pr(case: dict) -> str:
    drafts = [_draft(url, snapshot) for url, snapshot in _drafts(case)]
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


_HUNK = re.compile(r'^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@')


def _patch_size(diff: str) -> tuple[int, int]:
    """Count changed lines inside unified diff hunks, not file headers."""
    added = removed = old = new = 0
    for line in diff.split('\n'):
        if hunk := _HUNK.match(line):
            old, new = (int(count or '1') for count in hunk.groups())
        elif line.startswith('+') and new:
            added += 1
            new -= 1
        elif line.startswith('-') and old:
            removed += 1
            old -= 1
        elif line.startswith(' ') and old and new:
            old -= 1
            new -= 1
    return added, removed


def _size_label(diff: str) -> str:
    added, removed = _patch_size(diff)
    return f'+{added}/-{removed}'


def _judge_side(side: dict) -> str:
    upper = side['upper']
    bound = f'{upper:.2%}' if upper is not None else 'not available'
    files = ', '.join(side['files']) or 'none'
    tests = '; '.join(f'{path}: {", ".join(names)}' for path, names in side['tests'].items()) or 'none'
    errors = f" · {side['errors']} errors" if side.get('errors') else ''
    return (f"{side['trials']} trials · {side['failures']} failures{errors} · 95% upper bound: {bound}<br>"
            f"Files: {escape(files)} (+{side['added']}/−{side['removed']})<br>"
            f"Tests touched: {escape(tests)}")


def _comparison(row: dict | None, executor: str, jobs: set[str]) -> str:
    if row is None:
        return ''
    ours, theirs = row['ours'], row['maintainer']
    mode = ' · Simulated maintainer trials' if executor == 'fake' else ''
    status = ' (no patch)' if ours['status'] == 'no patch' else ''
    check = _validator(theirs['validator'], jobs)
    maintainer_diff = row['diffs'].get('maintainer') or ''
    maintainer_label = 'Parent → maintainer'
    if maintainer_diff:
        maintainer_label += f' · Maintainer fix: {_size_label(maintainer_diff)}'
    diffs = ''.join(
        f'<details><summary>{label}</summary><pre>{escape(_public(diff, jobs) or "No diff")}</pre></details>'
        for label, diff in (('Parent → ours', row['diffs']['ours']), (maintainer_label, maintainer_diff))
    )
    return f"""<section><h3>Maintainer comparison</h3>
<p>Category: {escape(row['category'])} · File overlap: {escape(row['overlap'])}{mode}</p>
<p>Ours{status}: {_judge_side(ours)}</p>
<p>Maintainer: {_judge_side(theirs)}<br>Validator: {check}</p>
{diffs}</section>"""


def _trial_total(case: dict) -> int:
    return sum((case.get(stage) or {}).get('total', 0) for stage in ('baseline', 'candidate'))


def _cost(case: dict, metric: dict, calls: int | str) -> str:
    tokens = ', '.join(f'{name}: {value:,}' for name, value in sorted(metric['tokens'].items()))
    time = _duration(metric['seconds']) if metric['timed'] or calls == 0 else 'not recorded'
    return (f'Cost: {calls} Tirion calls · Tirion time: {time} · Tirion tokens: {escape(tokens or "not recorded")}'
            f' · Docker trials: {_trial_total(case):,}')


def _case(case: dict, index: int, comparison: str, metrics: dict, jobs: set[str]) -> str:
    decision = _decision(case)
    default = ('Zero failures; 95% upper bound below 5%' if decision == 'verified'
               else 'No decision recorded')
    rule = '; '.join(case.get('reasons', [])) or default
    if case.get('trials_needed'):
        rule += f" · target: {case['trials_needed']} passing trials"
    patch = case.get('diff') or ''
    size = _size_label(patch) if patch else 'no patch'
    diff = escape(_public(patch or 'No patch recorded', jobs))
    elapsed = _elapsed(metrics.get('start'), metrics.get('verdict'))
    calls = metrics['calls'] if metrics.get('start') or metrics['calls'] else 'Not recorded'
    model = case.get('engineer_model')
    model_line = (f"<p>Engineer model: {escape(model['provider_profile'])}/{escape(model['base_model'])}</p>"
                  if model else '')
    badge = ('<p><strong>PLANTED PATCH (demo, not written by the engineer)</strong></p>'
             if case.get('source') == 'planted' else '')
    return f"""<article id="case-{index}"><h2>{escape(_public(case['test'], jobs))}</h2>
{badge}{model_line}
<p><strong>{escape(decision.upper())}</strong>Rule: {escape(rule)}</p>
<p>Baseline: {_baseline(case.get('baseline', {}))}<br>
Candidate: {_candidate(case.get('candidate'))}<br>
Validator: {_validator(case.get('validation'), jobs)}</p>
<p>Time to first verdict: {elapsed} · Tirion calls: {calls}</p>
<p>{_cost(case, metrics, calls)}</p>
<p>Patch size: {size}</p>
<pre>{diff}</pre>
<p>{_pr(case)}</p>{comparison}</article>"""


def _elapsed(start: str | None, end: str | None) -> str:
    if start is None or end is None:
        return 'Not recorded'
    seconds = _seconds_between(start, end)
    return _duration(seconds) if seconds >= 0 else 'Not recorded'


def _seconds_between(start: str, end: str) -> float:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def _duration(seconds: float) -> str:
    hours, remainder = divmod(round(seconds * 10), 36000)
    minutes, tenths = divmod(remainder, 600)
    return f'{hours}h {minutes:02d}m {tenths // 10:02d}s' if hours else f'{minutes}m {tenths / 10:04.1f}s'


_RUN_EVENTS = {'crash.detected', 'run.resumed', 'ENVELOPE_BLOCK', 'run.finished'}


def _event_label(event: str, data: dict) -> str:
    if event == 'baseline.complete':
        return f"Baseline done: {data['failed']}/{data['total']} failed"
    if event == 'verdict':
        return f"First verdict: {data['decision'].upper()}"
    if event == 'sonar.gate':
        return f"Sonar gate: {data['status']} · {data.get('pr', '')}"
    if event == 'pr.opened':
        return f"Draft PR opened: {data.get('pr', '')}"
    if event == 'ENVELOPE_BLOCK' and data.get('reason'):
        return f"{event}: {data['reason']}"
    return event


def _event_cases(cases: list[dict], events: list[dict]):
    by_job = {case.get(key): i for i, case in enumerate(cases) for key in ('job', 'revision_job')
              if case.get(key) not in (None, _MASK)}
    active = None
    undispatched = iter(range(len(cases)))
    for row in events:
        event = row['event']
        if event == 'run.resumed':
            # Legacy logs mask all job IDs alike; redispatch after resume breaks plan-order attribution.
            undispatched = iter(())
        if event in {'run.resumed', 'verification.round'}:
            active = None
        index = by_job.get(row.get('job'))
        if event == 'case.started':
            position = next(undispatched, None)
            active = index if index is not None else position
        yield row, index if index is not None else active


def _key_event(row: dict, metric: dict) -> bool:
    event = row['event']
    if event == 'case.started':
        metric.setdefault('start', row['ts'])
    elif event == 'baseline.complete' and not metric.get('baseline'):
        metric['baseline'] = True
        return True
    elif event == 'verdict' and 'verdict' not in metric and not row.get('data', {}).get('round', 0):
        metric['verdict'] = row['ts']
        return True
    return event in _RUN_EVENTS | {'pr.opened', 'sonar.gate'}


def _record_cost(row: dict, metric: dict, starts: dict) -> None:
    event = row['event']
    job = row.get('job')
    if event == 'tirion.started':
        metric['calls'] += 1
        starts[job] = row['ts']
    elif event == 'tirion.exit' and job in starts:
        seconds = _seconds_between(starts.pop(job), row['ts'])
        if seconds >= 0:
            metric['seconds'] += seconds
            metric['timed'] += 1
    elif event == 'engineer.usage':
        usage = row.get('data', {}).get('tokens')
        if isinstance(usage, dict):
            for name, value in usage.items():
                if type(value) is int or (type(value) is float and math.isfinite(value)):
                    metric['tokens'][name] += value


def _timeline(cases: list[dict], events: list[dict], jobs: set[str], zone: ZoneInfo) -> tuple[str, list[dict]]:
    metrics = [{'calls': 0, 'seconds': 0.0, 'timed': 0, 'tokens': Counter()} for _ in cases]
    pending = [{} for _ in cases]
    items = []
    opened = set()
    for row, index in _event_cases(cases, events):
        metric = metrics[index] if index is not None else {}
        if row['event'] == 'run.resumed':
            for starts in pending:
                starts.clear()
        if index is not None:
            _record_cost(row, metric, pending[index])
        if not _key_event(row, metric):
            continue
        event, data = row['event'], row.get('data', {})
        time = datetime.fromisoformat(row['ts']).astimezone(zone).strftime('%H:%M:%S %Z')
        pr = data.get('pr')
        if event == 'sonar.gate' and pr and pr not in opened:
            items.append(f'<li>{time} · Draft PR opened (first observed at Sonar gate): '
                         f'{escape(_public(pr, jobs))}</li>')
        if event in {'pr.opened', 'sonar.gate'}:
            opened.add(pr)
        label = _event_label(event, data)
        if index is not None and event not in {'crash.detected', 'run.resumed', 'run.finished'}:
            label = f'Case {index + 1} · {label}'
        items.append(f'<li>{time} · {escape(_public(label, jobs))}</li>')
    recorded = {url for case in cases for url, _ in _drafts(case) if sonar.pr_coordinates(url)}
    for url in sorted(recorded - opened):
        items.append(f'<li>Draft PR opened (time not recorded): {escape(_public(url, jobs))}</li>')
    rounds = sum(row['event'] == 'verification.round' for row in events)
    if rounds:
        items.append(f'<li>{rounds:,} verification rounds</li>')
    return ('<ol>' + ''.join(items) + '</ol>' if items else '<p>No key events recorded.</p>'), metrics


def _per_fix(summary: dict, metrics: list[dict], verified: int) -> str:
    if not verified:
        return 'no verified fixes'
    event_calls = sum(metric['calls'] for metric in metrics)
    calls = summary.get('calls', event_calls)
    timed = sum(metric['timed'] for metric in metrics)
    seconds = sum(metric['seconds'] for metric in metrics)
    trials = sum(map(_trial_total, summary['cases']))
    time = _duration(seconds / verified) if timed or calls == 0 else 'not recorded'
    return f'Per verified fix: {calls / verified:,.2f} Tirion calls · {time} Tirion time · {trials / verified:,.2f} trials'


def _gap_seconds(events: list[dict]) -> float:
    gaps = [event['data']['seconds'] for event in events if event.get('event') == 'clock.gap']
    if gaps:
        return sum(gaps)
    heartbeats = [datetime.fromisoformat(event['ts']) for event in events if event.get('event') == 'heartbeat']
    intervals = ((right - left).total_seconds() for left, right in zip(heartbeats, heartbeats[1:]))
    return sum(seconds - 60 for seconds in intervals if seconds > 120)


def _banner(summary: dict, comparisons: dict, window: str, mode: str, metrics: list[dict], gap: float) -> str:
    cases = summary['cases']
    counts = Counter(map(_decision, cases))
    verdicts = dict.fromkeys([*(d.name for d in Decision), *(key.upper() for key in counts)])
    totals = ''.join(f'<strong>{escape(d)} {counts[d.lower()]}</strong>' for d in verdicts)
    candidate = [case.get('candidate') or {} for case in cases]
    trials = sum(batch.get('total', 0) for batch in candidate)
    failures = sum(batch.get('failed', 0) for batch in candidate)
    errors = sum(batch.get('errored', 0) for batch in candidate)
    drafts = {url: snapshot for case in cases for url, snapshot in _drafts(case) if sonar.pr_coordinates(url)}
    links = '<br>'.join(_draft(url, snapshot) for url, snapshot in drafts.items())
    overlap = Counter(row['overlap'] for row in comparisons.values())
    overlap_line = ' · '.join(f'{escape(key)}: {count}' for key, count in sorted(overlap.items()))
    sizes = [sum(_patch_size(case['diff'])) for case in cases if case.get('diff')]
    median_line = f'<p>Median patch size: {median(sizes):g} changed lines</p>' if sizes else ''
    duration = _elapsed(summary['start'], summary['end'])
    wall = (datetime.fromisoformat(summary['end']) - datetime.fromisoformat(summary['start'])).total_seconds()
    timing = f' · Heartbeat gaps: {_duration(gap)} · Estimated active time: {_duration(max(0, wall - gap))}' if gap else ''
    return f"""<section aria-label="Run summary"><h2>Run at a glance</h2>
<p>{escape(window)} · {mode} · Duration: {duration}{timing}</p>
<p>Cases: {len(cases)} · Candidate trials: {trials:,} · Failures: {failures:,} · Errors: {errors:,}
 · Tirion calls: {summary.get('calls', 'Not recorded')}</p>
<p>{totals}</p><p>{_per_fix(summary, metrics, counts['verified'])}</p><p>Draft PRs: {len(drafts)}{f'<br>{links}' if links else ''}</p>
{median_line}{f'<p>Maintainer file overlap: {overlap_line}</p>' if overlap else ''}</section>"""


def render(summary: dict, events: list[dict], judge: dict | None = None) -> str:
    judge = judge or {}
    comparisons = judge.get('cases', {})
    executor = judge.get('executor', '')
    zone = ZoneInfo(os.environ.get('NIGHTSHIFT_REPORT_TZ', 'Asia/Kolkata'))
    start = datetime.fromisoformat(summary['start']).astimezone(zone)
    end = datetime.fromisoformat(summary['end']).astimezone(zone)
    window = f'{start:%Y-%m-%d %H:%M:%S %Z} → {end:%Y-%m-%d %H:%M:%S %Z}'
    cases = summary['cases']
    jobs = {case[key] for case in cases for key in ('job', 'revision_job') if case.get(key) not in (None, _MASK)}
    timeline, metrics = _timeline(cases, events, jobs, zone)
    ordered = sorted(enumerate(cases), key=lambda pair: _decision(pair[1]) != 'needs_human')
    actions = ''.join(
        f'<li>{_ACTIONS.get(_decision(case), "Resume")} · <a href="#case-{i}">{escape(_public(case["test"], jobs))}</a></li>'
        for i, case in ordered
    )
    mode = 'Simulated executor' if summary['simulated'] else 'Real Docker executor'
    simulation = ('Simulated trials illustrate the workflow; only a real executor tests the patch. '
                  if summary['simulated'] or executor == 'fake' else '')
    articles = ''.join(_case(case, i, _comparison(comparisons.get(case['test']), executor, jobs), metrics[i], jobs)
                       for i, case in enumerate(cases))
    return f"""{_HEADER}
{_banner(summary, comparisons, window, mode, metrics, _gap_seconds(events))}
<h2>What needs Sam</h2><ul>{actions}</ul>
{articles}
<section><h2>Timeline</h2>{timeline}</section>
<section><h2>Honest limits</h2>
<p>{simulation}The validator can miss dynamic aliases, indirect retries and semantic weakening.
Statistics assume independent trials. Nothing auto-merged. Only Sam can merge.</p></section>
<footer>Night shift clocked out at {escape(end.strftime('%H:%M %Z'))}. Coffee is on you.</footer>
</body></html>
"""


def _stored_diff(root: Path, case: dict, plan: dict) -> str | None:
    """Read the pre-scrub candidate diff or the fixed planted input without replaying either."""
    if case.get('source') == 'planted' and plan.get('planted_patch'):
        path = (root / plan['planted_patch']).resolve()
        if path.is_relative_to(root) and '.git' not in path.relative_to(root).parts:
            try:
                return path.read_text(encoding='utf-8')
            except FileNotFoundError:
                pass
    job = case.get('revision_job' if case.get('sonar_history') else 'job')
    if not job or job == _MASK:
        return None
    try:
        ledger = _child(_child(_child(_child(root, 'state'), 'crew'), job), 'ledger.sqlite3')
        if ledger.is_file():
            with closing(sqlite3.connect(f'{ledger.as_uri()}?mode=ro', uri=True)) as db:
                row = db.execute('SELECT candidate FROM stages WHERE name = ?', (job,)).fetchone()
            if row and row[0]:
                return json.loads(row[0]).get('diff')
    except (sqlite3.Error, ValueError):
        return None
    return None


def _restore(directory: Path, summary: dict, judge: dict | None) -> None:
    # Simulated runs live an extra level down, under state/simulated-runs.
    run = directory.resolve()
    root = run.parent.parent
    checkpoint_run = root.parent / 'runs' / run.name if run.parent.name == 'simulated-runs' else run
    root = checkpoint_run.parent.parent
    try:
        saved = _checkpoint(checkpoint_run)
    except FileNotFoundError:
        return
    except _UnreadableCheckpoint:
        print('note: checkpoint unreadable, test names stay redacted', file=sys.stderr)
        return
    cases, plans, progress = summary['cases'], saved['plan']['cases'], saved['cases']
    if not len(cases) == len(plans) == len(progress):
        return
    # As in judge.py, require every visible part of each test ID to match plan order.
    if any(not re.fullmatch('.+'.join(map(re.escape, case['test'].split(_MASK))), plan['test_id'])
           for case, plan in zip(cases, plans, strict=True)):
        return
    comparisons = (judge or {}).get('cases', {})
    restored_comparisons = {}
    for case, plan, row in zip(cases, plans, progress, strict=True):
        original = case['test']
        case['test'] = plan['test_id']
        if original in comparisons:
            restored_comparisons[case['test']] = comparisons[original]
        for key in ('job', 'revision_job', 'validation'):
            if key in row and case.get(key) in (None, _MASK):
                case[key] = row[key]
        diff = _stored_diff(root, case, plan)
        if diff:
            case['diff'] = diff
    if judge is not None:
        judge['cases'] = {**comparisons, **restored_comparisons}
        for old in comparisons.keys() - {case['test'] for case in cases}:
            judge['cases'].pop(old)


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
    _restore(directory, summary, judge)
    output.write_text(render(summary, [json.loads(line) for line in events], judge), encoding='utf-8')
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    print(generate(parser.parse_args().run))


if __name__ == '__main__':
    main()
