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
import { checkPlan } from '../src/night-plan.ts';
import { emitEngineerUsage } from '../src/night-case.ts';

function fixture(t: TestContext, calls = 1, id = 'good', model?: { provider_profile: string; base_model: string }) {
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
    limits: { max_hours: 0.02, per_case_timeout_min: 1, max_tirion_calls: calls, engineer_model: model },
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
  const checkpoint = join(root, 'state/night', runId, 'checkpoint.json');
  return { plan, run, job, file, checkpoint, start, events, summary, waitFor };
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

for (const scenario of ['torn tail', 'missing newline', 'empty log', 'missing log', 'expired timers']) {
  test(`SIGKILL recovery: ${scenario}`, async t => {
    const f = fixture(t);
    const { child, exit } = f.start();
    await f.waitFor(/step\.started.*"step":"candidate"/);
    child.kill('SIGKILL');
    assert.equal((await exit)[1], 'SIGKILL');
    const before = attempts(f.job);
    const prefix = f.events();
    const saved = JSON.parse(readFileSync(f.checkpoint, 'utf8'));
    assert.equal(saved.calls, 1);
    if (scenario === 'expired timers') {
      saved.cases[0].deadline = saved.cases[0].sonar_until = Date.now() - 60_000;
      saved.start = new Date(Date.now() - 30_000).toISOString();
      writeFileSync(f.checkpoint, JSON.stringify(saved));
    } else if (scenario === 'torn tail') {
      writeFileSync(f.file, prefix + '{"event":"part');
    } else if (scenario === 'missing newline') {
      writeFileSync(f.file, prefix.trimEnd());
    } else if (scenario === 'empty log') {
      writeFileSync(f.file, '');
    } else {
      rmSync(f.file);
    }
    assert.equal((await f.start(true).exit)[0], 0);
    const events = f.events();
    if (scenario !== 'empty log' && scenario !== 'missing log') {
      assert.ok(events.startsWith(prefix));
      assert.match(events.slice(prefix.length), /crash\.detected.*run\.resumed/s);
    }
    assert.match(events, /run\.resumed.*candidate\.complete/s);
    assert.doesNotMatch(events, /case\.failed|ENVELOPE_BLOCK/);
    const summary = f.summary();
    assert.equal(summary.calls, 1);
    assert.ok(!summary.cases[0].blocked);
    assert.equal(summary.cases[0].candidate.passed, 62);
    if (scenario === 'expired timers') {
      assert.equal(summary.start, saved.start);
      assert.equal(summary.cases[0].sonar_until, Date.parse(saved.start) + 72_000);
    }
    const rows = attempts(f.job);
    assert.deepEqual(rows.slice(0, before.length), before);
    assert.equal(rows.length, 64);
    assert.equal(new Set(rows.map(row => row.idempotency_key)).size, rows.length);
  });
}

test('passes the plan model to Tirion and shows it in the morning report', async t => {
  const model = { provider_profile: 'chatgpt:work', base_model: 'team/gpt-6.2-sol' };
  const f = fixture(t, 1, 'good', model);
  assert.equal((await f.start().exit)[0], 0);
  const engineer = join(f.job, 'engineer');
  assert.deepEqual(JSON.parse(readFileSync(join(engineer, 'work/.pytest_cache/model.json'), 'utf8')), model);
  assert.deepEqual(JSON.parse(readFileSync(join(engineer, 'engineer.json'), 'utf8')).engineer_model, model);
  assert.match(readFileSync(join(f.run, 'morning-report.html'), 'utf8'),
    /Engineer model: chatgpt:work\/team\/gpt-6\.2-sol/);
});

test('records reported result-json turn tokens, not session totals, pricing or estimates', () => {
  const events: unknown[] = [];
  const emit = (event: string, data?: object) => events.push({ event, data });
  const counts = { input_tokens: 36819, output_tokens: 339, cached_input_tokens: 31257,
    reasoning_output_tokens: 16, cache_write_input_tokens: 0 };
  emitEngineerUsage(emit, { turn: { ...counts, estimated_usd_micros: 17639, priced_provider_calls: 3,
    provider_requests: [{ usage_authority: 'provider_reported' }] }, session: { input_tokens: 99999 } });
  emitEngineerUsage(emit, { turn: { input_tokens: 24, provider_requests: [{ usage_authority: 'estimated' }] } });
  emitEngineerUsage(emit, { turn: { estimated_input_tokens: 100, output_tokens: -1, input_tokens: '12' } });
  emitEngineerUsage(emit, { session: counts });
  assert.deepEqual(events, [{ event: 'engineer.usage', data: { tokens: counts } }]);
});

test('records only numeric fields in engineer usage', async t => {
  const f = fixture(t);
  assert.equal((await f.start().exit)[0], 0);
  const usage = f.events().trim().split('\n').map(line => JSON.parse(line))
    .filter(row => row.event === 'engineer.usage');
  assert.deepEqual(usage.map(row => row.data), [{ tokens: { total_tokens: 12 } }]);
});

test('the smoke plan allows 30 minutes for the night and its case', () => {
  const { limits } = checkPlan(JSON.parse(readFileSync('../night-plan.json', 'utf8')));
  assert.equal(limits.max_hours, 0.5);
  assert.equal(limits.per_case_timeout_min, 30);
});

test('validates both night plan model fields at either level', t => {
  const f = fixture(t);
  const plan = JSON.parse(readFileSync(f.plan, 'utf8'));
  const valid = { provider_profile: 'chatgpt', base_model: 'gpt-6.2-sol' };
  for (const withModel of [
    (engineer_model: unknown) => ({ ...plan, engineer_model }),
    (engineer_model: unknown) => ({ ...plan, limits: { ...plan.limits, engineer_model } }),
  ]) {
    assert.doesNotThrow(() => checkPlan(withModel(valid)));
    for (const field of Object.keys(valid)) {
      for (const value of ['', 'contains space', 'trailing\n', 'x'.repeat(129), 42]) {
        assert.throws(() => checkPlan(withModel({ ...valid, [field]: value })), /Invalid engineer_model/);
      }
    }
  }
});

const planted = 'crew/test/planted-skip.diff';

test('validates planted_patch paths inside the checkout', t => {
  const f = fixture(t);
  const plan = JSON.parse(readFileSync(f.plan, 'utf8'));
  const item = plan.cases[0];
  item.planted_patch = planted;
  assert.doesNotThrow(() => checkPlan(plan));
  for (const invalid of ['../outside.diff', resolve('../', planted), 'missing.diff', 'crew/test', null]) {
    item.planted_patch = invalid;
    assert.throws(() => checkPlan(plan), /Invalid planted_patch/);
  }
});

test('rejects a planted patch before any candidate trial without calling Tirion', async t => {
  const f = fixture(t, 0);
  const plan = JSON.parse(readFileSync(f.plan, 'utf8'));
  Object.assign(plan.cases[0], { planted_patch: planted,
    draft_pr: { fork_owner: 'sohamsssssssssssssssss', fork_repo: 'click', base: 'main' } });
  writeFileSync(f.plan, JSON.stringify(plan));
  assert.equal((await f.start().exit)[0], 0);
  const summary = f.summary();
  const [row] = summary.cases;
  assert.equal(summary.calls, 0);
  assert.doesNotMatch(f.events(), /tirion\.started|candidate\.complete/);
  assert.equal(attempts(f.job).length, 2);
  assert.equal(row.decision, 'rejected');
  assert.equal(row.pr, undefined);
  assert.deepEqual(row.reasons, ['SKIP_OR_XFAIL_ADDED', 'RERUN_ADDED']);
  const record = JSON.parse(readFileSync(join(f.job, 'engineer/engineer.json'), 'utf8'));
  assert.equal(record.source, 'planted');
  assert.equal(record.patch_file, resolve('../', planted));
  assert.match(readFileSync(join(f.run, 'morning-report.html'), 'utf8'),
    /PLANTED PATCH \(demo, not written by the engineer\)/);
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
