import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import test, { after } from 'node:test';
import type { Driver, State } from '../src/night-case.ts';
import { pollGate, sonarOverride, type SonarFetcher } from '../src/sonar-loop.ts';

const root = mkdtempSync(join(tmpdir(), 'sonar-night-'));
after(() => rmSync(root, { recursive: true, force: true }));
process.env.NIGHTSHIFT_OUTPUT_ROOT = root;
process.env.NIGHTSHIFT_FAKE_EXECUTOR = '1';
process.env.NIGHTSHIFT_FAKE_TIRION = resolve('test/fake-tirion.mjs');
const { activities, report, snapshot, summarizeCase } = await import('../src/night-case.ts');
const { heartbeatGap } = await import('../src/run-log.ts');
const pr = (number: number) => `https://github.com/sam/click/pull/${number}`;

function fixture(id: string, calls: number, fails: boolean) {
  let saved = '';
  const drafts: string[] = [];
  const fetched: string[] = [];
  const state: State = {
    simulated: false, start: new Date().toISOString(), calls: 0,
    cases: [{ job: id, round: 0, total: 0, deadline: Date.now() + 45_000 }],
    plan: {
      cases: [{ id, repo_path: 'samples/flaky-demo', test_id: 'tests/test_hash.py', image: 'img',
        baseline_trials: 2, max_candidate_trials: 59,
        draft_pr: { fork_owner: 'sohamsssssssssssssssss', fork_repo: 'click', base: 'main' } }],
      limits: { max_hours: 1, per_case_timeout_min: 1, max_tirion_calls: calls },
    },
  };
  const fetchSonar: SonarFetcher = async (url, files) => {
    assert.deepEqual(files, ['tests/test_hash.py']);
    fetched.push(url);
    return fails && url === pr(1) ? { pr: url, status: 'ERROR',
      issues: [{ rule: 'python:S1', file: files[0], line: 1, message: 'fix me' }] } :
      { pr: url, status: 'OK', issues: [] };
  };
  function steps(current: State, fetch = fetchSonar) {
    const driver: Driver = { state: current, step: '', job: id, stopping: () => false, emit() {},
      save() { saved = JSON.stringify(current); } };
    return activities(driver, current.plan.cases[0], current.cases[0], { fetchSonar: fetch,
      async publish(job) { drafts.push(job); return { pr: pr(drafts.length) }; } });
  }
  return { state, row: state.cases[0], steps, drafts, fetched, resume: (): State => JSON.parse(saved) };
}

for (const [id, calls, failed] of [['good', 2, false], ['revise', 2, true], ['budget', 1, true]] as const) {
  test(`draft Sonar workflow: ${id}`, async () => {
    const f = fixture(id, calls, failed);
    for (const step of f.steps(f.state)) await step.run();
    assert.equal(f.row.decision, 'verified');
    if (id === 'revise') {
      assert.deepEqual(f.drafts, [id, `${id}-sonar`]);
      assert.deepEqual(f.fetched, [pr(1), pr(2)]);
      assert.equal(f.row.sonar_history?.[0].status, 'ERROR');
      assert.equal(f.row.sonar_revisions, 1);
      assert.equal(f.state.calls, 2);
      assert.equal((await snapshot(id)).total, 59);
      assert.equal((await snapshot(`${id}-sonar`)).total, 59);
      assert.match(readFileSync(join(root, 'state/crew', `${id}-sonar`, 'engineer/patch/tests/test_hash.py'), 'utf8'),
        /Sonar revision fixture/);
    } else {
      assert.deepEqual(f.drafts, [id]);
      assert.deepEqual(f.fetched, [pr(1)]);
      assert.equal(f.state.calls, 1);
      assert.equal(f.row.sonar_revisions, undefined);
    }
    assert.equal(f.row.sonar?.status, id === 'budget' ? 'ERROR' : 'OK');
    assert.deepEqual(sonarOverride(f.row.sonar), id === 'budget' ?
      { decision: 'needs_human', reasons: ['Sonar gate failed on draft PR #1'] } : {});
  });
}

test('heartbeat only reports gaps strictly longer than two minutes', () => {
  assert.equal(heartbeatGap(undefined, 150_000), undefined);
  assert.equal(heartbeatGap(0, 120_000), undefined);
  assert.equal(heartbeatGap(0, 120_001), 120.001);
});

