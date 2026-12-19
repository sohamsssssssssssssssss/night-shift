import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import test, { type TestContext } from 'node:test';
import { promisify } from 'node:util';

import { SAFE_PATH } from '../src/engineer.ts';

const demo = resolve('../samples/flaky-demo');
const execute = promisify(execFile);
const env = { ...process.env, PATH: SAFE_PATH, NIGHTSHIFT_FAKE_EXECUTOR: '1', NIGHTSHIFT_FAKE_TIRION: resolve('test/fake-tirion.mjs') };
const cli = resolve('src/cli.ts');
const target = 'tests/test_hash.py';

async function run(t: TestContext, scenario: string) {
  const job = `${scenario}-${randomUUID()}`;
  const dir = resolve('../state/crew', job);
  const engineer = join(dir, 'engineer');
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const { stdout } = await execute(process.execPath, [cli, 'run', '--job', job, '--repo', demo,
    '--test', target, '--image', 'img', '--baseline-n', '2', '--candidate-n', '59'], { env });
  const record = JSON.parse(readFileSync(join(engineer, 'engineer.json'), 'utf8'));
  assert.ok(!readdirSync(engineer).some(name => name.startsWith('tirion-state-')));
  const calls = readFileSync(join(engineer, 'work/.pytest_cache/calls'), 'utf8').length;
  const history = readFileSync(join(dir, 'checkpoints.jsonl'), 'utf8').trim().split('\n');
  return { outcome: JSON.parse(stdout), record, calls, dir, job, engineer, history };
}

test('collects replacement files without editing the target; resume reuses engineer.json', async t => {
  const original = readFileSync(join(demo, target));
  const { outcome, record, calls, dir, job, engineer, history } = await run(t, 'good');
  assert.equal(outcome.decision, 'verified');
  assert.equal(calls, 1);
  assert.deepEqual(record.changedFiles, [target]);
  assert.equal(record.explanation, 'Sorted shifts.');
  assert.equal(record.tokens.total_tokens, 12);
  assert.deepEqual(readFileSync(join(engineer, 'patch', target)), readFileSync(join(demo, 'patches/sort', target)));
  assert.deepEqual(readFileSync(join(demo, target)), original);

  // Replay the boundary just before Omega recorded the Engineer's completed step.
  const baseline = history.find(line => JSON.parse(line).checkpoint.nextNodeIds.includes('engineer_patch'));
  assert.ok(baseline);
  writeFileSync(join(dir, 'checkpoint.json'), baseline);
  const { stdout } = await execute(process.execPath, [cli, 'resume', '--job', job], {
    env: { ...env, NIGHTSHIFT_FAKE_TIRION: join(dir, 'must-not-run') },
  });
  assert.deepEqual(JSON.parse(stdout), outcome);
});

test('retries a lost connection exactly once', async t => {
  const { outcome, calls } = await run(t, 'retry');
  assert.equal(calls, 2);
  assert.equal(outcome.decision, 'verified');
});

for (const [scenario, code] of [['timeout', 143], ['approval', 1], ['lost', 75]] as const) {
  test(`exit ${code} escalates without a candidate step`, async t => {
    const { outcome, record, calls, history } = await run(t, scenario);
    assert.equal(calls, code === 75 ? 2 : 1);
    assert.equal(record.status, 'engineer_failed');
    assert.equal(record.exitCode, code);
    assert.equal(outcome.decision, 'needs_human');
    assert.deepEqual(outcome.reasons, [record.reason]);
    assert.deepEqual(JSON.parse(history.at(-1)!).checkpoint.completedNodeIds,
      ['input', 'hunter_baseline', 'engineer_patch', 'auditor_decide', 'final']);
  });
}

test('passes source edits through to the validator for rejection', async t => {
  const { outcome, record } = await run(t, 'source');
  assert.deepEqual(record.changedFiles, ['src/demo/__init__.py']);
  assert.equal(outcome.decision, 'rejected');
  assert.deepEqual(outcome.reasons, ['NON_TEST_FILE']);
});
