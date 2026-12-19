import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import test, { type TestContext } from 'node:test';
import { setTimeout as sleep } from 'node:timers/promises';
import { SAFE_PATH } from '../src/engineer.ts';

function fixture(t: TestContext, calls = 1, id = 'good') {
  const root = mkdtempSync(join(tmpdir(), 'night-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const plan = join(root, 'plan.json');
  const runId = '20260101-010101';
  const run = join(root, 'state/simulated-runs', runId);
  mkdirSync(run, { recursive: true });
  const file = join(run, 'events.jsonl');
  const job = join(root, 'state/crew', `${id}-${runId}`);
  writeFileSync(plan, JSON.stringify({
    cases: [{ id, repo_path: 'samples/flaky-demo', test_id: 'tests/test_hash.py', image: 'img',
      baseline_trials: 2, max_candidate_trials: 62, draft_pr: null }],
    limits: { max_hours: 0.02, per_case_timeout_min: 1, max_tirion_calls: calls },
  }));
  const env = { ...process.env, PATH: SAFE_PATH, NIGHTSHIFT_OUTPUT_ROOT: root, NIGHTSHIFT_RUN_ID: runId,
    NIGHTSHIFT_FAKE_TIRION: resolve('test/fake-tirion.mjs') };
  function start(resume = false) {
    const args = resume ? ['--resume', run] : ['--plan', plan, '--simulate'];
    const child = spawn(process.execPath, ['src/night.ts', ...args], {
      env, stdio: ['ignore', 'pipe', 'inherit'], timeout: 25000,
    });
    const exit = once(child, 'exit');
    t.after(() => { if (child.exitCode === null && !child.signalCode) child.kill(); });
    return { child, exit };
  }
  const events = () => readFileSync(file, 'utf8');
  const summary = () => JSON.parse(readFileSync(join(run, 'summary.json'), 'utf8'));
  async function waitFor(pattern: RegExp) {
    for (let i = 0; i < 1500; i++) {
      if (existsSync(file) && pattern.test(events())) return;
      await sleep(10);
    }
    assert.fail(`Missing ${pattern}: ${existsSync(file) && events()}`);
  }
  return { run, job, start, events, summary, waitFor };
}

function attempts(job: string) {
  const db = new DatabaseSync(join(job, 'ledger.sqlite3'), { readOnly: true });
  try {
    return db.prepare('SELECT * FROM attempts ORDER BY id').all();
  } finally {
    db.close();
  }
}

test('SIGKILL mid-case reclaims the Omega run, preserves trials and tightens the bound', async t => {
  const f = fixture(t);
  const { child, exit } = f.start();
  await f.waitFor(/baseline.complete/);
  child.kill('SIGKILL');
  assert.equal((await exit)[1], 'SIGKILL');
  const before = attempts(f.job);
  assert.equal(before.length, 2);
  assert.equal((await f.start(true).exit)[0], 0);
  const events = f.events();
  assert.match(events, /crash\.detected.*run\.resumed/s);
  assert.match(events, /heartbeat.*uptime.*current_case.*step.*calls/);
  assert.match(events, /verification\.round/);
  const rows = attempts(f.job);
  assert.deepEqual(rows.slice(0, 2), before);
  assert.equal(new Set(rows.map(row => row.idempotency_key)).size, 64);
  assert.equal(rows.length, 64);
  const summary = f.summary();
  assert.equal(summary.calls, 1);
  assert.equal(summary.simulated, true);
  assert.equal(summary.cases[0].candidate.passed, 62);
  assert.equal(summary.cases[0].decision, 'verified');
  assert.ok(summary.cases[0].upper < 1 - 0.05 ** (1 / 59));
  assert.match(readFileSync(join(f.run, 'morning-report.html'), 'utf8'), /Simulated executor/);
});

test('STOP finishes the current step and renders a resumable report', async t => {
  const f = fixture(t);
  const { exit } = f.start();
  await f.waitFor(/step.started.*baseline/);
  const stop = join(f.run, 'STOP');
  writeFileSync(stop, '');
  assert.equal((await exit)[0], 0);
  assert.match(f.events(), /baseline.complete.*run.stopped/s);
  assert.equal(f.summary().calls, 0);
  assert.ok(existsSync(join(f.run, 'morning-report.html')));
  rmSync(stop);
  assert.equal((await f.start(true).exit)[0], 0);
  assert.equal(f.summary().cases[0].decision, 'verified');
});

for (const [id, calls, reason] of [['good', 0, 'max_tirion_calls'], ['retry', 1, 'max_tirion_calls'],
  ['source', 1, 'NON_TEST_FILE']] as const) {
  test(`logs envelope refusal for ${id} with ${calls} calls`, async t => {
    const f = fixture(t, calls, id);
    assert.equal((await f.start().exit)[0], 0);
    assert.match(f.events(), new RegExp(`ENVELOPE_BLOCK.*${reason}`));
    assert.equal(f.summary().calls, calls);
    assert.equal(attempts(f.job).length, 2);
  });
}