for (const [cap, expected] of [[500, 448], [100, 100]]) {
  test(`round zero uses the baseline requirement with a cap of ${cap}`, async () => {
    const f = fixture(`rare-${cap}`, 1, false);
    f.state.plan.cases[0].max_candidate_trials = cap;
    const [baseline, engineer] = f.steps(f.state);
    await baseline.run();
    await engineer.run();
    // Simulate a legacy checkpoint and a completed low-rate baseline in its ledger.
    delete f.row.baseline_trials_needed;
    const db = new DatabaseSync(join(root, 'state/crew', f.row.job, 'ledger.sqlite3'));
    try {
      db.prepare('UPDATE stages SET baseline = ?').run(JSON.stringify({
        passed: 149, failed: 1, errored: 0, skipped_existing: 0, total: 150,
      }));
    } finally {
      db.close();
    }
    const candidate = f.steps(f.state).find(step => step.name === 'candidate')!;
    await candidate.run();
    await candidate.run();
    assert.equal(f.row.baseline_trials_needed, 448);
    assert.equal((await snapshot(f.row.job)).total, expected);
  });
}

test('an engineer patch refused by the validator is rejected without trials or a draft', async () => {
  const f = fixture('rejectengineer', 1, false);
  const steps = f.steps(f.state);
  await steps[0].run();
  await steps[1].run();
  const dir = join(root, 'state/crew', f.row.job, 'engineer');
  assert.notEqual(JSON.parse(readFileSync(join(dir, 'engineer.json'), 'utf8')).source, 'planted');
  writeFileSync(join(dir, 'patch/tests/test_hash.py'),
    'import pytest\ndef test_shift_order():\n    pytest.skip("invalid engineer patch")\n');
  for (const step of steps.slice(2)) await step.run();
  assert.equal(f.row.decision, 'rejected');
  assert.ok(f.row.reasons?.includes('SKIP_OR_XFAIL_ADDED'));
  assert.equal(f.row.total, 0);
  assert.deepEqual(f.drafts, []);
});

test('a rejected revision keeps the original draft, trials and diff in the report', async () => {
  const f = fixture('rejectrevision', 2, true);
  for (const step of f.steps(f.state)) await step.run();
  assert.deepEqual(f.drafts, ['rejectrevision']);
  assert.equal(f.row.pr, pr(1));
  assert.equal(f.row.decision, 'verified');
  assert.equal(f.row.total, 59);
  assert.equal(f.row.revision_outcome?.decision, 'rejected');
  const evidence = await summarizeCase(f.row, f.state.plan.cases[0].test_id);
  assert.equal(evidence.decision, 'needs_human');
  assert.equal(evidence.total, 59);
  assert.equal(evidence.upper, f.row.upper);
  assert.deepEqual(evidence.reasons, ['Sonar gate failed on draft PR #1']);
  const dir = mkdtempSync(join(root, 'report-'));
  writeFileSync(join(dir, 'summary.json'), JSON.stringify({ start: f.state.start, end: new Date().toISOString(),
    simulated: false, cases: [evidence] }));
  writeFileSync(join(dir, 'events.jsonl'), '');
  await report(dir);
  const html = readFileSync(join(dir, 'morning-report.html'), 'utf8');
  assert.match(html, /NEEDS_HUMAN.*Sonar gate failed on draft PR #1/);
  assert.match(html, /59 trials · 59 passed/);
  assert.match(html, /click#1<\/a> · Sonar gate: ERROR/);
  assert.match(html, /Sonar revision: attempted · REJECTED/);
  assert.doesNotMatch(html, /invalid revision/);
});

test('resume mid-poll keeps the draft, polling deadline and attempt budget', async () => {
  const f = fixture('resume', 1, false);
  const initial = f.steps(f.state);
  let entered!: () => void;
  const inFlight = new Promise<void>(resolve => { entered = resolve; });
  const stuck = f.steps(f.state, async () => {
    entered();
    return new Promise(() => {}); // the process that started this request is gone
  });
  for (const step of initial.slice(0, -3)) await step.run();
  void stuck.find(step => step.name === 'sonar')!.run();
  await inFlight;
  const restored = f.resume();
  assert.equal(restored.cases[0].pr, pr(1));
  assert.equal(typeof restored.cases[0].sonar_until, 'number');
  for (const step of f.steps(restored).slice(-4)) await step.run();
  assert.deepEqual(f.drafts, ['resume']);
  assert.equal(restored.calls, 1);
  assert.equal(restored.cases[0].sonar?.status, 'OK');
});

test('an expired case refuses the step without claiming the night ended', async () => {
  const f = fixture('expired', 1, false);
  f.row.deadline = Date.now() - 1;
  await assert.rejects(f.steps(f.state)[0].run(), /per_case_timeout_min/);
});

test('expired poll is unconfirmed without making a request', async () => {
  const never = async () => { assert.fail('deadline already expired'); };
  const gate = await pollGate(pr(1), [], Date.now(), never, never);
  assert.equal(gate.status, 'UNAVAILABLE');
  assert.deepEqual(sonarOverride(gate), {});
});
