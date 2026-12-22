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
:root {color-scheme: light dark; font: 100%/1.55 system-ui, sans-serif;
  --paper:#fff; --ink:#172636; --link:#00645e; --panel:#eff6f5; --line:#b6c9c7}
@media (prefers-color-scheme:dark) {
  :root {--paper:#101a25; --ink:#edf3fa; --link:#7de4d3; --panel:#1c2d38; --line:#405664}
}
body {background:var(--paper); color:var(--ink); max-width:76rem; margin:auto; padding:2rem 4%; overflow-wrap:anywhere}
h1,h2,h3 {line-height:1.2}
h1 {font-size:1rem; letter-spacing:.06em; text-transform:uppercase; color:var(--link)}
.stats {display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:.75rem}
.stats div {background:var(--panel); border-radius:.65rem; padding:1rem}
dd {margin:.25rem 0 0; font-size:1.18rem; font-weight:700; color:var(--link)}
.story {list-style:none; padding:0}
.story li {display:grid; grid-template-columns:4rem 1fr; padding:.25rem 0}
time {color:var(--link); font-weight:650; font-variant-numeric:tabular-nums}
li {margin:.35rem 0}
@media (max-width:48rem) {
  .stats {grid-template-columns:repeat(2,minmax(0,1fr)); gap:.5rem}
  .stats div {padding:.7rem} dd {font-size:1rem}
}
.lead {font-size:clamp(1.3rem,3vw,2rem); font-weight:650; line-height:1.3; max-width:44ch}
article,section {border-top:1px solid var(--line); margin-top:2rem}
pre {padding:1rem; overflow:auto; background:var(--panel); font-size:.9rem}
a,summary {color:var(--link); text-underline-offset:.2em}
summary {cursor:pointer; padding:.6rem 0; font-weight:600}
strong {display:inline-block; margin-right:1rem}
table {width:100%; border-collapse:collapse; font-variant-numeric:tabular-nums}
th,td {padding:.75rem .5rem; text-align:left; vertical-align:top; border-bottom:1px solid var(--line)}
thead,.check {background:var(--panel)}
tbody th {width:22%; overflow-wrap:anywhere}
.badge,td a,td:nth-child(4) span {white-space:nowrap}
td:nth-child(5) {min-width:7em}
td:nth-child(3) {word-break:normal; overflow-wrap:normal}
.check {padding:1rem}
.badge {display:inline-block; background:#783909; color:white; font-size:.85rem; padding:.18rem .5rem; border-radius:.4rem}
.verified {background:var(--link); color:var(--paper)}
@media screen and (max-width:60rem) {
  table,tbody,tr,td,tbody th {display:block; width:auto}
  thead {position:absolute; clip-path:inset(50%); width:1px; overflow:hidden}
  td {display:grid; grid-template-columns:40% 1fr; gap:.5rem; padding:.35rem .5rem; border:0}
  td:before {content:attr(data-label); font-weight:600}
  tbody th {background:var(--panel); margin-top:1rem}
}
@media print {
  :root {--paper:white; --ink:black; --link:black; --panel:white; --line:#555; font-size:9pt}
  body {padding:0} .badge {background:white; color:black; border:1px solid}
  pre {white-space:pre-wrap; overflow:visible} tr,.check {break-inside:avoid}
  h2,h3,summary {break-after:avoid}
}
</style></head><body><h1>Night Shift · Morning report</h1>"""
_ACTIONS = {
    'needs_human': 'Investigate', 'verified': 'Review, then merge if you agree',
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
    return escape(f'{k:,}/{n:,} failed · Clopper–Pearson 95% interval: {low:.2%}–{high:.2%}')


def _candidate(batch: dict | None) -> str:
    if not batch:
        return 'Not run'
    return escape('{total:,} trials · {passed:,} passed · {failed:,} failed · {errored:,} errors'.format(**batch))


def _validator(check: dict | None, jobs: set[str]) -> str:
    if not check:
        return 'Not run'
    if check['ok']:
        return 'Passed'
    reasons = '; '.join('{code} · {path} · {detail}'.format(**r) for r in check['reasons'])
    return 'Rejected' + (f' — {escape(_public(reasons, jobs))}' if reasons else '')


def _status(data: dict) -> str:
    return escape(str(data['status']) + (f": {data['reason']}" if data.get('reason') else ''))


def _label(url: str) -> str:
    return f'{url.split("/")[-3]}#{url.split("/")[-1]}' if sonar.pr_coordinates(url) else 'Invalid draft PR URL'


def _link(url: str, jobs: set[str]) -> str:
    if not sonar.pr_coordinates(url) or _public(url, jobs) != url:
        return 'Invalid draft PR URL'
    return f'<a href="{escape(url)}">{escape(_label(url))}</a>'


def _gate(snapshot: dict) -> str:
    return snapshot.get('gate', snapshot).get('status', 'UNAVAILABLE')


def _issues(snapshot: dict) -> str:
    issues = snapshot.get('issues', [])
    if isinstance(issues, dict):  # Older run summaries
        issues = issues.get('issues', [])
    messages = []
    for issue in issues:
        location = ':'.join(str(issue[k]) for k in ('file', 'line') if issue.get(k) is not None)
        messages.append(' · '.join(filter(None, (issue.get('rule'), location, issue.get('message', 'No message')))))
    return '; '.join(messages) or 'None recorded'


def _drafts(case: dict):
    for row in case.get('sonar_history', []):
        yield row['pr'], row
    if case.get('pr'):
        yield case['pr'], case.get('sonar') or {}


def _gate_entry(url: str, snapshot: dict, case: dict, metric: dict, jobs: set[str]) -> str:
    gate = snapshot.get('gate') or snapshot
    label = _status({'status': _gate(snapshot), 'reason': _public(gate.get('reason') or '', jobs)})
    note = ' · Sonar not confirmed' if _gate(snapshot) not in {'OK', 'ERROR'} else ''
    link = _link(url, jobs)
    if url != case.get('pr'):
        link += ' · superseded by ' + _link(case['pr'], jobs) if case.get('pr') else ' · superseded'
    time = metric.get('gates', {}).get(url, 'Time not recorded')
    return f'{time} · {link} · Sonar gate: {label}{note} · Open issues: {escape(_public(_issues(snapshot), jobs))}'


def _pr(case: dict, metric: dict, jobs: set[str]) -> str:
    drafts = [_gate_entry(row['pr'], row, case, metric, jobs) for row in case.get('sonar_history', [])]
    if case.get('sonar_revisions'):
        drafts.append(metric.get('revision', 'Time not recorded') + ' · Tirion revision')
        total = (case.get('revision_outcome') or {}).get('total')
        if total:
            drafts.append(metric.get('retest', 'Time not recorded') + f' · Retest: {total:,} trials')
    if case.get('pr'):
        current = _gate_entry(case['pr'], case.get('sonar') or {}, case, metric, jobs)
        if case.get('sonar_history'):
            drafts.append(current)
        else:
            drafts.insert(0, current)
    if not drafts:
        return 'No draft PR · Sonar not applicable'
    revision = case.get('revision_outcome') or {}
    details = 'attempted' if case.get('sonar_revisions') else 'not attempted'
    if revision.get('decision'):
        details += ' · ' + escape(revision['decision'].upper())
        if revision.get('reasons'):
            details += ' · ' + escape(_public('; '.join(revision['reasons']), jobs))
    drafts.append('Sonar revision: ' + details)
    return '<details><summary>Sonar timeline</summary>' + '<br>'.join(drafts) + '</details>'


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
    return f'+{added:,}/-{removed:,}'


def _judge_side(side: dict) -> str:
    upper = side['upper']
    bound = f'{upper:.2%}' if upper is not None else 'not available'
    files = ', '.join(side['files']) or 'none'
    tests = '; '.join(f'{path}: {", ".join(names)}' for path, names in side['tests'].items()) or 'none'
    errors = f" · {side['errors']:,} errors" if side.get('errors') else ''
    return (f"{side['trials']:,} trials · {side['failures']:,} failures{errors} · 95% upper bound: {bound}<br>"
            f"Files: {escape(files)} (+{side['added']:,}/−{side['removed']:,})<br>"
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
    diff = escape(_public(maintainer_diff, jobs) or 'No diff')
    return f"""<section><h3>Maintainer comparison</h3>
<p>Category: {escape(row['category'])} · File overlap: {escape(row['overlap'])}{mode}</p>
<p>Ours{status}: {_judge_side(ours)}</p>
<p>Maintainer: {_judge_side(theirs)}<br>Validator: {check}</p>
<details><summary>{maintainer_label}</summary><pre>{diff}</pre></details></section>"""


def _trial_total(case: dict) -> int:
    return sum((case.get(stage) or {}).get('total', 0) for stage in ('baseline', 'candidate'))


def _cost(case: dict, metric: dict, calls: int | str) -> str:
    tokens = ', '.join(f'{name}: {value:,}' for name, value in sorted(metric['tokens'].items()))
    time = _duration(metric['seconds']) if metric['timed'] or calls == 0 else 'not recorded'
    call_count = f'{calls:,}' if isinstance(calls, int) else calls
    unit = 'call' if calls == 1 else 'calls'
    return (f'Cost: {call_count} Tirion {unit} · Tirion time: {time} · Tirion tokens: {escape(tokens or "not recorded")}'
            f' · Docker trials: {_trial_total(case):,}')


def _rule(case: dict, metric: dict) -> str:
    reasons = '; '.join(case.get('reasons', []))
    needed = case.get('baseline_trials_needed')
    baseline = case.get('baseline') or {}
    if needed and baseline.get('failed'):
        failed = baseline['failed']
        valid = failed + baseline.get('passed', baseline['total'] - failed - baseline.get('errored', 0))
        rate = min(.05, failed / valid)
        rule = f'Zero failures; 95% upper bound below {rate * 100:.4g}%'
        original = metric.get('baseline')
        if case.get('sonar_history') and original and original.get('total'):
            rule += f" · Original baseline: {original['failed']:,}/{original['total']:,}"
        rule += f' · {needed:,} passing trials needed from the original baseline'
        return f'{reasons} · {rule}' if reasons else rule
    rule = reasons or ('Zero failures; 95% upper bound below 5%' if _decision(case) == 'verified'
                       else 'No decision recorded')
    if case.get('trials_needed'):
        rule += f" · target: {case['trials_needed']:,} passing trials"
    return rule


def _checks(case: dict, comparison: dict) -> dict[str, str]:
    notes = {}
    if re.search(r'^\+(?!\+)[^#\n]*\.seed\s*\(', case.get('diff') or '', re.M):
        notes['seed'] = 'The patch sets a random seed. Check whether the test still covers the intended variation.'
    path, *parts = case['test'].split('::')
    target = '.'.join(parts).split('[')[0]
    tests = comparison.get('ours', {}).get('tests', {})
    others = [name for file, names in tests.items() for name in names
              if file != path or (parts and _MASK not in parts and name != target)]
    if others:
        notes['others'] = 'The patch also changes these tests: ' + ', '.join(others) + '.'
    elif _MASK in parts and sum(map(len, tests.values())) > 1:
        notes['others'] = 'The patch also changes other tests. The target name is redacted; check the test list below.'
    return notes


def _case(case: dict, index: int, comparison: str, metrics: dict, jobs: set[str]) -> str:
    decision = _decision(case)
    rule = _public(_rule(case, metrics), jobs)
    check = ' '.join(metrics['checks'].values()) or 'Confirm the target still tests the intended behavior.'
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
<p>Time to first verdict: {elapsed}</p>
<p>{_cost(case, metrics, calls)}</p>
<p class="check"><strong>Check before merging</strong>{escape(_public(check, jobs))}</p>
<details><summary>Parent → ours · Patch size: {size}</summary>
<pre>{diff}</pre></details>
{_pr(case, metrics, jobs)}{comparison}</article>"""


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


def _recovery_lines(events: list[dict]) -> dict[int, str]:
    """Only claim a count when a resumed verdict confirms the completed batch."""
    lines = {}
    completed = None
    crashed = False
    resume = None
    for i, row in enumerate(events):
        event = row['event']
        data = row.get('data', {})
        if event == 'candidate.complete':
            completed = (row.get('job'), data.get('target'))
            resume = None
        elif event == 'crash.detected':
            crashed = True
            resume = None
        elif event == 'run.resumed' and crashed:
            crashed = False
            resume = i
            lines[i] = 'The process was stopped mid-run. It resumed from the last checkpoint.'
        elif event == 'verdict' and resume is not None:
            total = data.get('total')
            if type(total) is int and total > 0 and completed == (row.get('job'), total):
                lines[resume] = f'The process was stopped mid-run. It resumed and kept all {total:,} finished trials.'
            resume = None
    return lines


def _event_label(event: str, data: dict) -> str:
    if event == 'baseline.complete':
        return f"Baseline done: {data['failed']:,}/{data['total']:,} failed"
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
        metric['baseline'] = row['data']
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


def _revision_time(row: dict, metric: dict, zone: ZoneInfo) -> None:
    data = row.get('data', {})
    if row['event'] == 'tirion.started' and data.get('revision'):
        field = 'revision'
    elif row['event'] == 'step.finished' and row.get('step') == 'sonar-revision':
        field = 'retest'
    else:
        return
    metric[field] = datetime.fromisoformat(row['ts']).astimezone(zone).strftime('%H:%M:%S %Z')


def _timeline(cases: list[dict], events: list[dict], jobs: set[str], zone: ZoneInfo,
              recoveries: dict[int, str]) -> tuple[str, list[dict]]:
    metrics = [{'calls': 0, 'seconds': 0.0, 'timed': 0, 'tokens': Counter()} for _ in cases]
    pending = [{} for _ in cases]
    items = []
    opened = set()
    replaced = {row['pr']: _label(case['pr']) for case in cases if case.get('pr')
                for row in case.get('sonar_history', [])}
    for i, (row, index) in enumerate(_event_cases(cases, events)):
        metric = metrics[index] if index is not None else {}
        if row['event'] == 'run.resumed':
            for starts in pending:
                starts.clear()
        if index is not None:
            _record_cost(row, metric, pending[index])
            _revision_time(row, metric, zone)
        if not _key_event(row, metric):
            continue
        event, data = row['event'], row.get('data', {})
        time = datetime.fromisoformat(row['ts']).astimezone(zone).strftime('%H:%M:%S %Z')
        pr = data.get('pr')
        if event == 'sonar.gate':
            metric.setdefault('gates', {})[pr] = time
        if pr in replaced:
            data = dict(data, pr=f'{_label(pr)} superseded by {replaced[pr]}')
        if event == 'sonar.gate' and pr and pr not in opened:
            items.append(f'<li>{time} · Draft PR opened (first observed at Sonar gate): '
                         f'{escape(_public(data["pr"], jobs))}</li>')
        if event in {'pr.opened', 'sonar.gate'}:
            opened.add(pr)
        label = _event_label(event, data)
        if i in recoveries:
            label += ' · ' + recoveries[i]
        if index is not None and event not in {'crash.detected', 'run.resumed', 'run.finished'}:
            label = f'Case {index + 1} · {label}'
        items.append(f'<li>{time} · {escape(_public(label, jobs))}</li>')
    recorded = {url for case in cases for url, _ in _drafts(case) if sonar.pr_coordinates(url)}
    for url in sorted(recorded - opened):
        label = f'{_label(url)} superseded by {replaced[url]}' if url in replaced else url
        items.append(f'<li>Draft PR opened (time not recorded): {escape(_public(label, jobs))}</li>')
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
    unit = 'call' if calls == verified else 'calls'
    return f'Per verified fix: {calls / verified:,.2f} Tirion {unit} · {time} Tirion time · {trials / verified:,.2f} trials'


def _gap_seconds(events: list[dict]) -> float:
    gaps = [event['data']['seconds'] for event in events if event.get('event') == 'clock.gap']
    if gaps:
        return sum(gaps)
    heartbeats = [datetime.fromisoformat(event['ts']) for event in events if event.get('event') == 'heartbeat']
    intervals = ((right - left).total_seconds() for left, right in zip(heartbeats, heartbeats[1:]))
    return sum(seconds - 60 for seconds in intervals if seconds > 120)


def _lead(cases: list[dict], result: str, simulated: bool) -> str:
    if len(cases) == 1 and cases[0].get('source') == 'planted':
        lead = 'Safety demo: a deliberately bad patch was planted.'
        if _decision(cases[0]) == 'rejected' and not (cases[0].get('candidate') or {}).get('total'):
            lead = 'Safety demo: a deliberately bad patch was rejected before any trial ran.'
        return '<span class="badge">PLANTED PATCH</span> ' + lead
    noun = 'test' if len(cases) == 1 else 'tests'
    if simulated:
        return f'Simulated executor: {result} {noun} marked verified.'
    drafts = {c['pr'] for c in cases if _decision(c) == 'verified' and sonar.pr_coordinates(c.get('pr') or '')}
    waiting = '1 draft PR is' if len(drafts) == 1 else f'{len(drafts):,} draft PRs are'
    return f'{result} flaky {noun} fixed and verified overnight. {waiting} waiting for your review.'


def _headline(summary: dict, events: list[dict]) -> str:
    cases = summary['cases']
    result = f"{sum(_decision(c) == 'verified' for c in cases):,} of {len(cases):,}"
    lead = _lead(cases, result, summary['simulated'])
    candidate = [case.get('candidate') or {} for case in cases]
    trials = sum(batch.get('total', 0) for batch in candidate)
    failures = sum(batch.get('failed', 0) for batch in candidate)
    seconds = _seconds_between(summary['start'], summary['end'])
    duration = f'{int(seconds // 3600)}h {int(seconds % 3600 // 60):02d}m' if seconds >= 3600 else _duration(seconds)
    gap = _gap_seconds(events)
    timing = f'{duration}, ' + (f'{_duration(gap)} in gaps' if gap else 'no gaps')
    calls = summary.get('calls')
    if calls is None and any(e['event'] == 'tirion.started' for e in events):
        calls = sum(e['event'] == 'tirion.started' for e in events)
    cards = [('Tests verified', result), ('Failures after the fix', f'{failures:,} in {trials:,} trials' if trials else 'Not run'),
             ('Unattended time', timing), ('Tirion calls', f'{calls:,}' if calls is not None else 'Not recorded')]
    stats = ''.join(f'<div><dt>{label}</dt><dd>{value}</dd></div>' for label, value in cards)
    return f'<p class="lead">{lead}</p><dl class="stats">{stats}</dl>'


def _banner(summary: dict, comparisons: dict, window: str, mode: str, metrics: list[dict], events: list[dict]) -> str:
    gap = _gap_seconds(events)
    beats = sum(row['event'] == 'heartbeat' for row in events)
    cases = summary['cases']
    counts = Counter(map(_decision, cases))
    verdicts = dict.fromkeys([*(d.name for d in Decision), *(key.upper() for key in counts)])
    totals = ''.join(f'<strong>{escape(d)} {counts[d.lower()]:,}</strong>' for d in verdicts)
    errors = sum((case.get('candidate') or {}).get('errored', 0) for case in cases)
    overlap = Counter(row['overlap'] for row in comparisons.values())
    overlap_line = ' · '.join(f'{escape(key)}: {count:,}' for key, count in sorted(overlap.items()))
    sizes = [sum(_patch_size(case['diff'])) for case in cases if case.get('diff')]
    median_line = f'<p>Median patch size: {median(sizes):,g} changed lines</p>' if sizes else ''
    wall = _seconds_between(summary['start'], summary['end'])
    timing = f' · Estimated active time: {_duration(max(0, wall - gap))}' if gap else ''
    heartbeat = 'heartbeat' if beats == 1 else 'heartbeats'
    return f"""<section><h2>Run details</h2>
<p>{escape(window)} · {mode} · {beats:,} {heartbeat}{timing} · Candidate errors: {errors:,}</p>
<p>{totals}</p><p>{_per_fix(summary, metrics, counts['verified'])}</p>
{median_line}{f'<p>Maintainer file overlap: {overlap_line}</p>' if overlap else ''}</section>"""


def _failures(batch: dict | None) -> str:
    return f"{batch['failed']:,}/{batch['total']:,}" if batch and batch.get('total') else 'Not run'


def _gate_path(case: dict) -> str:
    return ' → revised → '.join(_gate(snapshot) for _, snapshot in _drafts(case)) or 'Not applicable'


_COLUMNS = ('Verdict', 'Failures before → after', 'Patch: ours vs maintainer', 'Sonar', 'Draft PR', 'What to do')


def _repo(case: dict) -> str:
    url = case.get('pr') or ''
    return url.split('/')[-3] if sonar.pr_coordinates(url) else case.get('repo', '')


def _project(case: dict) -> str:
    repo = _repo(case)
    return {'anyio': 'AnyIO', 'click': 'Click', 'trio': 'Trio'}.get(repo, repo or case['test'])


def _action(decision: str, checks: dict) -> str:
    if decision == 'verified' and 'seed' in checks:
        return 'Check the fixed random seed, then review'
    if decision == 'verified' and 'others' in checks:
        return 'Check the other tests touched, then review'
    return _ACTIONS.get(decision, 'Resume')


def _row(case: dict, index: int, comparison: dict, jobs: set[str], checks: dict) -> str:
    url = case.get('pr') or ''
    repo = _repo(case)
    name = case['test'].split('::')[-1]
    title = escape(_public(' · '.join(filter(None, (repo, name))), jobs))
    decision = _decision(case)
    badge = 'badge verified' if decision == 'verified' else 'badge'
    size = _size_label(case['diff']) if case.get('diff') else 'No patch'
    if other := comparison.get('diffs', {}).get('maintainer'):
        size += ' vs ' + _size_label(other)
    cells = (f'<span class="{badge}">{escape(decision.upper())}</span>',
             f"{_failures(case.get('baseline'))} → {_failures(case.get('candidate'))}",
             size, escape(_gate_path(case)), _link(url, jobs) if url else 'None',
             _action(decision, checks))
    body = ''.join(f'<td data-label="{label}"><span>{value}</span></td>' for label, value in zip(_COLUMNS, cells))
    return f'<tr><th scope="row"><a href="#case-{index}">{title}</a></th>{body}</tr>'


def _decisions(cases: list[dict], comparisons: dict, jobs: set[str], metrics: list[dict]) -> str:
    ordered = sorted(enumerate(cases), key=lambda pair: _decision(pair[1]) != 'needs_human')
    rows = ''.join(_row(case, i, comparisons.get(case['test'], {}), jobs, metrics[i]['checks']) for i, case in ordered)
    headers = ''.join(f'<th scope="col">{text}</th>' for text in ('Repository · test', *_COLUMNS))
    return f'''<h2>What needs Sam</h2>
<table><thead><tr>{headers}</tr></thead><tbody>{rows}</tbody></table>'''


def _issue_summary(snapshot: dict) -> str:
    issues = snapshot.get('issues') or []
    if isinstance(issues, dict):
        issues = issues.get('issues', [])
    if not issues:
        return 'no issue details recorded'
    rules = Counter(issue.get('rule', 'unspecified') for issue in issues)
    summary = ', '.join(f'{n:,} {rule} issue' + ('s' if n != 1 else '') for rule, n in rules.items())
    files = {issue.get('file') for issue in issues}
    lines = [str(issue['line']) for issue in issues if issue.get('line')]
    if len(files) == 1 and issues[0].get('file') and lines:
        location = 'line ' + lines[0] if len(lines) == 1 else 'lines ' + ', '.join(lines[:-1]) + ' and ' + lines[-1]
        summary += f" ({issues[0]['file']}, {location})"
    return summary


def _gate_concerns(case: dict, metric: dict):
    for url, snapshot in _drafts(case):
        status = _gate(snapshot)
        if status == 'ERROR':
            first = 'first ' if url != case.get('pr') else ''
            yield f'Sonar rejected our {first}{_project(case)} patch: {_issue_summary(snapshot)}.'
        elif status != 'OK':
            yield f'The Sonar gate for {_label(url)} was not confirmed ({status}).'
    current = case.get('sonar') or {}
    if case.get('sonar_history') and _gate(current) == 'OK':
        time = metric.get('gates', {}).get(case.get('pr'))
        when = f' at {time[:5]}' if time else ''
        subject = 'Tirion revised it once and the new patch' if case.get('sonar_revisions') == 1 else 'The revised patch'
        yield f'{subject} passed{when}.'


def _story_event(row: dict, case: dict, metric: dict) -> str:
    event, data = row['event'], row.get('data', {})
    project = _project(case)
    if event == 'verdict' and row['ts'] == metric.get('verdict') and data.get('decision') == 'verified' and data.get('total'):
        return f"{project} was verified after {data['total']:,} trials."
    if event != 'sonar.gate':
        return ''
    if data.get('status') == 'ERROR':
        snapshot = dict(_drafts(case)).get(data.get('pr'), {})
        action = 'Tirion received' if metric.get('revision') else 'Sonar reported'
        return f'Sonar rejected the {project} patch. {action} {_issue_summary(snapshot)}.'
    if data.get('status') == 'OK' and case.get('sonar_history') and data.get('pr') == case.get('pr'):
        return f'The revised {project} patch passed Sonar.'
    return ''


def _ending(reason: str) -> str:
    if reason == 'max_hours reached':
        return 'The run ended because the time limit was reached.'
    if reason.startswith('SKIP_OR_XFAIL_ADDED'):
        return 'The run ended because the validator blocked a new skip or expected failure.'
    return f'The run ended: {reason}.' if reason else 'The run ended.'


def _story(cases: list[dict], events: list[dict], metrics: list[dict], zone: ZoneInfo, jobs: set[str],
           recoveries: dict[int, str]) -> str:
    lines = []
    reason = ''
    for i, (row, index) in enumerate(_event_cases(cases, events)):
        event = row['event']
        text = recoveries.get(i, '')
        if event == 'run.started':
            text = 'The night shift started.'
        elif event == 'ENVELOPE_BLOCK':
            reason = row.get('data', {}).get('reason', '')
        elif event in {'case.started', 'run.resumed', 'verification.round'}:
            reason = ''
        elif event == 'run.finished':
            text = _ending(row.get('data', {}).get('reason') or reason or '')
        elif index is not None and event in {'verdict', 'sonar.gate'} and len(lines) < 7:
            text = _story_event(row, cases[index], metrics[index])
        if text:
            time = datetime.fromisoformat(row['ts']).astimezone(zone).strftime('%H:%M')
            lines.append(f'<li><time>{time}</time><span>{escape(_public(text, jobs))}</span></li>')
    if not lines:
        return ''
    return '<h2>The night at a glance</h2><ol class="story">' + ''.join(lines[:8]) + '</ol>'


def _concerns(case: dict, comparison: dict, metric: dict):
    yield from metric['checks'].values()
    if comparison:
        ours, theirs = comparison['ours'], comparison['maintainer']
        if comparison['diffs'].get('maintainer') and ours['added'] + ours['removed'] > theirs['added'] + theirs['removed']:
            sizes = f"+{ours['added']:,}/-{ours['removed']:,} vs +{theirs['added']:,}/-{theirs['removed']:,}"
            yield f'Our {_project(case)} patch is larger than the maintainer’s ({sizes}).'
        if theirs.get('errors'):
            yield f"The maintainer’s patch had {theirs['errors']:,} trial errors."
    yield from _gate_concerns(case, metric)
    revision = case.get('revision_outcome') or {}
    if revision.get('decision') and revision['decision'] != 'verified':
        yield 'The revision was ' + revision['decision'] + ': ' + ('; '.join(revision.get('reasons', [])) or 'no reason recorded') + '.'
    if _decision(case) != 'verified':
        yield 'The verdict was ' + _decision(case).upper() + ': ' + ('; '.join(case.get('reasons', [])) or 'no reason recorded') + '.'
    for stage in ('baseline', 'candidate'):
        if errors := (case.get(stage) or {}).get('errored'):
            yield f'The {stage} had {errors:,} trial errors.'


def _doubts(summary: dict, comparisons: dict, events: list[dict], metrics: list[dict], jobs: set[str],
            recoveries: dict[int, str]) -> str:
    items = []
    order = sorted(range(len(metrics)), key=lambda i: ('seed' not in metrics[i]['checks'], 'others' not in metrics[i]['checks']))
    for i in order:
        case = summary['cases'][i]
        notes = ' '.join(_concerns(case, comparisons.get(case['test'], {}), metrics[i]))
        if notes:
            label = escape(_public(_project(case), jobs))
            items.append(f'<li><a href="#case-{i}">{label}</a> · {escape(_public(notes, jobs))}</li>')
    if recoveries:
        items.append('<li>A crash interrupted the run. The process resumed from its checkpoint.</li>')
    if gap := _gap_seconds(events):
        items.append(f'<li>Heartbeat gaps totalled {_duration(gap)}.</li>')
    if any(m['calls'] and not m['tokens'] for m in metrics) or (summary.get('calls') and not any(m['tokens'] for m in metrics)):
        items.append('<li>The log did not record Tirion tokens for one or more cases.</li>')
    if any(e['event'] == 'ENVELOPE_BLOCK' and e.get('data', {}).get('reason') == 'max_hours reached' for e in events):
        items.append('<li>The run ended at its time limit.</li>')
    body = '<ul>' + ''.join(items) + '</ul>' if items else '<p>Nothing recorded</p>'
    return f'<section><h2>What went wrong / what to doubt</h2>{body}</section>'


def render(summary: dict, events: list[dict], judge: dict | None = None) -> str:
    judge = judge or {}
    comparisons = judge.get('cases', {})
    executor = judge.get('executor', '')
    zone = ZoneInfo(os.environ.get('NIGHTSHIFT_REPORT_TZ', 'Asia/Kolkata'))
    start = datetime.fromisoformat(summary['start']).astimezone(zone)
    end = datetime.fromisoformat(summary['end']).astimezone(zone)
    window = f'{start:%Y-%m-%d %H:%M:%S %Z} → {end:%Y-%m-%d %H:%M:%S %Z}'
    cases = []
    for case in summary['cases']:
        ours = comparisons.get(case['test'], {}).get('diffs', {}).get('ours')
        if ours and case.get('diff') in (None, '', _MASK):
            case = dict(case, diff=ours)
        cases.append(case)
    summary = dict(summary, cases=cases)
    jobs = {case[key] for case in cases for key in ('job', 'revision_job') if case.get(key) not in (None, _MASK)}
    recoveries = _recovery_lines(events)
    timeline, metrics = _timeline(cases, events, jobs, zone, recoveries)
    for case, metric in zip(cases, metrics):
        metric['checks'] = _checks(case, comparisons.get(case['test'], {}))
    mode = 'Simulated executor' if summary['simulated'] else 'Real Docker executor'
    simulation = ('Simulated trials illustrate the workflow; only a real executor tests the patch. '
                  if summary['simulated'] or executor == 'fake' else '')
    articles = ''.join(_case(case, i, _comparison(comparisons.get(case['test']), executor, jobs), metrics[i], jobs)
                       for i, case in enumerate(cases))
    return f"""{_HEADER}
{_headline(summary, events)}
{_story(cases, events, metrics, zone, jobs, recoveries)}
{_decisions(cases, comparisons, jobs, metrics)}
{_doubts(summary, comparisons, events, metrics, jobs, recoveries)}
{_banner(summary, comparisons, window, mode, metrics, events)}
{articles}
<section><details><summary>Timeline</summary>{timeline}</details></section>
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
        if not case.get('pr'):
            case['repo'] = (plan.get('draft_pr') or {}).get('fork_repo') or Path(plan.get('repo_path', '')).name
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
