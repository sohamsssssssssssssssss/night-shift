import assert from 'node:assert/strict';
import { execFile, spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { once } from 'node:events';
import { tmpdir } from 'node:os';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import test, { type TestContext } from 'node:test';
import { promisify } from 'node:util';
import type { AgentWorkflowCheckpoint } from '@future-agi/omega-core';

import { SAFE_PATH } from '../src/engineer.ts';

const cli = resolve('src/cli.ts');
const demo = resolve('../samples/flaky-demo');
const env = { ...process.env, PATH: SAFE_PATH, NIGHTSHIFT_FAKE_EXECUTOR: '1' };
const execute = promisify(execFile);

function fixture(t: TestContext, patch: string) {
  const job = randomUUID();
  const root = mkdtempSync(join(tmpdir(), 'crew-'));
  const env = { ...process.env, PATH: SAFE_PATH, NIGHTSHIFT_FAKE_EXECUTOR: '1', NIGHTSHIFT_OUTPUT_ROOT: root };
  const dir = join(root, 'state/crew', job);
  mkdirSync(dir, { recursive: true });
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const args = [cli, 'run', '--job', job, '--repo', demo, '--test', 'tests/test_hash.py::test_shift_order',
    '--image', 'img', '--patch', join(demo, 'patches', patch), '--baseline-n', '2', '--candidate-n', '59',
    '--hashseed-random'];
  return { job, dir, args, root, env };
}

function baselineAttempts(dir: string) {
  const db = new DatabaseSync(join(dir, 'ledger.sqlite3'), { readOnly: true });
  try {
    return db.prepare("SELECT * FROM attempts WHERE kind = 'baseline' ORDER BY id").all();
  } finally {
    db.close();
  }
}

function history(dir: string): AgentWorkflowCheckpoint[] {
  return readFileSync(join(dir, 'checkpoints.jsonl'), 'utf8').trim().split('\n')
    .map(line => JSON.parse(line).checkpoint);
}

test('SIGKILL after hunter_baseline resumes without repeating completed steps', { timeout: 30_000 }, async t => {
  const { job, dir, args, root, env } = fixture(t, 'sort');
  const child = spawn(process.execPath, ['--import', './test/kill-after-baseline.ts', ...args], {
    env, stdio: ['ignore', 'ignore', 'inherit'], timeout: 15_000,
  });
  const [, signal] = await once(child, 'exit');
  assert.equal(signal, 'SIGKILL');
  const before = baselineAttempts(dir);
  assert.equal(before.length, 2);
  const prior = history(dir);
  assert.deepEqual(prior.at(-1)?.completedNodeIds, ['input', 'hunter_baseline']);
  const saved = JSON.parse(readFileSync(join(dir, 'checkpoint.json'), 'utf8'));
  assert.deepEqual(saved.checkpoint, prior.at(-1));
  assert.equal(existsSync(join(root, 'runs')), false);
  const run = join(root, 'state/simulated-runs', saved.runId);
  const events = () => readFileSync(join(run, 'events.jsonl'), 'utf8');
  const prefix = events();
  assert.match(prefix, /workflow.checkpointed/);
  const { stdout } = await execute(process.execPath, [cli, 'resume', '--job', job], { env });
  assert.equal(JSON.parse(stdout).decision, 'verified');
  assert.deepEqual(baselineAttempts(dir), before);
  assert.ok(events().startsWith(prefix));
  assert.match(events(), /crash\.detected.*run\.resumed/s);
  const summary = JSON.parse(readFileSync(join(run, 'summary.json'), 'utf8'));
  assert.equal(summary.simulated, true);
  assert.equal(summary.cases[0].baseline.failed, 2);
  assert.equal(summary.cases[0].candidate.passed, 59);
  assert.match(summary.cases[0].diff, /@@/);
  assert.doesNotMatch(events(), /failure_tail|process.env|Simulated baseline failure/);
  const rounds = history(dir).filter(c => c.phase === 'after_superstep');
  assert.deepEqual(rounds.map(c => c.completedNodeIds.at(-1)), [
    'input', 'hunter_baseline', 'engineer_patch', 'auditor_candidate', 'auditor_decide', 'final',
  ]);
});

test('rejected patch is a successful CLI decision', async t => {
  const { args, env } = fixture(t, 'skip');
  const { stdout } = await execute(process.execPath, args, { env });
  assert.equal(JSON.parse(stdout).decision, 'rejected');
});

test('rejects unsafe job paths before loading state', async () => {
  await assert.rejects(execute(process.execPath, [cli, 'resume', '--job', '../escape'], { env }), /Invalid job ID/);
});
