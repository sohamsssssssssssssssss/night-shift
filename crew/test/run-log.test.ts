import assert from 'node:assert/strict';
import test from 'node:test';
import { scrub } from '../src/run-log.ts';

test('scrubs credentials and environment assignments without losing adjacent diff lines', () => {
  for (const value of ['Bearer example', 'API_KEY=example', 'ghp_example', 'sk-example',
    'password: example', 'HOME=/example', 'github_pat_example', 'sqp_example', 'example'.repeat(8)]) {
    assert.equal(scrub(`+ safe\n${value}\n- assert x == y`), '+ safe\n[redacted]\n- assert x == y');
  }
});

test('keeps token prefixes inside ordinary words', () => {
  const text = 'task-list risk-free desk-top-sk- my_hf_value unpypi-thing graph_x';
  assert.equal(scrub(text), text);
});
