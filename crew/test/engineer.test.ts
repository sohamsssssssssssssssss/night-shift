import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { tmpdir } from 'node:os';
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import test, { type TestContext } from 'node:test';
import { promisify } from 'node:util';

import { buildEngineerPrompt, SAFE_PATH } from '../src/engineer.ts';

const demo = resolve('../samples/flaky-demo');
const execute = promisify(execFile);
const baseEnv = { ...process.env, PATH: SAFE_PATH, NIGHTSHIFT_FAKE_EXECUTOR: '1', NIGHTSHIFT_FAKE_TIRION: resolve('test/fake-tirion.mjs') };
const cli = resolve('src/cli.ts');
const target = 'tests/test_hash.py';

async function run(t: TestContext, scenario: string) {
  const job = `${scenario}-${randomUUID()}`;
  const root = mkdtempSync(join(tmpdir(), 'engineer-'));
  const env = { ...baseEnv, NIGHTSHIFT_OUTPUT_ROOT: root };
  const dir = join(root, 'state/crew', job);
  const engineer = join(dir, 'engineer');
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const { stdout } = await execute(process.execPath, [cli, 'run', '--job', job, '--repo', demo,
    '--test', target, '--image', 'img', '--baseline-n', '2', '--candidate-n', '59'], { env });
  const record = JSON.parse(readFileSync(join(engineer, 'engineer.json'), 'utf8'));
  assert.ok(!readdirSync(engineer).some(name => name.startsWith('tirion-state-')));
  if (record.tirion?.error) t.diagnostic(`Fake engineer stderr: ${record.tirion.error}`);
  const calls = readFileSync(join(engineer, 'work/.pytest_cache/calls'), 'utf8').length;
  const history = readFileSync(join(dir, 'checkpoints.jsonl'), 'utf8').trim().split('\n');
  const log = join(root, 'state/simulated-runs', JSON.parse(history[0]).runId);
  return { outcome: JSON.parse(stdout), record, calls, dir, job, engineer, history, env, log };
}

test('historical target prompt includes baseline evidence but not judge ground truth', () => {
  const targetCase = {
    test_id: 'trio/tests/test_scheduler_determinism.py::test_the_trio_scheduler_is_not_deterministic',
    fix_sha: 'b83d5e2f47c986a107e87f1d3e9c62aeba55f549',
    fix_diff: 'diff --git a/tests/test_order.py b/tests/test_order.py\n+    assert sorted(paths) == expected',
  };
  const prompt = buildEngineerPrompt(targetCase.test_id, {
    passed: 30, failed: 10, errored: 0, skipped_existing: 0, total: 40,
    failure_tail: 'AssertionError: unexpected traversal order',
    ...targetCase,
  });
  const lines = prompt.split('\n');
  assert.ok(lines.includes('Make the smallest change that removes the nondeterminism. Change only the lines that cause it.'));
  assert.ok(lines.includes('Do not refactor, rename, reorder, reformat, add helpers, add comments, or touch unrelated tests.'));
  assert.ok(lines.includes('Prefer a fix of 10 changed lines or fewer; go larger only if smaller cannot work, and say why in the explanation.'));
  assert.ok(prompt.includes(targetCase.test_id));
  assert.ok(prompt.includes('"failed":10'));
  assert.ok(prompt.includes('AssertionError: unexpected traversal order'));
  assert.ok(!prompt.includes('fix_sha'));
  assert.ok(!prompt.includes(targetCase.fix_sha.slice(0, 12)));
  assert.ok(!prompt.includes('diff --git'));
  assert.ok(!prompt.includes('assert sorted(paths)'));
});

test('collects replacement files without editing the target; resume reuses engineer.json', async t => {
  const original = readFileSync(join(demo, target));
  const { outcome, record, calls, dir, job, engineer, history, env, log } = await run(t, 'good');
  assert.equal(outcome.decision, 'verified');
  assert.equal(calls, 1);
  assert.deepEqual(record.changedFiles, [target]);
  const model = { provider_profile: 'chatgpt', base_model: 'gpt-6.2-sol' };
  assert.deepEqual(record.engineer_model, model);
  assert.deepEqual(JSON.parse(readFileSync(join(engineer, 'work/.pytest_cache/model.json'), 'utf8')), model);
  assert.equal(record.explanation, 'Sorted shifts.');
  assert.equal(record.tokens.total_tokens, 12);
  assert.deepEqual(readFileSync(join(engineer, 'patch', target)), readFileSync(join(demo, 'patches/sort', target)));
  assert.deepEqual(readFileSync(join(demo, target)), original);

  // Replay the boundary just before Omega recorded the Engineer's completed step.
  const baseline = history.find(line => JSON.parse(line).checkpoint.nextNodeIds.includes('engineer_patch'));
  assert.ok(baseline);
  writeFileSync(join(dir, 'checkpoint.json'), baseline);
  writeFileSync(join(log, 'summary.json'), '{}');
  const { stdout } = await execute(process.execPath, [cli, 'resume', '--job', job], {
    env: { ...env, NIGHTSHIFT_FAKE_TIRION: join(dir, 'must-not-run') },
  });
  assert.deepEqual(JSON.parse(stdout), outcome);
  assert.equal(JSON.parse(readFileSync(join(log, 'summary.json'), 'utf8')).cases[0].decision, 'verified');
});

test('retries a lost connection exactly once', async t => {
  const { outcome, calls, log } = await run(t, 'retry');
  const events = readFileSync(join(log, 'events.jsonl'), 'utf8');
  assert.match(events, /"exitCode":75.*tirion\.retry.*"exitCode":0/s);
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
