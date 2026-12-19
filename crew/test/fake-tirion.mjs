import assert from 'node:assert/strict';
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { basename, resolve } from 'node:path';

const args = process.argv.slice(2);
const value = flag => args[args.indexOf(flag) + 1];
assert.equal(value('-C'), process.cwd());
assert.equal(value('--format'), 'result-json');
assert.equal(value('--timeout'), '900');
assert.equal(value('--prompt-permission-mode'), 'fail-on-ask');
assert.ok(process.env.HOME);
assert.equal(process.env.NIGHTSHIFT_FAKE_EXECUTOR, undefined);
assert.ok(!args.includes('--allow-network'));
const task = value('-p');
assert.match(task, /tests\/test_hash.py/);
assert.match(task, /"failed":2/);
assert.match(task, /Simulated baseline failure/);

const scenario = basename(resolve('../..')).split('-')[0];
mkdirSync('.pytest_cache', { recursive: true });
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
}
console.log(JSON.stringify({ status: 'success', exit_code: 0, final_text: 'Sorted shifts.', usage: { total_tokens: 12 } }));
