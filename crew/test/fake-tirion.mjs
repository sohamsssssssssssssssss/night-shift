import assert from 'node:assert/strict';
import { appendFileSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { basename, resolve } from 'node:path';

const args = process.argv.slice(2);
const value = flag => args[args.indexOf(flag) + 1];
// macOS can pass /var/... in TMPDIR while getcwd resolves it under /private/var.
assert.equal(realpathSync(value('-C')), realpathSync(process.cwd()));
assert.equal(value('--format'), 'result-json');
assert.equal(value('--timeout'), '900');
assert.equal(value('--prompt-permission-mode'), 'fail-on-ask');
const state = process.env.TIRION_HOME;
assert.equal(process.env.HOME, state);
assert.equal(process.env.PATH, '/usr/bin:/bin:/usr/sbin:/sbin');
assert.ok(realpathSync(state).startsWith(resolve(realpathSync('..'), 'tirion-state-')));
assert.ok(process.env.TIRION_SETTINGS_PATH);
mkdirSync(resolve(state, 'workspaces'), { recursive: true });
writeFileSync(resolve(state, 'workspaces/.tirion-storage-admission.turnstile.lock'), '');
assert.throws(() => writeFileSync(resolve('../outside-work'), ''), { code: /^(EPERM|EACCES)$/ });
assert.equal(process.env.NIGHTSHIFT_FAKE_EXECUTOR, undefined);
assert.ok(!args.includes('--allow-network'));
const task = value('-p');
assert.match(task, /tests\/test_hash.py/);
assert.match(task, /"failed":2/);
assert.match(task, /Simulated baseline failure/);

const scenario = basename(resolve('../..')).split('-')[0];
mkdirSync('.pytest_cache', { recursive: true });
writeFileSync('.pytest_cache/model.json', JSON.stringify({
  provider_profile: value('--build-provider-profile'), base_model: value('--build-base-model'),
}));
const calls = '.pytest_cache/calls';
appendFileSync(calls, 'x');
const count = readFileSync(calls, 'utf8').length;
if (scenario === 'timeout') process.exit(143);
if (scenario === 'approval') process.exit(1);
if (scenario === 'lost' || (scenario === 'retry' && count === 1)) process.exit(75);
if (scenario === 'source') {
  appendFileSync('src/demo/__init__.py', '\n# changed by fixture\n');
} else {
  const test = 'tests/test_hash.py';
  writeFileSync(test, readFileSync(test, 'utf8').replace('list(shifts())', 'sorted(shifts())'));
  if (task.includes('Sonar findings')) {
    assert.match(task, /python:S1/);
    assert.match(readFileSync(test, 'utf8'), /sorted\(shifts\(\)\)/);
    appendFileSync(test, scenario === 'rejectrevision'
      ? '\nimport pytest\npytest.skip("invalid revision")\n' : '\n# Sonar revision fixture\n');
  }
}
console.log(JSON.stringify({ status: 'success', exit_code: 0, final_text: 'Sorted shifts.', usage: { total_tokens: 12, detail: 'do not publish', cached: false, nested: { count: 3 } } }));
